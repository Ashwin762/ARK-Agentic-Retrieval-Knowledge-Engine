"""
Optional LOCAL speech-to-text provider: faster-whisper (CTranslate2-based
Whisper inference), so a voice command can be transcribed WITHOUT sending
audio to Groq. Selected via app.voice_config.STT_PROVIDER == "local"
(default remains "groq" -- app.audio_mode.transcribe_audio, unchanged).

Model files are downloaded lazily by faster-whisper itself (via
huggingface_hub) on first real call to transcribe_audio_local(), not at
import time -- and this module prints a clear, one-time message before
that first download so it is never silent. Subsequent calls reuse the
one cached WhisperModel instance (module-level, loaded once per process)
and the files huggingface_hub already cached on disk.

Same return-shape contract as app.audio_mode.transcribe_audio(), so
callers can swap providers without touching their own result handling:
    {"success": True, "text": str, "duration": float | None, "language": str | None}
    {"success": False, "error": "<clear message>"}
Never raises.
"""

import os
from typing import Optional

_model = None  # lazily constructed, reused across calls in this process


def _get_model():
    global _model
    if _model is not None:
        return _model

    from app.voice_config import LOCAL_STT_MODEL_SIZE
    from faster_whisper import WhisperModel

    print(
        f"[voice_stt_local] Loading faster-whisper '{LOCAL_STT_MODEL_SIZE}' model "
        f"(first use downloads it locally via huggingface_hub -- one-time, no further "
        f"network calls for transcription after this)..."
    )
    _model = WhisperModel(LOCAL_STT_MODEL_SIZE, device="cpu", compute_type="int8")
    print("[voice_stt_local] Model ready.")
    return _model


def transcribe_audio_local(audio_path: str) -> dict:
    """
    Transcribes a local audio file entirely offline via faster-whisper.
    Audio never leaves this machine -- no network call anywhere in this
    function (the one-time model download happens in _get_model(), which
    callers can trigger explicitly ahead of time if they want to avoid a
    delay on the first real command).
    """
    try:
        if not os.path.exists(audio_path):
            return {"success": False, "error": f"Audio file not found at '{audio_path}'"}

        model = _get_model()
        segments, info = model.transcribe(audio_path)
        text = " ".join(segment.text.strip() for segment in segments).strip()

        return {
            "success": True,
            "text": text,
            "duration": getattr(info, "duration", None),
            "language": getattr(info, "language", None),
        }
    except Exception as e:
        return {"success": False, "error": f"{type(e).__name__}: {e}"}


def transcribe_audio_dispatch(audio_path: str) -> dict:
    """
    Single call site that honors app.voice_config.STT_PROVIDER -- "local"
    routes here (fully offline), anything else (default "groq") routes to
    the existing, unmodified app.audio_mode.transcribe_audio. Callers that
    want the provider choice honored automatically should call this
    instead of audio_mode.transcribe_audio directly.
    """
    from app import voice_config

    if voice_config.uses_local_stt():
        return transcribe_audio_local(audio_path)

    from app.audio_mode import transcribe_audio
    return transcribe_audio(audio_path)
