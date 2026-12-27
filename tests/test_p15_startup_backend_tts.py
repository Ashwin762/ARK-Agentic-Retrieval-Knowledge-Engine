"""
P1.5: startup time (deferred transformers import, background RAG warm-up,
"still loading" notice), one backend shared with the Electron window
(~/.ark/backend.json, shared approval queue), no orphaned Electron children,
WinRT TTS with pyttsx3 fallback, and tray Quit / stale-file cleanup.
Fakes only: no real backend, models, mic, speaker, network or Groq.
"""

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import numpy as np
import pytest

from ark import runtime_files as rf
from ark.assistant import presence
from ark.assistant.controller import LOADING_NOTICE, AssistantController, PendingApproval
from ark.assistant.turn_log import TurnLogger
from ark.startup_timer import StartupTimer
from tests.test_assistant_controller import FakeClient, FakeRecorder, FakeSTT, FakeTTS, FakeUI, ask_task

REPO = Path(__file__).resolve().parent.parent


# ═══ 1. startup time ════════════════════════════════════════════════════
def test_langchain_import_no_longer_pulls_in_transformers_or_torch():
    """Fresh interpreter: with app.fast_startup, importing langchain_core's
    chat models must not import transformers/torch (it did: ~9 s warm,
    ~50 s cold), and token counting must still resolve lazily."""
    code = (
        "import sys\n"
        "from app.fast_startup import defer_langchain_tokenizer_import\n"
        "assert defer_langchain_tokenizer_import() is True\n"
        "import langchain_core.language_models.chat_models\n"
        "import langchain_core.language_models.base as base\n"
        "print('transformers' in sys.modules, 'torch' in sys.modules, base._HAS_TRANSFORMERS,"
        " base.GPT2TokenizerFast.__name__)\n"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=str(REPO), capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().splitlines()[-1] == "False False True _LazyGPT2TokenizerFast"


def test_deferral_is_a_no_op_when_too_late():
    from app.fast_startup import defer_langchain_tokenizer_import
    import langchain_core.language_models.base  # noqa: F401  (already imported in this test process)
    assert defer_langchain_tokenizer_import() is False


def test_api_main_defers_before_any_other_import():
    src = (REPO / "api" / "main.py").read_text(encoding="utf-8")
    assert src.index("defer_langchain_tokenizer_import()") < src.index("from fastapi import")


@pytest.fixture
def warmup():
    from app import model_warmup
    model_warmup._reset_for_tests()
    yield model_warmup
    model_warmup._reset_for_tests()


def test_model_warmup_reports_each_model_and_its_load_time(warmup):
    loaded = []
    status = warmup.warm_all({"embeddings": lambda: loaded.append("e"), "cross_encoder": lambda: loaded.append("c")})
    assert loaded == ["e", "c"] and status["ready"] is True
    assert {k: v["state"] for k, v in status["models"].items()} == {"embeddings": "ready", "cross_encoder": "ready"}
    assert all(isinstance(v["seconds"], float) for v in status["models"].values())


def test_model_warmup_failure_is_reported_not_raised(warmup):
    def boom():
        raise OSError("model files missing")
    status = warmup.warm_all({"embeddings": boom})
    assert status["ready"] is False and status["models"]["embeddings"]["state"] == "error"
    assert "model files missing" in status["models"]["embeddings"]["error"]


def test_model_warmup_can_be_disabled(warmup, monkeypatch):
    monkeypatch.setenv("ARK_WARM_MODELS", "0")
    assert warmup.start_background_warmup({"embeddings": lambda: None}) is False
    assert warmup.status() == {"ready": True, "models": {"embeddings": {"state": "skipped", "seconds": None,
                                                                         "error": None}}}


def test_model_warmup_runs_in_background_once(warmup, monkeypatch):
    monkeypatch.setenv("ARK_WARM_MODELS", "1")
    gate = threading.Event()
    assert warmup.start_background_warmup({"embeddings": gate.wait}) is True
    assert warmup.start_background_warmup({"embeddings": gate.wait}) is False  # only once per process
    assert warmup.status()["ready"] is False  # still loading -> /health already answers meanwhile
    gate.set()
    warmup._thread.join(5)
    assert warmup.status()["ready"] is True


def test_models_status_endpoint(warmup):
    from starlette.testclient import TestClient
    import api.main
    warmup.warm_all({"embeddings": lambda: None})
    body = TestClient(api.main.app).get("/api/v1/status/models").json()
    assert body["ready"] is True and body["models"]["embeddings"]["state"] == "ready"


def test_startup_timer_records_each_stage_once():
    t = [0.0]
    timer = StartupTimer(clock=lambda: t[0])
    t[0] = 1.25
    timer.mark("tray shown")
    t[0] = 9.0
    timer.mark("tray shown")  # first mark wins
    timer.mark("backend healthy")
    assert timer.summary() == {"tray shown": 1.25, "backend healthy": 9.0}


# ── "One moment, still loading" ────────────────────────────────────────
class StatusClient(FakeClient):
    def __init__(self, statuses, **kw):
        super().__init__(**kw)
        self.statuses = list(statuses)
        self.waited = []

    def models_status(self):
        value = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        if isinstance(value, Exception):
            raise value
        return value

    def wait_until_healthy(self, timeout):
        self.waited.append(timeout)
        return True


LOADING = {"ready": False, "models": {"embeddings": {"state": "loading"}}}
READY = {"ready": True, "models": {"embeddings": {"state": "ready"}}}


def make(client, *transcripts, tmp_path):
    tts, ui = FakeTTS(), FakeUI()
    c = AssistantController(client=client, recorder=FakeRecorder(), stt=FakeSTT(*transcripts), tts=tts, ui=ui,
                            turn_logger=TurnLogger(str(tmp_path / "a.jsonl")))
    return c, tts


def test_document_question_while_models_load_says_one_moment_then_answers(tmp_path):
    client = StatusClient([LOADING])
    c, tts = make(client, "what does my report say about the budget", tmp_path=tmp_path)
    record = c.run_turn(lambda: False)
    assert tts.spoken == [LOADING_NOTICE, "Done it."]  # notice first, never talked over
    assert record["notice"] == "loading" and client.names() == ["route_intent", "submit_task"]


def test_local_command_while_models_load_needs_no_notice(tmp_path):
    client = StatusClient([LOADING])
    c, tts = make(client, "what time is it", tmp_path=tmp_path)
    c.run_turn(lambda: False)
    assert tts.spoken == ["Done it."]


def test_backend_still_starting_waits_with_a_notice(tmp_path):
    client = StatusClient([ConnectionError("refused"), READY])
    c, tts = make(client, "what time is it", tmp_path=tmp_path)
    c.run_turn(lambda: False)
    assert client.waited and tts.spoken == [LOADING_NOTICE, "Done it."]


def test_once_ready_the_status_is_not_checked_again(tmp_path):
    client = StatusClient([READY])
    c, tts = make(client, "summarize my notes", "summarize my notes", tmp_path=tmp_path)
    c.run_turn(lambda: False)
    client.statuses = [AssertionError("should not be called")]
    c.run_turn(lambda: False)
    assert tts.spoken == ["Done it.", "Done it."]


# ═══ 2. one backend, one approval queue ═════════════════════════════════
def test_backend_json_has_port_pid_started_at_and_no_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_secret_value")
    path = rf.write_backend_file(54321, os.getpid(), path=tmp_path / "backend.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data) == {"port", "pid", "started_at"} and data["port"] == 54321
    assert "gsk_" not in path.read_text(encoding="utf-8")


def test_backend_env_adds_the_electron_console_origin_once():
    from ark.launcher import backend_env
    env = backend_env({"ARK_CORS_ALLOWED_ORIGINS": "http://localhost:5180,http://x:1"})
    origins = env["ARK_CORS_ALLOWED_ORIGINS"].split(",")
    assert origins.count("http://localhost:5180") == 1 and "http://127.0.0.1:5180" in origins and "http://x:1" in origins


def test_launcher_rewrites_backend_json_after_a_restart():
    from tests.test_p1_product import FakeBackend, FakeFiles, make_launcher
    events = []
    lch = make_launcher(events)
    lch.backend = FakeBackend(54321, events)
    lch._restart_backend()
    assert ("backend.json", 54321) in events


class QueueClient(FakeClient):
    def __init__(self, approval_status, task=None, **kw):
        super().__init__(**kw)
        self.approval_status = approval_status
        self.task_after = task or {"task_id": "t1", "status": "completed", "result": {"final_answer": "Opened Notepad."}}

    def get_approval(self, approval_id):
        self.calls.append(("get_approval", approval_id))
        if self.approval_status is None:
            return self.approval
        return {**(self.approval or {}), "status": self.approval_status}

    def get_task(self, task_id):
        self.calls.append(("get_task", task_id))
        return self.task_after


def pending_controller(client, tmp_path):
    task, approval = ask_task("critical")
    client.task, client.approval = task, approval
    tts, ui = FakeTTS(), FakeUI()
    c = AssistantController(client=client, recorder=FakeRecorder(), stt=FakeSTT("open notepad"), tts=tts, ui=ui,
                            turn_logger=TurnLogger(str(tmp_path / "a.jsonl")))
    client.approval_status = None
    c.run_turn(lambda: False)  # ASK -> card shown, pending set
    assert c.pending is not None
    return c, tts, ui


def test_approved_in_the_window_clears_our_card_and_speaks_the_result(tmp_path):
    client = QueueClient("approved")
    c, tts, ui = pending_controller(client, tmp_path)
    client.approval_status = "approved"
    said = c.check_pending_resolved(sleep=lambda s: None)
    assert said == "Opened Notepad." and tts.spoken[-1] == "Opened Notepad."
    assert c.pending is None and ui.cleared == 1
    assert "approve" not in client.names() and "resume_task" not in client.names()  # the window did that


def test_denied_in_the_window_is_spoken(tmp_path):
    client = QueueClient("denied")
    c, tts, ui = pending_controller(client, tmp_path)
    client.approval_status = "denied"
    assert c.check_pending_resolved(sleep=lambda s: None) == "Okay, cancelled on screen."
    assert c.pending is None


def test_still_pending_changes_nothing(tmp_path):
    client = QueueClient("pending")
    c, tts, ui = pending_controller(client, tmp_path)
    client.approval_status = "pending"
    assert c.check_pending_resolved() is None and c.pending is not None


def test_backend_down_while_checking_changes_nothing(tmp_path):
    client = QueueClient("pending")
    c, tts, ui = pending_controller(client, tmp_path)
    client.get_approval = lambda aid: (_ for _ in ()).throw(ConnectionError("down"))
    assert c.check_pending_resolved() is None and c.pending is not None


def test_window_approval_never_turns_a_spoken_yes_into_approval_for_critical(tmp_path):
    client = QueueClient("pending")
    c, tts, ui = pending_controller(client, tmp_path)
    c.stt = FakeSTT("yes")
    c.run_turn(lambda: False)
    assert "approve" not in client.names() and c.pending is not None


# ═══ 3. no orphaned children ════════════════════════════════════════════
def test_parent_watchdog_exits_when_the_parent_dies():
    from app.parent_watchdog import start_parent_watchdog
    alive = {"v": True}
    exited = threading.Event()
    stop = threading.Event()
    t = start_parent_watchdog(1234, is_alive=lambda pid: alive["v"], on_parent_exit=exited.set, interval=0.01, stop=stop)
    assert t is not None and not exited.wait(0.05)
    alive["v"] = False
    assert exited.wait(2)
    stop.set()


def test_parent_watchdog_off_without_a_parent(monkeypatch):
    from app.parent_watchdog import start_parent_watchdog
    monkeypatch.delenv("ARK_PARENT_PID", raising=False)
    assert start_parent_watchdog() is None


def test_wake_service_starts_the_watchdog():
    src = (REPO / "app" / "voice_wake_service.py").read_text(encoding="utf-8")
    assert "start_parent_watchdog()" in src


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_electron_node_tests_pass():
    files = [str(REPO / "electron" / "test" / f) for f in ("assistantPresence.test.js", "backendLocator.test.js")]
    out = subprocess.run(["node", "--test", *files], capture_output=True, text=True, timeout=120, cwd=str(REPO))
    assert out.returncode == 0, out.stdout + out.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_frontend_api_base_only_accepts_loopback():
    out = subprocess.run(["node", "--test", str(REPO / "frontend" / "src" / "services" / "apiBase.test.ts")],
                         capture_output=True, text=True, timeout=120, cwd=str(REPO))
    assert out.returncode == 0, out.stdout + out.stderr


def test_frontend_lists_every_pending_approval():
    panel = (REPO / "frontend" / "src" / "components" / "PendingApprovalsPanel.tsx").read_text(encoding="utf-8")
    app = (REPO / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert "listApprovals('pending')" in panel and "<PendingApprovalsPanel" in app
    assert "approveRequest(approvalId" in panel and "onApprove={handleApprove}" in panel  # only via a click


# ═══ 4. TTS ═════════════════════════════════════════════════════════════
class FakeWinRT:
    instances = []

    def __init__(self, voice="", rate=1.15):
        self.voice, self.rate, self.voice_name, self.calls = voice, rate, "Microsoft Zira", []
        FakeWinRT.instances.append(self)

    def synthesize(self, text):
        self.calls.append(text)
        import io
        import wave
        buf = io.BytesIO()
        tone = (np.sin(np.linspace(0, 200, 1600)) * 8000).astype(np.int16)
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(16000)
            wf.writeframes(np.concatenate([np.zeros(3200, np.int16), tone, np.zeros(8000, np.int16)]).tobytes())
        return buf.getvalue()


class FakePlayer:
    def __init__(self):
        self.played, self.stopped, self.events = [], 0, []

    def play(self, audio, samplerate):
        self.events.append("play")
        self.played.append((len(audio), samplerate))

    def wait(self):
        pass

    def stop(self):
        self.stopped += 1


def test_winrt_engine_is_used_kept_warm_and_trimmed():
    from ark.assistant.tts import TextToSpeech
    FakeWinRT.instances = []
    player = FakePlayer()
    t = TextToSpeech(engine="winrt", voice="Zira", winrt_factory=FakeWinRT, player=player)
    order = []
    t.speak("hello", on_start=lambda: order.append("start"))
    t.speak("again")
    assert t.engine == "winrt" and len(FakeWinRT.instances) == 1  # one synthesizer for the session
    assert FakeWinRT.instances[0].voice == "Zira" and FakeWinRT.instances[0].calls == ["hello", "again"]
    samples, rate = player.played[0]
    assert rate == 16000 and samples < 1600 + 2 * 640 + 10  # 0.2 s lead / 0.5 s trail silence trimmed to 40 ms
    assert order == ["start"]


def test_winrt_unavailable_falls_back_to_pyttsx3():
    from ark.assistant.tts import TextToSpeech
    from tests.test_assistant_components import _FakeEngine

    def broken(voice, rate=1.15):
        raise ImportError("winrt not installed")

    _FakeEngine.instances = []
    t = TextToSpeech(engine="winrt", winrt_factory=broken, engine_factory=_FakeEngine)
    t.speak("hello")
    assert t.engine == "pyttsx3" and _FakeEngine.instances[0].said == ["hello"]


def test_one_failed_winrt_synthesis_is_spoken_with_pyttsx3_not_silence():
    from ark.assistant.tts import TextToSpeech
    from tests.test_assistant_components import _FakeEngine

    class Flaky(FakeWinRT):
        def synthesize(self, text):
            raise OSError("synthesis failed")

    _FakeEngine.instances = []
    t = TextToSpeech(engine="winrt", winrt_factory=Flaky, engine_factory=_FakeEngine, player=FakePlayer())
    t.speak("still here")
    assert _FakeEngine.instances[0].said == ["still here"]


def test_barge_in_stops_winrt_playback():
    from ark.assistant.tts import TextToSpeech
    player = FakePlayer()
    t = TextToSpeech(engine="winrt", winrt_factory=FakeWinRT, player=player)
    t.stop()
    assert player.stopped == 1


def test_trim_silence_keeps_speech_and_margin():
    from ark.assistant.tts import trim_silence
    audio = np.concatenate([np.zeros(1000, np.int16), np.full(500, 9000, np.int16), np.zeros(4000, np.int16)])
    out = trim_silence(audio, 16000, keep_seconds=0.01)
    assert len(out) == 500 + 2 * 160 and trim_silence(np.zeros(10, np.int16), 16000).size == 0


def test_tts_config_defaults_and_validation(tmp_path, monkeypatch):
    from ark.assistant import config
    for name in config._ENV_OVERRIDES:
        monkeypatch.delenv(name, raising=False)
    cfg = config.load_config(tmp_path / "none.json")
    assert (cfg.tts_engine, cfg.tts_voice, cfg.tts_rate) == ("winrt", "", 1.15)
    monkeypatch.setenv("ARK_TTS_ENGINE", "kokoro")
    with pytest.raises(ValueError):
        config.load_config(tmp_path / "none.json")


def test_piper_is_documented_as_not_for_distribution():
    def flat(path):
        return " ".join(path.read_text(encoding="utf-8").split())
    readme, study = flat(REPO / "README.md"), flat(REPO / "docs" / "tts_study.md")
    assert "not supported for distribution" in study and "not supported for distribution" in readme
    reqs = (REPO / "requirements.txt").read_text(encoding="utf-8")
    assert not any(line.startswith("piper-tts") for line in reqs.splitlines())  # not installed by default


# ═══ 5. tray Quit and stale runtime files ═══════════════════════════════
class Part:
    def __init__(self, log, name, fail=False):
        self.log, self.name, self.fail = log, name, fail

    def stop(self):
        self.log.append(self.name)
        if self.fail:
            raise RuntimeError("already dead")


def test_tray_quit_stops_everything_and_removes_lock_and_backend_file(tmp_path, monkeypatch):
    from ark.assistant.__main__ import quit_assistant
    lock = tmp_path / "assistant.lock"
    backend = tmp_path / "backend.json"
    monkeypatch.setenv("ARK_ASSISTANT_LOCK", str(lock))
    monkeypatch.setenv("ARK_BACKEND_FILE", str(backend))
    presence.write_lock("ctrl+alt+space", path=lock)
    rf.write_backend_file(5555, os.getpid())
    log, after = [], []
    quit_assistant(reminders=Part(log, "reminders"), wake=Part(log, "wake", fail=True), hotkey=Part(log, "hotkey"),
                   tray=Part(log, "tray"), lock_file=lock, remove_backend_file=True, after=lambda: after.append(1))
    assert log == ["reminders", "wake", "hotkey", "tray"]  # a failing stop doesn't skip the rest
    assert not lock.exists() and not backend.exists() and after == [1]


def test_standalone_assistant_quit_leaves_someone_elses_backend_file(tmp_path, monkeypatch):
    from ark.assistant.__main__ import quit_assistant
    backend = tmp_path / "backend.json"
    monkeypatch.setenv("ARK_BACKEND_FILE", str(backend))
    rf.write_backend_file(5555, os.getpid())
    quit_assistant(lock_file=tmp_path / "none.lock", remove_backend_file=False)
    assert backend.exists()


def test_launcher_shutdown_removes_backend_file(tmp_path, monkeypatch):
    from ark.launcher import Launcher, RuntimeFiles
    backend = tmp_path / "backend.json"
    monkeypatch.setenv("ARK_BACKEND_FILE", str(backend))
    rf.write_backend_file(5555, os.getpid())
    Launcher(files=RuntimeFiles()).shutdown()
    assert not backend.exists()


def test_stale_files_with_dead_pids_are_ignored_and_cleaned_up(tmp_path, monkeypatch):
    lock, backend = tmp_path / "assistant.lock", tmp_path / "backend.json"
    monkeypatch.setenv("ARK_ASSISTANT_LOCK", str(lock))
    monkeypatch.setenv("ARK_BACKEND_FILE", str(backend))
    lock.write_text(json.dumps({"pid": 4242, "hotkey": "x", "started_at": 1}), encoding="utf-8")
    backend.write_text(json.dumps({"port": 1, "pid": 4243, "started_at": 1}), encoding="utf-8")
    dead = lambda pid: False
    assert rf.read_live(backend, dead, cleanup=False) is None and backend.exists()  # ignored...
    removed = rf.cleanup_stale(is_alive=dead)
    assert set(removed) == {lock, backend} and not lock.exists() and not backend.exists()  # ...and cleaned up


def test_live_files_are_kept(tmp_path, monkeypatch):
    lock, backend = tmp_path / "assistant.lock", tmp_path / "backend.json"
    monkeypatch.setenv("ARK_ASSISTANT_LOCK", str(lock))
    monkeypatch.setenv("ARK_BACKEND_FILE", str(backend))
    presence.write_lock("x", path=lock)
    rf.write_backend_file(1, os.getpid())
    assert rf.cleanup_stale() == [] and lock.exists() and backend.exists()
    assert presence.running_assistant(lock)["pid"] == os.getpid()


def test_corrupt_runtime_file_is_removed(tmp_path):
    bad = tmp_path / "backend.json"
    bad.write_text("{nope", encoding="utf-8")
    assert rf.read_live(bad) is None and not bad.exists()


def test_pid_alive():
    assert rf.pid_alive(os.getpid()) is True
    assert rf.pid_alive(0) is False and rf.pid_alive(None) is False and rf.pid_alive(True) is False
