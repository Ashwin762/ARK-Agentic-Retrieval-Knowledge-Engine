"""
Always-on wake word (M12): openWakeWord on the CPU, fully offline.

Flow: mic frames -> wake score -> (score >= threshold) -> controller claims
the turn (chime, overlay "Listening") -> record until silence (energy VAD,
hard cap) -> controller.finish_wake_turn(audio) -> same pipeline as
push-to-talk.

Privacy:
  - Frames live only in memory: nothing here writes audio to disk or logs.
    The only thing logged is a wake event (timestamp + score) per detection.
  - When the wake word is switched off or listening is paused, the mic
    stream is closed, not just ignored.

Model: a pretrained openWakeWord name ("hey_jarvis", the placeholder) or a
path to a custom .onnx/.tflite (ARK_WAKEWORD_MODEL), e.g. a trained
"hey ARK" -- see docs/train_hey_ark.md.
"""

import logging
import os
import threading
import time
from typing import Callable, Iterable, Iterator, Optional

import numpy as np

from app import voice_capture

log = logging.getLogger("ark.assistant.wake")

SAMPLE_RATE = voice_capture.SAMPLE_RATE
FRAME_SAMPLES = voice_capture.FRAME_SAMPLES  # 80 ms, openWakeWord's input size
FRAME_SECONDS = FRAME_SAMPLES / float(SAMPLE_RATE)

# Energy VAD for the post-wake recording.
SPEECH_RMS_FLOOR = voice_capture.SILENCE_RMS_THRESHOLD
NOISE_MULTIPLIER = 2.5
START_TIMEOUT_SECONDS = 4.0   # give up if nobody speaks after the chime
SKIP_AFTER_WAKE_SECONDS = 0.25  # drop the chime / tail of the wake phrase
COOLDOWN_SECONDS = 1.5


# ── Detection ───────────────────────────────────────────────────────────
class WakeWordDetector:
    """Wraps one openWakeWord model. load() never raises: it returns False
    and sets .error so the caller can fall back to the hotkey."""

    def __init__(self, model: str = "hey_jarvis", threshold: float = 0.5,
                 model_factory: Optional[Callable[..., object]] = None):
        self.model_spec = model
        self.threshold = threshold
        self._factory = model_factory
        self._model = None
        self.key: Optional[str] = None
        self.error: Optional[str] = None

    @property
    def loaded(self) -> bool:
        return self._model is not None

    @property
    def label(self) -> str:
        name = self.key or os.path.splitext(os.path.basename(self.model_spec))[0]
        return name.replace("_", " ")

    def load(self) -> bool:
        spec = (self.model_spec or "").strip()
        if not spec:
            self.error = "No wake-word model configured."
            return False
        is_path = spec.lower().endswith((".onnx", ".tflite"))
        if is_path and not os.path.exists(spec):
            self.error = f"Wake-word model file not found: {spec}"
            return False
        framework = "tflite" if spec.lower().endswith(".tflite") else "onnx"
        try:
            factory = self._factory
            if factory is None:
                from app.fast_startup import defer_openwakeword_training_import
                defer_openwakeword_training_import()  # skip the 14 s scikit-learn import (training only)
                from openwakeword.model import Model as factory
            model = factory(wakeword_models=[spec], inference_framework=framework)
            keys = list(getattr(model, "models", {}).keys())
            if not keys:
                raise RuntimeError("model loaded but exposes no wake words")
            self._model, self.key = model, keys[0]
            self.error = None
            return True
        except Exception as e:
            self.error = f"Could not load wake-word model '{spec}': {type(e).__name__}: {e}"
            return False

    def score(self, frame: np.ndarray) -> float:
        scores = self._model.predict(frame)
        return float(scores.get(self.key, 0.0))

    def detected(self, score: float) -> bool:
        return score >= self.threshold

    def reset(self) -> None:
        """Clears openWakeWord's rolling buffers so the audio that just
        triggered a detection can't trigger a second one."""
        reset = getattr(self._model, "reset", None)
        if callable(reset):
            reset()


# ── Post-wake recording (VAD) ───────────────────────────────────────────
def capture_until_silence(frames: Iterator[np.ndarray], *, max_seconds: float = 8.0,
                          silence_seconds: float = 0.8, ambient_rms: float = 0.0,
                          start_timeout_seconds: float = START_TIMEOUT_SECONDS,
                          skip_seconds: float = SKIP_AFTER_WAKE_SECONDS,
                          rms_floor: float = SPEECH_RMS_FLOOR) -> np.ndarray:
    """Pure: reads frames until `silence_seconds` of quiet after speech, no
    speech within `start_timeout_seconds`, or `max_seconds` in total (hard
    cap, counted from the first kept frame). Speech means RMS above
    max(rms_floor, ambient_rms * NOISE_MULTIPLIER). Returns int16 audio
    (empty if nothing was said)."""
    threshold = max(rms_floor, ambient_rms * NOISE_MULTIPLIER)
    skip = int(round(skip_seconds / FRAME_SECONDS))
    max_frames = max(1, int(round(max_seconds / FRAME_SECONDS)))
    silence_needed = max(1, int(round(silence_seconds / FRAME_SECONDS)))
    start_timeout = max(1, int(round(start_timeout_seconds / FRAME_SECONDS)))

    collected = []
    heard_speech = False
    quiet = 0
    for frame in frames:
        if skip > 0:
            skip -= 1
            continue
        collected.append(frame)
        if voice_capture.compute_rms(frame) >= threshold:
            heard_speech, quiet = True, 0
        elif heard_speech:
            quiet += 1
        if heard_speech and quiet >= silence_needed:
            break
        if not heard_speech and len(collected) >= start_timeout:
            return np.zeros(0, dtype=np.int16)
        if len(collected) >= max_frames:
            break
    if not heard_speech or not collected:
        return np.zeros(0, dtype=np.int16)
    return np.concatenate(collected).astype(np.int16)


