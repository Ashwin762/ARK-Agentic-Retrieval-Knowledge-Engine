"""
One-time setup step: downloads openwakeword's model files (the hey_jarvis
keyword model plus its shared embedding/melspectrogram support models,
~8 MB total, confirmed by a real run before this module was written).

Deliberately kept OUT of app.voice_wake (the always-on wake-scoring
module, which must contain zero network-capable references) and out of
app.voice_client's always-on loop: this is an explicit, clearly-announced,
one-time action, run either manually --

    python -m app.voice_setup

-- or automatically-but-loudly by app.voice_client on first startup if the
models are missing (it prints/speaks a clear message before calling this,
exactly once -- see SETUP.md). Never a silent background download.
"""


def download_wake_models() -> None:
    """Downloads the model files openwakeword.utils fetches by name --
    confirmed live to pull embedding_model, melspectrogram, silero_vad,
    and the hey_jarvis keyword model (both .onnx and .tflite variants)."""
    from openwakeword.utils import download_models
    from app.voice_wake import WAKE_MODEL_NAME

    print(f"[voice_setup] Downloading wake-word model files for '{WAKE_MODEL_NAME}' (one-time, ~8 MB)...")
    download_models([WAKE_MODEL_NAME])
    print("[voice_setup] Done.")


if __name__ == "__main__":
    download_wake_models()
