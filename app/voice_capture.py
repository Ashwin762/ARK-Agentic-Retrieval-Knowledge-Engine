"""
Bounded audio capture: a command recording after wake/push-to-talk NEVER
runs open-ended. A hard maximum duration AND an RMS-silence cutoff are
both enforced, whichever triggers first -- never "until the user says
stop," never an open mic.

The cutoff LOGIC (capture_bounded) is a pure function over an iterable of
frames, deliberately separate from the real microphone source
(_live_frame_source, which wraps sounddevice.InputStream) -- so the hard-
max/silence-cutoff behavior is fully testable with synthetic frames, with
no mic and no sounddevice call, while the real microphone path is a thin,
separately-exercised (integration-only) wrapper around the same logic.
"""

import wave
from typing import Callable, Iterable, Optional

import numpy as np

SAMPLE_RATE = 16000
FRAME_SAMPLES = 1280  # shared with app.voice_wake's expected frame size (80ms @ 16kHz)

# Hard ceiling for a single command capture -- within the 6-8s range the
# design specifies. Never exceeded regardless of continued speech.
MAX_COMMAND_SECONDS = 7.0

# Silence cutoff: this many consecutive seconds of low-RMS audio ends the
# capture early (the common case -- most commands are a few seconds).
SILENCE_DURATION_SECONDS = 0.8
SILENCE_RMS_THRESHOLD = 150.0  # int16 RMS; empirically quiet-room noise floor is well below this; also the ADAPTIVE floor's minimum (see calibration below)

# Adaptive noise-floor calibration: the leading ~240ms of a capture (the
# gap between the start earcon and the user actually speaking) is sampled
# as an estimate of THIS room's ambient noise, and the silence-cutoff
# threshold is raised above it (never below SILENCE_RMS_THRESHOLD) for the
# rest of the capture. Fixes the real failure mode of a single fixed
# threshold: in a noisier room, ambient noise alone can sit above 150 RMS,
# which would make capture_bounded think speech never stops. If speech
# starts immediately (within the calibration window), calibration never
# completes and behavior is unchanged from the fixed threshold -- this is
# a deliberate, safe fallback, not a bug.
CALIBRATION_SECONDS = 0.24
NOISE_FLOOR_MULTIPLIER = 2.0
# If a frame DURING the calibration window is at least this loud, it is
# almost certainly real speech starting immediately, not ambient noise --
# calibration aborts and detection falls back to the static floor from
# that frame on, instead of risking folding a loud speech frame into the
# "ambient" average. Comfortably above realistic room noise (even a noisy
# room) and comfortably below normal speech RMS at typical mic gain.
CALIBRATION_ABORT_RMS = 2000.0


def compute_rms(frame: np.ndarray) -> float:
    """RMS energy of one int16 frame. Pure, no I/O."""
    if frame.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(frame.astype(np.float64)))))


def is_silent_frame(frame: np.ndarray, threshold: float = SILENCE_RMS_THRESHOLD) -> bool:
    return compute_rms(frame) < threshold


