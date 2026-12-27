"""
P1 (one desktop product): launcher startup order and port handoff, crash
restart with backoff, wake-word audio supervision, `ark doctor` checks,
short approval prompts, the Electron presence lock, and the Electron hotkey
being released while the assistant runs. Fakes only -- no real backend
process, mic, model, network or Groq.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from ark import launcher as L
from ark.assistant import presence, prompts
from ark.assistant.controller import BACKEND_DOWN_REPLY, error_reply
from ark.doctor import FAIL, OK, WARN, check_backend, check_llm, check_mic, check_speech_model, check_wake_word, \
    format_report, run_checks, summarize
from ark.supervision import RestartPolicy, Supervisor

REPO = Path(__file__).resolve().parent.parent


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds
        return False  # "not stopped"


# ═══ launcher: order, port handoff, shutdown ════════════════════════════
class FakeBackend:
    def __init__(self, port, events):
        self.port, self.events = port, events
        self._alive = False

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def start(self):
        self.events.append(("backend.start", self.port))
        self._alive = True

    def alive(self):
        return self._alive

    def exit_code(self):
        return None if self._alive else 1

    def stop(self, timeout=10.0):
        self.events.append(("backend.stop", self.port))
        self._alive = False


class FakeSupervisor:
    instances = []

    def __init__(self, name, **kw):
        self.name, self.kw, self.started, self.stopped = name, kw, False, False
        FakeSupervisor.instances.append(self)

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


class FakeHandle:
    def __init__(self):
        self.notes, self.said = [], []

    def notify(self, m):
        self.notes.append(m)

    def say(self, m):
        self.said.append(m)


class FakeFiles:
    def __init__(self, events):
        self.events = events

    def write_backend(self, port, pid):
        self.events.append(("backend.json", port))

    def remove_backend(self):
        self.events.append(("backend.json removed",))


def make_launcher(events, healthy=True, port=54321, handles=None):
    """Launcher with fakes. The fake assistant calls on_started (tray + hotkey
    + wake word ready), then waits for the background startup half before
    "quitting", so the recorded order is deterministic."""
    FakeSupervisor.instances = []
    box = {}

    def health_wait(url, is_alive=None):
        events.append(("health", url))
        return healthy

    def run_checks(url):
        events.append(("checks", url))
        return []

    def run_assistant(backend_url, checks, on_started, wait_for_backend):
        events.append(("assistant", backend_url, wait_for_backend))
        handle = FakeHandle()
        if handles is not None:
            handles.append(handle)
        on_started(handle)
        box["launcher"]._finish_thread.join(5)
        events.append(("assistant.quit",))
        return 0

    lch = L.Launcher(port_finder=lambda: events.append(("port", port)) or port,
                     backend_factory=lambda p: FakeBackend(p, events), health_wait=health_wait,
                     run_checks=run_checks, run_assistant=run_assistant,
                     show_error=lambda t, m: events.append(("error", m)), supervisor_factory=FakeSupervisor,
                     files=FakeFiles(events), models_status=lambda url: {"ready": True, "models": {}})
    box["launcher"] = lch
    return lch


def test_startup_order_ui_first_then_backend_checks_and_port_handoff():
    events = []
    assert make_launcher(events).run() == 0
    url = "http://127.0.0.1:54321"
    assert events == [("port", 54321), ("backend.start", 54321), ("backend.json", 54321),
                      ("assistant", url, False),  # tray/hotkey/wake start before the backend is healthy
                      ("health", url), ("checks", url),
                      ("assistant.quit",), ("backend.stop", 54321), ("backend.json removed",)]
    sup = FakeSupervisor.instances[0]
    assert sup.name == "backend" and sup.started and sup.stopped  # quit stops supervision too


def test_backend_that_never_gets_healthy_is_spoken_and_cleaned_up():
    events, handles = [], []
    assert make_launcher(events, healthy=False, handles=handles).run() == 0
    names = [e[0] for e in events]
    assert names == ["port", "backend.start", "backend.json", "assistant", "health", "assistant.quit",
                     "backend.stop", "backend.json removed"]
    assert "checks" not in names and not FakeSupervisor.instances  # no supervision of a backend that never came up
    assert handles[0].said and "didn't start" in handles[0].said[0]


def test_backend_command_is_loopback_only_on_the_chosen_port():
    cmd = L.backend_command(54321, python="py")
    assert cmd[cmd.index("--host") + 1] == "127.0.0.1" and cmd[cmd.index("--port") + 1] == "54321"
    assert "0.0.0.0" not in cmd


def test_find_free_port_returns_a_bindable_loopback_port():
    import socket
    port = L.find_free_port()
    with socket.socket() as s:
        s.bind(("127.0.0.1", port))


def test_backend_process_spawns_with_the_port_and_stops_cleanly(tmp_path):
    calls = {}

    class Proc:
        pid = 7
        def __init__(self): self.code = None
        def poll(self): return self.code
        def terminate(self): calls["terminate"] = True; self.code = 0
        def wait(self, timeout=None): return self.code
        def kill(self): calls["kill"] = True

    def popen(cmd, **kw):
        calls["cmd"], calls["kw"] = cmd, kw
        return Proc()

    tied = []
    b = L.BackendProcess(55555, python="py", cwd=tmp_path, log_path=tmp_path / "backend.log", popen=popen,
                         tie_to_parent=tied.append)
    b.start()
    assert len(tied) == 1  # child joins the kill-on-close job, so it can't outlive the launcher
    assert b.alive() and calls["cmd"][-3] == "55555" and b.url == "http://127.0.0.1:55555"
    b.stop()
    assert calls.get("terminate") and not b.alive() and "kill" not in calls


def test_wait_for_health_polls_until_ok_and_fails_fast_if_process_dies():
    clock = FakeClock()
    answers = iter([False, False, True])
    assert L.wait_for_health("u", probe=lambda url: next(answers), sleep=clock.sleep, clock=clock)
    assert not L.wait_for_health("u", probe=lambda url: False, is_alive=lambda: False, sleep=clock.sleep, clock=clock)
    clock2 = FakeClock()
    assert not L.wait_for_health("u", timeout=5, probe=lambda url: False, sleep=clock2.sleep, clock=clock2)


# ═══ supervision: restart + backoff + give up ═══════════════════════════
def test_restart_policy_backoff_and_three_per_minute():
    clock = FakeClock()
    p = RestartPolicy(clock=clock)
    assert [p.record_failure() for _ in range(4)] == [1.0, 2.0, 4.0, None]
    clock.t += 61  # window slides: budget comes back
    assert p.record_failure() == 1.0


def make_supervisor(check_results, restart_fail=False):
    clock = FakeClock()
    notes, gave_up, restarts = [], [], []
    results = iter(check_results)

    def restart():
        restarts.append(clock.t)
        if restart_fail:
            raise RuntimeError("port in use")

    sup = Supervisor("backend", check=lambda: next(results), restart=restart, notify=notes.append,
                     policy=RestartPolicy(clock=clock), on_give_up=gave_up.append, sleep=clock.sleep)
    return sup, notes, gave_up, restarts, clock


def test_crash_is_restarted_with_a_visible_message():
    sup, notes, gave_up, restarts, _ = make_supervisor(["process exited with code 1", None])
    assert sup.step() == "restarted" and sup.step() == "ok"
    assert restarts and notes[0].startswith("ARK backend stopped (process exited with code 1). Restarting in 1 s.")
    assert notes[1] == "ARK backend is back." and not gave_up


def test_backoff_grows_then_gives_up_loudly():
    sup, notes, gave_up, restarts, clock = make_supervisor(["dead"] * 5)
    assert [sup.step() for _ in range(4)] == ["restarted", "restarted", "restarted", "gave_up"]
    assert [round(b - a) for a, b in zip([0] + restarts, restarts)][1:] == [2, 4]  # 1 s, then 2 s, then 4 s
    assert len(gave_up) == 1 and "Gave up after 3 restarts" in gave_up[0] and sup.gave_up
    assert sup.step() == "gave_up"  # stays down, no restart storm


def test_failed_restart_counts_against_the_budget():
    sup, notes, gave_up, restarts, _ = make_supervisor(["dead"], restart_fail=True)
    assert sup.step() == "gave_up" and len(restarts) == 3 and gave_up


def test_backend_health_detects_exit_and_hang():
    class B:
        url = "http://127.0.0.1:1"
        def __init__(self): self.up = True
        def alive(self): return self.up
        def exit_code(self): return 3

    b = B()
    answers = iter([True, False, False, False])
    check = L.BackendHealth(b, probe=lambda url: next(answers), unhealthy_limit=3)
    assert [check(), check(), check(), check()] == [None, None, None, "not answering /health"]
    b.up = False
    assert check() == "process exited with code 3"


def test_launcher_restart_waits_for_health():
    events = []
    lch = make_launcher(events)
    lch.backend = FakeBackend(1, events)
    lch.health_wait = lambda url, is_alive=None: False
    with pytest.raises(RuntimeError):
        lch._restart_backend()


def test_supervisor_notifies_on_screen_and_speaks_when_giving_up():
    events, handles = [], []
    make_launcher(events, handles=handles).run()
    handle, sup = handles[0], FakeSupervisor.instances[0]
    sup.kw["notify"]("ARK backend stopped (x). Restarting in 1 s.")
    sup.kw["on_give_up"]("gave up")
    assert handle.notes == ["ARK backend stopped (x). Restarting in 1 s."]  # tray toast
    assert handle.said and "couldn't restart" in handle.said[0]  # spoken + toast


# ═══ wake-word audio supervision ════════════════════════════════════════
def test_wake_audio_errors_back_off_then_disable_wake_but_keep_hotkey(tmp_path):
    from ark.assistant.turn_log import TurnLogger
    from ark.assistant.wake import WakeWordListener
    from tests.test_assistant_wake import FakeWakeController, loaded_detector

    clock = FakeClock()
    problems = []
    w = WakeWordListener(loaded_detector(), FakeWakeController(), TurnLogger(str(tmp_path / "a.jsonl")),
                         restart_policy=RestartPolicy(clock=clock),
                         on_problem=lambda m, gave_up: problems.append((m, gave_up)))
    w._stop.wait = lambda d: False  # don't actually sleep
    w.set_enabled(True)
    assert [w.handle_audio_error(OSError("device lost")) for _ in range(4)] == [True, True, True, False]
    assert problems[0] == ("Microphone problem - restarting wake word in 1 s.", False)
    assert problems[-1] == ("Wake word stopped after repeated microphone errors. The hotkey still works.", True)
    assert w.enabled is False


# ═══ doctor ═════════════════════════════════════════════════════════════
def test_mic_check():
    assert check_mic(lambda: "Realtek Mic").status == OK
    assert check_mic(lambda: None).status == FAIL

    def boom():
        raise OSError("no devices")
    assert check_mic(boom).status == FAIL


def test_speech_model_check():
    assert check_speech_model("local", "base.en", cached=lambda m: True).status == OK
    r = check_speech_model("local", "base.en", cached=lambda m: False)
    assert r.status == WARN and "downloads once" in r.fix
    assert check_speech_model("groq", "x", env=lambda n: None).status == FAIL
    assert check_speech_model("groq", "x", env=lambda n: "secret").status == OK


def test_wake_check():
    assert check_wake_word("hey_jarvis", probe=lambda m: None).status == OK
    r = check_wake_word("hey_ark.onnx", probe=lambda m: "file not found")
    assert r.status == WARN and "hotkey" in r.detail


def test_backend_check():
    assert check_backend(None).status == WARN
    assert check_backend("http://127.0.0.1:1", probe=lambda u: True).status == OK
    assert check_backend("http://127.0.0.1:1", probe=lambda u: False).status == FAIL


def test_llm_check_never_reveals_the_key():
    secret = "gsk_TOPSECRET123"
    env = {"GROQ_API_KEY": secret}
    r = check_llm(env=env.get, probe=lambda u: False)
    assert r.status == OK and secret not in r.detail + r.fix
    assert check_llm(env={}.get).status == FAIL
    local = {"ARK_MODEL_PROVIDER": "ollama"}
    assert check_llm(env=local.get, probe=lambda u: True).detail == "local mode (Ollama running)"
    assert check_llm(env=local.get, probe=lambda u: False).status == FAIL


def test_run_checks_report_and_summary():
    from ark.assistant.config import AssistantConfig
    probes = {"mic": lambda: "Mic", "whisper": lambda m: True, "wake": lambda m: None,
              "http": lambda u: True, "env": {"GROQ_API_KEY": "k"}.get}
    results = run_checks(backend_url="http://127.0.0.1:9", cfg=AssistantConfig(), probes=probes)
    assert [r.name for r in results] == ["mic", "speech model", "wake word", "backend", "language model"]
    assert summarize(results) == "all checks OK"
    probes["mic"] = lambda: None
    results = run_checks(backend_url=None, cfg=AssistantConfig(), probes=probes)
    assert summarize(results) == "problem: mic (run ark doctor)"
    report = format_report(results)
    assert "[FAIL] mic" in report and "fix:" in report


def test_doctor_report_never_contains_the_key_value():
    from ark.assistant.config import AssistantConfig
    secret = "gsk_TOPSECRET123"
    probes = {"mic": lambda: "Mic", "whisper": lambda m: True, "wake": lambda m: None,
              "http": lambda u: True, "env": {"GROQ_API_KEY": secret}.get}
    results = run_checks(backend_url="http://127.0.0.1:9", cfg=AssistantConfig(), probes=probes)
    assert secret not in format_report(results) + summarize(results)


def test_doctor_cli_exit_code(monkeypatch, capsys):
    from ark import doctor
    from ark.doctor import CheckResult
    monkeypatch.setattr(doctor, "run_checks", lambda backend_url=None: [CheckResult("mic", FAIL, "none")])
    assert doctor.main([]) == 1
    monkeypatch.setattr(doctor, "run_checks", lambda backend_url=None: [CheckResult("mic", OK, "Mic")])
    assert doctor.main([]) == 0
    assert "ARK doctor" in capsys.readouterr().out


def test_ark_cli_dispatch(monkeypatch):
    import ark.__main__ as cli
    import ark.doctor
    monkeypatch.setattr(ark.doctor, "main", lambda argv: 7)
    assert cli.main(["doctor"]) == 7
    assert cli.main(["nonsense"]) == 2


# ═══ short approval prompts ═════════════════════════════════════════════
@pytest.mark.parametrize("tool,args,risk,expected", [
    ("set_system_volume", {"percent": 30}, "low", "Set volume to 30? Say yes or tap confirm."),
    ("create_timer", {"seconds": 300}, "medium", "Start a 5 minute timer? Say yes or tap confirm."),
    ("launch_known_application", {"app_id": "notepad"}, "low", "Open Notepad? Say yes or tap confirm."),
    ("launch_application", {"app_id": "notepad"}, "critical", "Open Notepad? Please confirm on screen."),
    ("open_url", {"url": "https://x"}, "high", "Open that web page? Please confirm on screen."),
    ("weird_tool", {}, "unknown", "Use weird tool? Please confirm on screen."),
])
def test_prompts_are_one_short_sentence(tool, args, risk, expected):
    text = prompts.approval_prompt({"tool_name": tool, "arguments": args, "risk_level": risk})
    assert text == expected and len(text.split()) <= 10


def test_high_and_critical_prompts_never_invite_a_spoken_yes():
    for risk in ("high", "critical", "unknown", ""):
        assert "yes" not in prompts.approval_prompt({"tool_name": "x", "risk_level": risk}).lower()


def test_long_argument_values_are_trimmed():
    text = prompts.approval_prompt({"tool_name": "create_reminder", "risk_level": "medium",
                                    "arguments": {"text": "call the bank about the mortgage refinance paperwork and fees"}})
    assert len(text) < 90 and "..." in text


# ═══ friendly errors ════════════════════════════════════════════════════
def test_backend_down_is_spoken_not_silent():
    import requests
    assert error_reply(requests.ConnectionError("refused")) == BACKEND_DOWN_REPLY
    assert error_reply(ValueError("x")) == "Sorry, something went wrong talking to ARK."


# ═══ presence lock + hotkey handoff ═════════════════════════════════════
def test_presence_lock_written_and_removed_only_by_its_owner(tmp_path):
    path = tmp_path / "assistant.lock"
    presence.write_lock("ctrl+alt+space", path=path, pid=1234)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["pid"] == 1234 and data["hotkey"] == "ctrl+alt+space" and set(data) == {"pid", "hotkey", "started_at"}
    presence.remove_lock(path, pid=999)  # someone else's
    assert path.exists()
    presence.remove_lock(path, pid=1234)
    assert not path.exists()


def test_hotkey_retries_while_electron_lets_go():
    from ark.assistant.__main__ import start_hotkey
    from ark.assistant.hotkey import HotkeyUnavailableError
    attempts, sleeps = [], []

    class Listener:
        def __init__(self, combo, on_press):
            attempts.append(combo)

        def start(self):
            if len(attempts) < 3:
                raise HotkeyUnavailableError("taken")

    start_hotkey("ctrl+alt+space", None, listener_factory=Listener, sleep=sleeps.append)
    assert len(attempts) == 3 and len(sleeps) == 2

    class Never(Listener):
        def start(self):
            raise HotkeyUnavailableError("taken by another app")

    attempts.clear()
    with pytest.raises(HotkeyUnavailableError):
        start_hotkey("ctrl+alt+space", None, listener_factory=Never, sleep=lambda s: None)
    assert len(attempts) == 5


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_electron_releases_hotkey_while_assistant_runs():
    """Runs electron/test/assistantPresence.test.js (node --test): presence
    detection plus main.js's real onAssistantPresence/registerPttHotkey
    driven against a fake globalShortcut."""
    result = subprocess.run(["node", "--test", str(REPO / "electron" / "test" / "assistantPresence.test.js")],
                            capture_output=True, text=True, timeout=60, cwd=str(REPO))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "fail 0" in result.stdout


def test_electron_main_wires_presence_before_hotkeys():
    src = (REPO / "electron" / "main.js").read_text(encoding="utf-8")
    assert src.index("stopAssistantWatch = watchAssistant(onAssistantPresence);") < src.index("  registerHotkey();\n")
    body = src[src.index("function registerPttHotkey"):]
    assert body.splitlines()[1].strip().startswith("if (assistantRunning) return;")
