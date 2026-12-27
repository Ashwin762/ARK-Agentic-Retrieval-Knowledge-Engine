"""
M13: voice reply mode, the spoken-text sanitiser, the local intent matcher,
the new Windows skills and their risk tiers, known-app vs other launches,
Google tools absent unless configured, reminder alerts, and power
throttling. Mocked OS calls and LLMs only -- no network, no Groq, no mic,
no real app launches or key presses.
"""

import json
import os
import sys
import threading
from datetime import datetime, timezone

import numpy as np
import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from app import voice_approval, voice_style
from app.agent_communication import create_agent_api_router
from app.agent_runtime import AgentLimits, AgentRuntime
from app.approval_manager import ApprovalManager
from app.execution_boundary import ExecutionBoundary
from app.local_agent import HostConfig, LocalAgentHost
from app.local_intents import match_local_intent, parse_number
from app.permission_engine import Decision, PermissionEngine, PermissionPolicy
from app.tool_registry import Capabilities, RiskLevel, ToolRegistry, register_default_tools
from ark.assistant import perf
from ark.assistant.controller import AssistantController
from ark.assistant.reminders import ReminderWatcher, alert_text
from ark.assistant.speech_text import DETAILS_ON_SCREEN, strip_markup, to_speech
from ark.assistant.turn_log import TurnLogger
from tests.test_assistant_controller import FakeClient, FakeRecorder, FakeSTT, FakeTTS, FakeUI

WINDOWS = sys.platform == "win32"
ALL_FLAGS = ["ARK_ALLOW_GOOGLE", "ARK_ALLOW_SCREEN_READ", "ARK_ALLOW_DESKTOP_INPUT", "ARK_ALLOW_BROWSER",
             "ARK_ALLOW_FULL_DISK_ACCESS", "ARK_ALLOW_CLIPBOARD_READ", "ARK_ALLOW_CLIPBOARD_WRITE"]


class PoisonLLM:
    def invoke(self, messages):
        raise AssertionError("the LLM must not be called")


@pytest.fixture
def no_flags(monkeypatch):
    for name in ALL_FLAGS:
        monkeypatch.delenv(name, raising=False)


def make_registry():
    registry = ToolRegistry()
    register_default_tools(registry)
    return registry


@pytest.fixture
def registry(no_flags):
    return make_registry()


# ═══ Part A1: sanitiser ═════════════════════════════════════════════════
LONG_SEARCH_ANSWER = """The exact current time can be viewed on any of the clock websites listed below:

| Site | What it shows |
|------|---------------|
| **time.is** | Official atomic-clock time |

**How to get the current time right now**

1. Click any of the links above (e.g., https://time.is/).
2. The page shows the exact time.

**Sources used**
- Time.is 【Source 1】"""


def test_sanitiser_strips_markdown_tables_urls_and_citations():
    spoken, truncated = to_speech(LONG_SEARCH_ANSWER)
    assert truncated and spoken.endswith(DETAILS_ON_SCREEN)
    for bad in ("|", "**", "http", "time.is/", "【", "#", "```"):
        assert bad not in spoken
    body = spoken[: -len(DETAILS_ON_SCREEN)]
    assert len(body.split()) <= 40


def test_sanitiser_keeps_two_sentences_and_marks_truncation():
    spoken, truncated = to_speech("One fact. Two facts. Three facts. Four.")
    assert spoken == f"One fact. Two facts. {DETAILS_ON_SCREEN}" and truncated


def test_sanitiser_caps_words_even_within_two_sentences():
    long_sentence = " ".join(["word"] * 60) + "."
    spoken, truncated = to_speech(long_sentence)
    assert truncated and len(spoken.split()) == 40 + len(DETAILS_ON_SCREEN.split())


def test_short_plain_answer_is_untouched():
    assert to_speech("Paris.") == ("Paris.", False)
    assert to_speech("It's 7:50 PM.") == ("It's 7:50 PM.", False)


def test_sanitiser_removes_code_and_keeps_link_text():
    text = "Run this:\n```python\nprint('x')\n```\nSee [the docs](https://example.com/docs) for more."
    out = strip_markup(text)
    assert "print" not in out and "example.com" not in out and "the docs" in out


