"""
Text-to-speech for the tray assistant. All engines are fully local.

ARK_TTS_ENGINE (config "tts_engine"):
  winrt    (default) Windows.Media.SpeechSynthesis via the MIT-licensed
           pywinrt bindings. Kept warm: one synthesizer for the whole
           session, so there is no per-reply startup. Measured (P1.5 study,
           i9-13900H): 6-36 ms to synthesize a whole sentence, ~0 CPU, +33 MB.
  pyttsx3  SAPI via pyttsx3 -- the fallback whenever WinRT isn't available.
           Needs a fresh engine per utterance: a cached pyttsx3 2.99 engine
           only speaks once on Windows (measured), so it can't be kept warm.
  piper    Piper neural voice (piper_voice = path to a .onnx). Works, but
           piper-tts is GPL-3.0-or-later: NOT supported for distribution
           with ARK. For local experiments only.
Kokoro-82M was studied and not adopted (docs/tts_study.md): best quality,
but 0.6-1.3 s to first audio and 8-18 s of CPU per sentence here, and its
phonemizer dependencies (phonemizer-fork, espeakng-loader) are GPL-3.0.

ARK_TTS_VOICE (config "tts_voice"): part of a voice name, e.g. "Zira".
ARK_TTS_RATE (config "tts_rate", WinRT only): speaking rate, default 1.15.
WinRT pads each utterance with ~0.12 s of silence before and ~0.8 s after
(measured); that padding is trimmed so replies start and end sooner.
"""

import asyncio
import io
import os
import threading
import wave
from typing import Callable, Optional

import numpy as np

ENGINES = ("winrt", "pyttsx3", "piper")


def trim_silence(audio: np.ndarray, rate: int, keep_seconds: float = 0.04, threshold: float = 0.02) -> np.ndarray:
    """Cuts leading/trailing near-silence (below `threshold` x peak), keeping a
    short margin so words aren't clipped."""
    if audio.size == 0:
        return audio
    peak = float(np.abs(audio.astype(np.int32)).max())
    if peak <= 0:
        return audio[:0]
    loud = np.nonzero(np.abs(audio.astype(np.int32)) > threshold * peak)[0]
    keep = int(keep_seconds * rate)
    return audio[max(0, loud[0] - keep): min(audio.size, loud[-1] + 1 + keep)]


def _wav_to_array(raw: bytes):
    with wave.open(io.BytesIO(raw), "rb") as wf:
        rate, channels = wf.getframerate(), wf.getnchannels()
        audio = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1).astype(np.int16)
    return audio, rate


class WinRTSynth:
    """One warm Windows.Media.SpeechSynthesis.SpeechSynthesizer. Every WinRT
    call runs on this object's own event-loop thread (WinRT objects stay on
    the thread that made them); callers just get WAV bytes back."""

    def __init__(self, voice_hint: str = "", timeout: float = 15.0, rate: float = 1.15):
        self.rate = rate
        self.timeout = timeout
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._error: Optional[BaseException] = None
        self.voice_name = ""
        self._thread = threading.Thread(target=self._run, args=(voice_hint,), name="ark-winrt-tts", daemon=True)
        self._thread.start()
        self._ready.wait(timeout)
        if self._error is not None:
            raise self._error
        if not self._ready.is_set():
            raise TimeoutError("WinRT speech synthesizer did not start")

    def _run(self, voice_hint: str) -> None:
        asyncio.set_event_loop(self._loop)
        try:
            from winrt.windows.media.speechsynthesis import SpeechSynthesizer
            from winrt.windows.storage.streams import DataReader
            self._DataReader = DataReader
            self._synth = SpeechSynthesizer()
            if voice_hint:
                for voice in SpeechSynthesizer.all_voices:
                    if voice_hint.lower() in voice.display_name.lower():
                        self._synth.voice = voice
                        break
            self.voice_name = self._synth.voice.display_name
            try:
                self._synth.options.speaking_rate = max(0.5, min(3.0, float(self.rate)))
            except Exception:
                pass  # older Windows without SpeechSynthesizerOptions.SpeakingRate
            self._loop.run_until_complete(self._synthesize("ready"))  # warm the engine once
        except BaseException as e:
            self._error = e
            self._ready.set()
            return
        self._ready.set()
        self._loop.run_forever()

    async def _synthesize(self, text: str) -> bytes:
        stream = await self._synth.synthesize_text_to_stream_async(text)
        size = stream.size
        reader = self._DataReader(stream.get_input_stream_at(0))
        await reader.load_async(size)
        buf = bytearray(size)
        reader.read_bytes(buf)
        return bytes(buf)

    def synthesize(self, text: str) -> bytes:
        future = asyncio.run_coroutine_threadsafe(self._synthesize(text), self._loop)
        return future.result(self.timeout)

    def close(self) -> None:
        self._loop.call_soon_threadsafe(self._loop.stop)


