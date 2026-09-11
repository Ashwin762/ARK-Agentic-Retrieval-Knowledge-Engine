"""
Minimal multi-model routing gateway.

Every module in app/ (chat.py, doc_mode.py, evaluator.py, supervisor.py,
knowledge_graph.py, orchestrator.py, web_mode.py) currently hardcodes the
same ChatGroq(api_key=..., model_name="openai/gpt-oss-120b", temperature=...)
instantiation regardless of task. This file adds a routing layer in front
of that same pattern -- it does not change any pipeline logic, and no
existing call site is required to adopt it.

Current lineup on this Groq key (checked live -- see check_models.py;
this has changed before, so re-check before assuming a model below is
still live):
  openai/gpt-oss-120b, openai/gpt-oss-20b, qwen/qwen3.6-27b,
  qwen/qwen3.8-27b, groq/compound, groq/compound-mini, allam-2-7b,
  + guard/safeguard/whisper/orpheus models not relevant to text routing.

Two tiers, both on the same gpt-oss family already used everywhere else
(same provider behavior, just a smaller/faster sibling for FAST):
  FAST   - openai/gpt-oss-20b   routine, low-stakes: chat replies, query
           classification, planner sub-question generation
  STRONG - openai/gpt-oss-120b  tasks that need real reasoning quality:
           final answer generation, evidence verification, code
           generation/fixing in Supervisor

vision routes to qwen/qwen3.6-27b -- the only vision-capable model on
this key (see image_mode.py, which already hardcodes it directly via the
raw Groq client for multimodal content blocks; not wired to this file).
"""

import os
import json
from datetime import datetime

from langchain_groq import ChatGroq
from dotenv import load_dotenv

load_dotenv()

FAST_MODEL = "openai/gpt-oss-20b"
STRONG_MODEL = "openai/gpt-oss-120b"
VISION_MODEL = "qwen/qwen3.6-27b"

FAST = "FAST"
STRONG = "STRONG"

# task_type -> (tier, model, default temperature). task_type is just a
# string tag chosen by the call site -- this isn't a closed enum, callers
# can add new task types here as more call sites get wired in.
TASK_ROUTING = {
    "simple_chat":          (FAST,   FAST_MODEL,   0.7),
    "query_classification": (FAST,   FAST_MODEL,   0.0),
    "planning":             (FAST,   FAST_MODEL,   0.0),
    "query_rewrite":        (FAST,   FAST_MODEL,   0.0),
    "fact_extraction":      (FAST,   FAST_MODEL,   0.0),
    "answer_generation":    (STRONG, STRONG_MODEL, 0.3),
    "verification":         (STRONG, STRONG_MODEL, 0.0),
    "code_generation":      (STRONG, STRONG_MODEL, 0.2),
    "vision":               (STRONG, VISION_MODEL, 0.2),
}
# Unknown task types fail safe to STRONG rather than silently downgrading quality.
DEFAULT_ROUTING = (STRONG, STRONG_MODEL, 0.0)

# A FAST task with an unusually long input is routed up to STRONG instead --
# routine classification/planning prompts assume a short question, not a
# large pasted block of text.
LONG_INPUT_THRESHOLD = 2000

_llm_cache = {}  # (model_name, temperature) -> ChatGroq instance

USAGE_LOG_FILE = os.path.join("vector_store", "model_usage.json")


def classify_task(task_type: str, text_length: int = 0) -> tuple:
    """
    Returns (tier, model_name, temperature) for a given task_type.
    text_length is an optional complexity signal: an unusually long input
    on an otherwise-FAST task bumps it to STRONG.
    """
    tier, model, temperature = TASK_ROUTING.get(task_type, DEFAULT_ROUTING)
    if tier == FAST and text_length > LONG_INPUT_THRESHOLD:
        tier, model = STRONG, STRONG_MODEL
    return tier, model, temperature


def get_llm(task_type: str, text_length: int = 0) -> ChatGroq:
    """
    Returns a ChatGroq instance configured for the given task type,
    reusing the same instance across calls (cached by model+temperature)
    instead of re-creating a client every call. Logs which tier/model
    served the call -- see get_usage_stats().
    """
    tier, model, temperature = classify_task(task_type, text_length)

    cache_key = (model, temperature)
    if cache_key not in _llm_cache:
        _llm_cache[cache_key] = ChatGroq(
            api_key=os.getenv("GROQ_API_KEY"),
            model_name=model,
            temperature=temperature,
        )

    _log_usage(task_type, tier, model)
    return _llm_cache[cache_key]


# ── Usage log (same load/save/history-cap pattern as app/analytics.py) ──

def _load_usage() -> dict:
    if os.path.exists(USAGE_LOG_FILE):
        with open(USAGE_LOG_FILE, "r") as f:
            return json.load(f)
    return {
        "total_calls":  0,
        "fast_calls":   0,
        "strong_calls": 0,
        "call_history": [],
    }


def _save_usage(data: dict) -> None:
    os.makedirs("vector_store", exist_ok=True)
    with open(USAGE_LOG_FILE, "w") as f:
        json.dump(data, f, indent=2)


def _log_usage(task_type: str, tier: str, model: str) -> None:
    data = _load_usage()

    data["total_calls"] += 1
    data[f"{tier.lower()}_calls"] = data.get(f"{tier.lower()}_calls", 0) + 1

    data["call_history"].append({
        "time":      datetime.now().strftime("%H:%M:%S"),
        "task_type": task_type,
        "tier":      tier,
        "model":     model,
    })
    data["call_history"] = data["call_history"][-200:]  # keep last 200

    _save_usage(data)


def get_usage_stats() -> dict:
    return _load_usage()


def reset_usage_stats() -> None:
    _save_usage({
        "total_calls":  0,
        "fast_calls":   0,
        "strong_calls": 0,
        "call_history": [],
    })
