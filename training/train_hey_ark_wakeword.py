"""
Reproducible steps to train a REAL, custom "hey ark" openWakeWord model --
written honestly: this script CANNOT complete training on this machine,
and running it here will not fake a result. It only (a) writes a correct
openwakeword.train training-config YAML and (b) prints the exact commands
to run elsewhere. The output .onnx file is never fabricated by this repo.

WHY THIS CAN'T RUN HERE (checked directly, not assumed):
  - openwakeword.train imports torch (present), but ALSO torchinfo and
    torchmetrics, neither of which is installed in this project's venv.
    `import openwakeword.train` raises ModuleNotFoundError: torchinfo.
  - Even with those installed, real training additionally needs:
      * piper-sample-generator (a separate repo/tool) to synthesize
        thousands of TTS variants of "hey ark" as positive examples.
      * GB-scale negative/background audio (e.g. a slice of MIT's room
        impulse response + noise corpus, or similar) and room-impulse-
        response files for augmentation realism.
    None of that is present in, or appropriate to fetch into, this repo.
  - This is realistically a Linux-or-Colab task with a GPU. openWakeWord's
    own project (GitHub: dscripka/openWakeWord) documents and automates
    this exact flow in a Google Colab notebook linked from that repo's
    README, under its "Training New Models" section -- open the repo
    directly for that link; this script deliberately does not guess or
    hardcode a Colab URL it cannot verify.

WHAT THIS SCRIPT DOES DO, for real, right now:
  - write_training_config() writes a training_config.yml with the REAL
    key names and shapes openwakeword.train actually reads (confirmed by
    reading venv/Lib/site-packages/openwakeword/train.py directly, not
    from memory/docs) -- so the only missing piece once you're on
    Linux/Colab is `pip install torchinfo torchmetrics` and the piper /
    RIR / background assets the config points at.
  - print_next_steps() prints the exact commands to run there.

EXACT STEPS TO TRAIN FOR REAL AND DROP THE MODEL IN:
  1. Open a machine with a GPU (Colab's free tier works) and Python.
  2. `git clone https://github.com/dscripka/openWakeWord` and follow its
     README to find the official training Colab notebook link (do not
     guess the URL -- open the repo and follow the link it gives you),
     OR install locally:
       pip install openwakeword torch torchinfo torchmetrics speechbrain
       git clone https://github.com/rhasspy/piper-sample-generator
       # + download a piper TTS voice model per that repo's own README
       # + download RIR + background-noise datasets per openWakeWord's
       #   own training docs (these are the two large, separate asset
       #   downloads this script will not fetch on your behalf)
  3. From this repo, run (on the Linux/Colab machine, with this repo's
     `training/` directory copied over):
       python training/train_hey_ark_wakeword.py --write-config \
           --piper-path /path/to/piper-sample-generator \
           --rir-path /path/to/rir_dataset \
           --background-path /path/to/background_audio \
           --output-dir /path/to/output
     This writes training_config.yml next to this script (or at
     --output-dir if given).
  4. Generate + augment the synthetic clips, then train, exactly per
     openwakeword.train's own CLI (three separate flags, can be run as
     one command or staged):
       python -m openwakeword.train --training_config training_config.yml --generate_clips
       python -m openwakeword.train --training_config training_config.yml --augment_clips
       python -m openwakeword.train --training_config training_config.yml --train_model
  5. That produces <output_dir>/hey_ark/hey_ark.onnx (and a .tflite
     sibling, unused here). Copy ONLY the .onnx file into this repo at:
       models/hey_ark.onnx
  6. Back on this machine, set ARK_WAKE_WORD_MODEL=hey_ark (see
     app/voice_config.py) and restart app.voice_client -- it will detect
     the file and use it automatically; if the file is ever missing, it
     falls back to the pretrained "hey_jarvis" phrase with a printed
     message, never a silent substitution or a crash.

This script's own CLI below never trains anything -- it only ever writes
the config file and prints these steps, so it is honest to run on THIS
machine too (it will just tell you, correctly, that training must happen
elsewhere).
"""

import argparse
import os

MODELS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models")

# The exact phrase this custom model is trained to detect.
TARGET_PHRASE = ["hey ark"]

