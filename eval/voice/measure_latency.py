"""
Real, measured median/p95 latency for the three voice-pipeline stages
item 6 asks for, run against this actual machine/backend -- never
fabricated. Writes eval/results/voice_latency.csv (one row per sample)
and prints a median/p95 summary.

HONEST SCOPE AND INTERPRETATION, stated plainly:

1. "wake word to listening" -- the real gap between a wake-word/PTT
   trigger firing and the bounded command capture actually starting.
   In this codebase that gap IS app.voice_tts.play_acknowledgment_chime()
   (it runs synchronously, by design, BEFORE record_bounded_command() in
   both app/voice_client.py and app/voice_wake_service.py -- see their
   source). Measured here by calling the real function and timing it for
   real with this machine's real audio device, not assumed from the
   tone's nominal 120ms duration. The first call includes one-time audio
   device init and is EXCLUDED from the reported stats (reported
   separately) since it is a one-time cost, not a per-utterance one.

2. "end of speech to transcript" -- real transcription latency for a
   short command-length clip, measured for BOTH STT providers this phase
   supports: LOCAL (faster-whisper, free, as many samples as wanted) and
   GROQ (real network calls -- intentionally only a HANDFUL, per the
   task's own instruction to keep live Groq calls limited).

3. "transcript to first spoken word" -- in this architecture, TTS speaks
   the FULL final_answer at once (no sentence-by-sentence streaming --
   see the barge-in/streaming commit's own note on why that's not
   implemented), so "first spoken word" latency is realistically
   identical to "transcript ready -> full reply ready to speak". Measured
   via a HANDFUL of real POST /api/v1/chat calls against the backend
   already running on localhost:8000 (started separately -- this script
   does not start it, and skips this stage cleanly with a clear message
   if nothing answers there).
"""

import csv
import os
import sys
import time

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _PROJECT_ROOT)

RESULTS_DIR = os.path.join(_PROJECT_ROOT, "eval", "results")
CSV_PATH = os.path.join(RESULTS_DIR, "voice_latency.csv")
BACKEND_URL = "http://localhost:8000"

GROQ_SAMPLE_COUNT = 3  # "a handful" -- real network calls, kept small on purpose
LOCAL_SAMPLE_COUNT = 10
CHAT_SAMPLE_COUNT = 3  # also a handful -- real end-to-end backend calls


def _percentile(values, pct):
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(round((pct / 100.0) * (len(ordered) - 1))))
    return ordered[idx]


def _median(values):
    return _percentile(values, 50)


def measure_wake_to_listening(samples=8):
    from app import voice_tts

    latencies_ms = []
    cold_start_ms = None
    for i in range(samples):
        t0 = time.perf_counter()
        voice_tts.play_acknowledgment_chime()
        elapsed_ms = (time.perf_counter() - t0) * 1000
        if i == 0:
            cold_start_ms = elapsed_ms
        else:
            latencies_ms.append(elapsed_ms)
    return latencies_ms, cold_start_ms


def _synth_clip(text: str) -> str:
    import tempfile
    import pyttsx3

    fd, path = tempfile.mkstemp(suffix=".wav", prefix="ark_latency_")
    os.close(fd)
    engine = pyttsx3.init()
    engine.save_to_file(text, path)
    engine.runAndWait()
    engine.stop()
    return path