def test_abbreviations_do_not_split_sentences():
    spoken, truncated = to_speech("Meet at 5 p.m. Today. Bring snacks.")
    assert not truncated


# ═══ Part A1: server voice style ════════════════════════════════════════
class FakeLLM:
    def __init__(self, reply):
        self.reply, self.calls = reply, 0

    def invoke(self, messages):
        self.calls += 1
        return type("R", (), {"content": self.reply})()


def test_voice_style_skips_the_llm_for_short_plain_answers():
    assert voice_style.make_spoken("It's 7:50 PM.", llm_factory=lambda: PoisonLLM()) == "It's 7:50 PM."


def test_voice_style_rewrites_long_answers_with_one_llm_call():
    llm = FakeLLM("The exact time is on time.is; details are on screen.")
    assert voice_style.make_spoken(LONG_SEARCH_ANSWER, llm_factory=lambda: llm) == llm.reply
    assert llm.calls == 1


def test_voice_style_failure_returns_none():
    def broken():
        raise RuntimeError("no key")
    assert voice_style.make_spoken(LONG_SEARCH_ANSWER, llm_factory=broken) is None


def test_apply_to_task_only_for_voice_and_completed():
    done = {"status": "completed", "result": {"final_answer": "Paris."}}
    assert "spoken_answer" not in voice_style.apply_to_task(dict(done), None)
    assert voice_style.apply_to_task(dict(done), "voice")["spoken_answer"] == "Paris."
    waiting = {"status": "waiting_for_approval", "result": {"final_answer": None}}
    assert "spoken_answer" not in voice_style.apply_to_task(dict(waiting), "voice")


# ═══ Part B: local intent matcher ═══════════════════════════════════════
@pytest.mark.parametrize("text,tool,args", [
    ("What time is it?", "get_time", {}),
    ("what's the time", "get_time", {}),
    ("What is the date today?", "get_date", {}),
    ("What day is it?", "get_date", {}),
    ("Set volume to 30.", "set_system_volume", {"percent": 30}),
    ("set the volume to thirty percent", "set_system_volume", {"percent": 30}),
    ("Mute.", "set_volume_mute", {"muted": True}),
    ("unmute the sound", "set_volume_mute", {"muted": False}),
    ("Set brightness to 70%", "set_screen_brightness", {"percent": 70}),
    ("Pause the music", "media_play_pause", {}),
    ("Next song", "media_next", {}),
    ("Previous track", "media_prev", {}),
    ("Set a timer for one minute.", "create_timer", {"seconds": 60, "label": "Timer"}),
    ("set a 5 minute timer", "create_timer", {"seconds": 300, "label": "Timer"}),
    ("Hey Ark, open notepad please", "launch_known_application", {"app_id": "notepad"}),
    ("Open VS Code", "launch_known_application", {"app_id": "code"}),
    ("open file explorer", "launch_known_application", {"app_id": "explorer"}),
])
def test_local_intents_match(text, tool, args):
    intent = match_local_intent(text)
    assert intent is not None and intent.tool_name == tool and intent.arguments == args


@pytest.mark.parametrize("text", [
    "what time is the meeting tomorrow", "open the notepad file on my desktop", "set volume to 300",
    "what is the capital of France", "play some jazz on spotify", "open my resume", "stop",
    "remind me to call mom", "tell me a short joke", "",
])
def test_local_intents_do_not_match(text):
    assert match_local_intent(text) is None


def test_reminder_with_relative_time_matches():
    now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
    intent = match_local_intent("Remind me in 2 minutes to drink water", now=now)
    assert intent.tool_name == "create_reminder"
    assert intent.arguments == {"text": "drink water", "fire_at": "2026-12-13T12:02:00+00:00"}


def test_open_only_matches_apps_on_the_known_list():
    assert match_local_intent("open chrome", known_app_ids=["notepad"]) is None
    assert match_local_intent("open notepad", known_app_ids=["notepad"]).tool_name == "launch_known_application"


