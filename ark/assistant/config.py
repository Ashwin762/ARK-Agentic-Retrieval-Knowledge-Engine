"""
Assistant settings: defaults, overlaid by the JSON config file (opened by
the tray's "Settings" item), overlaid by environment variables.

The config file never holds secrets. ARK_AGENT_TOKEN is read from the
environment only, is never written to the file, and is never logged.
"""

import json
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Optional

STT_PROVIDERS = ("local", "groq")


def default_config_path() -> Path:
    override = os.getenv("ARK_ASSISTANT_CONFIG")
    if override:
        return Path(override)
    return Path.home() / ".ark" / "assistant.json"


@dataclass
class AssistantConfig:
    hotkey: str = "ctrl+alt+space"
    backend_url: str = "http://127.0.0.1:8000"
    stt_provider: str = "local"
    stt_model: str = "base.en"
    stt_compute_type: str = "int8"
    stt_device: str = "cpu"
    piper_voice: str = ""
    # winrt (default, kept warm) | pyttsx3 (fallback) | piper (GPL-3.0: local use only)
    tts_engine: str = "winrt"
    tts_voice: str = ""
    tts_rate: float = 1.15
    max_record_seconds: float = 15.0
    log_path: str = os.path.join("logs", "assistant.jsonl")
    overlay_hide_seconds: float = 10.0
    # Wake word (M12). Pretrained openWakeWord name or a path to a custom
    # .onnx/.tflite model (e.g. a trained "hey ARK"). Starts ON only if the
    # model actually loads; otherwise the hotkey is the only trigger.
    wake_word_enabled: bool = True
    wakeword_model: str = "hey_jarvis"
    wake_threshold: float = 0.5
    wake_max_record_seconds: float = 8.0
    wake_silence_seconds: float = 0.8
    # Prints a one-line per-turn timing summary to the console.
    debug: bool = False


# Environment variable -> config field. Env always wins over the file.
_ENV_OVERRIDES = {
    "ARK_ASSISTANT_HOTKEY": "hotkey",
    "ARK_BACKEND_URL": "backend_url",
    "ARK_STT_PROVIDER": "stt_provider",
    "ARK_STT_MODEL": "stt_model",
    "ARK_STT_COMPUTE_TYPE": "stt_compute_type",
    "ARK_STT_DEVICE": "stt_device",
    "ARK_PIPER_VOICE": "piper_voice",
    "ARK_TTS_ENGINE": "tts_engine",
    "ARK_TTS_VOICE": "tts_voice",
    "ARK_TTS_RATE": "tts_rate",
    "ARK_WAKEWORD_MODEL": "wakeword_model",
    "ARK_WAKEWORD_ENABLED": "wake_word_enabled",
    "ARK_WAKE_THRESHOLD": "wake_threshold",
    "ARK_ASSISTANT_DEBUG": "debug",
}

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", ""}


def _coerce(field_name: str, raw):
    default = getattr(AssistantConfig, field_name)
    if isinstance(default, bool):
        if isinstance(raw, bool):
            return raw
        text = str(raw).strip().lower()
        if text in _TRUE:
            return True
        if text in _FALSE:
            return False
        raise ValueError(f"'{field_name}' must be true or false, got '{raw}'.")
    if isinstance(default, float):
        return float(raw)
    return str(raw).strip()


def load_config(path: Optional[Path] = None) -> AssistantConfig:
    path = path or default_config_path()
    values = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise ValueError(f"Could not read assistant config at {path}: {e}") from e
        known = {f.name for f in fields(AssistantConfig)}
        values.update({k: _coerce(k, v) for k, v in data.items() if k in known})

    for env_name, field_name in _ENV_OVERRIDES.items():
        raw = os.getenv(env_name)
        if raw is not None and raw.strip():
            values[field_name] = _coerce(field_name, raw)

    cfg = AssistantConfig(**values)
    cfg.stt_provider = cfg.stt_provider.lower()
    if cfg.stt_provider not in STT_PROVIDERS:
        raise ValueError(f"stt_provider must be one of {STT_PROVIDERS}, got '{cfg.stt_provider}'.")
    cfg.tts_engine = cfg.tts_engine.lower()
    if cfg.tts_engine not in ("winrt", "pyttsx3", "piper"):
        raise ValueError(f"tts_engine must be winrt, pyttsx3 or piper, got '{cfg.tts_engine}'.")
    if not 0.0 < cfg.wake_threshold < 1.0:
        raise ValueError(f"wake_threshold must be between 0 and 1, got {cfg.wake_threshold}.")
    if not 0.0 < cfg.wake_max_record_seconds <= 15.0:
        raise ValueError(f"wake_max_record_seconds must be in (0, 15], got {cfg.wake_max_record_seconds}.")
    return cfg


def ensure_config_file(path: Optional[Path] = None) -> Path:
    """Writes the defaults to the config file if it doesn't exist yet, so
    the tray's Settings item always has something to open."""
    path = path or default_config_path()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(AssistantConfig()), indent=2), encoding="utf-8")
    return path


def agent_token() -> Optional[str]:
    token = os.getenv("ARK_AGENT_TOKEN", "").strip()
    return token or None