def measure_end_of_speech_to_transcript():
    clip_path = _synth_clip("what time is it")
    try:
        # Load/cache the model BEFORE timing anything, and in its own
        # try/except -- a one-time model load/download is not "latency",
        # and if it fails this stage reports that clearly instead of
        # feeding a nonsensical first-sample duration into the stats.
        local_latencies_ms = []
        local_error = None
        from app.voice_stt_local import _get_model, transcribe_audio_local

        try:
            _get_model()
        except Exception as e:
            local_error = f"model load failed: {type(e).__name__}: {e}"

        if local_error is None:
            for _ in range(LOCAL_SAMPLE_COUNT):
                t0 = time.perf_counter()
                result = transcribe_audio_local(clip_path)
                elapsed_ms = (time.perf_counter() - t0) * 1000
                if result.get("success"):
                    local_latencies_ms.append(elapsed_ms)
                elif local_error is None:
                    local_error = result.get("error")
            if not local_latencies_ms and local_error is None:
                local_error = "no successful local transcription (unknown reason)"

        groq_latencies_ms = []
        groq_error = None
        try:
            from app.audio_mode import transcribe_audio
            for _ in range(GROQ_SAMPLE_COUNT):
                t0 = time.perf_counter()
                result = transcribe_audio(clip_path)
                elapsed_ms = (time.perf_counter() - t0) * 1000
                if result.get("success"):
                    groq_latencies_ms.append(elapsed_ms)
                elif groq_error is None:
                    groq_error = result.get("error")
        except Exception as e:
            groq_error = f"{type(e).__name__}: {e}"

        return local_latencies_ms, local_error, groq_latencies_ms, groq_error
    finally:
        try:
            os.remove(clip_path)
        except OSError:
            pass


def measure_transcript_to_first_spoken_word():
    import requests

    try:
        requests.get(f"{BACKEND_URL}/health", timeout=2)
    except Exception as e:
        return None, f"Backend not reachable at {BACKEND_URL} ({type(e).__name__}: {e}) -- start it and re-run to measure this stage."

    latencies_ms = []
    for _ in range(CHAT_SAMPLE_COUNT):
        t0 = time.perf_counter()
        try:
            r = requests.post(f"{BACKEND_URL}/api/v1/chat", json={"message": "what time is it"}, timeout=60)
            r.raise_for_status()
        except Exception as e:
            return latencies_ms or None, f"{type(e).__name__}: {e}"
        latencies_ms.append((time.perf_counter() - t0) * 1000)
    return latencies_ms, None


def main():
    os.makedirs(RESULTS_DIR, exist_ok=True)
    rows = []

    print("[measure_latency] Stage 1/3: wake word -> listening (real acknowledgment-chime latency)...")
    wake_latencies, cold_start_ms = measure_wake_to_listening()
    for v in wake_latencies:
        rows.append({"stage": "wake_word_to_listening", "provider": "", "latency_ms": round(v, 2)})
    if cold_start_ms is not None:
        rows.append({"stage": "wake_word_to_listening_cold_start", "provider": "", "latency_ms": round(cold_start_ms, 2)})

    print("[measure_latency] Stage 2/3: end of speech -> transcript (local + a handful of Groq calls)...")
    local_latencies, local_error, groq_latencies, groq_error = measure_end_of_speech_to_transcript()
    for v in local_latencies:
        rows.append({"stage": "end_of_speech_to_transcript", "provider": "local_faster_whisper", "latency_ms": round(v, 2)})
    for v in groq_latencies:
        rows.append({"stage": "end_of_speech_to_transcript", "provider": "groq_whisper", "latency_ms": round(v, 2)})
    if local_error:
        print(f"[measure_latency] Local STT stage note (no local_faster_whisper rows written): {local_error}")
    if groq_error:
        print(f"[measure_latency] Groq STT stage note: {groq_error}")

    print("[measure_latency] Stage 3/3: transcript -> first spoken word (a handful of real /api/v1/chat calls)...")
    chat_latencies, chat_error = measure_transcript_to_first_spoken_word()
    for v in (chat_latencies or []):
        rows.append({"stage": "transcript_to_first_spoken_word", "provider": "backend_chat", "latency_ms": round(v, 2)})
    if chat_error:
        print(f"[measure_latency] Chat-latency stage note: {chat_error}")

    with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["stage", "provider", "latency_ms"])
        writer.writeheader()
        writer.writerows(rows)
    print(f"[measure_latency] Wrote {len(rows)} rows to {CSV_PATH}")

    _print_summary(rows)


def _print_summary(rows):
    stages = {}
    for row in rows:
        key = (row["stage"], row["provider"])
        stages.setdefault(key, []).append(row["latency_ms"])

    for (stage, provider), values in stages.items():
        label = f"{stage}" + (f" ({provider})" if provider else "")
        median = _median(values)
        p95 = _percentile(values, 95)
        print(f"  {label}: n={len(values)} median={median:.1f}ms p95={p95:.1f}ms")


if __name__ == "__main__":
    main()