def test_number_words():
    assert parse_number("thirty five") == 35 and parse_number("100") == 100 and parse_number("banana") is None


# ═══ Part B: runtime uses local intents with zero LLM calls ═════════════
def make_runtime(registry):
    engine = PermissionEngine(policy=PermissionPolicy.default())
    approvals = ApprovalManager()
    boundary = ExecutionBoundary(registry, engine, approval_manager=approvals)
    return AgentRuntime(boundary, registry, limits=AgentLimits(max_replans=0), llm=PoisonLLM(),
                        approval_manager=approvals)


def test_runtime_plans_local_intent_without_llm(registry):
    plan = make_runtime(registry)._create_plan("What time is it?")
    assert [s.tool_name for s in plan.steps] == ["get_time"]
    assert plan.allowed_tool_names == {"get_time"}


def test_runtime_time_request_completes_end_to_end_without_llm(registry):
    result = make_runtime(registry).run("What time is it?")
    assert result.status.value == "completed"
    assert result.final_answer.startswith("It's ")


def test_runtime_volume_request_stops_at_ask_without_llm(registry, monkeypatch):
    if not WINDOWS:
        pytest.skip("volume tool is Windows-only")
    called = []
    monkeypatch.setattr("app.system_skills.set_volume", lambda p: called.append(p) or {"volume": p})
    result = make_runtime(registry).run("set volume to 30")
    assert result.status.value == "waiting_for_approval"
    assert called == []  # nothing executed before approval


def test_local_intents_off_when_fast_path_disabled(registry, monkeypatch):
    monkeypatch.setenv("ARK_FAST_PATH_ENABLED", "0")
    assert make_runtime(registry)._try_local_intent("What time is it?") is None


def test_local_intent_for_unregistered_tool_falls_back(no_flags):
    registry = make_registry()
    del registry._tools["get_time"]  # e.g. a deployment that doesn't register the clock tool
    assert make_runtime(registry)._try_local_intent("What time is it?") is None


# ═══ Part B: risk tiers and decisions (default policy) ══════════════════
EXPECTED = {
    "get_time": (Capabilities.SYSTEM_CLOCK_READ, RiskLevel.LOW, Decision.ALLOW),
    "get_date": (Capabilities.SYSTEM_CLOCK_READ, RiskLevel.LOW, Decision.ALLOW),
    "create_timer": (Capabilities.ASSISTANT_REMINDER_WRITE, RiskLevel.MEDIUM, Decision.ASK),
    "create_reminder": (Capabilities.ASSISTANT_REMINDER_WRITE, RiskLevel.MEDIUM, Decision.ASK),
    "search_watched_folders": (Capabilities.FILESYSTEM_SEARCH_CONTENTS, RiskLevel.MEDIUM, Decision.ASK),
    "delete_sandbox_file": (Capabilities.FILESYSTEM_DELETE, RiskLevel.HIGH, Decision.DENY),
}
EXPECTED_WINDOWS = {
    "set_system_volume": (Capabilities.SYSTEM_VOLUME_CONTROL, RiskLevel.LOW, Decision.ASK),
    "set_volume_mute": (Capabilities.SYSTEM_VOLUME_CONTROL, RiskLevel.LOW, Decision.ASK),
    "set_screen_brightness": (Capabilities.SYSTEM_BRIGHTNESS_CONTROL, RiskLevel.LOW, Decision.ASK),
    "media_play_pause": (Capabilities.SYSTEM_MEDIA_CONTROL, RiskLevel.LOW, Decision.ASK),
    "media_next": (Capabilities.SYSTEM_MEDIA_CONTROL, RiskLevel.LOW, Decision.ASK),
    "media_prev": (Capabilities.SYSTEM_MEDIA_CONTROL, RiskLevel.LOW, Decision.ASK),
    "launch_known_application": (Capabilities.DESKTOP_LAUNCH_KNOWN_APP, RiskLevel.LOW, Decision.ASK),
    "launch_application": (Capabilities.DESKTOP_LAUNCH_APP, RiskLevel.CRITICAL, Decision.ASK),
}


