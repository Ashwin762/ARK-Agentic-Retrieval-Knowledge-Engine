"""
Deterministic, no-UIA, no-real-LLM tests of the Phase 3b orchestration added
to app/agent_runtime.py:

  * an initial plan STOPS AT DISCOVERY -- any input steps the planner wrote
    after a list_window_controls step are discarded and never executed;
  * after discovery, _maybe_plan_sequence expands the planner's short handles
    into the FULL signed references kept in task state (so the references --
    not a planner label -- are what gets hashed and approved);
  * a handle the planner names that was NOT in this discovery result is
    refused (a no-tool step), never acted on;
  * more than the cap of planned actions is refused, not truncated;
  * the runtime-only handle->token map is stripped from the stored
    observation, so no signed token is ever shown to the planner or the UI;
  * the sequence step's arguments carry the real references, so the approval
    card (rendered from those tokens) cannot be driven by planner text.

The sequence-planning LLM call (_plan_ui_sequence) is monkeypatched to return
handle-based actions directly -- no network, no model.
"""

import json
from typing import Any, Dict, List

import pytest

from app.tool_registry import (
    Capabilities, RiskLevel, ToolDefinition, NativeTool, ToolRegistry,
)
from app.permission_engine import PermissionEngine
from app.execution_boundary import ExecutionBoundary
from app.agent_runtime import AgentRuntime, AgentObservation, _DISCOVERY_TOOL, _SEQUENCE_TOOL
import app.desktop_input as di


class MockLLM:
    def __init__(self, plan_json: Dict[str, Any]):
        self.plan_json = plan_json
        self.call_count = 0

    def invoke(self, messages):
        self.call_count += 1

        class R:
            def __init__(self, text): self.content = text
        return R(json.dumps(self.plan_json))


def _runtime(plan_json=None):
    registry = ToolRegistry()
    boundary = ExecutionBoundary(registry, PermissionEngine())
    return AgentRuntime(boundary, registry, llm=MockLLM(plan_json or {"summary": "x", "steps": []}))


# ---------------------------------------------------------------------------
# Initial plan stops at discovery
# ---------------------------------------------------------------------------
def test_initial_plan_is_truncated_after_discovery():
    plan_json = {
        "summary": "do calc",
        "steps": [
            {"step_id": "1", "description": "launch", "tool_name": "launch_application",
             "arguments": {"app_id": "calc"}, "expected_outcome": "open"},
            {"step_id": "2", "description": "inspect", "tool_name": _DISCOVERY_TOOL,
             "arguments": {"app_id": "calc"}, "expected_outcome": "controls"},
            # Everything below must be discarded:
            {"step_id": "3", "description": "press 7", "tool_name": "invoke_ui_element",
             "arguments": {"app_id": "calc", "name": "Seven"}, "expected_outcome": "7"},
            {"step_id": "4", "description": "press +", "tool_name": "invoke_ui_element",
             "arguments": {"app_id": "calc", "name": "Plus"}, "expected_outcome": "+"},
        ],
    }
    plan = _runtime(plan_json)._create_plan("work out 7 plus 7")
    tools = [s.tool_name for s in plan.steps]
    assert tools == ["launch_application", _DISCOVERY_TOOL], tools
    assert not any(s.tool_name == "invoke_ui_element" for s in plan.steps)


