"""
Minimal persistent memory layer, additive on top of the existing
session-scoped st.session_state.chat_history in ui/streamlit_app.py.

Two independent stores, both under the existing gitignored vector_store/
convention (same as analytics.py's vector_store/analytics.json):

  Session history  - vector_store/sessions/<session_id>.json
                      A straight dump of the chat_history list (the same
                      {"role", "content", "category"} shape used
                      everywhere else), so it survives an app restart.
  Semantic facts   - vector_store/semantic_facts.json
                      A small, append-only, deduplicated list of short
                      durable facts pulled out of conversation turns by
                      one FAST-tier LLM call per turn (extract_semantic_facts).
                      Most turns yield nothing -- this is not a transcript,
                      just a handful of things worth remembering long-term.

Does not touch orchestrator.py's routing logic, doc_mode.py's retrieval
pipeline, or model_gateway.py's tiering -- it only registers one new
task_type ("fact_extraction") in model_gateway's existing routing table
and reuses get_llm(task_type) exactly like every other wired call site.
"""

import json
import os
import re

from langchain_core.messages import HumanMessage

from app.model_gateway import get_llm

SESSION_DIR = os.path.join("vector_store", "sessions")
SEMANTIC_FACTS_FILE = os.path.join("vector_store", "semantic_facts.json")

HISTORY_CAP = 200  # ~100 turns (each turn = one user + one assistant message)
SEMANTIC_FACTS_CAP = 50
FACT_EXTRACTION_MAX = 3

_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_-]")


def _safe_session_id(session_id: str) -> str:
    """Strips anything that isn't alnum/dash/underscore so session_id can't escape SESSION_DIR."""
    cleaned = _SAFE_ID_RE.sub("", str(session_id or "").strip())
    return cleaned or "default"


# ── Session history ──────────────────────────────────────────────────

def save_session_history(history: list, session_id: str = "default") -> None:
    """Persists chat_history (capped to the last HISTORY_CAP messages) to disk."""
    trimmed = history[-HISTORY_CAP:] if isinstance(history, list) else []
    os.makedirs(SESSION_DIR, exist_ok=True)
    path = os.path.join(SESSION_DIR, f"{_safe_session_id(session_id)}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(trimmed, f, indent=2)


def load_session_history(session_id: str = "default") -> list:
    """Loads a previously-saved chat_history. Returns [] if missing or corrupt -- never raises."""
    path = os.path.join(SESSION_DIR, f"{_safe_session_id(session_id)}.json")
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError, ValueError):
        return []


# ── Semantic facts ───────────────────────────────────────────────────

def extract_semantic_facts(conversation_turn: dict) -> list:
    """
    One FAST-tier LLM call that looks at a single {"user": ..., "assistant": ...}
    exchange and extracts 0-3 short, durable facts worth remembering long
    term (stated preferences, ongoing projects, recurring context).

    Most exchanges yield nothing -- this is intentional, not a bug. Never
    raises: returns [] on empty input or any parse/call failure.
    """
    if not isinstance(conversation_turn, dict):
        return []
    user_text = str(conversation_turn.get("user", "")).strip()
    assistant_text = str(conversation_turn.get("assistant", "")).strip()
    if not user_text and not assistant_text:
        return []

    prompt = f"""Look at this single exchange between a user and an assistant.
Extract at most 3 short, durable facts worth remembering long-term about
the user or their ongoing work -- e.g. stated preferences, ongoing
projects, or recurring context that would still be useful weeks from now.

Most exchanges contain nothing durable. Routine questions, one-off
factual answers, and small talk should yield an EMPTY list. Only extract
something if it is genuinely worth remembering beyond this conversation.

User: {user_text}
Assistant: {assistant_text}

Respond with ONLY valid JSON, no other text, in exactly this format:
{{"facts": ["short fact 1", "short fact 2"]}}
If nothing is durable, respond with {{"facts": []}}."""

    try:
        response = get_llm("fact_extraction", text_length=len(user_text) + len(assistant_text)).invoke(
            [HumanMessage(content=prompt)])
        raw = response.content.strip()
        if raw.startswith("```"):
            raw = raw.strip("`")
            if raw.lower().startswith("json"):
                raw = raw[4:]
        parsed = json.loads(raw)
        facts = parsed.get("facts", [])
        if not isinstance(facts, list):
            return []
        clean_facts = [str(f).strip() for f in facts if str(f).strip()]
        return clean_facts[:FACT_EXTRACTION_MAX]
    except Exception as e:
        print(f"[memory_store] Failed to extract semantic facts, skipping: {e}")
        return []


def load_semantic_facts() -> list:
    """Returns the stored semantic facts list. Returns [] if missing or corrupt -- never raises."""
    if not os.path.exists(SEMANTIC_FACTS_FILE):
        return []
    try:
        with open(SEMANTIC_FACTS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError, ValueError):
        return []


def save_semantic_facts(facts: list) -> None:
    """
    Appends new facts to the existing store, skipping case-insensitive
    duplicates, then caps the result at SEMANTIC_FACTS_CAP (oldest
    dropped first). No-op if facts is empty.
    """
    if not facts:
        return

    existing = load_semantic_facts()
    seen_lower = {f.strip().lower() for f in existing if isinstance(f, str)}

    for fact in facts:
        if not isinstance(fact, str):
            continue
        clean = fact.strip()
        if not clean or clean.lower() in seen_lower:
            continue
        existing.append(clean)
        seen_lower.add(clean.lower())

    existing = existing[-SEMANTIC_FACTS_CAP:]

    os.makedirs(os.path.dirname(SEMANTIC_FACTS_FILE), exist_ok=True)
    with open(SEMANTIC_FACTS_FILE, "w", encoding="utf-8") as f:
        json.dump(existing, f, indent=2)


def clear_semantic_facts() -> None:
    """Wipes the semantic facts store -- separate from clearing visible chat history."""
    os.makedirs(os.path.dirname(SEMANTIC_FACTS_FILE), exist_ok=True)
    with open(SEMANTIC_FACTS_FILE, "w", encoding="utf-8") as f:
        json.dump([], f, indent=2)