def _check(registry, name, expected):
    definition = registry.get(name).definition
    cap, risk, decision = expected
    assert (definition.capability, definition.risk_level) == (cap, risk)
    assert PermissionEngine(PermissionPolicy.default()).evaluate(definition).decision == decision


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_tool_tiers(registry, name):
    _check(registry, name, EXPECTED[name])


@pytest.mark.skipif(not WINDOWS, reason="Windows-only tools")
@pytest.mark.parametrize("name", sorted(EXPECTED_WINDOWS))
def test_windows_tool_tiers(registry, name):
    _check(registry, name, EXPECTED_WINDOWS[name])


@pytest.mark.skipif(not WINDOWS, reason="Windows-only tools")
def test_take_screenshot_is_medium_ask_and_only_registered_with_screen_read_flag(no_flags, monkeypatch):
    assert not make_registry().has("take_screenshot")
    monkeypatch.setenv("ARK_ALLOW_SCREEN_READ", "1")
    _check(make_registry(), "take_screenshot", (Capabilities.DESKTOP_SCREEN_READ, RiskLevel.MEDIUM, Decision.ASK))


def test_spoken_consent_matches_tiers():
    assert voice_approval.accepts_spoken_consent("low")       # launch_known_application, volume, media
    assert voice_approval.accepts_spoken_consent("medium")    # timers
    assert not voice_approval.accepts_spoken_consent("critical")  # launch_application


@pytest.mark.parametrize("flag", [None, "0", "false"])
def test_gmail_and_calendar_absent_unless_configured(no_flags, monkeypatch, flag):
    if flag is not None:
        monkeypatch.setenv("ARK_ALLOW_GOOGLE", flag)
    registry = make_registry()
    for name in ("calendar_today", "calendar_upcoming", "gmail_unread_summary"):
        assert not registry.has(name)


def test_gmail_and_calendar_registered_read_only_when_configured(no_flags, monkeypatch):
    monkeypatch.setenv("ARK_ALLOW_GOOGLE", "1")
    registry = make_registry()  # registration only: no OAuth, no network
    assert registry.get("calendar_today").definition.capability == Capabilities.CALENDAR_READ
    assert registry.get("gmail_unread_summary").definition.capability == Capabilities.EMAIL_READ


def test_no_allow_flag_means_no_gated_tools(no_flags):
    """With every ARK_ALLOW_* unset, none of the opt-in tools exist."""
    names = set(make_registry().list_tool_names())
    gated = {"take_screenshot", "ask_about_screen", "calendar_today", "gmail_unread_summary", "read_clipboard",
             "write_clipboard", "read_unrestricted_file", "invoke_ui_element", "browser_navigate"}
    assert not names & gated


# ═══ Part B: tool handlers with mocked OS ═══════════════════════════════
def test_get_time_and_date_messages(monkeypatch):
    from app import system_skills
    fixed = datetime(2026, 12, 13, 19, 5, tzinfo=timezone.utc)
    monkeypatch.setattr(system_skills, "_now", lambda: fixed)
    assert system_skills.current_time()["message"] == "It's 7:05 PM."
    assert system_skills.current_date()["message"] == "Today is Sunday, December 13, 2026."


@pytest.mark.parametrize("action,vk", [("play_pause", 0xB3), ("next", 0xB0), ("prev", 0xB1)])
def test_media_key_sends_exactly_one_fixed_key(monkeypatch, action, vk):
    from app import system_skills
    sent = []

    class FakeUser32:
        def keybd_event(self, key, scan, flags, extra):
            sent.append((key, flags))

    monkeypatch.setattr(system_skills, "_user32", lambda: FakeUser32())
    system_skills.send_media_key(action)
    assert sent == [(vk, 0x1), (vk, 0x3)]


def test_media_key_rejects_anything_else():
    from app import system_skills
    with pytest.raises(ValueError):
        system_skills.send_media_key("volume_up")


