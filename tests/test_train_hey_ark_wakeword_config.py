"""
Deterministic tests of training/train_hey_ark_wakeword.py's config-writing
logic only -- never exercises real training (that module's own docstring
explains, honestly, why real training cannot run in this repo/environment).
"""

import os
import sys

import yaml

TRAINING_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "training")
sys.path.insert(0, TRAINING_DIR)

import train_hey_ark_wakeword as trainer  # noqa: E402


def test_build_training_config_has_real_openwakeword_train_keys():
    """Every key here must match what venv/Lib/site-packages/openwakeword/
    train.py's CLI actually reads -- if this list goes stale, the config
    this script writes would silently fail against a real training run."""
    config = trainer.build_training_config("/piper", "/rir", "/background", "/out")
    required_keys = {
        "model_name", "target_phrase", "custom_negative_phrases", "output_dir",
        "piper_sample_generator_path", "rir_paths", "background_paths",
        "background_paths_duplication_rate", "n_samples", "n_samples_val",
        "tts_batch_size", "augmentation_rounds", "augmentation_batch_size",
        "model_type", "layer_size", "batch_n_per_class",
        "false_positive_validation_data_path", "steps", "max_negative_weight",
        "target_false_positives_per_hour",
    }
    assert required_keys.issubset(config.keys())


def test_build_training_config_targets_hey_ark():
    config = trainer.build_training_config("/piper", "/rir", "/background", "/out")
    assert config["model_name"] == "hey_ark"
    assert config["target_phrase"] == ["hey ark"]


def test_custom_negative_phrases_include_the_requested_confusers():
    config = trainer.build_training_config("/piper", "/rir", "/background", "/out")
    for confuser in ["hey mark", "hey park", "hey art", "okay"]:
        assert confuser in config["custom_negative_phrases"]


def test_write_training_config_produces_loadable_yaml(tmp_path):
    dest = tmp_path / "training_config.yml"
    result_path = trainer.write_training_config("/piper", "/rir", "/background", str(tmp_path / "out"), str(dest))
    assert result_path == str(dest)
    with open(dest, "r", encoding="utf-8") as f:
        loaded = yaml.safe_load(f)
    assert loaded["model_name"] == "hey_ark"


def test_main_without_write_config_never_writes_a_file(tmp_path, monkeypatch, capsys):
    """Running the script with no flags must never fabricate a config or
    a model -- just print help/guidance."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["train_hey_ark_wakeword.py"])
    trainer.main()
    out = capsys.readouterr().out
    assert "never trains a model" in out
    assert not (tmp_path / "training_config.yml").exists()
