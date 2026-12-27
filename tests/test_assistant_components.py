"""
M11: config, agent client, audio capture, STT and TTS selection, and a
structural check that ark/assistant never reaches the safety core directly.
No network, no Groq, no mic, no model download.
"""

import ast
import json
import os
import threading
from pathlib import Path

import numpy as np
import pytest

from ark.assistant import audio, config, stt as stt_mod, tts as tts_mod
from ark.assistant.agent_client import AgentClient

ASSISTANT_DIR = Path(__file__).resolve().parent.parent / "ark" / "assistant"


# ── config ──────────────────────────────────────────────────────────────
@pytest.fixture
def clean_env(monkeypatch):
    for name in list(config._ENV_OVERRIDES) + ["ARK_AGENT_TOKEN", "ARK_ASSISTANT_CONFIG"]:
        monkeypatch.delenv(name, raising=False)


def test_defaults_are_local_stt_base_en_int8_cpu(tmp_path, clean_env):
    cfg = config.load_config(tmp_path / "missing.json")
    assert (cfg.stt_provider, cfg.stt_model, cfg.stt_compute_type, cfg.stt_device) == ("local", "base.en", "int8", "cpu")
    assert cfg.hotkey == "ctrl+alt+space"


def test_env_overrides_file(tmp_path, clean_env, monkeypatch):
    path = tmp_path / "assistant.json"
    path.write_text(json.dumps({"stt_provider": "local", "hotkey": "ctrl+alt+v"}), encoding="utf-8")
    monkeypatch.setenv("ARK_STT_PROVIDER", "groq")
    cfg = config.load_config(path)
    assert cfg.stt_provider == "groq" and cfg.hotkey == "ctrl+alt+v"


