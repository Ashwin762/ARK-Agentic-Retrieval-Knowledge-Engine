"""
Deterministic tests of app.voice_stt_local -- a real faster-whisper model
is NEVER loaded here (that would require a real network download of
model weights); _get_model is monkeypatched to a fake model object, and
the dispatch function is tested against both provider settings.
"""

import os

import pytest

import app.voice_stt_local as stl


class _FakeSegment:
    def __init__(self, text):
        self.text = text


class _FakeInfo:
    duration = 1.23
    language = "en"


class _FakeModel:
    def __init__(self, segments):
        self._segments = segments

    def transcribe(self, audio_path):
        return self._segments, _FakeInfo()


def test_transcribe_audio_local_missing_file_returns_clear_error():
    result = stl.transcribe_audio_local("C:/definitely/does/not/exist.wav")
    assert result["success"] is False
    assert "not found" in result["error"]


def test_transcribe_audio_local_joins_segments(monkeypatch, tmp_path):
    audio_path = tmp_path / "clip.wav"
    audio_path.write_bytes(b"not a real wav, never opened by the fake model")

    fake_model = _FakeModel([_FakeSegment(" hey "), _FakeSegment("ark ")])
    monkeypatch.setattr(stl, "_get_model", lambda: fake_model)

    result = stl.transcribe_audio_local(str(audio_path))
    assert result == {"success": True, "text": "hey ark", "duration": 1.23, "language": "en"}


def test_transcribe_audio_local_never_raises_on_model_error(monkeypatch, tmp_path):
    audio_path = tmp_path / "clip.wav"
    audio_path.write_bytes(b"x")

    def _broken_model():
        raise RuntimeError("simulated model load failure")

    monkeypatch.setattr(stl, "_get_model", _broken_model)
    result = stl.transcribe_audio_local(str(audio_path))
    assert result["success"] is False
    assert "simulated model load failure" in result["error"]


def test_transcribe_audio_dispatch_routes_to_local_when_configured(monkeypatch):
    from app import voice_config
    monkeypatch.setattr(voice_config, "STT_PROVIDER", "local")
    monkeypatch.setattr(stl, "transcribe_audio_local", lambda path: {"success": True, "text": "LOCAL", "duration": None, "language": None})
    result = stl.transcribe_audio_dispatch("fake.wav")
    assert result["text"] == "LOCAL"


def test_transcribe_audio_dispatch_routes_to_groq_by_default(monkeypatch):
    from app import voice_config
    monkeypatch.setattr(voice_config, "STT_PROVIDER", "groq")

    import app.audio_mode as audio_mode
    monkeypatch.setattr(audio_mode, "transcribe_audio", lambda path: {"success": True, "text": "GROQ", "duration": None, "language": None})

    result = stl.transcribe_audio_dispatch("fake.wav")
    assert result["text"] == "GROQ"
