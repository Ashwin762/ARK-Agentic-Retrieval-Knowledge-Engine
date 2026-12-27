"""
Voice out: local, offline TTS only (pyttsx3 -> Windows SAPI5). No cloud
TTS path exists in this module -- confirmed live that pyttsx3 finds real,
fully offline SAPI voices on this machine (Microsoft David/Zira), using
ARK's existing pywin32/comtypes dependencies (already pinned in
requirements.txt for Phase 3's desktop input), so this adds no new
compiled dependency.
"""

import threading
from typing import Optional

# The engine currently inside runAndWait() (None when silent), kept only so
# stop_speaking() can interrupt it. A fresh engine is created for every
# utterance: with pyttsx3 2.99 on Windows a cached engine speaks only the
# first time -- later runAndWait() calls return in ~90 ms with no audio
# (measured live in M12). That silently muted every reply after the first
# on the Electron / web / voice-client paths.
_engine = None
_engine_lock = threading.Lock()


def _new_engine():
    import pyttsx3
    return pyttsx3.init()


def stop_speaking() -> None:
    """
    Interrupts whatever speak() is currently blocked inside (pyttsx3's
    own documented cross-thread interrupt -- engine.stop() while another
    thread/request is inside runAndWait()). This is the manual barge-in
    path: called right before a new push-to-talk/wake-word capture
    starts, so a reply already being spoken never talks over the next
    command. A no-op if nothing is speaking -- never raises.
    """
    with _engine_lock:
        engine = _engine
    if engine is None:
        return
    try:
        engine.stop()
    except Exception:
        pass


def speak(text: str) -> None:
    """Speaks `text` aloud via the local SAPI engine, blocking until done
    (pyttsx3's runAndWait()). A blank/whitespace-only text is a silent
    no-op, never an empty utterance. Uses a fresh engine every call (see
    the note on _engine above)."""
    global _engine
    if not isinstance(text, str) or not text.strip():
        return
    engine = _new_engine()
    with _engine_lock:
        _engine = engine
    try:
        engine.say(text.strip())
        engine.runAndWait()
    finally:
        with _engine_lock:
            if _engine is engine:
                _engine = None
        try:
            engine.stop()
        except Exception:
            pass
        # Drop the last strong reference so pyttsx3's weak engine cache
        # can't hand this exhausted engine back on the next init().
        del engine


def _tone(freq: float, duration: float, sample_rate: int = 16000):
    import numpy as np

    t = np.linspace(0, duration, int(sample_rate * duration), endpoint=False)
    # Fades the first/last ~5ms in/out so the tone never clicks/pops --
    # pure synthesis, no audio asset file, no network.
    envelope = np.ones_like(t)
    fade_samples = max(1, int(sample_rate * 0.005))
    envelope[:fade_samples] = np.linspace(0, 1, fade_samples)
    envelope[-fade_samples:] = np.linspace(1, 0, fade_samples)
    return (0.2 * envelope * np.sin(2 * np.pi * freq * t)).astype("float32")


def play_acknowledgment_chime() -> None:
    """A short, locally-synthesized rising tone played when listening
    STARTS (wake word fired, or push-to-talk pressed) -- a false wake is
    immediately obvious, and a real one gives instant feedback that
    capture has begun. Distinct from play_stop_listening_chime() below so
    the two are never confused by ear."""
    import sounddevice as sd

    tone = _tone(freq=880.0, duration=0.12)
    sd.play(tone, samplerate=16000)
    sd.wait()


def play_stop_listening_chime() -> None:
    """A short, locally-synthesized FALLING tone played when listening
    STOPS (silence detected / hard cap reached / hotkey released) --
    audibly the mirror image of play_acknowledgment_chime()'s rising
    tone, so start and stop are never confused by ear."""
    import numpy as np
    import sounddevice as sd

    tone = np.concatenate([_tone(freq=660.0, duration=0.07), _tone(freq=440.0, duration=0.09)])
    sd.play(tone, samplerate=16000)
    sd.wait()
