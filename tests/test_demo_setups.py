"""
Demo review, Part 4: personalised setups ("Study", "Presentation").

A setup is stored in Settings, triggered only by its name in the user's own
words (matched in code), checked strictly on load, and run as an ordinary plan
card of existing tools: preview, per-step approvals, ledger and rewind. The
volume, brightness and app launcher are fakes here; the real desktop, speakers
and screen are never touched. No network, no Groq.
"""

import json
import sys

import pytest

from app import activity_log, card_view, setups
from tests.test_cherry_pick_b1 import card_of, select  # noqa: F401
from tests.test_file_ops_s3 import FakeBin, fake_bin  # noqa: F401  (fixture)
from tests.test_preview_r3 import pstack  # noqa: F401  (fixture)
from tests.test_rewind_r2 import stack  # noqa: F401  (fixture)
from tests.test_system_control_s2 import FakeDesk, desk  # noqa: F401  (fixture)

STUDY = {"name": "Study", "apps": ["notepad"], "layout": [{"app": "notepad", "position": "left"}],
         "volume": 30, "brightness": 60}
KNOWN = ["notepad", "calc", "explorer", "chrome"]


@pytest.fixture(autouse=True)
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(activity_log, "LOG_PATH", str(tmp_path / "audit.json"))
    monkeypatch.setenv("ARK_SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(setups, "known_app_ids", lambda: list(KNOWN))
    return tmp_path


def store(tmp_path, items):
    (tmp_path / "settings.json").write_text(json.dumps({"setups": items}), encoding="utf-8")


@pytest.fixture
def levels(monkeypatch):
    """Fake speakers and screen, plus a fake launcher that records what it opened."""
    from app import launch_app, system_skills
    state = {"volume": 70, "brightness": 40, "launched": []}

    def setter(what):
        def set_(percent):
            state[what] = max(0, min(100, int(round(float(percent)))))
            return {what: state[what]}
        return set_
    monkeypatch.setattr(system_skills, "get_volume", lambda: state["volume"])
    monkeypatch.setattr(system_skills, "get_brightness", lambda: state["brightness"])
    monkeypatch.setattr(system_skills, "set_volume", setter("volume"))
    monkeypatch.setattr(system_skills, "set_brightness", setter("brightness"))

    def launch(app_id):
        state["launched"].append(app_id)
        return {"success": True, "app_id": app_id, "message": f"Opened {app_id}."}
    monkeypatch.setattr(launch_app, "launch_known_application", launch)
    return state


@pytest.fixture
def sstack(pstack, levels, scratch):
    if sys.platform != "win32":
        pytest.skip("volume, brightness and the launcher are Windows tools")
    from app.tool_registry import (build_launch_known_application_tool, build_set_screen_brightness_tool,
                                   build_set_system_volume_tool)
    for t in (build_launch_known_application_tool(), build_set_system_volume_tool(),
              build_set_screen_brightness_tool()):
        pstack["runtime"].tool_registry.register(t, overwrite=True)
    store(scratch, [STUDY])
    pstack["levels"] = levels
    return pstack


def say(s, text, **context):
    return s["host"].submit_task(text, context=context or None)


# ═══ trigger, matched in code ═══════════════════════════════════════════
@pytest.mark.parametrize("text", ["Study", "study", "study mode", "start study", "Start Study mode.",
                                  "switch to study", "use the study setup".replace("the ", ""),
                                  "run study please", "set up study"])
def test_the_name_in_the_users_own_words_triggers(text):
    assert setups.match(text, [STUDY])["name"] == "Study"


@pytest.mark.parametrize("text", ["study for my exam", "what is study mode", "I study", "studying",
                                  "delete study", "open notepad", "", "start presentation"])
def test_other_requests_do_not_trigger(text):
    assert setups.match(text, [STUDY]) is None


def test_a_setup_request_becomes_a_plan_card_without_the_model(sstack):
    s = sstack
    before = list(s["llm"].calls) if hasattr(s["llm"], "calls") else None
    task = say(s, "start study")
    assert task.status.value == "waiting_for_approval", task.error
    card = card_of(s, task)
    assert card["setup"] == "Study"
    assert [r["tool"] for r in card["steps"]] == ["launch_known_application", "snap_window",
                                                  "set_system_volume", "set_screen_brightness"]
    if before is not None:
        assert s["llm"].calls == before                       # matched in code: no model call


# ═══ tainted text can never trigger a setup ═════════════════════════════
@pytest.mark.parametrize("context", [{"tainted": True}, {"untrusted_goal": True}, {"origin": "agent"},
                                     {"origin": "routine"}, {"origin": "routine:morning"}])
def test_tainted_or_agent_text_never_triggers(sstack, context):
    s = sstack
    task = say(s, "Study", **context)
    req = s["mgr"].get_request(task.pending_approval_id) if task.pending_approval_id else None
    assert not (req and (req.arguments or {}).get("setup"))
    assert s["levels"]["launched"] == [] and s["levels"]["volume"] == 70


def test_no_setup_module_writes_from_the_agent_path():
    import inspect
    src = inspect.getsource(setups)
    assert "write_text" not in src and "open(" not in src.replace("json.loads", "")   # read-only module
    from app import agent_runtime
    rt = inspect.getsource(agent_runtime)
    assert "save_setups" not in rt and "app_settings" not in rt.split("_try_setup_plan", 1)[1].split("def ", 2)[1]


# ═══ strict validation on load ══════════════════════════════════════════
@pytest.mark.parametrize("bad, reason", [
    ({**STUDY, "script": "x"}, "unknown field"),
    ({**STUDY, "apps": ["cmd"], "layout": []}, "not in the known-app list"),
    ({**STUDY, "layout": [{"app": "notepad", "position": "under"}]}, "unknown window position"),
    ({**STUDY, "layout": [{"app": "calc", "position": "left"}]}, "doesn't open"),
    ({**STUDY, "layout": [{"app": "notepad", "position": "left", "tool": "delete_file"}]}, "exactly"),
    ({**STUDY, "volume": 101}, "0 to 100"),
    ({**STUDY, "brightness": "50"}, "0 to 100"),
    ({**STUDY, "volume": True}, "0 to 100"),
    ({**STUDY, "name": "Rewind"}, "ARK's own commands"),
    ({**STUDY, "name": "Undo everything"}, "ARK's own commands"),
    ({**STUDY, "name": "x" * 40}, "1-30"),
    ({**STUDY, "name": "Study; rm"}, "1-30"),
    ({**STUDY, "apps": ["notepad", "notepad"]}, "twice"),
    ({"name": "Empty"}, "must open an app"),
    ("Study", "must be an object"),
])
def test_invalid_setups_are_rejected_with_the_reason(bad, reason):
    with pytest.raises(setups.SetupError, match=reason):
        setups.validate_setup(bad, KNOWN)


def test_load_rejects_each_bad_setup_and_keeps_the_good_ones(scratch):
    store(scratch, [STUDY, {**STUDY, "name": "Bad", "apps": ["powershell"], "layout": []},
                    {**STUDY, "name": "study"}, {"name": "Talk", "apps": [], "layout": [], "volume": 80}])
    valid, problems = setups.load_setups()
    assert [s["name"] for s in valid] == ["Study", "Talk"]
    assert any("'Bad' rejected" in p for p in problems) and any("used twice" in p for p in problems)


def test_a_rejected_setup_cannot_be_triggered(sstack, scratch):
    store(scratch, [{**STUDY, "apps": ["notepad", "cmd"]}])
    assert setups.load_setups()[0] == []
    task = say(sstack, "Study")
    req = sstack["mgr"].get_request(task.pending_approval_id) if task.pending_approval_id else None
    assert not (req and (req.arguments or {}).get("setup"))


def test_saving_is_all_or_nothing(scratch):
    from app import app_settings
    store(scratch, [STUDY])
    with pytest.raises(app_settings.SettingsError):
        app_settings.save_setups([STUDY, {**STUDY, "name": "Other", "volume": 500}])
    assert setups.load_setups()[0] == [STUDY]                 # untouched
    saved = app_settings.save_setups([{**STUDY, "name": "Presentation", "volume": None}])
    assert [s["name"] for s in saved] == ["Presentation"]
    assert json.loads((scratch / "settings.json").read_text())["setups"][0]["name"] == "Presentation"


def test_the_settings_route_needs_the_window(scratch, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api import settings_api as sa
    app = FastAPI()
    app.include_router(sa.router)
    client = TestClient(app)
    prefix = next(r.path for r in sa.router.routes if r.path.endswith("/setups"))
    assert client.get(prefix).status_code == 200
    assert client.put(prefix, json={"setups": [STUDY]}).status_code == 400            # no window header
    origin = sa._allowed_origins()[0]
    r = client.put(prefix, json={"setups": [STUDY]}, headers={"X-ARK-Settings": "1", "Origin": "https://evil.example"})
    assert r.status_code == 403                                                        # not ARK's window
    assert setups.load_setups()[0] == []
    bad = client.put(prefix, json={"setups": [{**STUDY, "apps": ["cmd"]}]}, headers={"X-ARK-Settings": "1", "Origin": origin})
    assert bad.status_code == 400 and setups.load_setups()[0] == []
    ok = client.put(prefix, json={"setups": [STUDY]}, headers={"X-ARK-Settings": "1", "Origin": origin})
    assert ok.status_code == 200, ok.text
    assert setups.load_setups()[0] == [STUDY]


# ═══ the card: per-step approvals, can't-undo stated ════════════════════
def test_card_states_outcome_and_what_rewind_cannot_restore(sstack):
    s = sstack
    card = card_of(s, say(s, "Study"))
    view = card_view.build({"tool_name": "approve_plan", "arguments": card})
    text = json.dumps(view)
    assert view["outcome"].startswith("Sets up Study")
    assert "won't close" in text                                   # rewind can't close the opened app
    # the normal rules: launch and levels ask, placing a window is allowed by default policy
    assert [r["decision"] for r in card["steps"]] == ["asks", "runs", "asks", "asks"]


def test_untick_a_step_and_only_the_rest_runs(sstack):
    s, lv = sstack, sstack["levels"]
    task = say(s, "Study")
    out = select(s, task, [1, 2, 3])                               # untick the brightness step
    assert out["approved"], out
    done = s["host"].resume_task(task.task_id, out["approval_id"])
    assert done.status.value == "completed", done.error
    assert lv["launched"] == ["notepad"] and lv["volume"] == 30 and lv["brightness"] == 40
    inner = [r for r in s["mgr"].list_requests(task_id=task.task_id) if not r.tool_name.startswith("approve_plan")]
    assert sorted(r.tool_name for r in inner) == ["launch_known_application", "set_system_volume"]
    assert all(r.status.value == "consumed" and r.channel == "click" for r in inner)   # each by its own hash


def test_voice_cannot_approve_a_setup_card_beyond_its_rules(sstack):
    s = sstack
    task = say(s, "Study")
    req = s["mgr"].get_request(task.pending_approval_id)
    assert req.tool_name == "approve_plan_click"          # opening an app can't be undone: click only
    from app.approval_manager import ApprovalChannelError
    with pytest.raises(ApprovalChannelError):
        s["mgr"].approve(task.pending_approval_id, channel="voice")
    assert s["levels"]["launched"] == []


# ═══ rewind of volume and layout ═══════════════════════════════════════
def _run_all(s):
    task = say(s, "Study")
    out = select(s, task, [1, 2, 3, 4])
    done = s["host"].resume_task(task.task_id, out["approval_id"])
    assert done.status.value == "completed", done.error
    return task


def test_rewind_puts_back_volume_brightness_and_the_window(sstack):
    from app import rewind
    s, lv, desk = sstack, sstack["levels"], sstack["desk"]
    rect_before = list(desk.win[101]["rect"])
    task = _run_all(s)
    assert lv["volume"] == 30 and lv["brightness"] == 60 and desk.win[101]["rect"] != rect_before
    plan = rewind.build_plan({"scope": "request", "task_id": task.task_id})
    c = rewind.card(plan)
    assert any("volume" in x for x in c["restore"]) and any("brightness" in x for x in c["restore"])
    assert any("notepad" in x.lower() or "window" in x.lower() for x in c["restore"])
    assert c["cannot_undo"] == ["Opened an app (rewind won't close it)"]
    rt = say(s, f"undo what you did in request {task.task_id}")
    assert rt.status.value == "waiting_for_approval", rt.error
    s["mgr"].approve(rt.pending_approval_id, channel="click")
    back = s["host"].resume_task(rt.task_id, rt.pending_approval_id)
    while back.status.value == "waiting_for_approval":
        s["mgr"].approve(back.pending_approval_id, channel="click")
        back = s["host"].resume_task(back.task_id, back.pending_approval_id)
    assert back.status.value == "completed", back.error
    assert lv["volume"] == 70 and lv["brightness"] == 40
    assert desk.win[101]["rect"] == rect_before
    assert lv["launched"] == ["notepad"]                           # rewind never launches or closes apps


def test_rewind_leaves_a_level_the_user_changed_since(sstack):
    from app import rewind
    s, lv = sstack, sstack["levels"]
    task = _run_all(s)
    lv["volume"] = 55                                              # the user moved it afterwards
    c = rewind.card(rewind.build_plan({"scope": "request", "task_id": task.task_id}))
    assert any("volume" in x.lower() for x in c["skip"]), c


def test_the_window_router_sends_a_setup_name_to_the_agent_without_the_model(scratch, monkeypatch):
    from app import intent_router, model_gateway
    store(scratch, [STUDY])

    def no_model(*a, **k):
        raise AssertionError("the router must not ask the model about a setup name")
    monkeypatch.setattr(model_gateway, "get_llm", no_model)
    assert intent_router.decide_route("start study", False, None) == intent_router.AGENT_ROUTE
    assert intent_router.decide_route("Study", True, None) == intent_router.CHAT_ROUTE        # attachment: chat
    store(scratch, [])
    from app.tool_registry import ToolRegistry
    assert intent_router.decide_route("Study", False, ToolRegistry()) == intent_router.CHAT_ROUTE   # model fails -> chat


def test_launch_waits_for_the_window_before_the_next_step(monkeypatch):
    from app import windows_control as wc
    seen = {"n": 0}

    def windows():
        seen["n"] += 1
        return [{"image": r"C:\\Apps\\Notepad.exe"}] if seen["n"] >= 3 else []
    monkeypatch.setattr(wc, "_top_level_windows", windows)
    assert wc.wait_for_window("notepad.exe", seconds=5, poll=0.01) is True and seen["n"] == 3
    monkeypatch.setattr(wc, "_top_level_windows", lambda: [])
    assert wc.wait_for_window("notepad.exe", seconds=0.05, poll=0.01) is False
