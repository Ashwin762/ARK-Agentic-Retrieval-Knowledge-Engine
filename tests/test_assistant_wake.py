"""
M12: wake word detection (mocked openWakeWord), post-wake VAD cut-off,
spoken cancel while an approval is pending, the hotkey still working with
the wake word off, per-stage timings, and the M11 review fixes.
No network, no Groq, no real mic, no model download.
"""

import ast
import json
import time
from pathlib import Path

import numpy as np
import pytest

from ark.assistant import config, hotkey as hk, stt as stt_mod
from ark.assistant.controller import CANCELLED_REPLY, CONFIRM_ON_SCREEN, AssistantController, is_cancel
from ark.assistant.turn_log import TurnLogger
from ark.assistant.wake import FRAME_SAMPLES, WakeWordDetector, WakeWordListener, capture_until_silence
from tests.test_assistant_controller import (HELD, FakeClient, FakeRecorder, FakeSTT, FakeTTS, FakeUI, ask_task,
                                             make)
from tests.test_assistant_hotkey import FakeKernel32, FakeUser32

FRAME_S = FRAME_SAMPLES / 16000.0


def speech(n=1, amp=3000):
    return [np.full(FRAME_SAMPLES, amp, dtype=np.int16) * np.where(np.arange(FRAME_SAMPLES) % 2, 1, -1).astype(np.int16)
            for _ in range(n)]


def quiet(n=1):
    return [np.zeros(FRAME_SAMPLES, dtype=np.int16) for _ in range(n)]


# ── fake openWakeWord ──────────────────────────────────────────────────
class FakeOWWModel:
    """Scores a frame by a marker in its first sample: 7777 -> 0.9 (the
    wake phrase), anything else -> 0.1."""

    def __init__(self, wakeword_models, inference_framework):
        self.models = {"hey_jarvis": object()}
        self.framework = inference_framework
        self.resets = 0

    def predict(self, frame):
        return {"hey_jarvis": 0.9 if int(frame[0]) == 7777 else 0.1}

    def reset(self):
        self.resets += 1


def wake_frame():
    f = np.full(FRAME_SAMPLES, 50, dtype=np.int16)
    f[0] = 7777
    return f


def loaded_detector(threshold=0.5):
    d = WakeWordDetector("hey_jarvis", threshold, model_factory=FakeOWWModel)
    assert d.load()
    return d


class FakeWakeController:
    def __init__(self, accept=True, busy=False):
        self.paused = False
        self.accept = accept
        self.busy = busy
        self.begun = 0
        self.finished = []

    def is_busy(self):
        return self.busy

    def begin_wake_turn(self):
        self.begun += 1
        return self.accept

    def finish_wake_turn(self, audio):
        self.finished.append(audio)


def make_listener(tmp_path, controller=None, detector=None, **kw):
    controller = controller or FakeWakeController()
    detector = detector or loaded_detector()
    log = tmp_path / "assistant.jsonl"
    listener = WakeWordListener(detector, controller, TurnLogger(str(log)), **kw)
    listener.set_enabled(True)
    return listener, controller, log


# ── detection threshold ────────────────────────────────────────────────
def test_detector_loads_pretrained_placeholder_and_scores():
    d = loaded_detector()
    assert d.key == "hey_jarvis" and d.label == "hey jarvis"
    assert d.detected(d.score(wake_frame())) and not d.detected(d.score(quiet()[0]))


def test_score_above_threshold_starts_a_turn_and_logs_only_timestamp_and_score(tmp_path):
    listener, ctrl, log = make_listener(tmp_path)
    listener.process(iter(quiet(5) + [wake_frame()] + quiet(3) + speech(6) + quiet(20)))

    assert ctrl.begun == 1 and len(ctrl.finished) == 1
    assert len(ctrl.finished[0]) > 0
    lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert lines == [{"event": "wake", "timestamp": lines[0]["timestamp"], "score": 0.9}]


def test_score_below_threshold_never_starts_a_turn(tmp_path):
    listener, ctrl, log = make_listener(tmp_path, detector=loaded_detector(threshold=0.95))
    listener.process(iter(quiet(5) + [wake_frame()] + speech(10) + quiet(20)))
    assert ctrl.begun == 0 and ctrl.finished == []
    assert not log.exists()


