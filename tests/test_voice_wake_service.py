"""
Deterministic tests of app.voice_wake_service -- no real microphone or
network. sounddevice is replaced with a fake module whose InputStream
yields zero frames instantly; stdin is replaced with a StringIO so the
background reader thread delivers scripted PTT/QUIT commands without a
real pipe. Every assertion reads the real newline-delimited JSON this
module writes to stdout (via capsys), the same protocol
electron/wakeWordSupervisor.js will parse.
"""

import io
import json
import sys
import types

import numpy as np
import pytest

import app.voice_wake_service as svc


def _parse_events(captured_out: str):
    return [json.loads(line) for line in captured_out.strip().splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# _capture_and_transcribe
# ---------------------------------------------------------------------------
def _mute_chimes(monkeypatch):
    monkeypatch.setattr(svc.voice_tts, "play_acknowledgment_chime", lambda: None)
    monkeypatch.setattr(svc.voice_tts, "play_stop_listening_chime", lambda: None)


def test_capture_and_transcribe_emits_transcript_on_success(monkeypatch, capsys):
    _mute_chimes(monkeypatch)
    monkeypatch.setattr(svc.voice_capture, "record_bounded_command", lambda *a, **k: np.zeros(100, dtype="int16"))
    monkeypatch.setattr(svc, "_save_temp_wav", lambda audio: "fake.wav")
    monkeypatch.setattr(svc, "_cleanup_temp_wav", lambda path: None)

    import app.voice_stt_local as stl
    monkeypatch.setattr(stl, "transcribe_audio_dispatch", lambda path: {"success": True, "text": "set a timer"})

    svc._capture_and_transcribe()
    events = _parse_events(capsys.readouterr().out)
    assert {"event": "state", "state": "capturing"} in events
    assert {"event": "state", "state": "transcribing"} in events
    assert {"event": "transcript", "text": "set a timer"} in events


def test_capture_and_transcribe_emits_error_on_failed_transcription(monkeypatch, capsys):
    _mute_chimes(monkeypatch)
    monkeypatch.setattr(svc.voice_capture, "record_bounded_command", lambda *a, **k: np.zeros(100, dtype="int16"))
    monkeypatch.setattr(svc, "_save_temp_wav", lambda audio: "fake.wav")
    monkeypatch.setattr(svc, "_cleanup_temp_wav", lambda path: None)

    import app.voice_stt_local as stl
    monkeypatch.setattr(stl, "transcribe_audio_dispatch", lambda path: {"success": False, "error": "no speech detected"})

    svc._capture_and_transcribe()
    events = _parse_events(capsys.readouterr().out)
    assert {"event": "error", "message": "no speech detected"} in events
    assert not any(e.get("event") == "transcript" for e in events)


def test_capture_and_transcribe_emits_error_on_empty_transcript(monkeypatch, capsys):
    _mute_chimes(monkeypatch)
    monkeypatch.setattr(svc.voice_capture, "record_bounded_command", lambda *a, **k: np.zeros(100, dtype="int16"))
    monkeypatch.setattr(svc, "_save_temp_wav", lambda audio: "fake.wav")
    monkeypatch.setattr(svc, "_cleanup_temp_wav", lambda path: None)

    import app.voice_stt_local as stl
    monkeypatch.setattr(stl, "transcribe_audio_dispatch", lambda path: {"success": True, "text": "   "})

    svc._capture_and_transcribe()
    events = _parse_events(capsys.readouterr().out)
    assert {"event": "error", "message": "Didn't catch a clear command."} in events


def test_capture_and_transcribe_always_cleans_up_temp_file_even_on_error(monkeypatch):
    _mute_chimes(monkeypatch)
    monkeypatch.setattr(svc.voice_capture, "record_bounded_command", lambda *a, **k: np.zeros(100, dtype="int16"))
    monkeypatch.setattr(svc, "_save_temp_wav", lambda audio: "fake.wav")

    cleaned_up = []
    monkeypatch.setattr(svc, "_cleanup_temp_wav", lambda path: cleaned_up.append(path))

    import app.voice_stt_local as stl

    def _raise(path):
        raise RuntimeError("boom")

    monkeypatch.setattr(stl, "transcribe_audio_dispatch", _raise)

    with pytest.raises(RuntimeError):
        svc._capture_and_transcribe()
    assert cleaned_up == ["fake.wav"]


# ---------------------------------------------------------------------------
# run() -- fake sounddevice + scripted stdin, proves the PTT/QUIT protocol
# and that it never calls route_intent/chat/approve/deny (it imports none
# of those at all -- see test_voice_wake_service_never_imports_routing_or_approval_endpoints).
# ---------------------------------------------------------------------------
class _FakeStream:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n):
        return np.zeros((n, 1), dtype="int16"), False


class _FakeSoundDevice(types.ModuleType):
    def InputStream(self, **kwargs):
        return _FakeStream()


def test_run_emits_ready_and_listening_then_quits_cleanly(monkeypatch, capsys):
    monkeypatch.setattr(svc, "_ensure_wake_model_loaded", lambda: object())
    monkeypatch.setitem(sys.modules, "sounddevice", _FakeSoundDevice("sounddevice"))
    monkeypatch.setattr(sys, "stdin", io.StringIO("QUIT\n"))

    from app import voice_config
    monkeypatch.setattr(voice_config, "WAKE_ENGINE", "openwakeword")
    monkeypatch.setattr(svc.voice_wake, "resolve_wake_model_name", lambda: "hey_jarvis")
    monkeypatch.setattr(svc.voice_wake, "score_frame", lambda *a, **k: 0.0)
    monkeypatch.setattr(svc.voice_wake, "is_wake_detected", lambda score: False)

    svc.run()

    events = _parse_events(capsys.readouterr().out)
    assert {"event": "ready"} in events
    assert {"event": "state", "state": "listening"} in events
    assert not any(e.get("event") == "transcript" for e in events)


def test_run_handles_ptt_command_then_quits(monkeypatch, capsys):
    monkeypatch.setattr(svc, "_ensure_wake_model_loaded", lambda: object())
    monkeypatch.setitem(sys.modules, "sounddevice", _FakeSoundDevice("sounddevice"))
    monkeypatch.setattr(sys, "stdin", io.StringIO("PTT\nQUIT\n"))

    from app import voice_config
    monkeypatch.setattr(voice_config, "WAKE_ENGINE", "openwakeword")
    monkeypatch.setattr(svc.voice_wake, "resolve_wake_model_name", lambda: "hey_jarvis")
    monkeypatch.setattr(svc.voice_wake, "score_frame", lambda *a, **k: 0.0)
    monkeypatch.setattr(svc.voice_wake, "is_wake_detected", lambda score: False)

    captured_calls = []
    monkeypatch.setattr(svc, "_capture_and_transcribe", lambda: captured_calls.append(True))

    svc.run()
    assert captured_calls == [True]


def test_voice_wake_service_never_imports_routing_or_approval_endpoints():
    """Structural proof this helper process can never approve/deny or
    submit a task on its own -- it only ever produces a transcript. Same
    AST-identifier methodology as tests/test_voice_no_network_in_wake_stage.py."""
    import ast
    import os

    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "voice_wake_service.py")
    with open(path, "r", encoding="utf-8") as f:
        source = f.read()
    tree = ast.parse(source, filename=path)

    forbidden_identifiers = {"route_intent", "submit_task", "approve", "deny", "resume_task", "chat"}
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)

    overlap = forbidden_identifiers & found
    assert not overlap, f"app/voice_wake_service.py references routing/approval identifiers: {sorted(overlap)}"
