# Real voice recordings for the wake-word comparison

Empty on purpose -- `eval/voice/run_wake_word_comparison.py` only ever uses
synthetic TTS clips until real recordings exist here. Drop `.wav` files
(mono, any sample rate -- resampled to 16kHz automatically) named:

```
<category>__<phrase with underscores for spaces>__<label>.wav
```

`category` is one of `positive_hey_ark`, `positive_hey_jarvis`, `confuser`,
or `ordinary`. For example:

```
positive_hey_ark__hey_ark__me_quiet_room.wav
confuser__hey_mark__me_quiet_room.wav
ordinary__what_time_is_it__me_noisy_room.wav
```

Re-run `python eval/voice/run_wake_word_comparison.py` afterward -- it picks
these up automatically alongside the synthetic clips and reports true/false
accept rates and latency across both.
