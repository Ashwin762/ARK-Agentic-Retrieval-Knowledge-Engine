"""
Real AgentRuntime + real ToolRegistry/ExecutionBoundary/PermissionEngine,
testing app.agent_runtime's new tier-routing + planner-bypass fast path
(app.request_complexity / app.fast_path_extractors) end to end through
_create_plan(). A "poison" LLM that raises if ever invoked proves the
fast-path-HIT cases genuinely skip the planning LLM call entirely, not
just that the resulting plan happens to look right.

Safety is the central thing under test here: every fast-path plan must
still carry allowed_tool_names restricted to exactly the one tool, and
every real execution still goes through the SAME, completely unmodified
PermissionEngine/ApprovalManager/ExecutionBoundary -- this file never
touches those modules.
"""

import pytest

from app.tool_registry import ToolRegistry, register_default_tools
from app.permission_engine import PermissionEngine, PermissionPolicy
from app.execution_boundary import ExecutionBoundary
from app.approval_manager import ApprovalManager
from app.agent_runtime import AgentRuntime, AgentLimits


class _PoisonLLM:
    """Raises if ever invoked -- proves a fast-path HIT truly never calls the LLM."""
    def invoke(self, messages):
        raise AssertionError("The LLM must never be invoked for a fast-path HIT.")


class _FixedPlanLLM:
    """Mock chat model returning a fixed plan/extraction JSON for every call."""
    def __init__(self, response_json: str):
        self._response_json = response_json
        self.call_count = 0

    def invoke(self, messages):
        self.call_count += 1
        class _Resp:
            content = self._response_json
        return _Resp()


@pytest.fixture
def real_registry():
    registry = ToolRegistry()
    register_default_tools(registry)
    return registry


@pytest.fixture
def real_runtime_factory(real_registry):
    def _make(llm):
        engine = PermissionEngine(policy=PermissionPolicy.default())
        approvals = ApprovalManager()
        boundary = ExecutionBoundary(real_registry, engine, approval_manager=approvals)
        return AgentRuntime(boundary, real_registry, limits=AgentLimits(max_replans=0), llm=llm, approval_manager=approvals)
    return _make


# ---------------------------------------------------------------------------
# Fast path HIT (rule-based) -- the LLM must never be called
# ---------------------------------------------------------------------------
def test_volume_goal_hits_fast_path_via_rule_extraction_no_llm_call(real_runtime_factory):
    runtime = real_runtime_factory(_PoisonLLM())
    plan = runtime._create_plan("volume to 30")
    assert len(plan.steps) == 1
    assert plan.steps[0].tool_name == "set_system_volume"
    assert plan.steps[0].arguments == {"percent": 30}
    assert plan.allowed_tool_names == {"set_system_volume"}


def test_open_url_goal_hits_fast_path_via_rule_extraction_no_llm_call(real_runtime_factory):
    runtime = real_runtime_factory(_PoisonLLM())
    plan = runtime._create_plan("open youtube.com")
    assert plan.steps[0].tool_name == "open_url"
    assert plan.steps[0].arguments == {"url": "https://youtube.com"}


def test_list_reminders_goal_hits_fast_path_no_llm_call(real_runtime_factory):
    runtime = real_runtime_factory(_PoisonLLM())
    plan = runtime._create_plan("what are my reminders")
    assert plan.steps[0].tool_name == "list_reminders"
    assert plan.steps[0].arguments == {}


# ---------------------------------------------------------------------------
# Fast path MISS -- falls back to the full planner (the mock LLM IS called)
# ---------------------------------------------------------------------------
def test_complex_multi_step_goal_falls_back_to_full_planner(real_runtime_factory):
    plan_json = (
        '{"summary": "search then open", "steps": ['
        '{"step_id": "1", "description": "search", "tool_name": "search_web", "arguments": {"query": "today'
        "'"
        's news"}},'
        '{"step_id": "2", "description": "open", "tool_name": "open_url", "arguments": {"url": "https://example.com"}}'
        ']}'
    )
    llm = _FixedPlanLLM(plan_json)
    runtime = real_runtime_factory(llm)
    plan = runtime._create_plan("search the web for today's news and then open example.com")
    assert llm.call_count == 1
    assert len(plan.steps) == 2
    assert plan.steps[0].tool_name == "search_web"


def test_document_signal_tool_never_fast_paths(real_runtime_factory):
    """search_web as the clear top match is a COMPLEX_SIGNAL_TOOL --
    must always go through the full planner, never the fast path, even
    with a clean score margin and no multi-step language."""
    plan_json = '{"summary": "s", "steps": [{"step_id": "1", "description": "d", "tool_name": "search_web", "arguments": {"query": "latest ai news"}}]}'
    llm = _FixedPlanLLM(plan_json)
    runtime = real_runtime_factory(llm)
    plan = runtime._create_plan("search the web for the latest ai news")
    assert llm.call_count == 1
    assert plan.steps[0].tool_name == "search_web"


