"""
Local, on-device wake-word SCORING only. Deliberately the narrowest module
in the voice interface: it imports ONLY openwakeword + numpy, and contains
NO reference to any network-capable primitive (requests, urllib, socket,
http.client, ...) anywhere in its source -- verified structurally by
tests/test_voice_no_network_in_wake_stage.py, not merely by this docstring's
promise. Scoring one audio frame never performs a network call: openwakeword's
ONNX inference runs entirely against the two locally-downloaded support
models (embedding, melspectrogram) and the one keyword model, with no
telemetry/call-home in its predict() path.

Model file download is handled by the SEPARATE app.voice_setup module
(which does use requests, transitively, inside openwakeword.utils) --
intentionally kept out of this file, and invoked as an explicit, one-time,
clearly-announced setup step (see SETUP.md), never silently and never
from inside the always-on listening loop.

Shipped keyword: "hey_jarvis" (openwakeword's closest pretrained, assistant-
cadence keyword -- see the Phase "voice interface" design report for why a
genuinely custom "Hey ARK" model is explicitly deferred, not half-built).
"""

from typing import Optional

import numpy as np

WAKE_MODEL_NAME = "hey_jarvis"

# 16kHz, 80ms frames (1280 samples) -- openwakeword's expected input shape,
# confirmed by direct testing against a loaded model before this module was
# written.
WAKE_SAMPLE_RATE = 16000
WAKE_FRAME_SAMPLES = 1280

# Conservative default: openwakeword's own guidance and this design's
# false-wake mitigation (a higher threshold trades a few missed wakes --
# caught by push-to-talk -- for fewer false fires on background noise).
DEFAULT_WAKE_THRESHOLD = 0.5


class ModelsNotDownloaded(Exception):
    """
    Raised when the wake-word model files are not present on disk yet.
    Carries a clear, actionable message pointing at the one-time setup
    step (`python -m app.voice_setup`) -- never triggers a silent
    download from here.
    """


def load_wake_model(inference_framework: str = "onnx"):
    """
    Loads the shipped hey_jarvis keyword model. Raises ModelsNotDownloaded
    with a clear, actionable message if the model files are missing --
    the caller (app.voice_client) is responsible for running the one-time
    setup step, never this module.
    """
    from openwakeword.model import Model

    try:
        return Model(wakeword_models=[WAKE_MODEL_NAME], inference_framework=inference_framework)
    except Exception as e:
        msg = str(e)
        if "NO_SUCHFILE" in msg or "doesn't exist" in msg or "No such file" in msg:
            raise ModelsNotDownloaded(
                f"Wake-word model files for '{WAKE_MODEL_NAME}' are not downloaded yet. "
                f"Run `python -m app.voice_setup` once (one-time, ~8 MB) before starting "
                f"the voice client."
            ) from e
        raise


def score_frame(model, frame: np.ndarray) -> float:
    """
    Scores ONE 80ms/1280-sample int16 frame against the loaded model and
    returns the hey_jarvis confidence (0.0-1.0). Pure local inference --
    no network call, confirmed live and enforced structurally (see module
    docstring).
    """
    scores = model.predict(frame)
    return float(scores.get(WAKE_MODEL_NAME, 0.0))


def is_wake_detected(score: float, threshold: float = DEFAULT_WAKE_THRESHOLD) -> bool:
    """Pure threshold check -- kept as its own function so the threshold
    policy is one obvious, testable place, not buried in the main loop."""
    return score >= threshold
