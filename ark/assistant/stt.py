"""
Speech-to-text. Default is local faster-whisper (audio never leaves the
machine); ARK_STT_PROVIDER=groq opts into Groq Whisper via the existing
app.audio_mode.transcribe_audio.

transcribe() takes 16 kHz mono int16 audio and returns
{"success": True, "text": str} or {"success": False, "error": str}. It
never raises.
"""

import os
import tempfile
import threading

import numpy as np

from app import voice_capture

MIN_AUDIO_SECONDS = 0.3


class SpeechToText:
    def __init__(self, provider: str = "local", model: str = "base.en", compute_type: str = "int8", device: str = "cpu"):
        self.provider = provider
        self.model_name = model
        self.compute_type = compute_type
        self.device = device
        self._model = None
        self._load_lock = threading.Lock()

    def _get_model(self):
        with self._load_lock:
            if self._model is None:
                from faster_whisper import WhisperModel
                print(f"[assistant] Loading faster-whisper '{self.model_name}' ({self.device}, {self.compute_type}); "
                      f"downloads once if it isn't cached yet.")
                try:
                    # Cached model: load offline. Without this faster-whisper asks
                    # the Hugging Face Hub on every start (a network call, and a
                    # crash if the connection drops mid-request).
                    self._model = WhisperModel(self.model_name, device=self.device,
                                               compute_type=self.compute_type, local_files_only=True)
                except Exception:
                    self._model = WhisperModel(self.model_name, device=self.device, compute_type=self.compute_type)
            return self._model

    def warm_up(self) -> None:
        """Loads the model and runs one silent decode so the first real turn
        doesn't pay for CTranslate2's lazy initialisation. VAD is off here on
        purpose: with it on, silence is filtered out and the decoder never runs."""
        if self.provider != "local":
            return
        model = self._get_model()
        silence = np.zeros(voice_capture.SAMPLE_RATE, dtype=np.float32)
        language = "en" if self.model_name.endswith(".en") else None
        segments, _ = model.transcribe(silence, language=language, beam_size=1, vad_filter=False)
        list(segments)  # the generator is lazy; consuming it is what runs the decoder

    def transcribe(self, audio: np.ndarray) -> dict:
        if audio is None or len(audio) < MIN_AUDIO_SECONDS * voice_capture.SAMPLE_RATE:
            return {"success": False, "error": "Recording was too short."}
        try:
            if self.provider == "groq":
                return self._transcribe_groq(audio)
            return self._transcribe_local(audio)
        except Exception as e:
            return {"success": False, "error": f"{type(e).__name__}: {e}"}

    def _transcribe_local(self, audio: np.ndarray) -> dict:
        samples = audio.astype(np.float32) / 32768.0
        language = "en" if self.model_name.endswith(".en") else None
        segments, _ = self._get_model().transcribe(samples, language=language, beam_size=1, vad_filter=True)
        text = " ".join(s.text.strip() for s in segments).strip()
        return {"success": True, "text": text}

    def _transcribe_groq(self, audio: np.ndarray) -> dict:
        from app.audio_mode import transcribe_audio

        fd, path = tempfile.mkstemp(suffix=".wav", prefix="ark_assistant_")
        os.close(fd)
        try:
            voice_capture.save_wav(audio, path)
            result = transcribe_audio(path)
        finally:
            try:
                os.remove(path)
            except OSError:
                pass
        if not result.get("success"):
            return {"success": False, "error": result.get("error", "Transcription failed.")}
        return {"success": True, "text": result.get("text", "")}