def test_ambiguous_volume_goal_falls_back_through_llm_extraction_then_full_planner(real_runtime_factory):
    """'turn the volume up' has no digit for the rule extractor -- falls
    to the structured-extraction LLM call; if THAT also can't produce
    valid arguments (mocked here to refuse), falls to the full planner."""
    # The structured-extraction call and the full-planner call share the
    # same mocked LLM in this test -- its response is a full plan JSON,
    # which is NOT valid {"percent": ...} arguments for set_system_volume
    # (extra keys, schema has additionalProperties: False), so the
    # extraction attempt is correctly rejected by schema validation and
    # the SAME mock is then used again for the real planning call.
    plan_json = '{"summary": "s", "steps": [{"step_id": "1", "description": "d", "tool_name": "set_system_volume", "arguments": {"percent": 75}}]}'
    llm = _FixedPlanLLM(plan_json)
    runtime = real_runtime_factory(llm)
    plan = runtime._create_plan("turn the volume up")
    assert llm.call_count >= 1
    assert plan.steps[0].tool_name == "set_system_volume"
    assert plan.steps[0].arguments == {"percent": 75}


# ---------------------------------------------------------------------------
# Config switches
# ---------------------------------------------------------------------------
def test_fast_path_disabled_always_uses_full_planner(real_runtime_factory, monkeypatch):
    monkeypatch.setenv("ARK_FAST_PATH_ENABLED", "0")
    plan_json = '{"summary": "s", "steps": [{"step_id": "1", "description": "d", "tool_name": "set_system_volume", "arguments": {"percent": 30}}]}'
    llm = _FixedPlanLLM(plan_json)
    runtime = real_runtime_factory(llm)
    plan = runtime._create_plan("volume to 30")
    assert llm.call_count == 1, "with the fast path disabled, the full planner LLM must be called even for a trivially-parseable goal"
    assert plan.steps[0].tool_name == "set_system_volume"


def test_replan_never_attempts_fast_path(real_runtime_factory):
    """A replan (replan_count>0, failure_context set) always goes
    through the full planner -- even for an otherwise fast-pathable goal."""
    plan_json = '{"summary": "s", "steps": [{"step_id": "1", "description": "d", "tool_name": "set_system_volume", "arguments": {"percent": 40}}]}'
    llm = _FixedPlanLLM(plan_json)
    runtime = real_runtime_factory(llm)
    plan = runtime._create_plan("volume to 30", failure_context="Tool 'set_system_volume' failed with error: boom", replan_count=1)
    assert llm.call_count == 1
    assert plan.replan_count == 1


def test_adaptive_tier_routing_disabled_always_uses_planning_task_type(real_runtime_factory):
    runtime = real_runtime_factory(_PoisonLLM())
    complexity = runtime._classify_complexity_safe("search the web for today's news")
    assert runtime._choose_planning_task_type(complexity) == "planning_complex"

    import os
    old = os.environ.get("ARK_ADAPTIVE_TIER_ROUTING")
    os.environ["ARK_ADAPTIVE_TIER_ROUTING"] = "0"
    try:
        assert runtime._choose_planning_task_type(complexity) == "planning"
    finally:
        if old is None:
            os.environ.pop("ARK_ADAPTIVE_TIER_ROUTING", None)
        else:
            os.environ["ARK_ADAPTIVE_TIER_ROUTING"] = old


# ---------------------------------------------------------------------------
# Safety: fast-path plans still enforce shortlist/permission/approval
# exactly like a planner-produced plan
# ---------------------------------------------------------------------------
def test_fast_path_plan_still_requires_approval_for_a_medium_risk_tool(real_runtime_factory):
    """create_note is MEDIUM/ASK -- running a fast-path plan for it must
    still stop at waiting_for_approval, never auto-execute."""
    runtime = real_runtime_factory(_PoisonLLM())
    result = runtime.run('add a note saying buy milk')
    assert result.status.value == "waiting_for_approval"
    assert result.plan.allowed_tool_names == {"create_note"}


def test_fast_path_plan_allowed_tool_names_blocks_any_other_tool(real_runtime_factory):
    """Structural proof the fast path's own shortlist is as strict as
    advertised: even though execution never tries another tool here, the
    plan object itself must restrict allowed_tool_names to exactly the
    one fast-pathed tool, not the normal broader shortlist."""
    runtime = real_runtime_factory(_PoisonLLM())
    plan = runtime._create_plan("volume to 30")
    assert plan.allowed_tool_names == {"set_system_volume"}
    assert "create_reminder" not in plan.allowed_tool_names
