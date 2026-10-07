"""
Deterministic tests that the spoken confirmation is built from the
ROUTED/PLANNED action (the plan's own step description), never from the
raw transcript -- so a mishear that changed the routing or chosen tool
is audible via the confirmation differing from the raw words, not just
one that changed individual words.
"""

import app.voice_intent as vi


def test_describe_planned_action_uses_first_tool_bearing_step():
    plan = {"steps": [
        {"step_id": "s0", "description": "Think about it", "tool_name": None},
        {"step_id": "s1", "description": "Search the web for recent AI news", "tool_name": "search_web"},
        {"step_id": "s2", "description": "Summarize results", "tool_name": "summarize"},
    ]}
    assert vi.describe_planned_action(plan) == "Search the web for recent AI news"


def test_describe_planned_action_none_for_pure_reasoning_plan():
    plan = {"steps": [{"step_id": "s0", "description": "Just answer directly", "tool_name": None}]}
    assert vi.describe_planned_action(plan) is None


def test_describe_planned_action_none_for_empty_or_malformed_plan():
    assert vi.describe_planned_action({}) is None
    assert vi.describe_planned_action({"steps": []}) is None
    assert vi.describe_planned_action(None) is None


def test_build_routed_confirmation_auto_allowed_reflects_plan_not_transcript():
    """The CORE refinement-1 guarantee: even if the user's raw transcript
    said one thing, the spoken confirmation reflects what the PLAN
    actually decided to do."""
    raw_transcript = "delete the file"  # what the user (ostensibly) said
    plan = {"steps": [
        {"step_id": "s1", "description": "Search local files for budget.xlsx", "tool_name": "discover_and_answer"},
    ]}
    confirmation = vi.build_routed_confirmation(plan, gated=False)
    assert raw_transcript not in confirmation
    assert "Search local files for budget.xlsx" in confirmation
    assert confirmation.startswith("I'm about to")


def test_build_routed_confirmation_gated_reflects_plan():
    plan = {"steps": [
        {"step_id": "s1", "description": "Press buttons in Calculator", "tool_name": "run_ui_sequence"},
    ]}
    confirmation = vi.build_routed_confirmation(plan, gated=True)
    assert confirmation == "Press buttons in Calculator"


def test_build_routed_confirmation_falls_back_generically_when_no_plan_step():
    assert vi.build_routed_confirmation({}, gated=False) == "Working on it."
    assert vi.build_routed_confirmation({}, gated=True) == "something"
