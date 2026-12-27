"""
Offline FALLBACK keyword spotter for "hey ark", using Vosk's restricted-
grammar recognition mode -- selectable via app.voice_config.WAKE_ENGINE ==
"vosk", alongside (never replacing, by default) the openwakeword scorer in
app.voice_wake. Vosk's grammar restriction here deliberately only ever
recognizes the literal phrase "hey ark" or the catch-all [unk] token --
never free dictation -- which keeps it fast (small decode graph) and
resistant to accidentally matching unrelated speech.

Structurally local: the recognizer runs entirely against the on-disk
acoustic model directory; no network call anywhere in this module. The
one-time, explicit `python -m app.voice_setup --vosk` download step is the
only place that touches the network for this engine, exactly mirroring
openwakeword's own model download in app.voice_setup.download_wake_models.

Model directory expected at MODELS_DIR/vosk-model-small-en-us-0.15
(~40 MB, Vosk's smallest English model -- plenty for one restricted
phrase; see app.voice_setup.download_vosk_model for the download).
"""

import json
import os

import numpy as np

from app.voice_wake import MODELS_DIR, WAKE_SAMPLE_RATE

VOSK_MODEL_DIR_NAME = "vosk-model-small-en-us-0.15"
VOSK_MODEL_PATH = os.path.join(MODELS_DIR, VOSK_MODEL_DIR_NAME)

# The one phrase this recognizer is allowed to report -- everything else
# collapses into the catch-all [unk] token. Lowercase, matches Vosk's own
# output casing.
WAKE_PHRASE = "hey ark"


class VoskModelNotDownloaded(Exception):
    """
    Raised when the Vosk model directory is not present on disk yet.
    Carries a clear, actionable message pointing at the one-time setup
    step -- never triggers a silent download from here.
    """


def load_vosk_wake_recognizer():
    """
    Loads a Vosk KaldiRecognizer restricted (via SetGrammar) to recognizing
    only "hey ark" or [unk] -- never free dictation. Raises
    VoskModelNotDownloaded with an actionable message if the model
    directory is missing. One recognizer instance is meant to be reused
    across the whole listening session (call .Reset() between attempts,
    not a fresh load_vosk_wake_recognizer() call).
    """
    if not os.path.isdir(VOSK_MODEL_PATH):
        raise VoskModelNotDownloaded(
            f"Vosk model not found at '{VOSK_MODEL_PATH}'. Run "
            f"`python -m app.voice_setup --vosk` once (one-time, ~40 MB) "
            f"before selecting ARK_WAKE_WORD_ENGINE=vosk."
        )

    import vosk

    vosk.SetLogLevel(-1)  # silence Kaldi's own stderr logging
    model = vosk.Model(model_path=VOSK_MODEL_PATH)
    recognizer = vosk.KaldiRecognizer(model, WAKE_SAMPLE_RATE)
    recognizer.SetGrammar(json.dumps([WAKE_PHRASE, "[unk]"]))
    return recognizer


def feed_frame(recognizer, frame: np.ndarray) -> bool:
    """
    Feeds one int16 PCM frame (same WAKE_SAMPLE_RATE/shape convention as
    app.voice_wake.score_frame) to the recognizer and returns True the
    instant "hey ark" is recognized, in either Vosk's partial result (for
    lower latency) or its final result (once Vosk itself decides the
    utterance ended). Pure local inference -- no network call.
    """
    audio_bytes = np.asarray(frame, dtype=np.int16).tobytes()
    is_final = recognizer.AcceptWaveform(audio_bytes)
    raw = recognizer.Result() if is_final else recognizer.PartialResult()
    result = json.loads(raw)
    text = (result.get("text") or result.get("partial") or "").strip().lower()
    return WAKE_PHRASE in text
