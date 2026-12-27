"""
Deterministic (ZERO LLM calls), BM25-based tool shortlist -- ranks
ARK's registered tools against a user's goal text and returns only the
top-k most relevant tool names (default k=6), unioned with a small,
fixed set of always-on core tools. Built to keep the planner's own
prompt (app.agent_runtime.AgentRuntime._create_plan) under
model_gateway.py's LONG_INPUT_THRESHOLD: at 38 registered tools, the
full tool-description prompt is ~13,000 characters, well past the
2,000-char threshold that silently promotes a nominally FAST-tier
"planning" call to the STRONG tier (see docs/SIRI_ROADMAP.md's Phase 2
report, and docs/CORE_RESEARCH.md, for how this was first discovered
and measured).

Uses rank_bm25 (already a pinned project dependency, requirements.txt
-- the same library app.retriever.py's own BM25 index already uses),
not a new dependency.

STRUCTURAL SAFETY NOTE, read before touching this file: this module
ONLY decides what the planner is SHOWN. It has no authority over what
can be EXECUTED -- a tool left out of the shortlist is simply not
offered in the prompt, but if a plan somehow names it anyway (a model
hallucination, a forged/replayed plan, or a bug), app.agent_runtime's
AgentRuntime._execute_via_boundary() independently refuses to execute
it, a check that runs BEFORE the Permission Engine is ever consulted --
not a replacement for it, an ADDITIONAL layer on top. The Permission
Engine, Approval Manager, and Execution Boundary are completely
untouched by this module and by that enforcement.
"""

import re
from typing import Any, Dict, List, Optional, Set

from rank_bm25 import BM25Okapi

DEFAULT_SHORTLIST_K = 6

# Always offered to the planner regardless of keyword overlap -- the two
# most general-purpose "answer a question from content" tools. Matches
# the planner's own PRE-EXISTING special-cased disambiguation (the
# document_state_line in AgentRuntime._create_plan already singles these
# two out independently of keyword matching), so keeping them always
# visible preserves exactly that existing behavior under shortlisting.
ALWAYS_ON_CORE_TOOLS: Set[str] = {"ask_document", "discover_and_answer"}

_TOKEN_RE = re.compile(r"[a-z0-9']+")


def _tokenize(text: str) -> List[str]:
    return _TOKEN_RE.findall((text or "").lower())


# Example-phrase corpus for every tool that does NOT declare its own
# example_phrases on its ToolDefinition -- i.e. every tool that predates
# this shortlist work. Touching 20+ existing build_*_tool() functions
# just to add a field already achievable here, in one place, with zero
# risk to their own tested behavior, was judged the better trade-off.
# Keyed by the real, exact registered tool name.
FALLBACK_EXAMPLE_PHRASES: Dict[str, List[str]] = {
    "list_sandbox_files": ["list the sandbox files", "what files are in the sandbox"],
    "write_sandbox_file": ["write a file in the sandbox", "save this text to a file", "create a file named notes.txt"],
    "delete_sandbox_file": ["delete a sandbox file", "remove the file from the sandbox"],
    "run_sandbox_python": ["run this python script", "execute some python code", "run a script to plot this data"],
    "ask_document": ["what does the document say about", "summarize the uploaded document", "according to this document"],
    "discover_and_answer": ["what does the report say", "find the document about the budget and summarize it", "according to the quarterly report"],
    "analyze_codebase": ["analyze the code in the sandbox", "review this codebase", "find bugs in the sandbox code"],
    "search_web": ["search the web for", "look up the latest news on", "what's the current price of"],
    "transcribe_and_answer_audio": ["transcribe this voice memo", "what does this recording say", "summarize this audio clip"],
    "discover_and_answer_audio": ["what did the meeting recording say", "find the audio file about and summarize it"],
    "list_open_applications": ["what windows are open", "what apps are currently open", "list open applications"],
    "launch_application": ["open notepad", "launch calculator", "start the calculator app", "open the calculator"],
    "list_window_controls": ["what buttons are in this window", "list the controls in notepad"],
    "invoke_ui_element": ["press the ok button", "click the submit button in this app"],
    "set_ui_value": ["type this text into the field", "replace the text in this box"],
    "run_ui_sequence": ["press these buttons in order", "fill out this form for me"],
    "browser_navigate": ["navigate the browser to this page", "go to this page in the sandboxed browser"],
    "browser_discover": ["what links are on this page", "list the buttons on this webpage"],
    "browser_read_page": ["read this webpage", "what does this page say"],
    "browser_click": ["click this link on the page", "click the submit button on the page"],
    "browser_type": ["type my name into this field on the page"],
    "read_unrestricted_file": ["read this file anywhere on disk", "open this file outside the sandbox"],
}


