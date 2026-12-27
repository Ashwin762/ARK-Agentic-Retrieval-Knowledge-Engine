"""
app.voice_tts must use a fresh pyttsx3 engine per utterance: a cached
engine on Windows (pyttsx3 2.99) speaks only the first time, which muted
every reply after the first on the Electron / web / voice-client paths.
No real audio device: pyttsx3.init is replaced by a fake.
"""

import sys
import threading
import types

import pytest

from app import voice_tts


class FakeEngine:
    instances = []

    def __init__(self):
        self.said, self.runs, self.stops = [], 0, 0
        FakeEngine.instances.append(self)

    def say(self, text):
        self.said.append(text)

    def runAndWait(self):
        self.runs += 1

    def stop(self):
        self.stops += 1


@pytest.fixture
def fake_pyttsx3(monkeypatch):
    FakeEngine.instances = []
    module = types.SimpleNamespace(init=lambda *a, **k: FakeEngine())
    monkeypatch.setitem(sys.modules, "pyttsx3", module)
    monkeypatch.setattr(voice_tts, "_engine", None)
    return module


def test_every_reply_gets_its_own_engine(fake_pyttsx3):
    voice_tts.speak("first")
    voice_tts.speak("second")
    voice_tts.speak("third")
    assert [e.said for e in FakeEngine.instances] == [["first"], ["second"], ["third"]]
    assert all(e.runs == 1 for e in FakeEngine.instances)
    assert voice_tts._engine is None  # nothing held once speech ends


def test_blank_text_creates_no_engine(fake_pyttsx3):
    voice_tts.speak("   ")
    assert FakeEngine.instances == []


def test_stop_speaking_interrupts_the_engine_that_is_speaking(fake_pyttsx3, monkeypatch):
    started, release = threading.Event(), threading.Event()

    class SlowEngine(FakeEngine):
        def runAndWait(self):
            started.set()
            release.wait(2)

    monkeypatch.setattr(fake_pyttsx3, "init", lambda *a, **k: SlowEngine())
    worker = threading.Thread(target=voice_tts.speak, args=("a long answer",))
    worker.start()
    assert started.wait(2)
    voice_tts.stop_speaking()
    release.set()
    worker.join(2)
    assert FakeEngine.instances[0].stops >= 2  # barge-in stop + cleanup stop


def test_stop_speaking_when_silent_is_a_no_op(fake_pyttsx3):
    voice_tts.stop_speaking()
    assert FakeEngine.instances == []