def capture_bounded(
    frames: Iterable[np.ndarray],
    max_seconds: float = MAX_COMMAND_SECONDS,
    silence_seconds: float = SILENCE_DURATION_SECONDS,
    sample_rate: int = SAMPLE_RATE,
    frame_samples: int = FRAME_SAMPLES,
    rms_threshold: float = SILENCE_RMS_THRESHOLD,
    calibration_seconds: float = CALIBRATION_SECONDS,
    noise_floor_multiplier: float = NOISE_FLOOR_MULTIPLIER,
) -> np.ndarray:
    """
    Consumes frames from `frames` (any iterable -- a generator over a real
    mic stream, or a list of synthetic frames in a test) and returns the
    concatenated int16 audio, stopping at the FIRST of:
      - max_seconds of audio accumulated (hard ceiling, always enforced,
        regardless of how many frames `frames` could still produce), or
      - `silence_seconds` of CONSECUTIVE low-RMS frames after at least one
        non-silent frame has been seen (so capture doesn't end instantly
        on leading silence before the user starts speaking).
    Never consumes more than max_seconds worth of frames from the
    iterable, even if it is infinite (a live mic stream).

    Adaptive noise floor: the leading `calibration_seconds` of frames --
    as long as they're all still BEFORE any speech is detected -- are
    averaged into an ambient-RMS estimate, and the silence threshold used
    for the rest of the capture becomes max(rms_threshold, ambient_rms *
    noise_floor_multiplier). If speech starts within that calibration
    window, calibration never completes and `rms_threshold` alone is used
    throughout -- the original, unconditional behavior -- which is the
    deliberate, safe fallback for a quiet room / immediate speech.
    """
    frame_duration = frame_samples / float(sample_rate)
    max_frames = max(1, int(round(max_seconds / frame_duration)))
    silence_frames_needed = max(1, int(round(silence_seconds / frame_duration)))
    calibration_frames_needed = max(1, int(round(calibration_seconds / frame_duration)))

    collected = []
    consecutive_silence = 0
    heard_speech = False
    calibration_rms_values = []
    effective_threshold = rms_threshold

    for i, frame in enumerate(frames):
        collected.append(frame)

        if not heard_speech and len(calibration_rms_values) < calibration_frames_needed:
            frame_rms = compute_rms(frame)
            if frame_rms >= CALIBRATION_ABORT_RMS:
                # Unambiguous speech during the calibration window --
                # abort calibration, fall back to the static floor, and
                # let this frame fall through to the normal check below
                # (it's real speech, so it should be evaluated normally,
                # not silently discarded as "calibration data").
                calibration_rms_values = []
                effective_threshold = rms_threshold
            else:
                # Ambient-range frame: pure calibration data, never fed
                # into the heard_speech/silence state machine itself.
                calibration_rms_values.append(frame_rms)
                if len(calibration_rms_values) == calibration_frames_needed:
                    ambient_rms = sum(calibration_rms_values) / len(calibration_rms_values)
                    effective_threshold = max(rms_threshold, ambient_rms * noise_floor_multiplier)
                if (i + 1) >= max_frames:
                    break
                continue

        if is_silent_frame(frame, effective_threshold):
            if heard_speech:
                consecutive_silence += 1
        else:
            heard_speech = True
            consecutive_silence = 0

        if heard_speech and consecutive_silence >= silence_frames_needed:
            break
        if (i + 1) >= max_frames:
            break

    if not collected:
        return np.zeros(0, dtype=np.int16)
    return np.concatenate(collected).astype(np.int16)


def save_wav(audio: np.ndarray, path: str, sample_rate: int = SAMPLE_RATE) -> str:
    """Writes mono 16-bit PCM audio to `path` (stdlib wave module -- no new
    dependency). Returns `path` for convenience."""
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(audio.astype(np.int16).tobytes())
    return path


def _live_frame_source(duration_cap_seconds: float, sample_rate: int = SAMPLE_RATE,
                       frame_samples: int = FRAME_SAMPLES):
    """
    Real microphone frame generator (sounddevice), used only by
    app.voice_client -- never imported by the deterministic test suite.
    Yields int16 frames of `frame_samples` from the default input device
    for at most `duration_cap_seconds` (a belt-and-suspenders bound on
    top of capture_bounded's own max_seconds, so even a caller bug can't
    produce an open-ended stream here).
    """
    import sounddevice as sd

    max_frames = max(1, int(round(duration_cap_seconds / (frame_samples / float(sample_rate)))))
    with sd.InputStream(samplerate=sample_rate, channels=1, dtype="int16", blocksize=frame_samples) as stream:
        for _ in range(max_frames):
            data, _ = stream.read(frame_samples)
            yield data[:, 0].copy()


def record_bounded_command(max_seconds: float = MAX_COMMAND_SECONDS,
                           silence_seconds: float = SILENCE_DURATION_SECONDS) -> np.ndarray:
    """Real-mic convenience wrapper: live frames -> capture_bounded. Used
    by app.voice_client; not exercised by the deterministic test suite."""
    frames = _live_frame_source(duration_cap_seconds=max_seconds + 1.0)
    return capture_bounded(frames, max_seconds=max_seconds, silence_seconds=silence_seconds)
