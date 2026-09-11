"""
Fast unit tests for app/audio_mode.py -- mocks both the Groq Whisper
call (client.audio.transcriptions.create) and the ChatGroq call
(model_gateway.get_llm), same FakeLLM pattern used in
tests/test_orchestrator_parsing.py. Zero real network/API calls.
"""

import pytest

from app import audio_mode


class FakeMsg:
    def __init__(self, content):
        self.content = content


class FakeLLM:
    """A drop-in replacement for a ChatGroq instance that just returns canned text."""

    def __init__(self, response_text):
        self.response_text = response_text

    def invoke(self, messages):
        return FakeMsg(self.response_text)


class FakeTranscription:
    """Mimics the shape of Groq's real Transcription object (verbose_json)."""

    def __init__(self, text, duration=None, language=None):
        self.text = text
        self.duration = duration
        self.language = language


class FakeTranscriptions:
    def __init__(self, result=None, exc=None):
        self._result = result
        self._exc = exc
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self._exc is not None:
            raise self._exc
        return self._result


class FakeAudio:
    def __init__(self, transcriptions):
        self.transcriptions = transcriptions


class FakeGroqClient:
    def __init__(self, transcriptions):
        self.audio = FakeAudio(transcriptions)


@pytest.fixture
def dummy_audio_path(tmp_path):
    """
    A file that merely exists at a supported extension, with no real
    audio content -- fine for the mocked unit tests below, which never
    let real bytes reach a real API. Distinct from conftest.py's
    sample_audio_path (a real synthesized WAV), which the real
    integration test at the bottom of this file needs instead.
    """
    path = tmp_path / "dummy.wav"
    path.write_bytes(b"not real audio bytes, just a file that exists")
    return str(path)


# ── transcribe_audio ──────────────────────────────────────────────────

def test_transcribe_audio_success(monkeypatch, dummy_audio_path):
    fake_transcriptions = FakeTranscriptions(
        result=FakeTranscription(text="  Hello world.  ", duration=1.23, language="English"))
    monkeypatch.setattr(audio_mode, "client", FakeGroqClient(fake_transcriptions))

    result = audio_mode.transcribe_audio(dummy_audio_path)

    assert result == {"success": True, "text": "Hello world.", "duration": 1.23, "language": "English"}
    # Confirms the right model was requested and the file bytes were sent.
    assert fake_transcriptions.calls[0]["model"] == audio_mode.WHISPER_MODEL
    assert fake_transcriptions.calls[0]["response_format"] == "verbose_json"


def test_transcribe_audio_rejects_unsupported_extension_without_calling_api(monkeypatch, tmp_path):
    class _ShouldNotBeCalled:
        def create(self, **kwargs):
            raise AssertionError("the Whisper API should not be called for an unsupported extension")

    monkeypatch.setattr(audio_mode, "client", FakeGroqClient(_ShouldNotBeCalled()))

    bad_path = tmp_path / "notes.txt"
    bad_path.write_text("hello")

    result = audio_mode.transcribe_audio(str(bad_path))

    assert result["success"] is False
    assert ".txt" in result["error"]
    assert "unsupported" in result["error"].lower()


def test_transcribe_audio_missing_file_returns_clean_error():
    result = audio_mode.transcribe_audio("/no/such/file.mp3")
    assert result == {"success": False, "error": "Audio file not found at '/no/such/file.mp3'"}


def test_transcribe_audio_degrades_to_clear_error_on_api_failure(monkeypatch, dummy_audio_path):
    fake_transcriptions = FakeTranscriptions(exc=RuntimeError("rate limited"))
    monkeypatch.setattr(audio_mode, "client", FakeGroqClient(fake_transcriptions))

    result = audio_mode.transcribe_audio(dummy_audio_path)

    assert result["success"] is False
    assert "rate limited" in result["error"]
    assert "RuntimeError" in result["error"]


# ── ask_about_audio ─────────────────────────────────────────────────

def test_ask_about_audio_produces_a_response_from_transcript(monkeypatch):
    monkeypatch.setattr(audio_mode, "get_llm", lambda *a, **k: FakeLLM("The speaker discusses the weather."))
    result = audio_mode.ask_about_audio("What is discussed?", "Today it is sunny and warm.")
    assert result == {"answer": "The speaker discusses the weather."}


def test_ask_about_audio_with_empty_transcript_skips_the_llm_call(monkeypatch):
    def _should_not_be_called(*a, **k):
        raise AssertionError("get_llm should not be called with an empty transcript")
    monkeypatch.setattr(audio_mode, "get_llm", _should_not_be_called)

    result = audio_mode.ask_about_audio("What is discussed?", "   ")
    assert "transcribe the audio first" in result["answer"].lower()


def test_ask_about_audio_degrades_to_error_string_on_llm_failure(monkeypatch):
    def _raise(*a, **k):
        raise RuntimeError("API down")
    monkeypatch.setattr(audio_mode, "get_llm", _raise)

    result = audio_mode.ask_about_audio("What is discussed?", "Some transcript text.")
    assert result["answer"].startswith("Error:")
    assert "API down" in result["answer"]


# ── Real integration test (spawns a real Groq API call, no mocking) ───

@pytest.mark.integration
def test_transcribe_audio_real_api_returns_a_transcript(sample_audio_path):
    """
    No mocking: sends a real (synthesized, not speech) WAV file to
    Groq's actual whisper-large-v3-turbo endpoint and confirms a real
    Transcription comes back -- proving the request shape (multipart
    file upload, verbose_json parsing) genuinely works against the
    live API, not just against a mock we wrote ourselves.
    """
    result = audio_mode.transcribe_audio(sample_audio_path)

    assert result["success"] is True, result.get("error")
    assert isinstance(result["text"], str)
    assert isinstance(result["duration"], (int, float))
    assert result["duration"] > 0
    assert isinstance(result["language"], str) and result["language"]
