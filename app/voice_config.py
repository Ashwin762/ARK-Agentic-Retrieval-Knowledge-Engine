"""
Central, read-only config for Phase 3's voice-first additions -- every
new env-var knob this phase introduces lives here, in one place, so
nothing scatters `os.getenv` calls with slightly different defaults
across modules. Mirrors the existing *_config.py read-only-loader
convention (watched_dirs_config.py, launchable_apps_config.py, ...):
no write function exists here or anywhere else; a human (or an
installer script) sets these as real environment variables.

None of this touches app.permission_engine, app.approval_manager, or
app.execution_boundary -- these are all voice INPUT/OUTPUT choices
(which wake engine, which model, which transcription provider), never
an authorization decision.
"""

import os

_TRUE_VALUES = {"1", "true", "yes"}


def _is_truthy(name: str, default: bool = False) -> bool:
    raw = os.getenv(name, "")
    if not raw.strip():
        return default
    return raw.strip().lower() in _TRUE_VALUES


# ── Wake-word engine selection ──────────────────────────────────────
# "openwakeword" (default) -- app.voice_wake, ONNX local inference.
# "vosk" -- app.voice_wake_vosk, restricted-grammar offline fallback.
WAKE_ENGINE = (os.getenv("ARK_WAKE_WORD_ENGINE") or "openwakeword").strip().lower()

# "hey_jarvis" (default, shipped/pretrained) or "hey_ark" (a custom
# model dropped at models/hey_ark.onnx -- see training/train_hey_ark_
# wakeword.py for how to produce one). app.voice_wake falls back to
# hey_jarvis with a clear printed message if hey_ark is selected but
# the model file isn't present -- never a silent substitution.
WAKE_MODEL_SELECTION = (os.getenv("ARK_WAKE_WORD_MODEL") or "hey_jarvis").strip().lower()

# Opt-in gate for the backend's background wake-word SERVICE (continuous
# mic listening in app.voice_wake_service) -- OFF by default, matching
# every other ARK_ALLOW_* opt-in capability's posture. The Electron
# tray toggle and the console's wake-word toggle both ultimately call
# the same /api/v1/voice/wake/start endpoint, which itself checks this
# flag before ever opening a microphone stream.
WAKE_SERVICE_ALLOWED = _is_truthy("ARK_ALLOW_WAKE_WORD_SERVICE", default=False)


# ── Speech-to-text provider selection ───────────────────────────────
# "groq" (default) -- app.audio_mode.transcribe_audio, Groq Whisper API,
# audio leaves this machine. "local" -- app.voice_stt_local, faster-
# whisper, fully offline, audio never leaves this machine.
STT_PROVIDER = (os.getenv("ARK_VOICE_STT_PROVIDER") or "groq").strip().lower()
LOCAL_STT_MODEL_SIZE = (os.getenv("ARK_VOICE_LOCAL_STT_MODEL") or "small").strip().lower()


def uses_local_stt() -> bool:
    return STT_PROVIDER == "local"


def stt_privacy_notice() -> str:
    """Exactly what the voice settings UI shows for which STT path is active -- re-read live, not cached, so a config change is reflected immediately."""
    if uses_local_stt():
        return f"Voice is processed locally (faster-whisper '{LOCAL_STT_MODEL_SIZE}') -- audio never leaves this machine."
    return "Audio is sent to Groq (Whisper API) for transcription."
