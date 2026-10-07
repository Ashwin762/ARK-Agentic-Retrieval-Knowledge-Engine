"""
Voice out: local, offline TTS only (pyttsx3 -> Windows SAPI5). No cloud
TTS path exists in this module -- confirmed live that pyttsx3 finds real,
fully offline SAPI voices on this machine (Microsoft David/Zira), using
ARK's existing pywin32/comtypes dependencies (already pinned in
requirements.txt for Phase 3's desktop input), so this adds no new
compiled dependency.
"""

from typing import Optional

_engine = None


def _get_engine():
    global _engine
    if _engine is None:
        import pyttsx3
        _engine = pyttsx3.init()
    return _engine


def speak(text: str) -> None:
    """Speaks `text` aloud via the local SAPI engine, blocking until done
    (pyttsx3's runAndWait()). A blank/whitespace-only text is a silent
    no-op, never an empty utterance."""
    if not isinstance(text, str) or not text.strip():
        return
    engine = _get_engine()
    engine.say(text.strip())
    engine.runAndWait()


def play_acknowledgment_chime() -> None:
    """A short, locally-synthesized tone (no audio asset file, no network)
    played on wake/push-to-talk, so a false wake is immediately obvious
    and a real wake gives instant feedback that capture has started."""
    import numpy as np
    import sounddevice as sd

    sample_rate = 16000
    duration = 0.12
    freq = 880.0
    t = np.linspace(0, duration, int(sample_rate * duration), endpoint=False)
    tone = (0.2 * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    sd.play(tone, samplerate=sample_rate)
    sd.wait()
