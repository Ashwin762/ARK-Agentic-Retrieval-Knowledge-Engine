"""
ARK-owned local notes/to-do store -- Phase 2 "daily skills" (see
docs/SIRI_ROADMAP.md). A single flat JSON file under the existing
gitignored vector_store/ convention (same as app.memory_store's
vector_store/semantic_facts.json), never a host filesystem write and
never an arbitrary path: the only path this module ever touches is
NOTES_PATH below, fixed at import time, not derived from any argument.

Each note: {"id": str, "text": str, "done": bool, "created_at": str}.
id is a short random token generated here, never supplied by a caller --
delete_note()/complete_note() only ever act on an id that already
exists in this store, so there is no way to reach, let alone mutate,
anything outside this one file.
"""

import json
import os
import secrets
from datetime import datetime, timezone

NOTES_PATH = os.path.join("vector_store", "notes.json")

MAX_TEXT_LENGTH = 500
MAX_NOTES = 500  # a hard ceiling so a runaway loop of add_note() calls can't grow this file unboundedly


def _load() -> list:
    if not os.path.exists(NOTES_PATH):
        return []
    try:
        with open(NOTES_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError, ValueError):
        return []


def _save(notes: list) -> None:
    os.makedirs(os.path.dirname(NOTES_PATH), exist_ok=True)
    with open(NOTES_PATH, "w", encoding="utf-8") as f:
        json.dump(notes, f, indent=2)


def add_note(text: str) -> dict:
    """
    Creates one new note/to-do. Raises ValueError on invalid input --
    the caller (the tool handler) turns that into an ordinary tool
    error, not a hard denial; nothing here makes an authorization
    decision.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text is required and must be a non-empty string.")
    text = text.strip()
    if len(text) > MAX_TEXT_LENGTH:
        raise ValueError(f"text is too long ({len(text)} chars, max {MAX_TEXT_LENGTH}).")

    notes = _load()
    if len(notes) >= MAX_NOTES:
        raise ValueError(f"Already at the {MAX_NOTES}-note limit -- complete or delete an existing note first.")

    note = {
        "id": secrets.token_hex(6),
        "text": text,
        "done": False,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    notes.append(note)
    _save(notes)
    return note


def list_notes(include_done: bool = True) -> list:
    """Returns every stored note, newest first. include_done=False hides completed items."""
    notes = _load()
    if not include_done:
        notes = [n for n in notes if not n.get("done")]
    return list(reversed(notes))


def complete_note(note_id: str) -> bool:
    """Marks one note done=True. Returns False (not an error) if note_id doesn't exist."""
    notes = _load()
    for note in notes:
        if note.get("id") == note_id:
            note["done"] = True
            _save(notes)
            return True
    return False


def delete_note(note_id: str) -> bool:
    """Removes one note by id. Returns False (not an error) if note_id doesn't exist."""
    notes = _load()
    remaining = [n for n in notes if n.get("id") != note_id]
    if len(remaining) == len(notes):
        return False
    _save(remaining)
    return True
