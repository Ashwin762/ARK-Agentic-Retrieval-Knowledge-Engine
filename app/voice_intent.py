"""
Builds the SPOKEN intent confirmation from the ROUTED/PLANNED action --
the planner's own stated description of the step it decided to take --
never from the raw transcript. This is what makes a mishear that
changed the ROUTING or the CHOSEN TOOL audible, not only one that
changed the words: if the system misheard "search the web" as "search
the file," the spoken confirmation says "I'm about to search local
files for ..." (the plan's real step), not an echo of whatever the
transcript said -- so the two can visibly diverge and the human can
catch the mismatch before (low/medium) or without (critical/high,
visual-only) approving anything.
"""

from typing import Any, Dict, List, Optional


def _first_acting_step(steps: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The first step that actually names a tool (skips pure-reasoning
    steps, which have no tool_name) -- the step whose execution is what
    the human needs to be told about."""
    for step in steps or []:
        if step.get("tool_name"):
            return step
    return None


def describe_planned_action(plan: Dict[str, Any]) -> Optional[str]:
    """
    Returns a short, human phrase describing the first REAL (tool-
    bearing) step of `plan` (a plan.to_dict()-shaped dict), built from
    that step's OWN `description` field -- text the PLANNER wrote when
    deciding the step, not the user's spoken words. Returns None if the
    plan has no acting step (pure reasoning, or an empty/malformed
    plan) -- callers must handle that by falling back to a generic
    phrase, never to the raw transcript.
    """
    if not isinstance(plan, dict):
        return None
    step = _first_acting_step(plan.get("steps") or [])
    if step is None:
        return None
    desc = step.get("description")
    if not isinstance(desc, str) or not desc.strip():
        return None
    return desc.strip().rstrip(".")


def build_routed_confirmation(plan: Dict[str, Any], *, gated: bool) -> str:
    """
    The spoken line announcing what the system decided to do, used:
      - for an auto-allowed action (gated=False): spoken AFTER routing,
        describing the planned action ("I'm about to <planned action>")
        -- per refinement 1, reflecting the plan, not the transcript.
      - for a gated (ASK) action (gated=True): the lead-in clause that
        app.voice_approval.build_spoken_approval_prompt's `planned_action`
        argument is built from -- "already reflects the planned action,"
        per refinement 1's second clause.
    """
    action = describe_planned_action(plan)
    if action is None:
        return "Working on it." if not gated else "something"
    return f"I'm about to {action}." if not gated else action