# Confuser phrases the user explicitly asked to be measured against
# (eval/voice/ false-accept comparison) -- fed here too as adversarial
# negative examples during training itself, since openwakeword.train's
# generate_adversarial_texts() only derives negatives FROM target_phrase
# (near-miss pronunciations), not from phrases a human already suspects
# are confusable.
CUSTOM_NEGATIVE_PHRASES = [
    "hey mark", "hey park", "hey art", "hey are k", "a ark", "okay",
]


def build_training_config(piper_path: str, rir_path: str, background_path: str, output_dir: str) -> dict:
    """
    Returns the REAL config dict openwakeword.train's CLI reads (key
    names/shapes confirmed against venv/Lib/site-packages/openwakeword/
    train.py's own `config["..."]` reads, not reconstructed from memory).
    Numeric defaults below are openWakeWord's own documented starting
    points for a single-phrase model -- a human doing the real training
    run on Linux/Colab should feel free to tune n_samples/steps upward if
    the resulting true-accept rate (see eval/voice/) isn't high enough.
    """
    return {
        "model_name": "hey_ark",
        "target_phrase": TARGET_PHRASE,
        "custom_negative_phrases": CUSTOM_NEGATIVE_PHRASES,
        "output_dir": output_dir,
        "piper_sample_generator_path": piper_path,
        "rir_paths": [rir_path],
        "background_paths": [background_path],
        "background_paths_duplication_rate": [1],
        "n_samples": 20000,
        "n_samples_val": 2000,
        "tts_batch_size": 50,
        "augmentation_rounds": 1,
        "augmentation_batch_size": 16,
        "model_type": "dnn",
        "layer_size": 32,
        "batch_n_per_class": {"positive": 200, "adversarial_negative": 200},
        # Per openWakeWord's own docs: a small held-out set of real-world
        # negative audio (NOT containing the wake phrase), pre-computed to
        # openwakeword features, used to estimate false-positives/hour
        # during training. Must be supplied by whoever runs the real
        # training job -- this repo has no such recording to ship.
        "false_positive_validation_data_path": os.path.join(output_dir, "fp_validation_features.npy"),
        "steps": 50000,
        "max_negative_weight": 1500,
        "target_false_positives_per_hour": 0.2,
    }


def write_training_config(piper_path: str, rir_path: str, background_path: str, output_dir: str, dest: str) -> str:
    import yaml

    config = build_training_config(piper_path, rir_path, background_path, output_dir)
    with open(dest, "w", encoding="utf-8") as f:
        yaml.dump(config, f, default_flow_style=False, sort_keys=False)
    return dest


def print_next_steps(config_path: str) -> None:
    print(
        f"[train_hey_ark_wakeword] Wrote '{config_path}'.\n"
        f"This machine cannot run the actual training (see this script's module\n"
        f"docstring for exactly why). On a Linux/Colab machine with torch,\n"
        f"torchinfo, torchmetrics, piper-sample-generator, and the RIR/background\n"
        f"datasets installed, run:\n\n"
        f"  python -m openwakeword.train --training_config {config_path} --generate_clips\n"
        f"  python -m openwakeword.train --training_config {config_path} --augment_clips\n"
        f"  python -m openwakeword.train --training_config {config_path} --train_model\n\n"
        f"Then copy the resulting hey_ark.onnx into this repo at models/hey_ark.onnx\n"
        f"and set ARK_WAKE_WORD_MODEL=hey_ark."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-config", action="store_true", help="Write training_config.yml and print next steps")
    parser.add_argument("--piper-path", default="/path/to/piper-sample-generator")
    parser.add_argument("--rir-path", default="/path/to/rir_dataset")
    parser.add_argument("--background-path", default="/path/to/background_audio")
    parser.add_argument("--output-dir", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "output"))
    parser.add_argument("--dest", default=None, help="Where to write the config YAML (default: alongside this script)")
    args = parser.parse_args()

    if not args.write_config:
        parser.print_help()
        print(
            "\nThis script never trains a model on its own. Pass --write-config to\n"
            "generate training_config.yml and print the real commands to run on a\n"
            "Linux/Colab machine with the training dependencies installed."
        )
        return

    dest = args.dest or os.path.join(os.path.dirname(os.path.abspath(__file__)), "training_config.yml")
    config_path = write_training_config(args.piper_path, args.rir_path, args.background_path, args.output_dir, dest)
    print_next_steps(config_path)


if __name__ == "__main__":
    main()