def test_detector_state_is_reset_after_a_detection(tmp_path):
    det = loaded_detector()
    listener, _, _ = make_listener(tmp_path, detector=det)
    listener.process(iter([wake_frame()] + speech(4) + quiet(20)))
    assert det._model.resets == 1


def test_no_scoring_while_a_turn_is_running(tmp_path):
    listener, ctrl, log = make_listener(tmp_path, controller=FakeWakeController(busy=True))
    listener.process(iter([wake_frame()] * 5))
    assert ctrl.begun == 0 and not log.exists()


def test_cooldown_prevents_double_trigger(tmp_path):
    now = [0.0]
    listener, ctrl, _ = make_listener(tmp_path, controller=FakeWakeController(accept=False),
                                      clock=lambda: now[0])
    listener.process(iter([wake_frame(), wake_frame()]))
    assert ctrl.begun == 1
    now[0] = 5.0
    listener.process(iter([wake_frame()]))
    assert ctrl.begun == 2


def test_missing_custom_model_falls_back_to_hotkey_only(tmp_path):
    d = WakeWordDetector(str(tmp_path / "hey_ark.onnx"), model_factory=FakeOWWModel)
    assert d.load() is False and "not found" in d.error
    listener = WakeWordListener(d, FakeWakeController(), TurnLogger(str(tmp_path / "a.jsonl")))
    listener.set_enabled(True)
    assert listener.enabled is False


def test_custom_model_path_is_passed_to_openwakeword(tmp_path):
    path = tmp_path / "hey_ark.onnx"
    path.write_bytes(b"x")
    seen = {}

    def factory(wakeword_models, inference_framework):
        seen.update(models=wakeword_models, framework=inference_framework)
        m = FakeOWWModel(wakeword_models, inference_framework)
        m.models = {"hey_ark": object()}
        return m

    d = WakeWordDetector(str(path), model_factory=factory)
    assert d.load() and d.key == "hey_ark"
    assert seen == {"models": [str(path)], "framework": "onnx"}


def test_model_that_fails_to_load_reports_why():
    def boom(**kw):
        raise RuntimeError("onnxruntime missing")

    d = WakeWordDetector("hey_jarvis", model_factory=boom)
    assert d.load() is False and "onnxruntime missing" in d.error


# ── VAD cut-off ────────────────────────────────────────────────────────
def test_vad_stops_after_silence_following_speech():
    frames = iter(quiet(2) + speech(10) + quiet(30) + speech(10))
    audio = capture_until_silence(frames, silence_seconds=0.8, skip_seconds=0)
    silence_frames = round(0.8 / FRAME_S)
    assert len(audio) == (2 + 10 + silence_frames) * FRAME_SAMPLES
    assert len(list(frames)) > 0  # the trailing speech was never consumed


def test_vad_never_exceeds_max_seconds():
    audio = capture_until_silence(iter(speech(500)), max_seconds=8.0, skip_seconds=0)
    assert len(audio) == round(8.0 / FRAME_S) * FRAME_SAMPLES


def test_vad_returns_nothing_if_no_one_speaks():
    audio = capture_until_silence(iter(quiet(500)), start_timeout_seconds=2.0, skip_seconds=0)
    assert len(audio) == 0


def test_vad_threshold_adapts_to_ambient_noise():
    hum = speech(40, amp=400)  # above the fixed floor, but it's just a noisy room
    assert len(capture_until_silence(iter(hum), ambient_rms=400, start_timeout_seconds=1.0, skip_seconds=0)) == 0


def test_vad_skips_the_chime():
    frames = iter(speech(3) + quiet(60))
    assert len(capture_until_silence(frames, skip_seconds=3 * FRAME_S, start_timeout_seconds=1.0)) == 0


# ── full wake turn through the real controller ─────────────────────────
def wait_for(predicate, timeout=5.0):
    deadline = time.time() + timeout
    while not predicate() and time.time() < deadline:
        time.sleep(0.01)
    return predicate()


def test_wake_word_runs_the_same_pipeline_as_push_to_talk(tmp_path):
    client = FakeClient()
    tts, ui = FakeTTS(), FakeUI()
    recorder = FakeRecorder()
    log = tmp_path / "assistant.jsonl"
    logger = TurnLogger(str(log))
    c = AssistantController(client=client, recorder=recorder, stt=FakeSTT("set a timer"), tts=tts, ui=ui,
                            turn_logger=logger)
    listener = WakeWordListener(loaded_detector(), c, logger)
    listener.set_enabled(True)

    listener.process(iter([wake_frame()] + speech(8) + quiet(20)))
    assert wait_for(lambda: tts.spoken == ["Done it."])
    assert wait_for(lambda: not c.is_busy())

    assert client.names() == ["route_intent", "submit_task"]
    assert recorder.recorded == 0  # the wake path records via VAD, not hold-to-talk
    assert ui.states[0] == "listening"
    events = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert [e["event"] for e in events] == ["wake", "turn"]
    assert events[1]["trigger"] == "wake"


