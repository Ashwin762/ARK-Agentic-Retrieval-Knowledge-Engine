"""
Real, measured comparison of the two wake-word engines on SYNTHETIC TTS
clips (both local Windows SAPI voices -- David, Zira). Produces one row
per (engine, phrase, voice) in eval/results/voice_wake_comparison.csv and
prints a true-accept / false-accept / latency summary.

HONEST SCOPE, stated plainly (not glossed over):
  - app.voice_wake (openwakeword) only ever has the PRETRAINED "hey_jarvis"
    model available in this environment -- there is no trained hey_ark.onnx
    (see training/train_hey_ark_wakeword.py for why real training can't
    run here). So openwakeword's TRUE-accept rate below is measured
    against ITS OWN phrase ("hey jarvis"), not "hey ark" -- it is a
    sanity baseline, not a like-for-like "hey ark" comparison. Its
    FALSE-accept rate against the confuser/ordinary set IS directly
    comparable, and meaningful on its own (does the shipped default
    engine accidentally fire on things that sound like "hey ark"?).
  - app.voice_wake_vosk (grammar-restricted Vosk) DOES genuinely detect
    "hey ark" -- the real small English Vosk model was downloaded for
    this run (`python -m app.voice_setup --vosk`), so vosk's true-accept
    and false-accept numbers below are a real, like-for-like measurement
    of the actual target phrase.
  - These are SYNTHETIC TTS clips, not real human speech -- the task
    description itself anticipates this ("recordings I will add under
    eval/voice/ later"). Treat these numbers as a first, reproducible
    signal, not a final verdict; re-run this script once real recordings
    land under eval/voice/recordings/ (see load_real_recordings() below,
    which is wired in but a no-op until that directory has files).
"""

import csv
import os
import sys
import tempfile
import time
import wave

import numpy as np
import scipy.signal

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _PROJECT_ROOT)

RESULTS_DIR = os.path.join(_PROJECT_ROOT, "eval", "results")
RECORDINGS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "recordings")
CSV_PATH = os.path.join(RESULTS_DIR, "voice_wake_comparison.csv")

TARGET_SAMPLE_RATE = 16000  # app.voice_wake.WAKE_SAMPLE_RATE / app.voice_wake_vosk's expectation
FRAME_SAMPLES = 1280  # app.voice_wake.WAKE_FRAME_SAMPLES (80ms @ 16kHz)

# category -> list of phrases
PHRASES = {
    "positive_hey_ark": ["hey ark"],
    "positive_hey_jarvis": ["hey jarvis"],  # openwakeword's own shipped phrase, sanity baseline
    "confuser": ["hey mark", "hey park", "hey art", "hey are k", "okay"],
    "ordinary": [
        "what is the weather like today",
        "can you set a timer for five minutes",
        "remind me to call mom tomorrow",
    ],
}


def _sapi_voices():
    import pyttsx3
    engine = pyttsx3.init()
    voices = engine.getProperty("voices")
    engine.stop()
    return [v.id for v in voices]


def _synthesize_clip(text: str, voice_id: str) -> np.ndarray:
    """Returns a 16kHz mono int16 numpy array of `text` spoken by `voice_id`."""
    import pyttsx3

    fd, path = tempfile.mkstemp(suffix=".wav", prefix="ark_wake_eval_")
    os.close(fd)
    try:
        engine = pyttsx3.init()
        engine.setProperty("voice", voice_id)
        engine.save_to_file(text, path)
        engine.runAndWait()
        engine.stop()

        with wave.open(path, "rb") as w:
            sr = w.getframerate()
            raw = w.readframes(w.getnframes())
        audio = np.frombuffer(raw, dtype=np.int16)

        if sr != TARGET_SAMPLE_RATE:
            n_out = int(round(len(audio) * TARGET_SAMPLE_RATE / sr))
            audio = scipy.signal.resample(audio, n_out).astype(np.int16)
        return audio
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _frames(audio: np.ndarray):
    for i in range(0, len(audio), FRAME_SAMPLES):
        chunk = audio[i:i + FRAME_SAMPLES]
        if len(chunk) < FRAME_SAMPLES:
            chunk = np.pad(chunk, (0, FRAME_SAMPLES - len(chunk)))
        yield chunk


