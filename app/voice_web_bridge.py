"""
Thin HTTP-facing bridge between the React frontend's "Jarvis mode" voice
controls and ARK's EXISTING voice backend -- app.audio_mode.transcribe_audio
(Groq Whisper, already used by app.voice_client's standalone CLI path) and
app.voice_tts.speak (local SAPI5, already used there too). Neither function
is modified; this module only adds the plumbing a browser needs to reach
them over HTTP, since a browser tab cannot import Python modules directly.

No new capability, no new permission rule, no change to approval_manager.py,
execution_boundary.py, or permission_engine.py: a transcribed voice command
is handed to the frontend as plain text, which then goes through the SAME
POST /api/v1/agent/tasks / route-intent / approval flow a typed message
already goes through (see frontend/src/App.tsx's handleSendMessage). This
module never calls ApprovalManager, ExecutionBoundary, or any tool directly
-- it cannot approve anything, because it has no path to do so.

speak_text() runs app.voice_tts.speak() SYNCHRONOUSLY (blocking until the
local SAPI engine finishes the utterance) -- correct and intentional for a
same-machine live demo: the HTTP response returning exactly when speech
ends is what lets the frontend's orb show a "Speaking" state for the real
duration, with no fake timer.
"""
import os
import tempfile
import uuid


def transcribe_uploaded_audio(raw_bytes: bytes, filename_hint: str = "voice_command.webm") -> dict:
    """
    Saves an uploaded audio clip to a temp file and transcribes it via the
    EXISTING app.audio_mode.transcribe_audio() -- same Groq Whisper call
    app.voice_client's CLI path already makes, unmodified. Always cleans
    up the temp file. Returns transcribe_audio()'s own result dict
    unchanged: {"success": True, "text": ..., ...} or
    {"success": False, "error": ...}.
    """
    from app.audio_mode import transcribe_audio

    ext = os.path.splitext(filename_hint)[1].lower() or ".webm"
    temp_path = os.path.join(tempfile.gettempdir(), f"ark_voice_{uuid.uuid4().hex}{ext}")
    try:
        with open(temp_path, "wb") as f:
            f.write(raw_bytes)
        return transcribe_audio(temp_path)
    finally:
        try:
            os.remove(temp_path)
        except OSError:
            pass


def speak_text(text: str) -> None:
    """Speaks `text` aloud via the EXISTING app.voice_tts.speak() --
    blocking until the utterance finishes. A blank/whitespace-only text
    is already a silent no-op in voice_tts.speak() itself."""
    from app.voice_tts import speak

    speak(text)


def stop_speaking() -> None:
    """
    Manual barge-in: interrupts whatever speak_text() call is currently
    blocked mid-utterance (FastAPI runs this sync endpoint's handler in a
    worker thread, so this request reaches app.voice_tts.stop_speaking()
    concurrently with that one). Called by the frontend right before it
    starts a new push-to-talk/wake-word capture, so ARK's own reply never
    talks over the user's next command.
    """
    from app.voice_tts import stop_speaking as _stop

    _stop()
