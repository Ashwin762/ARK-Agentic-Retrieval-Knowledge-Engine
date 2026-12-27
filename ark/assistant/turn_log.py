"""
logs/assistant.jsonl: one JSON line per voice turn and one per wake-word
detection. Only the whitelisted fields below are ever written, and only as
plain scalars -- audio arrays, bytes, or nested objects are rejected rather
than serialized. Wake events carry nothing but the timestamp and score.
"""

import json
import os
import threading
import time
from typing import Optional

LOGGED_FIELDS = (
    "trigger",
    "transcript",
    "route",
    "decision",
    "tool",
    "risk",
    "status",
    "latency_ms",
    "stt_ms",
    "runtime_ms",
    "tts_ms",
    "total_ms",
    "first_audio_ms",
    "notice",
    "error",
)

_SCALARS = (str, int, float, bool, type(None))


class TurnLogger:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()

    @staticmethod
    def _timestamp() -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%S%z")

    def _write(self, record: dict) -> None:
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    def log(self, **fields) -> Optional[dict]:
        record = {"event": "turn", "timestamp": self._timestamp()}
        for name in LOGGED_FIELDS:
            value = fields.get(name)
            if not isinstance(value, _SCALARS):
                raise TypeError(f"turn log field '{name}' must be a plain scalar, got {type(value).__name__}")
            record[name] = value
        self._write(record)
        return record

    def log_wake(self, score: float) -> dict:
        record = {"event": "wake", "timestamp": self._timestamp(), "score": round(float(score), 3)}
        self._write(record)
        return record