# ---------------------------------------------------------------------------
# Consolidation-pass fix: the post-discovery cut is scoped to the desktop-
# input ACTION family only -- an unrelated step for a different tool,
# planned after list_window_controls, must survive. (Confirmed as a real
# regression before this fix via two Phase 3 integration tests.)
# ---------------------------------------------------------------------------
def test_unrelated_step_after_discovery_survives_the_cut():
    plan_json = {
        "summary": "mixed goal",
        "steps": [
            {"step_id": "1", "description": "launch", "tool_name": "launch_application",
             "arguments": {"app_id": "calc"}, "expected_outcome": "open"},
            {"step_id": "2", "description": "inspect", "tool_name": _DISCOVERY_TOOL,
             "arguments": {"app_id": "calc"}, "expected_outcome": "controls"},
            # Desktop-input-family steps after discovery: must still be discarded.
            {"step_id": "3", "description": "press 7", "tool_name": "invoke_ui_element",
             "arguments": {"app_id": "calc", "name": "Seven"}, "expected_outcome": "7"},
            # An UNRELATED tool after discovery: must survive the cut.
            {"step_id": "4", "description": "look up something", "tool_name": "search_web",
             "arguments": {"query": "today's date"}, "expected_outcome": "an answer"},
        ],
    }
    plan = _runtime(plan_json)._create_plan("open calculator and also look something up")
    tools = [s.tool_name for s in plan.steps]
    assert tools == ["launch_application", _DISCOVERY_TOOL, "search_web"], tools
    assert not any(s.tool_name == "invoke_ui_element" for s in plan.steps)


def test_goal_supplied_identifier_plans_direct_action_step_without_discovery():
    """
    Confirms _create_plan's post-processing does NOT mangle a direct
    single-action plan (no discovery step present -> the truncation loop
    is a no-op, unchanged from before this fix). This is a code-level
    sanity check only: whether a REAL planner LLM actually chooses to
    produce this shape, honoring rule 8's reworded carve-out ("the goal
    states the exact identifier directly"), is a prompt-compliance
    question a MockLLM test cannot verify -- that is what the two fixed
    Phase 3 integration tests (test_integration_desktop_input.py) prove
    with a real model.
    """
    plan_json = {
        "summary": "direct press",
        "steps": [
            {"step_id": "1", "description": "press num7Button", "tool_name": "invoke_ui_element",
             "arguments": {"app_id": "calculator", "automation_id": "num7Button"}, "expected_outcome": "7"},
        ],
    }
    plan = _runtime(plan_json)._create_plan(
        "Use the invoke_ui_element tool to press the control with automation_id 'num7Button' "
        "in app_id 'calculator'."
    )
    tools = [s.tool_name for s in plan.steps]
    assert tools == ["invoke_ui_element"], tools


def test_plan_without_discovery_is_not_truncated():
    plan_json = {
        "summary": "read",
        "steps": [
            {"step_id": "1", "description": "a", "tool_name": "read_file", "arguments": {}, "expected_outcome": ""},
            {"step_id": "2", "description": "b", "tool_name": "summarize", "arguments": {}, "expected_outcome": ""},
        ],
    }
    plan = _runtime(plan_json)._create_plan("read something")
    assert [s.tool_name for s in plan.steps] == ["read_file", "summarize"]


# ---------------------------------------------------------------------------
# _maybe_plan_sequence: handle expansion, refusals, token hygiene
# ---------------------------------------------------------------------------
def _discovery_obs(runtime):
    """A realistic successful discovery observation: planner-facing controls
    (handles + metadata, NO tokens) plus the runtime-only handle->token map."""
    ref7 = di.make_reference({
        "window_hwnd": 111, "element_pid": 9, "element_create_time": "t",
        "process_image": "calculatorapp.exe", "runtime_id": [1, 7],
        "automation_id": "num7Button", "name": "Seven", "control_type": "button",
        "app_label": "Calculator",
    })
    refplus = di.make_reference({
        "window_hwnd": 111, "element_pid": 9, "element_create_time": "t",
        "process_image": "calculatorapp.exe", "runtime_id": [1, 8],
        "automation_id": "plusButton", "name": "Plus", "control_type": "button",
        "app_label": "Calculator",
    })
    output = {
        "success": True,
        "app_id": "calc",
        "controls": [
            {"handle": "c1", "control_type": "button", "name": "Seven",
             "automation_id": "num7Button", "is_enabled": True, "settable": False},
            {"handle": "c2", "control_type": "button", "name": "Plus",
             "automation_id": "plusButton", "is_enabled": True, "settable": False},
        ],
        "_handle_references": {"c1": ref7, "c2": refplus},
    }
    return AgentObservation(step_id="2", tool_name=_DISCOVERY_TOOL, success=True, output=output), ref7, refplus