def test_wake_word_while_paused_is_ignored(tmp_path):
    client = FakeClient()
    c, _, _, _ = make(client, "anything", tmp_path=tmp_path)
    c.paused = True
    listener = WakeWordListener(loaded_detector(), c, TurnLogger(str(tmp_path / "w.jsonl")))
    listener.set_enabled(True)
    listener.process(iter([wake_frame()] + speech(5)))
    assert client.calls == []


# ── hotkey still works with the wake word off ──────────────────────────
def test_hotkey_still_works_when_wake_word_is_off(tmp_path):
    client = FakeClient()
    tts = FakeTTS()
    c = AssistantController(client=client, recorder=FakeRecorder(), stt=FakeSTT("summarize my meeting notes"), tts=tts,
                            ui=FakeUI(), turn_logger=TurnLogger(str(tmp_path / "a.jsonl")))
    listener = WakeWordListener(loaded_detector(), c, TurnLogger(str(tmp_path / "a.jsonl")))
    listener.set_enabled(False)
    listener.process(iter([wake_frame()] + speech(8) + quiet(20)))
    assert client.calls == []  # wake word off -> nothing happened

    hotkey_listener = hk.HotkeyListener("ctrl+alt+space", c.on_hotkey, user32=FakeUser32(), kernel32=FakeKernel32())
    hotkey_listener.start()
    assert wait_for(lambda: tts.spoken == ["Done it."])
    assert client.names() == ["route_intent", "submit_task"]


# ── spoken cancel ──────────────────────────────────────────────────────
@pytest.mark.parametrize("text", ["cancel", "Cancel.", "never mind", "Nevermind!", "forget it", "cancel that"])
def test_cancel_phrases(text):
    assert is_cancel(text)


@pytest.mark.parametrize("text", ["cancel my 3pm meeting", "open notepad", "yes", "", None])
def test_not_cancel_phrases(text):
    assert not is_cancel(text)


@pytest.mark.parametrize("risk", ["low", "medium", "high", "critical"])
@pytest.mark.parametrize("phrase", ["cancel", "never mind"])
def test_cancel_during_pending_approval_denies_it_via_the_endpoint(tmp_path, risk, phrase):
    task, approval = ask_task(risk)
    client = FakeClient(task=task, approval=approval)
    c, tts, ui, _ = make(client, "open notepad", phrase, tmp_path=tmp_path)

    c.run_turn(HELD)
    assert c.pending is not None
    record = c.run_turn(HELD)

    assert client.names()[-2:] == ["deny", "cancel_task"]
    assert "approve" not in client.names() and "resume_task" not in client.names()
    assert c.pending is None and ui.cleared == 1
    assert tts.spoken[-1] == CANCELLED_REPLY
    assert record["status"] == "cancelled"
    assert ui.states[-1] == "idle"


def test_cancel_with_nothing_pending_never_calls_the_runtime(tmp_path):
    client = FakeClient()
    c, tts, _, _ = make(client, "never mind", tmp_path=tmp_path)
    record = c.run_turn(HELD)
    assert client.calls == [] and tts.spoken == [CANCELLED_REPLY] and record["status"] == "cancelled"


def test_high_risk_yes_is_still_refused_after_cancel_support(tmp_path):
    task, approval = ask_task("high")
    client = FakeClient(task=task, approval=approval)
    c, tts, _, _ = make(client, "open notepad", "yes", tmp_path=tmp_path)
    c.run_turn(HELD)
    c.run_turn(HELD)
    assert "approve" not in client.names() and "deny" not in client.names()
    assert tts.spoken[-1] == CONFIRM_ON_SCREEN and c.pending is not None


# ── timings + debug line ───────────────────────────────────────────────
class StepClock:
    """Advances by a fixed step each time it's read."""

    def __init__(self):
        self.t = 0.0

    def __call__(self):
        self.t += 0.1
        return self.t


