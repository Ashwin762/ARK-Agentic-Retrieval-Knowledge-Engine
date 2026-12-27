"""
One-time setup step: downloads model files for the voice interface.

Deliberately kept OUT of app.voice_wake / app.voice_wake_vosk (the
always-on wake-scoring modules, which must contain zero network-capable
references) and out of app.voice_client's always-on loop: this is an
explicit, clearly-announced, one-time action, run either manually --

    python -m app.voice_setup         # openwakeword's hey_jarvis model (~8 MB)
    python -m app.voice_setup --vosk  # Vosk's offline fallback spotter (~40 MB)

-- or automatically-but-loudly by app.voice_client on first startup if the
models are missing (it prints/speaks a clear message before calling this,
exactly once -- see SETUP.md). Never a silent background download.
"""

import os
import sys
import zipfile


def download_wake_models() -> None:
    """Downloads the model files openwakeword.utils fetches by name --
    confirmed live to pull embedding_model, melspectrogram, silero_vad,
    and the hey_jarvis keyword model (both .onnx and .tflite variants)."""
    from openwakeword.utils import download_models
    from app.voice_wake import WAKE_MODEL_NAME

    print(f"[voice_setup] Downloading wake-word model files for '{WAKE_MODEL_NAME}' (one-time, ~8 MB)...")
    download_models([WAKE_MODEL_NAME])
    print("[voice_setup] Done.")


def download_vosk_model() -> None:
    """
    Downloads Vosk's smallest English model (vosk-model-small-en-us-0.15,
    ~40 MB zipped) from Vosk's own public model host and unzips it under
    MODELS_DIR -- the same directory app.voice_wake_vosk.VOSK_MODEL_PATH
    expects. Only touches the network when run explicitly, never from
    inside app.voice_wake_vosk itself.
    """
    import requests

    from app.voice_wake import MODELS_DIR
    from app.voice_wake_vosk import VOSK_MODEL_DIR_NAME, VOSK_MODEL_PATH

    if os.path.isdir(VOSK_MODEL_PATH):
        print(f"[voice_setup] Vosk model already present at '{VOSK_MODEL_PATH}'.")
        return

    os.makedirs(MODELS_DIR, exist_ok=True)
    url = f"https://alphacephei.com/vosk/models/{VOSK_MODEL_DIR_NAME}.zip"
    zip_path = os.path.join(MODELS_DIR, f"{VOSK_MODEL_DIR_NAME}.zip")

    print(f"[voice_setup] Downloading Vosk model from '{url}' (one-time, ~40 MB)...")
    response = requests.get(url, stream=True, timeout=60)
    response.raise_for_status()
    with open(zip_path, "wb") as f:
        for chunk in response.iter_content(chunk_size=1 << 20):
            f.write(chunk)

    print(f"[voice_setup] Extracting to '{MODELS_DIR}'...")
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(MODELS_DIR)
    os.remove(zip_path)
    print("[voice_setup] Done.")


if __name__ == "__main__":
    if "--vosk" in sys.argv:
        download_vosk_model()
    else:
        download_wake_models()