def test_maybe_plan_sequence_expands_handles_to_full_references(monkeypatch):
    rt = _runtime()
    obs, ref7, refplus = _discovery_obs(rt)
    # Planner returns handle-based actions (never tokens).
    monkeypatch.setattr(rt, "_plan_ui_sequence",
                        lambda goal, controls: [{"handle": "c1", "action": "invoke"},
                                                {"handle": "c2", "action": "invoke"}])
    step = rt._maybe_plan_sequence("press 7 then plus", obs)
    assert step is not None
    assert step.tool_name == _SEQUENCE_TOOL
    actions = step.arguments["actions"]
    assert [a["reference"] for a in actions] == [ref7, refplus], \
        "handles must be expanded into the exact signed references from discovery"
    # And the stored observation no longer carries any token.
    assert "_handle_references" not in obs.output


def test_maybe_plan_sequence_refuses_unknown_handle(monkeypatch):
    rt = _runtime()
    obs, _, _ = _discovery_obs(rt)
    monkeypatch.setattr(rt, "_plan_ui_sequence",
                        lambda goal, controls: [{"handle": "c1", "action": "invoke"},
                                                {"handle": "c99", "action": "invoke"}])  # c99 not in discovery
    step = rt._maybe_plan_sequence("do it", obs)
    assert step is not None
    assert step.tool_name is None, "an unknown handle must NOT produce an executable sequence"
    assert "c99" in step.description and "Refused" in step.description


def test_maybe_plan_sequence_refuses_over_the_cap(monkeypatch):
    rt = _runtime()
    obs, _, _ = _discovery_obs(rt)
    # 11 planned actions (even if they all reference real handles) -> refused, not truncated.
    monkeypatch.setattr(rt, "_plan_ui_sequence",
                        lambda goal, controls: [{"handle": "c1", "action": "invoke"}] * 11)
    step = rt._maybe_plan_sequence("spam", obs)
    assert step is not None
    assert step.tool_name is None
    assert "11" in step.description and "not truncated" in step.description.lower()


def test_maybe_plan_sequence_ignores_non_discovery_obs():
    rt = _runtime()
    other = AgentObservation(step_id="1", tool_name="read_file", success=True, output={"success": True})
    assert rt._maybe_plan_sequence("x", other) is None


def test_maybe_plan_sequence_ignores_failed_discovery():
    rt = _runtime()
    failed = AgentObservation(step_id="2", tool_name=_DISCOVERY_TOOL, success=False,
                              output={"success": False, "error": "no window"})
    assert rt._maybe_plan_sequence("x", failed) is None


def test_sequence_step_text_is_carried_for_setvalue(monkeypatch):
    rt = _runtime()
    # A settable field discovery.
    ref = di.make_reference({
        "window_hwnd": 1, "element_pid": 2, "element_create_time": "t",
        "process_image": "notepad.exe", "runtime_id": [9], "automation_id": "",
        "name": "Text editor", "control_type": "document", "app_label": "Notepad",
    })
    obs = AgentObservation(step_id="2", tool_name=_DISCOVERY_TOOL, success=True, output={
        "success": True, "controls": [
            {"handle": "c1", "control_type": "document", "name": "Text editor",
             "automation_id": "", "is_enabled": True, "settable": True}],
        "_handle_references": {"c1": ref},
    })
    monkeypatch.setattr(rt, "_plan_ui_sequence",
                        lambda goal, controls: [{"handle": "c1", "action": "setvalue", "text": "hello"}])
    step = rt._maybe_plan_sequence("type hello", obs)
    assert step.tool_name == _SEQUENCE_TOOL
    a = step.arguments["actions"][0]
    assert a["action"] == "setvalue" and a["text"] == "hello" and a["reference"] == ref