def test_create_timer_writes_a_reminder(registry, monkeypatch):
    seen = {}

    def fake_create(text, fire_at):
        seen.update(text=text, fire_at=fire_at)
        return {"id": "r1", "text": text, "fire_at": fire_at}

    monkeypatch.setattr("app.reminders_store.create_reminder", fake_create)
    out = registry.get("create_timer").handler({"seconds": 60})
    assert seen["text"] == "Timer: 1 minute is up" and out["message"] == "Timer set for 1 minute."
    delta = datetime.fromisoformat(seen["fire_at"]) - datetime.now(timezone.utc)
    assert 55 <= delta.total_seconds() <= 61


def test_create_timer_rejects_bad_durations(registry):
    from app.tool_registry import ToolInvocationError
    for bad in ({"seconds": 0}, {"seconds": 10 ** 6}, {"seconds": "ten"}, {"seconds": True}):
        with pytest.raises(ToolInvocationError):
            registry.get("create_timer").handler(bad)


def test_screenshot_saves_only_inside_the_watched_folder(tmp_path):
    from app.screenshot import SUBFOLDER, take_screenshot
    watched = [{"path": str(tmp_path / "docs"), "label": "Docs"}]
    os.makedirs(watched[0]["path"])
    out = take_screenshot(capture=lambda: b"\x89PNG fake", denial_reason=lambda: "", watched=watched,
                          now=datetime(2026, 12, 13, 12, 0, 0))
    assert out["path"] == os.path.join(watched[0]["path"], SUBFOLDER, "screenshot-20261213-120000.png")
    assert open(out["path"], "rb").read() == b"\x89PNG fake"


def test_screenshot_refused_for_denied_foreground_app(tmp_path):
    from app.screenshot import take_screenshot
    captured = []
    with pytest.raises(PermissionError):
        take_screenshot(capture=lambda: captured.append(1) or b"x", denial_reason=lambda: "'keepass.exe' is denied",
                        watched=[{"path": str(tmp_path), "label": "x"}])
    assert captured == []


def test_screenshot_needs_a_watched_folder():
    from app.screenshot import take_screenshot
    with pytest.raises(ValueError):
        take_screenshot(capture=lambda: b"x", denial_reason=lambda: "", watched=[])


def test_screenshot_unknown_label_is_refused(tmp_path):
    from app.screenshot import take_screenshot
    with pytest.raises(ValueError):
        take_screenshot("Secrets", capture=lambda: b"x", denial_reason=lambda: "",
                        watched=[{"path": str(tmp_path), "label": "Docs"}])


def test_search_watched_folders_name_content_and_question():
    from app.watched_search import search_watched_folders
    names = lambda q: [{"path": "/w/budget.txt", "name": "budget.txt"}]
    contents = lambda q: [{"path": "/w/budget.txt", "name": "budget.txt", "matches": [{"line": "total 42"}]},
                          {"path": "/w/notes.md", "name": "notes.md", "matches": [{"line": "budget soon"}]}]
    asked = []

    def answer(path, question):
        asked.append((path, question))
        return {"answer": "The total is 42.", "confidence": 0.9}

    out = search_watched_folders("budget", question="what's the total?", search_names=names,
                                 search_contents=contents, answer_from_file=answer)
    assert [r["name"] for r in out["results"]] == ["budget.txt", "notes.md"]
    assert out["results"][0]["matched"] == "name+content"
    assert asked == [("/w/budget.txt", "what's the total?")] and out["message"] == "The total is 42."

    out2 = search_watched_folders("budget", question="q", pick=2, search_names=names, search_contents=contents,
                                  answer_from_file=answer)
    assert asked[-1][0] == "/w/notes.md" and out2["chosen_file"] == "notes.md"


def test_search_watched_folders_never_answers_from_outside_results():
    from app.watched_search import search_watched_folders
    with pytest.raises(ValueError):
        search_watched_folders("x", question="q", pick=5, search_names=lambda q: [{"path": "/w/a", "name": "a"}],
                               search_contents=lambda q: [], answer_from_file=lambda p, q: {})


