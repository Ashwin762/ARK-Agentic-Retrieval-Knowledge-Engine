"""
Persists pipeline execution traces -- the same on_progress(stage, detail)
events already rendered live in ui/streamlit_app.py's st.status view --
so a run can be replayed later instead of being discarded the moment the
live view closes.

Same gitignored vector_store/ convention as retriever.py's pickled index,
memory_store.py's session/fact stores, and graph_store.py's persisted
graph: one JSON file per trace under vector_store/traces/<trace_id>.json,
capped at MAX_STORED_TRACES (oldest -- by creation time, not filename --
deleted first).
"""

import json
import os
import re
import time
import uuid
from datetime import datetime

TRACES_DIR = os.path.join("vector_store", "traces")
MAX_STORED_TRACES = 200

_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_-]")


def new_trace_id() -> str:
    """Same run-id shape as supervisor.py's _make_run_id: sorts chronologically, can't collide."""
    return f"trace_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"


def _safe_trace_id(trace_id: str) -> str:
    """Strips anything that isn't alnum/dash/underscore so trace_id can't escape TRACES_DIR."""
    cleaned = _SAFE_ID_RE.sub("", str(trace_id or "").strip())
    return cleaned or "trace"


def _trace_path(trace_id: str) -> str:
    return os.path.join(TRACES_DIR, f"{_safe_trace_id(trace_id)}.json")


def save_trace(trace_id: str, category: str, query: str, events: list, final_result: dict) -> None:
    """
    Persists a full trace: every on_progress stage + the final result.
    events without a real "detail" or already-dict shape are accepted
    as-is; final_result is normalized to a dict (some categories --
    general_chat, image_analysis -- return a plain string).
    Caps total stored traces at MAX_STORED_TRACES, deleting the oldest
    (by creation time) once the cap is exceeded.
    """
    os.makedirs(TRACES_DIR, exist_ok=True)

    safe_id = _safe_trace_id(trace_id)
    record = {
        "trace_id": safe_id,
        "category": category,
        "query": query,
        "created_at": time.time(),
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "events": events if isinstance(events, list) else [],
        "final_result": final_result if isinstance(final_result, dict) else {"answer": final_result},
    }

    with open(_trace_path(safe_id), "w", encoding="utf-8") as f:
        json.dump(record, f, indent=2, default=str)

    _enforce_cap()


def _enforce_cap() -> None:
    if not os.path.isdir(TRACES_DIR):
        return
    files = [os.path.join(TRACES_DIR, name) for name in os.listdir(TRACES_DIR) if name.endswith(".json")]
    if len(files) <= MAX_STORED_TRACES:
        return

    def _created_at(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f).get("created_at", 0)
        except (json.JSONDecodeError, OSError, ValueError):
            return 0

    files.sort(key=_created_at)
    for path in files[: len(files) - MAX_STORED_TRACES]:
        try:
            os.remove(path)
        except OSError:
            pass


def list_traces(limit: int = 50) -> list:
    """
    Returns trace summaries -- trace_id, timestamp, category, a short
    query preview, and confidence if the final result carried one --
    sorted newest first. Corrupt/unreadable trace files are skipped,
    not raised.
    """
    if not os.path.isdir(TRACES_DIR):
        return []

    entries = []
    for name in os.listdir(TRACES_DIR):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(TRACES_DIR, name), "r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError, ValueError):
            continue

        query = str(data.get("query", ""))
        final_result = data.get("final_result")
        confidence = final_result.get("confidence") if isinstance(final_result, dict) else None

        entries.append((
            data.get("created_at", 0),
            {
                "trace_id": data.get("trace_id", name[:-5]),
                "timestamp": data.get("timestamp", ""),
                "category": data.get("category", ""),
                "query_preview": query[:60] + "..." if len(query) > 60 else query,
                "confidence": confidence,
            },
        ))

    entries.sort(key=lambda pair: pair[0], reverse=True)
    return [summary for _, summary in entries[:limit]]


def load_trace(trace_id: str) -> dict:
    """Loads the full trace detail. Returns None if missing or corrupt -- never raises."""
    path = _trace_path(trace_id)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError, ValueError):
        return None
