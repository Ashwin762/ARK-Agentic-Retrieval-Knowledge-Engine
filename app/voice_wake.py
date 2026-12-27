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

Shipped default keyword: "hey_jarvis" (openwakeword's closest pretrained,
assistant-cadence keyword). A genuinely custom "Hey ARK" model is
SELECTABLE (app.voice_config.WAKE_MODEL_SELECTION == "hey_ark") once one
has been trained and dropped at MODELS_DIR/hey_ark.onnx -- see
training/train_hey_ark_wakeword.py for the real, reproducible training
steps (this environment cannot run that training itself; see that
script's own module docstring for why, stated plainly, not faked).
Selecting "hey_ark" with no such file present falls back to hey_jarvis
with one clear, printed message -- never a silent substitution and
never a crash.
"""

import os
from typing import Optional

import numpy as np

MODELS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models")

# Pretrained, always available once app.voice_setup has run once.
PRETRAINED_WAKE_MODEL_NAME = "hey_jarvis"

# Backward-compatible alias -- existing callers (app.voice_client,
# existing tests) import WAKE_MODEL_NAME directly; keep it meaning
# exactly what it always meant (the pretrained default), independent of
# whatever app.voice_config.WAKE_MODEL_SELECTION says.
WAKE_MODEL_NAME = PRETRAINED_WAKE_MODEL_NAME


def resolve_wake_model_name() -> str:
    """
    Returns the real keyword NAME load_wake_model() should use, honoring
    app.voice_config.WAKE_MODEL_SELECTION with a loud, logged fallback
    to the pretrained phrase if "hey_ark" was selected but
    MODELS_DIR/hey_ark.onnx doesn't exist yet.
    """
    from app.voice_config import WAKE_MODEL_SELECTION

    if WAKE_MODEL_SELECTION != "hey_ark":
        return PRETRAINED_WAKE_MODEL_NAME

    custom_path = os.path.join(MODELS_DIR, "hey_ark.onnx")
    if os.path.exists(custom_path):
        return "hey_ark"

    print(
        f"[voice_wake] ARK_WAKE_WORD_MODEL=hey_ark was selected, but no model file exists at "
        f"'{custom_path}' yet -- falling back to the pretrained '{PRETRAINED_WAKE_MODEL_NAME}' "
        f"phrase. See training/train_hey_ark_wakeword.py for how to train and drop in a real "
        f"hey_ark.onnx."
    )
    return PRETRAINED_WAKE_MODEL_NAME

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
    Loads whichever keyword app.voice_config.WAKE_MODEL_SELECTION
    resolves to (see resolve_wake_model_name() -- pretrained "hey_jarvis"
    by default, or a real "hey_ark" model file if one has been trained
    and selected). Raises ModelsNotDownloaded with a clear, actionable
    message if the PRETRAINED model files are missing -- the caller
    (app.voice_client / app.voice_wake_service) is responsible for
    running the one-time setup step, never this module. Returns the
    model only (backward compatible with every existing caller) -- call
    resolve_wake_model_name() separately (cheap, deterministic) to get
    the matching key for score_frame(..., model_key=...).
    """
    from openwakeword.model import Model

    model_key = resolve_wake_model_name()
    wakeword_arg = os.path.join(MODELS_DIR, "hey_ark.onnx") if model_key == "hey_ark" else model_key

    try:
        return Model(wakeword_models=[wakeword_arg], inference_framework=inference_framework)
    except Exception as e:
        msg = str(e)
        if "NO_SUCHFILE" in msg or "doesn't exist" in msg or "No such file" in msg:
            raise ModelsNotDownloaded(
                f"Wake-word model files for '{model_key}' are not downloaded yet. "
                f"Run `python -m app.voice_setup` once (one-time, ~8 MB) before starting "
                f"the voice client."
            ) from e
        raise


def score_frame(model, frame: np.ndarray, model_key: str = WAKE_MODEL_NAME) -> float:
    """
    Scores ONE 80ms/1280-sample int16 frame against the loaded model and
    returns `model_key`'s confidence (0.0-1.0) -- defaults to the
    pretrained hey_jarvis key for backward compatibility with existing
    callers that only ever loaded that one model. Pure local inference --
    no network call, confirmed live and enforced structurally (see module
    docstring).
    """
    scores = model.predict(frame)
    return float(scores.get(model_key, 0.0))


def is_wake_detected(score: float, threshold: float = DEFAULT_WAKE_THRESHOLD) -> bool:
    """Pure threshold check -- kept as its own function so the threshold
    policy is one obvious, testable place, not buried in the main loop."""
    return score >= threshold