def _tool_corpus_text(tool: Dict[str, Any]) -> str:
    """One BM25 'document' per tool: its name (readable, repeated for extra weight), description, and example phrases."""
    name = tool.get("name", "")
    description = tool.get("description", "")
    phrases = tool.get("example_phrases") or FALLBACK_EXAMPLE_PHRASES.get(name, [])
    readable_name = name.replace("_", " ")
    parts = [readable_name, readable_name, description] + list(phrases)
    return " ".join(p for p in parts if p)


def rank_tools(
    query: str,
    tools: List[Dict[str, Any]],
    k: int = DEFAULT_SHORTLIST_K,
    core_tools: Optional[Set[str]] = None,
) -> List[str]:
    """
    Returns the names of the top-k tools by BM25 relevance to `query`,
    unioned with `core_tools` (default ALWAYS_ON_CORE_TOOLS) -- in the
    SAME relative order `tools` was given in (the real registry's own
    order), for a deterministic, stable prompt. `tools` is the real
    output of ToolRegistry.list_tools() (or any list of dicts with at
    least 'name'/'description'/'example_phrases' keys).

    If `tools` has k or fewer entries, every tool is returned (there is
    nothing to shorten). Never raises on an empty query or empty tools
    list -- returns core_tools-only / [] respectively.
    """
    if core_tools is None:
        core_tools = ALWAYS_ON_CORE_TOOLS
    if not tools:
        return []

    names = [t.get("name", "") for t in tools]
    if len(tools) <= k:
        return names

    corpus = [_tokenize(_tool_corpus_text(t)) for t in tools]
    bm25 = BM25Okapi(corpus)
    scores = bm25.get_scores(_tokenize(query))

    ranked = sorted(zip(names, scores), key=lambda pair: pair[1], reverse=True)
    top_k_names = {n for n, _ in ranked[:k]}
    selected = top_k_names | (core_tools & set(names))
    return [n for n in names if n in selected]


def rank_tools_scored(query: str, tools: List[Dict[str, Any]]) -> List[tuple]:
    """
    Returns [(tool_name, bm25_score), ...] for EVERY tool in `tools`,
    sorted descending by score -- unlike rank_tools(), this exposes the
    raw per-tool relevance score rather than just a top-k name set. Used
    by app.request_complexity's zero-LLM complexity classifier, which
    needs the real score MARGIN between the top candidate and the
    runner-up to decide how confident a single-tool match is, not merely
    which tools clear an arbitrary top-k cutoff.

    Same BM25 corpus/tokenization as rank_tools() (not a second scoring
    method) -- this and rank_tools() will always agree on relative
    ordering. Never raises on an empty query or empty tools list --
    returns [].
    """
    if not tools:
        return []
    names = [t.get("name", "") for t in tools]
    corpus = [_tokenize(_tool_corpus_text(t)) for t in tools]
    bm25 = BM25Okapi(corpus)
    scores = bm25.get_scores(_tokenize(query))
    return sorted(zip(names, (float(s) for s in scores)), key=lambda pair: pair[1], reverse=True)
