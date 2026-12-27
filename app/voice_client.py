"""
ARK's voice interface: a SECOND LOCAL CLIENT of the existing, loopback-
only Agent Control Plane API (app.agent_communication's FastAPI router),
exactly as the web frontend is the first. It holds NO capability the web
client lacks, and introduces NO new one: every action a spoken command
can trigger flows through the exact same POST /route-intent -> plan ->
ASK/DENY/ALLOW -> approval gate a typed message does, via the SAME HTTP
endpoints, calling the SAME ApprovalManager/ExecutionBoundary/
PermissionEngine the web client's requests reach. This module adds no
tool, no capability, no permission rule, and does not touch
approval_manager.py, execution_boundary.py, or permission_engine.py --
there is nothing for it to add there, because voice is an input/output
layer OVER the existing gate, never a second path around it.

What IS new, and deliberately bounded: one additional always-on LOCAL
process holding microphone and text-to-speech access on this machine --
app.voice_wake (local wake-word scoring, no network path at all -- see
its own docstring and tests/test_voice_no_network_in_wake_stage.py),
app.voice_capture (hard-bounded command recording, never an open mic),
and app.voice_tts (local SAPI speech, no cloud TTS). The ONLY place this
process reaches the network is (a) the EXISTING app.audio_mode.
transcribe_audio() call for a bounded command clip, and (b) the SAME
loopback HTTP calls to this machine's own backend that the web frontend
already makes. Run as its own process: `python -m app.voice_client`.

THE LOAD-BEARING SAFETY RULE (structural, see app.voice_approval): a
spoken "yes" is accepted as consent ONLY for LOW/MEDIUM risk approvals.
CRITICAL and HIGH risk approvals are announced by voice for awareness,
but NEVER accept a spoken yes/no -- consent requires the visual
approval card's click. This module never second-guesses that decision;
app.voice_approval.accepts_spoken_consent() is the one place it is made.
"""

import os
import tempfile
from typing import Any, Dict, Optional

import requests

from app import voice_approval, voice_capture, voice_intent, voice_tts, voice_wake

DEFAULT_BASE_URL = "http://127.0.0.1:8000"
HTTP_TIMEOUT = 30
APPROVAL_WAIT_TIMEOUT_SECONDS = 120  # bounded wait for a CRITICAL/HIGH approval resolved via the web UI
APPROVAL_POLL_INTERVAL_SECONDS = 3

# A usable transcript must be non-empty after stripping, and contain at
# least this many non-whitespace characters -- filters empty/near-empty
# Whisper output (silence, a cough, a single stray character) without
# trying to be a full garbage-text classifier.
MIN_TRANSCRIPT_CHARS = 2


