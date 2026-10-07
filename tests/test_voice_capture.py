"""
Deterministic (no mic) tests of app.voice_capture's bounded-capture logic:
capture_bounded() is a pure function over an iterable of frames, so the
hard max-duration and silence-cutoff behavior is fully testable with
synthetic frames.
"""

import numpy as np

import app.voice_capture as vcap


def _loud_frame(n=vcap.FRAME_SAMPLES):
    return np.full(n, 20000, dtype=np.int16)  # well above the silence threshold


def _quiet_frame(n=vcap.FRAME_SAMPLES):
    return np.zeros(n, dtype=np.int16)


def test_compute_rms_distinguishes_loud_and_quiet():
    assert vcap.compute_rms(_loud_frame()) > vcap.SILENCE_RMS_THRESHOLD
    assert vcap.compute_rms(_quiet_frame()) < vcap.SILENCE_RMS_THRESHOLD


def test_capture_bounded_enforces_hard_max_duration_even_with_infinite_frames():
    """An INFINITE generator of loud (non-silent) frames must still stop
    at max_seconds -- the hard ceiling is enforced regardless of how long
    the source could keep producing audio."""
    def infinite_loud_frames():
        while True:
            yield _loud_frame()

    max_seconds = 1.0
    audio = vcap.capture_bounded(infinite_loud_frames(), max_seconds=max_seconds, silence_seconds=100.0)

    expected_samples = int(round(max_seconds / (vcap.FRAME_SAMPLES / float(vcap.SAMPLE_RATE)))) * vcap.FRAME_SAMPLES
    assert len(audio) == expected_samples, "captured audio must match exactly the hard max-duration frame budget"
    assert len(audio) / vcap.SAMPLE_RATE <= max_seconds + 0.01


def test_capture_bounded_stops_early_on_silence_after_speech():
    """Speech frames followed by enough consecutive silent frames must end
    the capture well before max_seconds."""
    frame_duration = vcap.FRAME_SAMPLES / float(vcap.SAMPLE_RATE)
    # The function's OWN internal frame budget for the silence cutoff
    # (no fudge factor here -- this must match capture_bounded's formula
    # exactly for the assertion below to be meaningful).
    silence_frames_needed = max(1, int(round(vcap.SILENCE_DURATION_SECONDS / frame_duration)))

    # Pad the trailing silence well past what's needed, to prove the
    # EXTRA frames are never consumed once the cutoff fires.
    frames = [_loud_frame(), _loud_frame()] + [_quiet_frame()] * (silence_frames_needed + 5)
    audio = vcap.capture_bounded(iter(frames), max_seconds=10.0, silence_seconds=vcap.SILENCE_DURATION_SECONDS)

    expected_frame_count = 2 + silence_frames_needed
    assert len(audio) == expected_frame_count * vcap.FRAME_SAMPLES


def test_capture_bounded_does_not_end_on_leading_silence_before_speech():
    """Silence BEFORE any speech must not trigger the cutoff -- otherwise
    a capture would end before the user even starts talking."""
    frame_duration = vcap.FRAME_SAMPLES / float(vcap.SAMPLE_RATE)
    silence_frames_needed = max(1, int(round(vcap.SILENCE_DURATION_SECONDS / frame_duration)))

    # Lots of leading silence (deliberately MORE than silence_frames_needed,
    # to prove leading silence alone never triggers the cutoff), then
    # speech, then enough trailing silence to cut.
    leading_silence = silence_frames_needed + 5
    frames = [_quiet_frame()] * leading_silence + [_loud_frame()] + [_quiet_frame()] * (silence_frames_needed + 2)
    audio = vcap.capture_bounded(iter(frames), max_seconds=10.0, silence_seconds=vcap.SILENCE_DURATION_SECONDS)

    expected_frame_count = leading_silence + 1 + silence_frames_needed
    assert len(audio) == expected_frame_count * vcap.FRAME_SAMPLES, \
        "leading silence must not trigger the cutoff before speech is heard"


def test_capture_bounded_empty_source_returns_empty_array():
    audio = vcap.capture_bounded(iter([]), max_seconds=5.0)
    assert len(audio) == 0


def test_save_wav_roundtrip(tmp_path):
    import wave
    audio = np.array([100, -100, 200, -200], dtype=np.int16)
    path = str(tmp_path / "test.wav")
    vcap.save_wav(audio, path, sample_rate=16000)

    with wave.open(path, "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 16000
        frames = wf.readframes(wf.getnframes())
        roundtripped = np.frombuffer(frames, dtype=np.int16)
        assert np.array_equal(roundtripped, audio)
