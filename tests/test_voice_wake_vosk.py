"""
Deterministic tests of app.voice_wake_vosk's own logic (grammar
restriction, partial/final result parsing, the missing-model error path).
No real Vosk model is loaded -- load_vosk_wake_recognizer() is only
exercised for its NotDownloaded error path; feed_frame() is exercised
against a fake recognizer object so these tests run without the ~40 MB
model file present.
"""

import json

import numpy as np
import pytest

import app.voice_wake_vosk as vw


class _FakeRecognizer:
    """Stands in for vosk.KaldiRecognizer: records fed bytes, returns a
    scripted partial/final result each call."""

    def __init__(self, scripted_results):
        self.scripted_results = list(scripted_results)
        self.fed = []

    def AcceptWaveform(self, data):
        self.fed.append(data)
        is_final, _ = self.scripted_results[len(self.fed) - 1]
        return is_final

    def Result(self):
        _, payload = self.scripted_results[len(self.fed) - 1]
        return json.dumps({"text": payload})

    def PartialResult(self):
        _, payload = self.scripted_results[len(self.fed) - 1]
        return json.dumps({"partial": payload})


def _frame():
    return np.zeros(1280, dtype="int16")


def test_feed_frame_detects_wake_phrase_in_partial_result():
    rec = _FakeRecognizer([(False, "hey ark")])
    assert vw.feed_frame(rec, _frame()) is True


def test_feed_frame_detects_wake_phrase_in_final_result():
    rec = _FakeRecognizer([(True, "hey ark")])
    assert vw.feed_frame(rec, _frame()) is True


@pytest.mark.parametrize("text", ["", "[unk]", "hey mark", "hey park", "hey art", "okay", "the weather today"])
def test_feed_frame_rejects_everything_else(text):
    rec = _FakeRecognizer([(False, text)])
    assert vw.feed_frame(rec, _frame()) is False


def test_feed_frame_is_case_insensitive():
    rec = _FakeRecognizer([(True, "HEY ARK")])
    assert vw.feed_frame(rec, _frame()) is True


def test_load_vosk_wake_recognizer_raises_clear_error_when_model_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(vw, "VOSK_MODEL_PATH", str(tmp_path / "does-not-exist"))
    with pytest.raises(vw.VoskModelNotDownloaded, match="voice_setup --vosk"):
        vw.load_vosk_wake_recognizer()


def test_grammar_restricts_to_wake_phrase_and_unk(monkeypatch, tmp_path):
    """Confirms the grammar actually passed to SetGrammar is restricted
    to exactly WAKE_PHRASE + [unk] -- not free dictation -- by faking out
    vosk.Model/KaldiRecognizer and capturing the call."""
    model_dir = tmp_path / "vosk-model-small-en-us-0.15"
    model_dir.mkdir()
    monkeypatch.setattr(vw, "VOSK_MODEL_PATH", str(model_dir))

    captured = {}

    class _FakeKaldiRecognizer:
        def __init__(self, model, sample_rate):
            captured["sample_rate"] = sample_rate

        def SetGrammar(self, grammar_json):
            captured["grammar"] = json.loads(grammar_json)

    class _FakeVoskModule:
        @staticmethod
        def SetLogLevel(level):
            pass

        @staticmethod
        def Model(model_path):
            return object()

        KaldiRecognizer = _FakeKaldiRecognizer

    import sys
    monkeypatch.setitem(sys.modules, "vosk", _FakeVoskModule)

    vw.load_vosk_wake_recognizer()
    assert captured["grammar"] == [vw.WAKE_PHRASE, "[unk]"]
    assert captured["sample_rate"] == vw.WAKE_SAMPLE_RATE