# ═══ [A] known-app allowlist vs everything else ═════════════════════════
@pytest.fixture
def known_apps_file(tmp_path, monkeypatch):
    notepad = tmp_path / "notepad.exe"
    notepad.write_bytes(b"")
    shell = tmp_path / "cmd.exe"
    shell.write_bytes(b"")
    cfg = tmp_path / "known_apps.json"
    cfg.write_text(json.dumps({"known_apps": [
        {"id": "notepad", "label": "Notepad", "paths": [str(tmp_path / "missing.exe"), str(notepad)]},
        {"id": "shell", "label": "Shell", "paths": [str(shell)]},
        {"id": "ghost", "label": "Ghost", "paths": [str(tmp_path / "nope.exe")]},
        {"id": "unset", "label": "Unset", "paths": ["%ARK_TEST_UNSET_VAR%\\x.exe"]},
    ]}), encoding="utf-8")
    monkeypatch.setattr("app.known_apps_config.CONFIG_PATH", str(cfg))
    monkeypatch.delenv("ARK_TEST_UNSET_VAR", raising=False)
    return {"notepad": str(notepad), "shell": str(shell)}


def test_known_apps_loader_first_existing_path_wins_and_skips_missing(known_apps_file):
    from app.known_apps_config import load_known_apps
    apps = {a["id"]: a["path"] for a in load_known_apps()}
    assert apps == {"notepad": os.path.abspath(known_apps_file["notepad"]),
                    "shell": os.path.abspath(known_apps_file["shell"])}


@pytest.fixture
def fake_create_process(monkeypatch):
    launched = []

    class Handle:
        def Close(self):
            pass

    fake_wp = type(sys)("win32process")
    fake_wp.STARTUPINFO = lambda: object()
    fake_wp.CreateProcess = lambda app, cmd, *rest: launched.append(cmd) or (Handle(), Handle(), 4242, 1)
    fake_wp.GetExitCodeProcess = lambda h: 259
    fake_wc = type(sys)("win32con")
    fake_wc.NORMAL_PRIORITY_CLASS, fake_wc.STILL_ACTIVE = 0x20, 259
    monkeypatch.setitem(sys.modules, "win32process", fake_wp)
    monkeypatch.setitem(sys.modules, "win32con", fake_wc)
    return launched


def test_known_app_launches_with_its_own_quoted_path_and_no_arguments(known_apps_file, fake_create_process):
    from app.launch_app import launch_known_application
    out = launch_known_application("notepad")
    assert out["success"] and out["message"] == "Opened Notepad."
    assert fake_create_process == ['"' + os.path.abspath(known_apps_file["notepad"]) + '"']


def test_unknown_app_is_refused_by_known_launcher(known_apps_file, fake_create_process):
    from app.launch_app import launch_known_application
    out = launch_known_application("calculator-not-listed")
    assert not out["success"] and fake_create_process == []


def test_hard_denylist_still_applies_to_known_apps(known_apps_file, fake_create_process):
    from app.launch_app import launch_known_application
    out = launch_known_application("shell")  # a cmd.exe on the known list is still refused
    assert not out["success"] and "Refused" in out["error"] and fake_create_process == []


def test_known_launcher_ignores_the_general_launchable_allowlist(known_apps_file, fake_create_process, monkeypatch):
    from app.launch_app import launch_known_application
    monkeypatch.setattr("app.launchable_apps_config.get_launchable_app",
                        lambda app_id: {"id": app_id, "label": "X", "path": known_apps_file["notepad"]})
    assert not launch_known_application("calculator")["success"]


@pytest.mark.skipif(not WINDOWS, reason="Windows-only tools")
def test_boundary_hard_denies_shell_on_known_list_before_any_approval(registry, known_apps_file):
    boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()), approval_manager=ApprovalManager())
    result = boundary.execute("launch_known_application", {"app_id": "shell"})
    assert not result.success and result.error["type"] == "HardExclusionDenied"


@pytest.mark.skipif(not WINDOWS, reason="Windows-only tools")
def test_known_app_asks_and_non_allowlisted_app_goes_to_critical_tool(registry, known_apps_file):
    boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()), approval_manager=ApprovalManager())
    known = boundary.execute("launch_known_application", {"app_id": "notepad"})
    assert not known.success and known.error["type"] == "PermissionApprovalRequired"
    assert known.permission_decision["risk_level"] == "low"
    other = boundary.execute("launch_application", {"app_id": "anything"})
    assert other.permission_decision["risk_level"] == "critical"
    assert other.error["type"] == "PermissionApprovalRequired"