def load_real_recordings():
    """
    Returns [(phrase_category, phrase_text, clip_label, audio_int16_16k)]
    for any real recordings dropped under eval/voice/recordings/ (wav
    files, 16kHz mono preferred -- resampled automatically if not).
    No-op (empty list) until that directory has files -- never fabricates
    recordings that don't exist.
    """
    results = []
    if not os.path.isdir(RECORDINGS_DIR):
        return results
    for fname in sorted(os.listdir(RECORDINGS_DIR)):
        if not fname.lower().endswith(".wav"):
            continue
        path = os.path.join(RECORDINGS_DIR, fname)
        with wave.open(path, "rb") as w:
            sr = w.getframerate()
            raw = w.readframes(w.getnframes())
        audio = np.frombuffer(raw, dtype=np.int16)
        if sr != TARGET_SAMPLE_RATE:
            n_out = int(round(len(audio) * TARGET_SAMPLE_RATE / sr))
            audio = scipy.signal.resample(audio, n_out).astype(np.int16)
        # Filename convention: "<category>__<phrase>__<label>.wav"
        stem = os.path.splitext(fname)[0]
        parts = stem.split("__")
        category = parts[0] if len(parts) > 0 else "unknown"
        phrase = parts[1].replace("_", " ") if len(parts) > 1 else stem
        label = parts[2] if len(parts) > 2 else "recording"
        results.append((category, phrase, label, audio))
    return results


def _run_openwakeword(audio: np.ndarray):
    from app import voice_wake

    model = voice_wake.load_wake_model()
    detected = False
    detect_frame = None
    frame_latencies = []
    for i, frame in enumerate(_frames(audio)):
        t0 = time.perf_counter()
        score = voice_wake.score_frame(model, frame, model_key=voice_wake.WAKE_MODEL_NAME)
        frame_latencies.append(time.perf_counter() - t0)
        if not detected and voice_wake.is_wake_detected(score):
            detected = True
            detect_frame = i
    return detected, detect_frame, frame_latencies


def _run_vosk(audio: np.ndarray, recognizer):
    from app import voice_wake_vosk

    recognizer.Reset()
    detected = False
    detect_frame = None
    frame_latencies = []
    for i, frame in enumerate(_frames(audio)):
        t0 = time.perf_counter()
        hit = voice_wake_vosk.feed_frame(recognizer, frame)
        frame_latencies.append(time.perf_counter() - t0)
        if not detected and hit:
            detected = True
            detect_frame = i
    return detected, detect_frame, frame_latencies


def main():
    os.makedirs(RESULTS_DIR, exist_ok=True)

    from app import voice_wake_vosk
    vosk_recognizer = voice_wake_vosk.load_vosk_wake_recognizer()

    rows = []
    voice_ids = _sapi_voices()
    print(f"[run_wake_word_comparison] Using {len(voice_ids)} local SAPI voice(s): {voice_ids}")

    clips = []
    for category, phrases in PHRASES.items():
        for phrase in phrases:
            for voice_id in voice_ids:
                clips.append((category, phrase, voice_id.split("\\")[-1], voice_id))
    clips.extend((cat, phrase, label, None) for cat, phrase, label, _audio in load_real_recordings())

    real_recordings = {(c, p, lbl): audio for c, p, lbl, audio in load_real_recordings()}

    for category, phrase, voice_label, voice_id in clips:
        if (category, phrase, voice_label) in real_recordings:
            audio = real_recordings[(category, phrase, voice_label)]
            source = "recording"
        else:
            audio = _synthesize_clip(phrase, voice_id)
            source = "synthetic_tts"

        ow_detected, ow_frame, ow_lat = _run_openwakeword(audio)
        vk_detected, vk_frame, vk_lat = _run_vosk(audio, vosk_recognizer)

        for engine, detected, frame, lat in [
            ("openwakeword_hey_jarvis", ow_detected, ow_frame, ow_lat),
            ("vosk_hey_ark", vk_detected, vk_frame, vk_lat),
        ]:
            rows.append({
                "engine": engine,
                "category": category,
                "phrase": phrase,
                "voice": voice_label,
                "source": source,
                "detected": detected,
                "detect_latency_ms": None if frame is None else round(frame * 80, 1),
                "mean_frame_inference_ms": round(1000 * sum(lat) / len(lat), 3) if lat else None,
            })

    with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    print(f"[run_wake_word_comparison] Wrote {len(rows)} rows to {CSV_PATH}")
    _print_summary(rows)


def _print_summary(rows):
    import statistics

    for engine in sorted({r["engine"] for r in rows}):
        engine_rows = [r for r in rows if r["engine"] == engine]
        positive_category = "positive_hey_ark" if "vosk" in engine else "positive_hey_jarvis"
        positives = [r for r in engine_rows if r["category"] == positive_category]
        negatives = [r for r in engine_rows if r["category"] in ("confuser", "ordinary")]

        true_accept = sum(r["detected"] for r in positives) / len(positives) if positives else float("nan")
        false_accept = sum(r["detected"] for r in negatives) / len(negatives) if negatives else float("nan")
        frame_latencies = [r["mean_frame_inference_ms"] for r in engine_rows if r["mean_frame_inference_ms"] is not None]
        median_lat = statistics.median(frame_latencies) if frame_latencies else float("nan")

        print(
            f"  {engine}: true-accept={true_accept:.0%} (n={len(positives)}, phrase='{positive_category}') "
            f"false-accept={false_accept:.0%} (n={len(negatives)}) "
            f"median per-frame inference={median_lat:.3f}ms"
        )


if __name__ == "__main__":
    main()