class TextToSpeech:
    def __init__(self, piper_voice: str = "", engine_factory: Optional[Callable[[], object]] = None,
                 engine: str = "pyttsx3", voice: str = "", winrt_factory: Optional[Callable[..., object]] = None,
                 player=None, rate: float = 1.15):
        self.rate = rate
        self.piper_voice = piper_voice
        self._voice = None
        self._winrt = None
        self._engine_factory = engine_factory
        self._winrt_factory = winrt_factory or WinRTSynth
        self._player = player  # sounddevice-like (play/wait/stop); injectable for tests
        self._current = None  # the pyttsx3 engine speaking right now, for barge-in
        self._lock = threading.Lock()
        self._idle = threading.Event()
        self._idle.set()
        self.voice_name = ""
        self.engine = self._pick_engine((engine or "pyttsx3").strip().lower(), voice)
        print(f"[assistant] TTS engine: {self.engine}" + (f" ({self.voice_name})" if self.voice_name else ""))

    # ── engine choice ──────────────────────────────────────────────────
    def _pick_engine(self, requested: str, voice: str) -> str:
        if requested not in ENGINES:
            print(f"[assistant] Unknown TTS engine '{requested}'; using pyttsx3.")
            return "pyttsx3"
        if requested == "piper" or (requested == "pyttsx3" and self.piper_voice):
            if self._load_piper():
                return "piper"
            return "pyttsx3"
        if requested == "winrt":
            try:
                self._winrt = self._winrt_factory(voice, rate=self.rate)
                self.voice_name = getattr(self._winrt, "voice_name", "")
                try:
                    self._sd()  # import the audio player now, not on the first reply
                except Exception:
                    pass
                return "winrt"
            except Exception as e:
                print(f"[assistant] WinRT speech unavailable ({type(e).__name__}: {e}); falling back to pyttsx3.")
        return "pyttsx3"

    def _load_piper(self) -> bool:
        if not self.piper_voice or not os.path.exists(self.piper_voice):
            print(f"[assistant] Piper voice not found at '{self.piper_voice}'; falling back to pyttsx3.")
            return False
        try:
            try:
                from piper_tts import PiperVoice
            except ImportError:
                from piper import PiperVoice
            self._voice = PiperVoice.load(self.piper_voice)
            print("[assistant] Piper is GPL-3.0 and not supported for distribution with ARK (local use only).")
            return True
        except Exception as e:
            print(f"[assistant] Piper unavailable ({type(e).__name__}: {e}); falling back to pyttsx3.")
            return False

    def _sd(self):
        if self._player is None:
            import sounddevice
            self._player = sounddevice
        return self._player

    # ── speaking ───────────────────────────────────────────────────────
    def speak(self, text: str, on_start: Optional[Callable[[], None]] = None) -> None:
        """Blocks until the utterance finishes. `on_start` is called once, as
        close as the engine allows to the moment audio starts playing
        (pyttsx3: SAPI's start-of-stream event; WinRT/Piper: right before
        playback) -- that's what first_audio_ms measures."""
        if not isinstance(text, str) or not text.strip():
            return
        fired = []

        def started(*_args, **_kwargs):
            if not fired:
                fired.append(True)
                if on_start is not None:
                    try:
                        on_start()
                    except Exception:
                        pass

        self._idle.clear()
        try:
            if self.engine == "winrt":
                self._speak_winrt(text.strip(), started)
            elif self.engine == "piper":
                self._speak_piper(text.strip(), started)
            else:
                self._speak_pyttsx3(text.strip(), started)
        finally:
            started()  # engine never reported a start (e.g. instant stop): still report once
            self._idle.set()

    def wait_idle(self, timeout: float = 2.0) -> bool:
        """True once nothing is speaking (the engine has released the audio
        device). Called before a new capture starts."""
        return self._idle.wait(timeout)

    def _play(self, audio: np.ndarray, rate: int, started: Callable[[], None]) -> None:
        sd = self._sd()
        started()
        sd.play(audio, samplerate=rate)
        sd.wait()

    def _speak_winrt(self, text: str, started: Callable[[], None]) -> None:
        try:
            raw = self._winrt.synthesize(text)
        except Exception as e:
            # One bad synthesis must not silence ARK: say it with pyttsx3 instead.
            print(f"[assistant] WinRT synthesis failed ({type(e).__name__}: {e}); using pyttsx3 for this reply.")
            self._speak_pyttsx3(text, started)
            return
        audio, rate = _wav_to_array(raw)
        self._play(trim_silence(audio, rate), rate, started)

    def _new_engine(self):
        if self._engine_factory is not None:
            return self._engine_factory()
        import pyttsx3
        return pyttsx3.init()

    def _speak_pyttsx3(self, text: str, started: Callable[[], None]) -> None:
        engine = self._new_engine()
        with self._lock:
            self._current = engine
        try:
            try:
                engine.connect("started-utterance", started)
            except Exception:
                started()  # engine without callbacks: best effort, report at submit time
            engine.say(text)
            engine.runAndWait()
        finally:
            with self._lock:
                self._current = None
            try:
                engine.stop()
            except Exception:
                pass
            del engine  # drop the last strong ref so pyttsx3's weak cache can't hand it back

    def _speak_piper(self, text: str, started: Callable[[], None]) -> None:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            self._voice.synthesize_wav(text, wf)
        audio, rate = _wav_to_array(buf.getvalue())
        self._play(audio, rate, started)

    def stop(self) -> None:
        """Barge-in: cut off whatever is being spoken. Never raises."""
        try:
            if self.engine in ("winrt", "piper"):
                self._sd().stop()
            with self._lock:
                engine = self._current
            if engine is not None:
                engine.stop()
        except Exception:
            pass


def make_tts(cfg) -> TextToSpeech:
    """The assistant's TTS for this config: tts_engine / ARK_TTS_ENGINE
    (default winrt, pyttsx3 fallback) and tts_voice / ARK_TTS_VOICE."""
    return TextToSpeech(getattr(cfg, "piper_voice", ""), engine=getattr(cfg, "tts_engine", "winrt"),
                        voice=getattr(cfg, "tts_voice", ""), rate=getattr(cfg, "tts_rate", 1.15))