def test_turn_records_per_stage_timings_and_debug_line(tmp_path, capsys):
    client = FakeClient()
    c = AssistantController(client=client, recorder=FakeRecorder(), stt=FakeSTT("set a timer"), tts=FakeTTS(),
                            ui=FakeUI(), turn_logger=TurnLogger(str(tmp_path / "a.jsonl")), clock=StepClock(),
                            debug=True)
    record = c.run_turn(HELD)
    for key in ("stt_ms", "runtime_ms", "tts_ms", "total_ms"):
        assert isinstance(record[key], int) and record[key] >= 0
    assert record["total_ms"] == record["stt_ms"] + record["runtime_ms"] + record["tts_ms"]
    out = capsys.readouterr().out
    assert "[assistant] turn trigger=hotkey" in out and "first_audio=" in out and "total=" in out


def test_no_debug_line_by_default(tmp_path, capsys):
    c, _, _, _ = make(FakeClient(), "set a timer", tmp_path=tmp_path)
    c.run_turn(HELD)
    assert "[assistant] turn" not in capsys.readouterr().out


def test_stt_warm_up_runs_one_silent_decode():
    calls = []

    class FakeModel:
        def transcribe(self, samples, language=None, beam_size=None, vad_filter=None):
            calls.append((len(samples), vad_filter))

            def gen():
                calls.append("decoded")
                yield from ()
            return gen(), None

    s = stt_mod.SpeechToText(provider="local", model="base.en")
    s._model = FakeModel()
    s.warm_up()
    assert calls == [(16000, False), "decoded"]


# ── config + hotkey review fixes ───────────────────────────────────────
@pytest.fixture
def clean_env(monkeypatch):
    for name in list(config._ENV_OVERRIDES) + ["ARK_AGENT_TOKEN", "ARK_ASSISTANT_CONFIG"]:
        monkeypatch.delenv(name, raising=False)


def test_wake_defaults(tmp_path, clean_env):
    cfg = config.load_config(tmp_path / "missing.json")
    assert cfg.wake_word_enabled is True and cfg.wakeword_model == "hey_jarvis"
    assert cfg.wake_max_record_seconds == 8.0 and cfg.debug is False


def test_wakeword_model_and_flags_from_env(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("ARK_WAKEWORD_MODEL", r"C:\models\hey_ark.onnx")
    monkeypatch.setenv("ARK_WAKEWORD_ENABLED", "off")
    monkeypatch.setenv("ARK_ASSISTANT_DEBUG", "1")
    cfg = config.load_config(tmp_path / "missing.json")
    assert cfg.wakeword_model == r"C:\models\hey_ark.onnx"
    assert cfg.wake_word_enabled is False and cfg.debug is True


def test_bad_boolean_is_rejected(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("ARK_WAKEWORD_ENABLED", "maybe")
    with pytest.raises(ValueError):
        config.load_config(tmp_path / "missing.json")


def test_configured_hotkey_is_what_gets_registered(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("ARK_ASSISTANT_HOTKEY", "ctrl+alt+a")
    cfg = config.load_config(tmp_path / "missing.json")
    user32 = FakeUser32()
    listener = hk.HotkeyListener(cfg.hotkey, lambda is_held: None, user32=user32, kernel32=FakeKernel32())
    listener.start()
    assert wait_for(lambda: user32.unregistered == 1)
    assert user32.registered == [(hk.HOTKEY_ID, hk.MOD_CONTROL | hk.MOD_ALT | hk.MOD_NOREPEAT, ord("A"))]


def test_conflict_message_names_the_configured_combo_and_how_to_change_it():
    listener = hk.HotkeyListener("ctrl+alt+a", lambda is_held: None,
                                 user32=FakeUser32(register_ok=False), kernel32=FakeKernel32())
    with pytest.raises(hk.HotkeyUnavailableError) as err:
        listener.start()
    msg = str(err.value)
    assert "'ctrl+alt+a'" in msg and "ARK_ASSISTANT_HOTKEY" in msg and "Electron" not in msg


# ── privacy: the wake path never persists audio ────────────────────────
def test_wake_module_never_writes_audio():
    source = (Path(__file__).resolve().parent.parent / "ark" / "assistant" / "wake.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    called = {getattr(n.func, "attr", getattr(n.func, "id", None)) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    assert not called & {"open", "save_wav", "write", "tofile", "save", "dump", "log"}
    assert called & {"log_wake"}