def test_invalid_stt_provider_is_rejected(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("ARK_STT_PROVIDER", "cloud-magic")
    with pytest.raises(ValueError):
        config.load_config(tmp_path / "missing.json")


def test_config_file_never_contains_the_agent_token(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("ARK_AGENT_TOKEN", "super-secret-token")
    path = config.ensure_config_file(tmp_path / "assistant.json")
    assert "super-secret-token" not in path.read_text(encoding="utf-8")
    assert config.agent_token() == "super-secret-token"


# ── agent client ────────────────────────────────────────────────────────
class _Resp:
    def __init__(self, body):
        self._body = body
        self.ok = True

    def raise_for_status(self):
        pass

    def json(self):
        return self._body


class _Session:
    def __init__(self):
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append(("POST", url, json, headers))
        return _Resp({"route": "agent"})

    def get(self, url, headers=None, timeout=None):
        self.calls.append(("GET", url, None, headers))
        return _Resp({})


def test_agent_client_uses_the_agent_api_and_sends_token_header():
    session = _Session()
    client = AgentClient("http://127.0.0.1:8000/", token="tok", session=session)
    assert client.route_intent("open notepad") == "agent"
    method, url, body, headers = session.calls[0]
    assert url == "http://127.0.0.1:8000/api/v1/agent/route-intent"
    assert body == {"message": "open notepad", "has_attachment": False}
    assert headers == {"X-ARK-Agent-Token": "tok"}


def test_agent_client_without_token_sends_no_auth_header():
    session = _Session()
    AgentClient("http://127.0.0.1:8000", session=session).submit_task("x")
    assert session.calls[0][3] == {}


# ── audio ───────────────────────────────────────────────────────────────
def _frames(n):
    return (np.full(1280, i, dtype=np.int16) for i in range(n))


def test_capture_stops_when_hotkey_released():
    held = iter([True, True, False])
    out = audio.collect_while_held(_frames(100), lambda: next(held), max_seconds=15)
    assert len(out) == 3 * 1280


def test_capture_never_exceeds_max_seconds():
    out = audio.collect_while_held(_frames(10_000), lambda: True, max_seconds=1.0)
    assert len(out) <= 16000 + 1280


def test_recorder_uses_injected_frame_source():
    rec = audio.Recorder(max_seconds=1.0, frame_source=lambda cap: _frames(5))
    assert len(rec.record_while_held(lambda: True)) == 5 * 1280


# ── STT ─────────────────────────────────────────────────────────────────
def test_too_short_audio_fails_without_loading_a_model():
    s = stt_mod.SpeechToText()
    result = s.transcribe(np.zeros(100, dtype=np.int16))
    assert result["success"] is False and s._model is None


def test_local_stt_uses_faster_whisper_model(monkeypatch):
    class Seg:
        def __init__(self, text):
            self.text = text

    class FakeModel:
        def transcribe(self, samples, language=None, beam_size=None, vad_filter=None):
            assert samples.dtype == np.float32 and language == "en"
            return [Seg(" open "), Seg("notepad ")], None

    s = stt_mod.SpeechToText(provider="local", model="base.en")
    s._model = FakeModel()
    assert s.transcribe(np.ones(16000, dtype=np.int16)) == {"success": True, "text": "open notepad"}


def test_groq_stt_goes_through_audio_mode_and_deletes_temp_file(monkeypatch):
    seen = {}

    def fake_transcribe(path):
        seen["path"] = path
        assert os.path.exists(path)
        return {"success": True, "text": "hello"}

    monkeypatch.setattr("app.audio_mode.transcribe_audio", fake_transcribe)
    s = stt_mod.SpeechToText(provider="groq")
    assert s.transcribe(np.ones(16000, dtype=np.int16)) == {"success": True, "text": "hello"}
    assert not os.path.exists(seen["path"])


def test_stt_never_raises(monkeypatch):
    s = stt_mod.SpeechToText(provider="local")

    class Boom:
        def transcribe(self, *a, **k):
            raise RuntimeError("model broke")

    s._model = Boom()
    result = s.transcribe(np.ones(16000, dtype=np.int16))
    assert result["success"] is False and "model broke" in result["error"]


# ── TTS ─────────────────────────────────────────────────────────────────
class _FakeEngine:
    instances = []

    def __init__(self):
        self.said, self.runs, self.stops = [], 0, 0
        _FakeEngine.instances.append(self)

    def say(self, text):
        self.said.append(text)

    def runAndWait(self):
        self.runs += 1

    def stop(self):
        self.stops += 1


def test_tts_falls_back_to_pyttsx3_without_a_piper_voice():
    _FakeEngine.instances = []
    t = tts_mod.TextToSpeech(piper_voice="", engine_factory=_FakeEngine)
    assert t.engine == "pyttsx3"
    t.speak("hello")
    assert [e.said for e in _FakeEngine.instances] == [["hello"]]


def test_pyttsx3_gets_a_fresh_engine_for_every_reply():
    # A cached pyttsx3 engine only speaks once on Windows (measured), so
    # every reply must use a new one.
    _FakeEngine.instances = []
    t = tts_mod.TextToSpeech(piper_voice="", engine_factory=_FakeEngine)
    t.speak("one")
    t.speak("two")
    assert [e.said for e in _FakeEngine.instances] == [["one"], ["two"]]
    assert all(e.runs == 1 for e in _FakeEngine.instances)


def test_barge_in_stops_the_engine_that_is_speaking():
    started, release = threading.Event(), threading.Event()

    class SlowEngine(_FakeEngine):
        def runAndWait(self):
            started.set()
            release.wait(2)

    _FakeEngine.instances = []
    t = tts_mod.TextToSpeech(piper_voice="", engine_factory=SlowEngine)
    worker = threading.Thread(target=t.speak, args=("a long answer",))
    worker.start()
    assert started.wait(2)
    t.stop()
    release.set()
    worker.join(2)
    assert _FakeEngine.instances[0].stops >= 1
    t.stop()  # nothing speaking -> no-op, never raises


def test_tts_falls_back_when_piper_voice_file_is_missing(tmp_path):
    t = tts_mod.TextToSpeech(piper_voice=str(tmp_path / "nope.onnx"))
    assert t.engine == "pyttsx3"


# ── structure ───────────────────────────────────────────────────────────
FORBIDDEN_MODULES = {
    "app.execution_boundary", "app.permission_engine", "app.approval_manager",
    "app.tool_registry", "app.agent_runtime", "app.local_agent",
}


@pytest.mark.parametrize("path", sorted(ASSISTANT_DIR.glob("*.py")), ids=lambda p: p.name)
def test_assistant_never_imports_the_safety_core_or_tools(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
        for name in names:
            assert name not in FORBIDDEN_MODULES, f"{path.name} imports {name}"
