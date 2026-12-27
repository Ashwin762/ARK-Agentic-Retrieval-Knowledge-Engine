"""
Deterministic tests of app.voice_tts's two earcons -- sounddevice.play/
wait is monkeypatched so no real audio plays during the test run; the
actual synthesized waveform is still generated for real and inspected,
proving start/stop are audibly distinct (different pitch/shape), not
just two names for the same tone.
"""

import sys
import types

import numpy as np
import pytest

import app.voice_tts as tts


class _FakeSoundDevice(types.ModuleType):
    def __init__(self, name):
        super().__init__(name)
        self.played = []

    def play(self, data, samplerate):
        self.played.append((data.copy(), samplerate))

    def wait(self):
        pass


@pytest.fixture
def fake_sd(monkeypatch):
    fake = _FakeSoundDevice("sounddevice")
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    return fake


def test_play_acknowledgment_chime_plays_one_tone_at_16khz(fake_sd):
    tts.play_acknowledgment_chime()
    assert len(fake_sd.played) == 1
    data, sample_rate = fake_sd.played[0]
    assert sample_rate == 16000
    assert data.dtype == np.float32
    assert len(data) > 0


def test_play_stop_listening_chime_plays_one_tone_at_16khz(fake_sd):
    tts.play_stop_listening_chime()
    assert len(fake_sd.played) == 1
    data, sample_rate = fake_sd.played[0]
    assert sample_rate == 16000
    assert data.dtype == np.float32


def test_start_and_stop_chimes_are_audibly_different_waveforms(fake_sd):
    tts.play_acknowledgment_chime()
    start_waveform, _ = fake_sd.played[0]

    fake_sd.played.clear()
    tts.play_stop_listening_chime()
    stop_waveform, _ = fake_sd.played[0]

    assert len(start_waveform) != len(stop_waveform), "start/stop chimes should differ in duration too, not just pitch"
    # Different fundamental frequency -> different number of zero-crossings
    # over the same leading window, a cheap, real signal-shape check.
    window = min(len(start_waveform), len(stop_waveform), 800)
    start_crossings = np.sum(np.diff(np.sign(start_waveform[:window])) != 0)
    stop_crossings = np.sum(np.diff(np.sign(stop_waveform[:window])) != 0)
    assert start_crossings != stop_crossings


def test_tone_helper_fades_in_and_out_to_avoid_clicks():
    tone = tts._tone(freq=880.0, duration=0.12)
    assert abs(tone[0]) < abs(tone[len(tone) // 2])
    assert abs(tone[-1]) < abs(tone[len(tone) // 2])


# ---------------------------------------------------------------------------
# stop_speaking -- manual barge-in
# ---------------------------------------------------------------------------
def test_stop_speaking_is_a_noop_when_nothing_has_spoken_yet(monkeypatch):
    monkeypatch.setattr(tts, "_engine", None)
    tts.stop_speaking()  # must not raise


def test_stop_speaking_calls_engine_stop(monkeypatch):
    calls = []
    fake_engine = type("FakeEngine", (), {"stop": lambda self: calls.append(True)})()
    monkeypatch.setattr(tts, "_engine", fake_engine)
    tts.stop_speaking()
    assert calls == [True]


def test_stop_speaking_never_raises_even_if_engine_stop_fails(monkeypatch):
    fake_engine = type("FakeEngine", (), {"stop": lambda self: (_ for _ in ()).throw(RuntimeError("boom"))})()
    monkeypatch.setattr(tts, "_engine", fake_engine)
    tts.stop_speaking()  # must not raise
