"""
Deterministic (ZERO LLM calls) classifier deciding, for ONE user goal:
  (a) is this "simple" (a single, clearly-dominant tool match, no
      multi-step/document/open-ended signal, reasonably short) or
      "complex" (multi-step, document-referencing, open-ended, or the
      tool shortlist itself has no clear winner)?
  (b) if simple, which single tool is the clear target?

Used by AgentRuntime._create_plan (app/agent_runtime.py) for two
SEPARATE purposes:
  1. Tier routing (explicit, logged, config-switchable via
     ARK_ADAPTIVE_TIER_ROUTING): a "complex" goal's planning LLM call
     uses the STRONG tier (task_type "planning_complex") instead of the
     default FAST "planning" -- before this module existed, EVERY
     planning call used FAST regardless of real complexity (only a raw
     character-length overflow ever promoted one to STRONG). A "simple"
     goal keeps the existing FAST "planning" task_type unchanged.
  2. Fast-path eligibility (config-switchable via ARK_FAST_PATH_ENABLED):
     only a "simple" classification with a single, clearly-dominant
     top_tool is ever offered the planner-LLM-call bypass (see
     app.fast_path_extractors / AgentRuntime._try_fast_path) -- any
     complex/ambiguous goal always goes through the full, unmodified
     planning LLM call.

ZERO authority over permission/approval/execution: this module only
ever influences which LLM-call SHAPE happens (or doesn't) BEFORE a plan
exists. Every resulting AgentStep -- whichever path produced it -- still
goes through the exact same AgentRuntime._execute_via_boundary() ->
ExecutionBoundary -> PermissionEngine -> ApprovalManager pipeline,
completely unmodified by this module.
"""

import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

# Tools whose mere presence as the top BM25 match signals "this needs
# real reasoning over content or an external source", never a rule-
# based/structured-extraction target -- the content-synthesis/read-only-
# exploration tools, plus the one UI-sequence tool that depends on a
# prior discovery step it cannot see here.
COMPLEX_SIGNAL_TOOLS = {
    "ask_document", "discover_and_answer", "discover_and_answer_audio",
    "transcribe_and_answer_audio", "analyze_codebase", "search_web",
    "ask_about_screen", "run_ui_sequence", "browser_navigate",
    "browser_discover", "browser_read_page", "browser_click", "browser_type",
}

# Explicit multi-step / open-ended language -- any match forces
# "complex" regardless of how clean the shortlist's own score margin
# looks, since a single BM25-dominant tool can still be just the FIRST
# of several steps a goal actually describes.
_MULTI_STEP_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"\band then\b", r"\bafter that\b", r"\bonce (?:that|you)\b",
        r"\bfirst\b.*\bthen\b", r"\bcompare\b", r"\bsummarize\b",
        r";", r"\bstep\s*\d\b", r"\band also\b",
    ]
]

# Top score must beat the runner-up by at least this ratio to count as
# a "clearly dominant" single-tool match.
MIN_MARGIN_RATIO = 1.6

# A goal this long is more likely to be describing something open-ended
# or multi-part than a single simple command ("volume to 30").
MAX_SIMPLE_GOAL_CHARS = 160


@dataclass
class ComplexityResult:
    is_simple: bool
    top_tool: Optional[str]
    top_score: float
    runner_up_score: float
    reasons: List[str] = field(default_factory=list)

    @property
    def margin_ratio(self) -> float:
        if self.runner_up_score > 0:
            return self.top_score / self.runner_up_score
        return float("inf") if self.top_score > 0 else 0.0


def classify_complexity(goal: str, ranked_scored: List[Tuple[str, float]]) -> ComplexityResult:
    """
    `ranked_scored` is app.tool_shortlist.rank_tools_scored(goal, tools)'s
    output: [(tool_name, bm25_score), ...] sorted descending, over EVERY
    registered tool (not just a top-k shortlist). Pure function, no I/O,
    no LLM call, safe to call on every planning request.
    """
    if not ranked_scored:
        return ComplexityResult(False, None, 0.0, 0.0, ["no tools scored"])

    top_tool, top_score = ranked_scored[0]
    runner_up_score = ranked_scored[1][1] if len(ranked_scored) > 1 else 0.0

    reasons: List[str] = []
    if top_score <= 0:
        reasons.append("top tool score is zero -- no confident match")
    if top_tool in COMPLEX_SIGNAL_TOOLS:
        reasons.append(f"top tool '{top_tool}' is a content-synthesis/complex-signal tool")
    if len(goal) > MAX_SIMPLE_GOAL_CHARS:
        reasons.append(f"goal exceeds {MAX_SIMPLE_GOAL_CHARS} chars ({len(goal)})")
    for pattern in _MULTI_STEP_PATTERNS:
        if pattern.search(goal):
            reasons.append(f"goal matches multi-step pattern /{pattern.pattern}/")
            break

    margin_ratio = (top_score / runner_up_score) if runner_up_score > 0 else (float("inf") if top_score > 0 else 0.0)
    if margin_ratio < MIN_MARGIN_RATIO:
        reasons.append(f"score margin {margin_ratio:.2f} < {MIN_MARGIN_RATIO} (top={top_score:.3f}, runner_up={runner_up_score:.3f})")

    is_simple = not reasons
    return ComplexityResult(is_simple, top_tool, top_score, runner_up_score, reasons)