def test_local_open_request_for_unlisted_app_is_not_a_known_launch(registry, known_apps_file):
    # chrome isn't in this test's known list -> no local intent -> normal planner (here: poisoned LLM)
    assert make_runtime(registry)._try_local_intent("open chrome") is None
    plan = make_runtime(registry)._try_local_intent("open notepad")
    assert plan.steps[0].tool_name == "launch_known_application"


# ═══ voice-style through the real HTTP API ══════════════════════════════
@pytest.fixture
def api(registry):
    host = LocalAgentHost(make_runtime(registry), config=HostConfig())
    app = FastAPI()
    app.include_router(create_agent_api_router(host))
    host.start()
    return TestClient(app)


def test_voice_request_gets_spoken_answer_and_web_request_does_not(api):
    voice = api.post("/api/v1/agent/tasks", json={"goal": "What time is it?", "response_style": "voice"}).json()
    web = api.post("/api/v1/agent/tasks", json={"goal": "What time is it?"}).json()
    assert voice["status"] == web["status"] == "completed"
    assert voice["spoken_answer"] == voice["result"]["final_answer"]
    assert "spoken_answer" not in web


def test_unknown_response_style_is_rejected(api):
    assert api.post("/api/v1/agent/tasks", json={"goal": "x", "response_style": "shout"}).status_code == 422


# ═══ assistant: local intents, voice mode, first audio ══════════════════
def make_controller(client, *transcripts, tmp_path, tts=None):
    tts = tts or FakeTTS()
    ui = FakeUI()
    shown = []
    ui.show_reply = shown.append
    c = AssistantController(client=client, recorder=FakeRecorder(), stt=FakeSTT(*transcripts), tts=tts, ui=ui,
                            turn_logger=TurnLogger(str(tmp_path / "a.jsonl")))
    return c, tts, shown


def test_local_intent_skips_llm_router_and_requests_voice_style(tmp_path):
    client = FakeClient()
    c, _, _ = make_controller(client, "What time is it?", tmp_path=tmp_path)
    record = c.run_turn(lambda: False)
    assert client.names() == ["submit_task"] and client.styles == ["voice"]
    assert record["route"] == "local"


def test_chat_route_requests_voice_style(tmp_path):
    client = FakeClient(route="chat")
    c, _, _ = make_controller(client, "what is the capital of France", tmp_path=tmp_path)
    c.run_turn(lambda: False)
    assert client.names() == ["route_intent", "chat"] and client.styles == ["voice"]


def test_long_answer_is_spoken_short_and_shown_in_full(tmp_path):
    client = FakeClient(task={"task_id": "t", "status": "completed", "result": {"final_answer": LONG_SEARCH_ANSWER}})
    c, tts, shown = make_controller(client, "summarize the clock sites", tmp_path=tmp_path)
    c.run_turn(lambda: False)
    assert tts.spoken[0].endswith(DETAILS_ON_SCREEN) and "|" not in tts.spoken[0]
    assert "time.is - Official atomic-clock time" in shown[0]  # overlay keeps the table content
    assert "https://time.is/" in shown[0] and "**" not in shown[0]


def test_runtime_spoken_answer_is_preferred(tmp_path):
    client = FakeClient(task={"task_id": "t", "status": "completed", "spoken_answer": "It's on time dot is.",
                              "result": {"final_answer": LONG_SEARCH_ANSWER}})
    c, tts, _ = make_controller(client, "summarize the clock sites", tmp_path=tmp_path)
    c.run_turn(lambda: False)
    assert tts.spoken == ["It's on time dot is."]


