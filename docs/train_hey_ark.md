# Training a custom "hey ARK" wake word

The assistant ships with openWakeWord's pretrained **"hey jarvis"** as a
placeholder. A custom model is a drop-in: train a model, copy the `.onnx`
file to the PC and point `ARK_WAKEWORD_MODEL` at it. You don't need any code
changes.

> This repo has not run training. Training needs Linux (Piper sample
> generation is Linux-only and untested on Windows, per openWakeWord) and
> ideally a GPU. Google Colab's free tier works.

## Option 1: the simple Colab notebook (about an hour, no setup)

openWakeWord's README links this notebook in its "Training New Models"
section:

<https://colab.research.google.com/drive/1q1oe2zOyZp7UsB3jJiQ1IFn8z5YfjwEb?usp=sharing>

1. Open it, choose **Runtime → Change runtime type → T4 GPU**.
2. Set the target phrase to `hey ark`. Try spellings that synthesize well,
   for example `hey ark` and `hey arc`, and listen to the sample clips the
   notebook plays.
3. Run all cells. The README says the whole flow takes under an hour. It
   also warns that models from this quick path can be less accurate in some
   environments.
4. Download the resulting `hey_ark.onnx`.

## Option 2: the full pipeline (better accuracy, more control)

Use `notebooks/automatic_model_training.ipynb` from
<https://github.com/dscripka/openWakeWord> on Colab or a Linux machine with a
GPU. It runs `openwakeword/train.py` in three stages driven by a YAML config
(template: `examples/custom_model.yml`):

```bash
python openwakeword/train.py --training_config hey_ark.yml --generate_clips  # Piper synthetic positives + adversarial negatives (~10 min on a T4)
python openwakeword/train.py --training_config hey_ark.yml --augment_clips   # room impulse responses + background noise
python openwakeword/train.py --training_config hey_ark.yml --train_model     # trains, then exports .onnx (and .tflite)
```

What the notebook downloads (sizes not stated there; expect several GB):

- `rhasspy/piper-sample-generator` and the `en_US-libritts_r-medium.pt`
  voice, for the synthetic "hey ark" clips.
- MIT environmental impulse responses, part of AudioSet and FMA, for
  augmentation.
- Precomputed negative features
  `openwakeword_features_ACAV100M_2000_hrs_16bit.npy` (~2,000 h) and
  `validation_set_features.npy` (~11 h, for the false-positive estimate).

Suggested config values to start from:

```yaml
target_phrase: ["hey ark"]
model_name: hey_ark
n_samples: 5000          # more synthetic positives -> better recall
steps: 20000
target_false_positives_per_hour: 0.2
```

`training/train_hey_ark_wakeword.py` in this repo writes a matching config
(`--write-config`) and prints the same commands.

## Drop it in

```powershell
mkdir models -Force
copy $HOME\Downloads\hey_ark.onnx models\hey_ark.onnx
$env:ARK_WAKEWORD_MODEL = "$PWD\models\hey_ark.onnx"   # or set "wakeword_model" in %USERPROFILE%\.ark\assistant.json
venv\Scripts\python.exe -m ark.assistant
```

The tray tooltip should read `wake word: 'hey ark'`. If the file is missing
or fails to load, the assistant says why in the console, turns the wake word
off, and falls back to the hotkey. It never silently uses another model.
On Windows only onnxruntime is installed, so use the `.onnx` export, not
`.tflite`. `models/` is git-ignored.

## Tune the threshold

openWakeWord's pretrained models are tuned for a 0.5 threshold. A custom
model needs testing in your own room:

- Too many false wakes: raise `wake_threshold` (for example 0.6–0.7) or
  `ARK_WAKE_THRESHOLD`.
- Missed wakes: lower it (0.35–0.45), or retrain with more `n_samples`.
- Each detection is logged to `logs/assistant.jsonl` as
  `{"event": "wake", "timestamp": ..., "score": ...}`. Say the phrase 20 times
  and watch the scores, then leave the mic idle for an hour and count false
  wakes.
