# TTS replacement study (P1.5)

**Result:** Windows WinRT `SpeechSynthesizer` is the new default
(`ARK_TTS_ENGINE=winrt`), with pyttsx3 as the fallback. Kokoro-82M sounds
best but isn't adopted: it's slow on CPU and its text-to-phoneme dependencies
are GPL-3.0. **Piper is not supported for distribution** (GPL-3.0-or-later).

Measured on the dev laptop (i9-13900H, Windows 11, Balanced plan), each
engine in its own fresh process, warm engine, same three sentences.
Samples are in [`tts_samples/`](tts_samples/) (`<engine>_1..3.wav`).

## Results

First audio = time from "speak" to the first sample being ready to play.
CPU is process CPU time per sentence, summed over all cores.

| | pyttsx3 (current) | WinRT SpeechSynthesizer | Kokoro-82M, int8 | Kokoro-82M, fp32 |
|---|---|---|---|---|
| First audio, short prompt (9 words) | 328 ms* | 36 ms | 4020 ms | 875 ms |
| First audio, 6 words | 24 ms | 6 ms | 2519 ms | 579 ms |
| First audio, 13 words | 24 ms | 19 ms | 6589 ms | 1332 ms |
| CPU per sentence | 78–250 ms | 0–16 ms | 35–92 s | 8–18 s |
| RAM added | +26 MB | +33 MB | +346 MB | +533 MB |
| Engine start | per reply (can't stay warm, see below) | 0.07–0.28 s once | 6.8 s once | 2.2 s once |
| Voices | Windows SAPI (David, Zira) | the same Windows voices (David, Zira, Mark) | neural (`af_heart`) | neural |
| Quality (my notes; please listen) | robotic, 22 kHz | same voices as pyttsx3, 16 kHz | clearly most natural, 24 kHz | same as int8 |
| Download | none | none | 88 MB model + 27 MB voices | 310 MB model + 27 MB voices |
| Offline | yes | yes | yes (after download) | yes (after download) |
| Licence | pyttsx3 MPL-2.0; voices ship with Windows | pywinrt bindings MIT; engine and voices ship with Windows | model Apache-2.0, `kokoro-onnx` MIT, **but `phonemizer-fork` and `espeakng-loader` (eSpeak NG) are GPL-3.0** | same |

\* First call in the process, which includes engine creation.

**Silence padding** (from the samples): WinRT adds about 0.12 s before and
0.8 s after every utterance; pyttsx3 about 0.1 s and 0.65 s; Kokoro about
0.04 s and 0.1 s. WinRT also speaks more slowly by default: 3.8 s against
3.0 s for pyttsx3 on the same sentence, padding excluded.

## Why WinRT

- **Fastest by far:** a whole sentence is ready in 4–36 ms, so first audio
  is effectively immediate.
- **No per-reply startup:** one synthesizer stays warm for the session.
  pyttsx3 can't do this, because a cached pyttsx3 2.99 engine on Windows only
  speaks once (found in M12).
- **Almost no CPU:** it doesn't compete with speech-to-text on a laptop.
  Kokoro's 8–18 s of CPU per sentence would slow STT noticeably.
- **Clean licence, nothing to download, fully offline.**

The trade-off is voice quality: WinRT uses the same Windows voices as
pyttsx3, so it doesn't sound better. Kokoro is the quality option if that
becomes the priority, but only once its phonemizer can be replaced with a
non-GPL one, and probably only with a GPU or a much smaller model.

## What ARK does now

- `ARK_TTS_ENGINE=winrt` (default). If WinRT can't start, or a single
  synthesis fails, ARK speaks with pyttsx3 instead. It is never silent.
- Leading and trailing silence is trimmed, keeping 40 ms at each end.
- `ARK_TTS_RATE` (default 1.15) sets the speaking rate. 1.15 roughly matches
  pyttsx3's pace.
- `ARK_TTS_VOICE` picks a voice by part of its name, e.g. `Zira`.
- `ARK_TTS_ENGINE=pyttsx3` keeps the old behaviour.
- `ARK_TTS_ENGINE=piper` still works for local experiments, but piper-tts is
  GPL-3.0-or-later and is **not supported for distribution** with ARK.

Live in the assistant after the change: first audio 3–7 ms. Whole replies
are shorter too: "Okay, cancelled." takes 1.3 s, down from 2.4 s before
trimming and from 2.2 s with pyttsx3.