def test_first_audio_ms_is_logged(tmp_path):
    t = [0.0]

    def clock():
        t[0] += 0.25
        return t[0]

    client = FakeClient()
    c = AssistantController(client=client, recorder=FakeRecorder(), stt=FakeSTT("summarize my notes"), tts=FakeTTS(),
                            ui=FakeUI(), turn_logger=TurnLogger(str(tmp_path / "a.jsonl")), clock=clock)
    record = c.run_turn(lambda: False)
    assert isinstance(record["first_audio_ms"], int) and 0 < record["first_audio_ms"] <= record["total_ms"]
    entry = json.loads((tmp_path / "a.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert entry["first_audio_ms"] == record["first_audio_ms"]


def test_capture_waits_for_tts_to_go_idle(tmp_path):
    order = []

    class TrackingTTS(FakeTTS):
        def stop(self):
            order.append("stop")

        def wait_idle(self, timeout=2.0):
            order.append("wait_idle")
            return True

    class TrackingRecorder(FakeRecorder):
        def record_while_held(self, is_held):
            order.append("record")
            return super().record_while_held(is_held)

    c = AssistantController(client=FakeClient(), recorder=TrackingRecorder(), stt=FakeSTT("summarize my notes"),
                            tts=TrackingTTS(), ui=FakeUI(), turn_logger=TurnLogger(str(tmp_path / "a.jsonl")))
    c.run_turn(lambda: False)
    assert order[:3] == ["stop", "wait_idle", "record"]


def test_real_tts_reports_first_audio_and_goes_idle():
    from ark.assistant.tts import TextToSpeech

    class Engine:
        def connect(self, name, cb):
            self.cb = cb

        def say(self, text):
            pass

        def runAndWait(self):
            self.cb("utterance")

        def stop(self):
            pass

    t = TextToSpeech("", engine_factory=Engine)
    started = []
    t.speak("hello", on_start=lambda: started.append(1))
    assert started == [1] and t.wait_idle(0.1)


# ═══ timer / reminder alerts ════════════════════════════════════════════
class AlertClient:
    def __init__(self, due):
        self.due, self.acked = due, []

    def due_reminders(self):
        return [r for r in self.due if r["id"] not in self.acked]

    def acknowledge_reminder(self, rid):
        self.acked.append(rid)


def test_due_timer_is_toasted_spoken_once_and_acknowledged(tmp_path):
    client = AlertClient([{"id": "r1", "text": "Timer: 1 minute is up"}])
    c, tts, _ = make_controller(FakeClient(), tmp_path=tmp_path)
    toasts = []
    watcher = ReminderWatcher(client, c, notify=toasts.append)
    assert watcher.poll_once() == 1 and watcher.poll_once() == 0
    assert toasts == ["Timer: 1 minute is up."] and tts.spoken == ["Timer: 1 minute is up."]
    assert client.acked == ["r1"]


def test_alert_waits_for_running_turn(tmp_path):
    c, tts, _ = make_controller(FakeClient(), tmp_path=tmp_path)
    c._turn_lock.acquire()
    assert c.announce("Reminder: x.", wait_seconds=0.05) is False and tts.spoken == []
    c._turn_lock.release()
    assert c.announce("Reminder: x.") is True


def test_alert_text():
    assert alert_text({"text": "drink water"}) == "Reminder: drink water."
    assert alert_text({"text": ""}) == "Your reminder is due."


def test_backend_offline_never_crashes_the_watcher(tmp_path):
    class Down:
        def due_reminders(self):
            raise ConnectionError("down")

    c, _, _ = make_controller(FakeClient(), tmp_path=tmp_path)
    assert ReminderWatcher(Down(), c, notify=lambda m: None).poll_once() == 0


# ═══ power throttling opt-out ═══════════════════════════════════════════
def test_power_throttling_opt_out_requests_execution_speed_unthrottled():
    calls = []

    class Kernel32:
        def GetCurrentProcess(self):
            return -1

        def SetProcessInformation(self, handle, info_class, state_ptr, size):
            state = state_ptr._obj
            calls.append((info_class, state.Version, state.ControlMask, state.StateMask, size))
            return 1

    assert perf.disable_power_throttling(Kernel32()) is True
    assert calls == [(4, 1, 0x1, 0x0, 12)]


def test_power_throttling_failure_is_harmless():
    class Kernel32:
        def GetCurrentProcess(self):
            return -1

        def SetProcessInformation(self, *a):
            raise OSError("not supported")

    assert perf.disable_power_throttling(Kernel32()) is False
