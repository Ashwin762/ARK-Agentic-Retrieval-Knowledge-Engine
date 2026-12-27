"""
Hold-to-talk capture: records from the default mic while the hotkey is
held, up to a hard cap. Reuses app.voice_capture's real mic frame source
(16 kHz mono int16), so there is still no open-ended microphone stream.
Audio stays in memory; nothing here writes it to disk.
"""

from typing import Callable, Iterable, Optional

import numpy as np

from app import voice_capture

SAMPLE_RATE = voice_capture.SAMPLE_RATE


def collect_while_held(frames: Iterable[np.ndarray], is_held: Callable[[], bool], max_seconds: float,
                       sample_rate: int = SAMPLE_RATE, frame_samples: int = voice_capture.FRAME_SAMPLES) -> np.ndarray:
    """Pure: concatenates frames until is_held() turns False or max_seconds is reached."""
    max_frames = max(1, int(round(max_seconds * sample_rate / frame_samples)))
    collected = []
    for i, frame in enumerate(frames):
        collected.append(frame)
        if not is_held() or (i + 1) >= max_frames:
            break
    if not collected:
        return np.zeros(0, dtype=np.int16)
    return np.concatenate(collected).astype(np.int16)


class Recorder:
    def __init__(self, max_seconds: float = 15.0, frame_source: Optional[Callable[[float], Iterable[np.ndarray]]] = None):
        self.max_seconds = max_seconds
        self._frame_source = frame_source or (lambda cap: voice_capture._live_frame_source(duration_cap_seconds=cap))

    def record_while_held(self, is_held: Callable[[], bool]) -> np.ndarray:
        frames = self._frame_source(self.max_seconds + 1.0)
        return collect_while_held(frames, is_held, self.max_seconds)

    @staticmethod
    def start_chime() -> None:
        try:
            from app.voice_tts import play_acknowledgment_chime
            play_acknowledgment_chime()
        except Exception:
            pass

    @staticmethod
    def stop_chime() -> None:
        try:
            from app.voice_tts import play_stop_listening_chime
            play_stop_listening_chime()
        except Exception:
            pass
