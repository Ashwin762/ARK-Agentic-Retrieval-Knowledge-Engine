"""
Shared, resumable daily token-budget tracker for all remaining with-LLM
research work (see eval/run_budgeted_remaining.py). The real binding
constraint discovered this session is Groq's per-model DAILY token cap
(measured ~200,000 tokens/day for the STRONG tier, openai/gpt-oss-120b)
-- NOT the per-minute throttle. This module tracks real tokens spent
today from the real API responses and persists progress after every
single call, so a crash or a real 429 never loses the count.

Token source: langchain-groq 1.1.2's ChatGroq sets AIMessage.
usage_metadata['total_tokens'] on every real response (confirmed by
reading venv/Lib/site-packages/langchain_groq/chat_models.py --
_create_usage_metadata() is called from both the sync and streaming
code paths). This module hooks ChatGroq.invoke exactly once per
process, so EVERY real Groq call made through app.model_gateway.get_llm()
or any other ChatGroq instance (e.g. the judge cross-check's second
judge, instantiated directly) is counted automatically -- callers never
pass token counts by hand, and nothing in app/ needs to change.

Deliberately does NOT hook Ollama's chat model -- the local model has no
quota to track.
"""

import json
import os
import threading
from datetime import date

EVAL_DIR = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.path.join(EVAL_DIR, "results")
BUDGET_PATH = os.path.join(RESULTS_DIR, "token_budget.json")

# Intentionally below Groq's real ~200,000/day cap for the STRONG model --
# a soft ceiling checked BEFORE starting a new work item, not a hard cap
# enforced mid-call (a question's LLM calls are not interruptible once
# started, so real usage can overshoot this by up to one item's true
# cost -- observed up to ~8,500 tokens for a full_system question with a
# reflection retry).
DAILY_LIMIT = 180_000

_lock = threading.Lock()
_hook_installed = False


def _today() -> str:
    return date.today().isoformat()


def _load() -> dict:
    if not os.path.exists(BUDGET_PATH):
        return {"date": _today(), "tokens_used": 0, "calls": 0}
    with open(BUDGET_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    if data.get("date") != _today():
        return {"date": _today(), "tokens_used": 0, "calls": 0}
    return data


def _save(data: dict) -> None:
    os.makedirs(RESULTS_DIR, exist_ok=True)
    tmp_path = BUDGET_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp_path, BUDGET_PATH)


def record_usage(total_tokens) -> None:
    """Adds a real, measured token count to today's running total.
    Thread-safe and persisted immediately -- never buffered in memory
    only, so progress survives a crash mid-run."""
    if not total_tokens:
        return
    with _lock:
        data = _load()
        data["tokens_used"] = data.get("tokens_used", 0) + int(total_tokens)
        data["calls"] = data.get("calls", 0) + 1
        _save(data)


def tokens_used_today() -> int:
    return _load().get("tokens_used", 0)


def tokens_remaining_today() -> int:
    return max(0, DAILY_LIMIT - tokens_used_today())


def has_budget_for(estimated_tokens: int) -> bool:
    """True if starting one more work item estimated to cost
    `estimated_tokens` would not be expected to cross the soft daily
    ceiling. A pre-check only: the estimate is a conservative guess from
    this session's real measured per-item costs (see
    eval/run_budgeted_remaining.py's ESTIMATED_TOKENS_PER_ITEM), and real
    usage -- tracked via record_usage(), fed by the real API responses --
    is the only ground truth."""
    return tokens_remaining_today() >= estimated_tokens


def install_tracking_hook() -> None:
    """
    Idempotent: wraps ChatGroq.invoke exactly once per process so every
    real Groq call anywhere in this process is counted, without touching
    app.model_gateway or any eval script's own call sites. Safe to call
    more than once (no-ops after the first successful install).
    """
    global _hook_installed
    if _hook_installed:
        return

    from langchain_groq import ChatGroq

    if getattr(ChatGroq.invoke, "_ark_budget_tracked", False):
        _hook_installed = True
        return

    _original_invoke = ChatGroq.invoke

    def _tracked_invoke(self, *args, **kwargs):
        response = _original_invoke(self, *args, **kwargs)
        usage = getattr(response, "usage_metadata", None)
        if usage:
            total = usage.get("total_tokens")
            if total:
                record_usage(total)
        return response

    _tracked_invoke._ark_budget_tracked = True
    ChatGroq.invoke = _tracked_invoke
    _hook_installed = True