# ---------------------------------------------------------------------------
# HTTP helpers -- the SAME endpoints the web frontend calls (see
# frontend/src/services/api.ts). Module-level functions so tests can
# monkeypatch them directly (e.g. monkeypatch.setattr(voice_client,
# "submit_task", fake)) without needing a real backend.
# ---------------------------------------------------------------------------
def route_intent(base_url: str, message: str, has_attachment: bool = False) -> str:
    r = requests.post(f"{base_url}/api/v1/agent/route-intent",
                      json={"message": message, "has_attachment": has_attachment},
                      timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return r.json()["route"]


def submit_task(base_url: str, goal: str) -> Dict[str, Any]:
    r = requests.post(f"{base_url}/api/v1/agent/tasks", json={"goal": goal}, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return r.json()


def get_task(base_url: str, task_id: str) -> Dict[str, Any]:
    r = requests.get(f"{base_url}/api/v1/agent/tasks/{task_id}", timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return r.json()


def get_approval(base_url: str, approval_id: str) -> Dict[str, Any]:
    r = requests.get(f"{base_url}/api/v1/agent/approvals/{approval_id}", timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return r.json()


def approve(base_url: str, approval_id: str, reason: str = "voice: spoken yes") -> Dict[str, Any]:
    # Always channel "voice": the backend refuses a spoken yes for HIGH/CRITICAL
    # (floor rule F4). This module never computes a click proof.
    r = requests.post(f"{base_url}/api/v1/agent/approvals/{approval_id}/approve",
                      json={"reason": reason, "channel": "voice"}, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return r.json()


def deny(base_url: str, approval_id: str, reason: str = "voice: spoken no") -> Dict[str, Any]:
    r = requests.post(f"{base_url}/api/v1/agent/approvals/{approval_id}/deny",
                      json={"reason": reason}, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return r.json()


def resume_task(base_url: str, task_id: str, approval_id: str) -> Dict[str, Any]:
    r = requests.post(f"{base_url}/api/v1/agent/tasks/{task_id}/resume",
                      json={"approval_id": approval_id}, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return r.json()


def chat(base_url: str, message: str) -> Dict[str, Any]:
    r = requests.post(f"{base_url}/api/v1/chat", json={"message": message}, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return r.json()


# ---------------------------------------------------------------------------
# Transcript gating -- an empty/garbage transcript is NEVER forwarded to
# /route-intent (or anywhere else that would act on it).
# ---------------------------------------------------------------------------
def is_transcript_usable(text: Optional[str]) -> bool:
    """
    True only for a transcript worth acting on: a non-empty string with
    at least MIN_TRANSCRIPT_CHARS non-whitespace characters, and not
    PURELY punctuation/symbols (a transcription artifact, not a word).
    """
    if not isinstance(text, str):
        return False
    stripped = text.strip()
    if len(stripped) < MIN_TRANSCRIPT_CHARS:
        return False
    return any(ch.isalnum() for ch in stripped)


# ---------------------------------------------------------------------------
# Command handling: transcript -> route -> (agent plan/approval | chat)
# ---------------------------------------------------------------------------
def handle_transcript(base_url: str, transcript: str) -> None:
    """
    The full post-transcription flow for ONE bounded command capture.
    Never called unless is_transcript_usable(transcript) is already True
    -- see run_voice_client / the push-to-talk and wake-triggered paths,
    both of which check that before calling this.
    """
    route = route_intent(base_url, transcript, has_attachment=False)

    if route == "agent":
        task = submit_task(base_url, transcript)
        _handle_agent_task(base_url, task)
    else:
        result = chat(base_url, transcript)
        voice_tts.speak(result.get("message") or "I don't have an answer for that.")


def _handle_agent_task(base_url: str, task: Dict[str, Any]) -> None:
    status = task.get("status")
    plan = ((task.get("result") or {}).get("plan")) or {}

    if status == "waiting_for_approval":
        _handle_pending_approval(base_url, task, plan)
        return

    # Terminal (completed/failed/stopped) on the FIRST response -- the
    # backend already ran every auto-allowed step synchronously. Refinement
    # 1: announce the routed/planned action (from the plan itself), not an
    # echo of the raw transcript, THEN the final result.
    confirmation = voice_intent.build_routed_confirmation(plan, gated=False)
    voice_tts.speak(confirmation)
    final_answer = (task.get("result") or {}).get("final_answer")
    if final_answer:
        voice_tts.speak(final_answer)


def _handle_pending_approval(base_url: str, task: Dict[str, Any], plan: Dict[str, Any]) -> None:
    task_id = task.get("task_id")
    approval_id = task.get("pending_approval_id")
    approval = get_approval(base_url, approval_id)
    planned_action = voice_intent.build_routed_confirmation(plan, gated=True)
    prompt = voice_approval.build_spoken_approval_prompt(approval, planned_action=planned_action)
    voice_tts.speak(prompt)

    if not voice_approval.accepts_spoken_consent(approval.get("risk_level")) or voice_approval.click_only(approval):
        # CRITICAL/HIGH (or an always-click floor action): no spoken yes/no is ever captured for this. Wait
        # (bounded) for the human to resolve it via the visual card, then
        # report the outcome. Never calls record_bounded_command /
        # parse_spoken_yes_no / approve / deny on this branch.
        _await_visual_resolution(base_url, task_id)
        return

    # LOW/MEDIUM only: a second bounded capture for the spoken decision.
    voice_tts.play_acknowledgment_chime()
    audio = voice_capture.record_bounded_command()
    voice_tts.play_stop_listening_chime()
    path = _save_temp_wav(audio)
    try:
        from app.audio_mode import transcribe_audio
        result = transcribe_audio(path)
    finally:
        _cleanup_temp_wav(path)

    decision = voice_approval.parse_spoken_yes_no(result.get("text", "") if result.get("success") else "")
    if decision is None:
        voice_tts.speak("I didn't catch a clear yes or no -- leaving this pending. You can still decide on the card.")
        return

    if decision:
        approve(base_url, approval_id)
    else:
        deny(base_url, approval_id)
    resumed = resume_task(base_url, task_id, approval_id)
    final_answer = (resumed.get("result") or {}).get("final_answer")
    if final_answer:
        voice_tts.speak(final_answer)
    elif resumed.get("status") == "waiting_for_approval":
        # Another approval followed immediately (e.g. a multi-step plan) --
        # handle it the same way, respecting the same risk-tier rule.
        plan2 = ((resumed.get("result") or {}).get("plan")) or {}
        _handle_pending_approval(base_url, resumed, plan2)


def _await_visual_resolution(base_url: str, task_id: str) -> None:
    """Bounded poll (never indefinite) waiting for a human to resolve a
    CRITICAL/HIGH approval via the visual card."""
    import time
    waited = 0.0
    while waited < APPROVAL_WAIT_TIMEOUT_SECONDS:
        time.sleep(APPROVAL_POLL_INTERVAL_SECONDS)
        waited += APPROVAL_POLL_INTERVAL_SECONDS
        task = get_task(base_url, task_id)
        status = task.get("status")
        if status == "waiting_for_approval":
            continue
        final_answer = (task.get("result") or {}).get("final_answer")
        if final_answer:
            voice_tts.speak(final_answer)
        elif status in ("failed", "stopped"):
            voice_tts.speak("That action did not complete.")
        return
    voice_tts.speak("Still waiting on the approval card -- I'll stop checking for now; it's still pending on screen.")


def _save_temp_wav(audio) -> str:
    fd, path = tempfile.mkstemp(suffix=".wav", prefix="ark_voice_")
    os.close(fd)
    voice_capture.save_wav(audio, path)
    return path


def _cleanup_temp_wav(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Main loop -- real mic/keyboard, not exercised by the deterministic suite.
# ---------------------------------------------------------------------------
def _ensure_wake_model_loaded():
    """
    Loads whichever wake engine app.voice_config.WAKE_ENGINE selects.
    "vosk" loads the offline-fallback grammar-restricted recognizer
    (app.voice_wake_vosk); anything else (default "openwakeword") loads
    the openwakeword scorer, exactly as before this engine choice existed.
    """
    from app import voice_config

    if voice_config.WAKE_ENGINE == "vosk":
        from app import voice_wake_vosk
        try:
            return voice_wake_vosk.load_vosk_wake_recognizer()
        except voice_wake_vosk.VoskModelNotDownloaded:
            print("[voice_client] Vosk model not found -- running one-time setup.")
            from app.voice_setup import download_vosk_model
            download_vosk_model()
            return voice_wake_vosk.load_vosk_wake_recognizer()

    try:
        return voice_wake.load_wake_model()
    except voice_wake.ModelsNotDownloaded:
        print("[voice_client] Wake-word models not found -- running one-time setup.")
        from app.voice_setup import download_wake_models
        download_wake_models()
        return voice_wake.load_wake_model()


def _wait_for_trigger(model, model_key: str = voice_wake.WAKE_MODEL_NAME, engine: str = "openwakeword") -> None:
    """
    Blocks until EITHER the wake word fires OR the push-to-talk key
    (SPACE) is pressed, whichever happens first. Push-to-talk is the
    reliable floor independent of wake-word accuracy (msvcrt -- stdlib,
    Windows, zero new dependency). model_key defaults to the pretrained
    openwakeword phrase for backward compatibility; run_voice_client
    passes the real resolved key (hey_jarvis, or hey_ark once trained and
    selected). engine="vosk" instead feeds frames to the Vosk recognizer
    via app.voice_wake_vosk.feed_frame and resets it after a hit so the
    next wait starts clean.
    """
    import msvcrt
    import sounddevice as sd

    with sd.InputStream(samplerate=voice_wake.WAKE_SAMPLE_RATE, channels=1, dtype="int16",
                        blocksize=voice_wake.WAKE_FRAME_SAMPLES) as stream:
        while True:
            if msvcrt.kbhit():
                key = msvcrt.getch()
                if key == b" ":
                    return
            frame, _ = stream.read(voice_wake.WAKE_FRAME_SAMPLES)
            if engine == "vosk":
                from app import voice_wake_vosk
                if voice_wake_vosk.feed_frame(model, frame[:, 0]):
                    model.Reset()
                    return
            else:
                score = voice_wake.score_frame(model, frame[:, 0], model_key=model_key)
                if voice_wake.is_wake_detected(score):
                    return


def run_voice_client(base_url: str = DEFAULT_BASE_URL) -> None:
    from app import voice_config

    engine = voice_config.WAKE_ENGINE
    model = _ensure_wake_model_loaded()
    if engine == "vosk":
        model_key = "hey_ark"
        wake_phrase = "Hey ARK (offline Vosk fallback)"
    else:
        model_key = voice_wake.resolve_wake_model_name()
        wake_phrase = "Hey ARK" if model_key == "hey_ark" else "Hey Jarvis"
    print(f"[voice_client] Ready. Say '{wake_phrase}' or press SPACE (in this console) to talk. "
          f"Talking to backend at {base_url}.")
    while True:
        try:
            _wait_for_trigger(model, model_key=model_key, engine=engine)
            voice_tts.play_acknowledgment_chime()
            audio = voice_capture.record_bounded_command()
            voice_tts.play_stop_listening_chime()
            path = _save_temp_wav(audio)
            try:
                from app.audio_mode import transcribe_audio
                result = transcribe_audio(path)
            finally:
                _cleanup_temp_wav(path)

            if not result.get("success"):
                voice_tts.speak("Sorry, I couldn't understand that.")
                continue
            transcript = result.get("text", "")
            if not is_transcript_usable(transcript):
                voice_tts.speak("I didn't catch a clear command.")
                continue

            handle_transcript(base_url, transcript)
        except KeyboardInterrupt:
            print("[voice_client] Stopping.")
            break
        except Exception as e:
            print(f"[voice_client] Error: {type(e).__name__}: {e}")
            voice_tts.speak("Sorry, something went wrong.")


if __name__ == "__main__":
    run_voice_client()