def live_mic_frames(stop: Callable[[], bool]) -> Iterator[np.ndarray]:
    """Real microphone (16 kHz mono int16, 80 ms frames) until stop() is
    true. Yields in-memory arrays only; the stream closes when the
    generator is closed or stop() turns true."""
    import sounddevice as sd

    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=FRAME_SAMPLES) as stream:
        while not stop():
            data, _ = stream.read(FRAME_SAMPLES)
            yield data[:, 0].copy()


# ── Listener ────────────────────────────────────────────────────────────
class WakeWordListener:
    """Background thread: holds the mic open only while the wake word is
    enabled and the assistant isn't paused, scores every frame, and on a
    detection asks the controller to start a turn."""

    def __init__(self, detector: WakeWordDetector, controller, turn_logger, *,
                 max_record_seconds: float = 8.0, silence_seconds: float = 0.8,
                 frame_source: Optional[Callable[[Callable[[], bool]], Iterable[np.ndarray]]] = None,
                 clock: Callable[[], float] = time.monotonic, cooldown_seconds: float = COOLDOWN_SECONDS,
                 restart_policy=None, on_problem: Optional[Callable[[str, bool], None]] = None):
        self.detector = detector
        self.controller = controller
        self.turn_logger = turn_logger
        self.max_record_seconds = max_record_seconds
        self.silence_seconds = silence_seconds
        self._frame_source = frame_source or live_mic_frames
        self.clock = clock
        self.cooldown_seconds = cooldown_seconds
        from ark.supervision import RestartPolicy
        self.restart_policy = restart_policy or RestartPolicy()
        self.on_problem = on_problem
        self._enabled = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_wake = -1e9
        self._ambient = 0.0
        self.detections = 0

    # enable / disable (tray toggle)
    @property
    def enabled(self) -> bool:
        return self._enabled.is_set()

    def set_enabled(self, on: bool) -> None:
        if on and not self.detector.loaded:
            return  # nothing to listen with; the hotkey stays the only trigger
        (self._enabled.set if on else self._enabled.clear)()

    def _active(self) -> bool:
        return self._enabled.is_set() and not self._stop.is_set() and not self.controller.paused

    # thread lifecycle
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="ark-wake", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._enabled.set()  # wake the idle wait so the thread can exit

    def _run(self) -> None:
        while not self._stop.is_set():
            if not self._active():
                time.sleep(0.2)
                continue
            try:
                self.process(iter(self._frame_source(lambda: not self._active())))
            except Exception as e:
                if not self.handle_audio_error(e):
                    return

    def handle_audio_error(self, error: Exception) -> bool:
        """Mic stream / scoring crashed. Backs off and says so; after too many
        failures (RestartPolicy: 3 a minute) turns the wake word off and says
        the hotkey still works. Returns True to retry, False to stop."""
        reason = f"{type(error).__name__}: {error}"
        delay = self.restart_policy.record_failure()
        if delay is None:
            self._enabled.clear()
            message = "Wake word stopped after repeated microphone errors. The hotkey still works."
            log.error("%s Last error: %s", message, reason)
            self._report(message, gave_up=True)
            return False
        log.error("Wake-word audio error (%s); restarting in %.0f s.", reason, delay)
        self._report(f"Microphone problem - restarting wake word in {delay:.0f} s.", gave_up=False)
        self._stop.wait(delay)
        return not self._stop.is_set()

    def _report(self, message: str, gave_up: bool) -> None:
        if self.on_problem is not None:
            try:
                self.on_problem(message, gave_up)
            except Exception:
                log.exception("wake-word on_problem handler failed")

    # core loop, driven by any frame iterator (real mic or test frames)
    def process(self, frames: Iterator[np.ndarray]) -> None:
        for frame in frames:
            if not self._active():
                return
            if self.controller.is_busy():
                continue  # don't score while a turn runs (and never on our own TTS)
            rms = voice_capture.compute_rms(frame)
            score = self.detector.score(frame)
            if not self.detector.detected(score):
                self._ambient = 0.95 * self._ambient + 0.05 * rms if self._ambient else rms
                continue
            now = self.clock()
            if now - self._last_wake < self.cooldown_seconds:
                continue
            self._last_wake = now
            self.detections += 1
            self.turn_logger.log_wake(score)
            if not self.controller.begin_wake_turn():
                continue
            audio = np.zeros(0, dtype=np.int16)
            try:
                audio = capture_until_silence(frames, max_seconds=self.max_record_seconds,
                                              silence_seconds=self.silence_seconds, ambient_rms=self._ambient)
            finally:
                self.detector.reset()
                self.controller.finish_wake_turn(audio)
