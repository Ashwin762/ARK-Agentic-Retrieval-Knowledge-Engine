"""
Standalone wake-word + capture + transcribe HELPER PROCESS for the
Electron shell (electron/wakeWordSupervisor.js spawns this exact module
as a child process: `python -m app.voice_wake_service`). Deliberately
NOT an HTTP server and NOT app.voice_client -- this process only ever
produces a TRANSCRIPT string; it never calls /route-intent, /chat,
/approve, /deny, or anything else on the backend. The existing React
console (via useJarvisVoice, extended for the Electron bridge) is the
one place that transcript is handed to the normal send-message pipeline
-- so every safety property that pipeline already has (approval gating,
"voice never approves" in the UI) applies unchanged. This process adds
no capability the web client lacks, same principle as app.voice_client's
own docstring.

Protocol (newline-delimited JSON on stdout, one object per line, always
flushed immediately so the parent process sees it promptly):
    {"event": "ready"}
    {"event": "state", "state": "listening" | "capturing" | "transcribing"}
    {"event": "transcript", "text": "..."}
    {"event": "error", "message": "..."}

Protocol on stdin (newline-delimited, read by a background thread so it
never blocks the wake-scoring loop):
    "PTT\n"   -- trigger one bounded capture immediately (hold-to-talk
                 hotkey path), independent of the wake word firing.
    "QUIT\n"  -- exit cleanly (the parent may also just kill the process;
                 both are handled).

Audio handling: a bounded command clip (app.voice_capture.record_bounded_command,
hard-capped, silence-truncated) is written to a TEMPORARY wav file only
long enough to call transcribe_audio_dispatch(), then deleted immediately
(_cleanup_temp_wav) -- the exact same transient-temp-file pattern
app.voice_client.py already uses. Nothing is logged or retained: this
module never writes the transcript or audio to any file of its own, and
the only persistent artifact is whatever app.audio_mode.transcribe_audio
/ app.voice_stt_local sends over the network (Groq) or keeps in memory
(local faster-whisper) -- identical privacy posture to the existing CLI
voice client, not a new one.
"""

import json
import os
import queue
import sys
import tempfile
import threading
import time

from app import voice_capture, voice_tts, voice_wake


def _emit(event: dict) -> None:
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def _stdin_reader(command_queue: "queue.Queue[str]") -> None:
    for line in sys.stdin:
        command = line.strip()
        if command:
            command_queue.put(command)


def _save_temp_wav(audio) -> str:
    fd, path = tempfile.mkstemp(suffix=".wav", prefix="ark_voice_svc_")
    os.close(fd)
    voice_capture.save_wav(audio, path)
    return path


def _cleanup_temp_wav(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _ensure_wake_model_loaded():
    from app import voice_config

    if voice_config.WAKE_ENGINE == "vosk":
        from app import voice_wake_vosk
        try:
            return voice_wake_vosk.load_vosk_wake_recognizer()
        except voice_wake_vosk.VoskModelNotDownloaded:
            from app.voice_setup import download_vosk_model
            download_vosk_model()
            return voice_wake_vosk.load_vosk_wake_recognizer()

    try:
        return voice_wake.load_wake_model()
    except voice_wake.ModelsNotDownloaded:
        from app.voice_setup import download_wake_models
        download_wake_models()
        return voice_wake.load_wake_model()


def _capture_and_transcribe() -> None:
    from app.voice_stt_local import transcribe_audio_dispatch

    _emit({"event": "state", "state": "capturing"})
    voice_tts.play_acknowledgment_chime()
    audio = voice_capture.record_bounded_command()
    voice_tts.play_stop_listening_chime()
    path = _save_temp_wav(audio)
    try:
        _emit({"event": "state", "state": "transcribing"})
        result = transcribe_audio_dispatch(path)
    finally:
        _cleanup_temp_wav(path)

    if not result.get("success"):
        _emit({"event": "error", "message": result.get("error") or "Transcription failed."})
        return

    text = (result.get("text") or "").strip()
    if not text:
        _emit({"event": "error", "message": "Didn't catch a clear command."})
        return

    _emit({"event": "transcript", "text": text})


def run() -> None:
    from app import voice_config
    from app.parent_watchdog import start_parent_watchdog

    start_parent_watchdog()  # exits if the Electron shell that started us dies (ARK_PARENT_PID)

    engine = voice_config.WAKE_ENGINE
    model = _ensure_wake_model_loaded()

    command_queue: "queue.Queue[str]" = queue.Queue()
    reader_thread = threading.Thread(target=_stdin_reader, args=(command_queue,), daemon=True)
    reader_thread.start()

    _emit({"event": "ready"})

    import sounddevice as sd

    with sd.InputStream(samplerate=voice_wake.WAKE_SAMPLE_RATE, channels=1, dtype="int16",
                        blocksize=voice_wake.WAKE_FRAME_SAMPLES) as stream:
        _emit({"event": "state", "state": "listening"})
        while True:
            try:
                command = command_queue.get_nowait()
            except queue.Empty:
                command = None

            if command == "QUIT":
                return
            if command == "PTT":
                _capture_and_transcribe()
                _emit({"event": "state", "state": "listening"})
                continue

            frame, _ = stream.read(voice_wake.WAKE_FRAME_SAMPLES)
            woken = False
            if engine == "vosk":
                from app import voice_wake_vosk
                woken = voice_wake_vosk.feed_frame(model, frame[:, 0])
                if woken:
                    model.Reset()
            else:
                model_key = voice_wake.resolve_wake_model_name()
                score = voice_wake.score_frame(model, frame[:, 0], model_key=model_key)
                woken = voice_wake.is_wake_detected(score)

            if woken:
                _capture_and_transcribe()
                _emit({"event": "state", "state": "listening"})


if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        pass
    except Exception as e:
        _emit({"event": "error", "message": f"{type(e).__name__}: {e}"})
        time.sleep(0.1)  # give stdout a moment to flush before the process exits
        raise
