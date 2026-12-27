"""
Tests for app.tool_shortlist's deterministic (no-LLM) BM25 ranking, and
for the structurally SEPARATE enforcement in app.agent_runtime that a
plan naming a tool outside its own shortlist is refused at execution --
even when that tool is real, registered, and would otherwise be
ALLOWed by the Permission Engine. Proves the two layers are genuinely
independent: shortlisting only governs what the planner SEES; the
Permission Engine/Execution Boundary/Approval Manager are completely
unmodified and still make the real authorization decision whenever a
shortlisted tool actually runs.
"""

import pytest

from app.tool_shortlist import rank_tools, ALWAYS_ON_CORE_TOOLS, DEFAULT_SHORTLIST_K
from app.tool_registry import ToolRegistry, register_default_tools
from app.permission_engine import PermissionEngine, PermissionPolicy
from app.agent_runtime import AgentRuntime, AgentLimits, AgentStatus
from app.execution_boundary import ExecutionBoundary


# ── rank_tools() unit tests ──────────────────────────────────────────

_SAMPLE_TOOLS = [
    {"name": "create_note", "description": "Adds a note or to-do item.", "example_phrases": ["add milk to my notes"]},
    {"name": "create_reminder", "description": "Creates a reminder or timer.", "example_phrases": ["remind me in 10 minutes"]},
    {"name": "set_system_volume", "description": "Sets the system volume.", "example_phrases": ["volume to 30"]},
    {"name": "open_url", "description": "Opens a URL in the browser.", "example_phrases": ["open youtube.com"]},
    {"name": "search_web", "description": "Searches the live web.", "example_phrases": ["search the web for"]},
    {"name": "ask_document", "description": "Answers from a loaded document.", "example_phrases": []},
    {"name": "discover_and_answer", "description": "Finds and answers from a watched file.", "example_phrases": []},
    {"name": "launch_application", "description": "Launches a pre-approved application.", "example_phrases": ["open notepad"]},
]


def test_rank_tools_returns_everything_when_fewer_than_k():
    result = rank_tools("add milk to my notes", _SAMPLE_TOOLS[:3], k=6)
    assert set(result) == {"create_note", "create_reminder", "set_system_volume"}


def test_rank_tools_includes_the_best_matching_tool():
    result = rank_tools("add milk to my notes", _SAMPLE_TOOLS, k=2)
    assert "create_note" in result


def test_rank_tools_always_includes_core_tools():
    result = rank_tools("volume to 30", _SAMPLE_TOOLS, k=2, core_tools={"ask_document"})
    assert "ask_document" in result
    assert "set_system_volume" in result


def test_rank_tools_empty_list_returns_empty():
    assert rank_tools("anything", [], k=6) == []


def test_rank_tools_deterministic_order_matches_input_order():
    """Same query, same tools, called twice -> identical result (no hidden randomness)."""
    a = rank_tools("open youtube.com", _SAMPLE_TOOLS, k=3)
    b = rank_tools("open youtube.com", _SAMPLE_TOOLS, k=3)
    assert a == b


def test_default_shortlist_k_is_six():
    assert DEFAULT_SHORTLIST_K == 6


def test_always_on_core_tools_contains_the_two_document_tools():
    assert ALWAYS_ON_CORE_TOOLS == {"ask_document", "discover_and_answer"}


# ── Execution-time enforcement: real AgentRuntime, real tools ───────

class _FixedPlanLLM:
    """Mock chat model returning a fixed plan JSON for every planning call."""
    def __init__(self, plan_json: str):
        self._plan_json = plan_json

    def invoke(self, messages):
        class _Resp:
            content = self._plan_json
        return _Resp()


@pytest.fixture
def real_runtime_with_empty_shortlist(monkeypatch):
    """
    Forces the shortlist to be empty (no core tools, k=0-equivalent) so
    ANY real tool the plan names is, by definition, outside it -- the
    cleanest way to prove the enforcement without depending on BM25
    scoring specifics.
    """
    registry = ToolRegistry()
    register_default_tools(registry)
    engine = PermissionEngine(policy=PermissionPolicy.default())
    boundary = ExecutionBoundary(registry, engine)

    plan_json = (
        '{"summary": "test", "steps": [{"step_id": "s1", "description": "list notes", '
        '"tool_name": "list_notes", "arguments": {}}]}'
    )
    runtime = AgentRuntime(boundary, registry, limits=AgentLimits(max_replans=0), llm=_FixedPlanLLM(plan_json))
    monkeypatch.setattr(runtime, "_shortlisted_tool_names", lambda goal: set())  # empty, non-None shortlist
    return runtime


def test_real_registered_tool_outside_shortlist_is_refused_at_execution(real_runtime_with_empty_shortlist):
    """
    list_notes is LOW/ALLOW (the Permission Engine would approve it
    instantly with zero human interaction) -- proves the refusal here
    is NOT the Permission Engine denying it, it's the shortlist
    enforcement layer, which runs independently.
    """
    runtime = real_runtime_with_empty_shortlist
    result = runtime.run("what's on my list")
    assert result.status == AgentStatus.FAILED
    obs = result.observations[0]
    assert obs.success is False
    assert obs.error["type"] == "ToolNotShortlisted"
    assert "list_notes" in obs.error["message"]


def test_genuinely_unregistered_tool_name_still_gets_its_own_distinct_error(monkeypatch):
    """A tool name that was never registered at all (hallucinated/misspelled) must NOT be relabeled 'not shortlisted' -- it's a different, more specific failure."""
    registry = ToolRegistry()
    register_default_tools(registry)
    engine = PermissionEngine(policy=PermissionPolicy.default())
    boundary = ExecutionBoundary(registry, engine)

    plan_json = (
        '{"summary": "test", "steps": [{"step_id": "s1", "description": "x", '
        '"tool_name": "totally_made_up_tool", "arguments": {}}]}'
    )
    runtime = AgentRuntime(boundary, registry, limits=AgentLimits(max_replans=0), llm=_FixedPlanLLM(plan_json))
    monkeypatch.setattr(runtime, "_shortlisted_tool_names", lambda goal: set())

    result = runtime.run("do something nonexistent")
    assert result.status == AgentStatus.FAILED
    obs = result.observations[0]
    assert obs.success is False
    assert "ToolNotFoundError" in str(obs.error)
    assert obs.error.get("type") != "ToolNotShortlisted"


def test_shortlisted_tool_executes_normally_through_the_real_permission_engine():
    """When the tool IS in the shortlist, it goes through the exact same real ExecutionBoundary/PermissionEngine path as before -- proving nothing about authorization itself changed."""
    registry = ToolRegistry()
    register_default_tools(registry)
    engine = PermissionEngine(policy=PermissionPolicy.default())
    boundary = ExecutionBoundary(registry, engine)

    plan_json = (
        '{"summary": "test", "steps": [{"step_id": "s1", "description": "list notes", '
        '"tool_name": "list_notes", "arguments": {}}]}'
    )
    runtime = AgentRuntime(boundary, registry, limits=AgentLimits(max_replans=0), llm=_FixedPlanLLM(plan_json))
    result = runtime.run("what's on my list")
    assert result.status == AgentStatus.COMPLETED
    assert result.observations[0].success is True


def test_allowed_tool_names_none_means_no_extra_restriction(monkeypatch):
    """A plan with allowed_tool_names=None (shortlisting unavailable) behaves exactly as if this feature didn't exist."""
    registry = ToolRegistry()
    register_default_tools(registry)
    engine = PermissionEngine(policy=PermissionPolicy.default())
    boundary = ExecutionBoundary(registry, engine)

    plan_json = (
        '{"summary": "test", "steps": [{"step_id": "s1", "description": "list notes", '
        '"tool_name": "list_notes", "arguments": {}}]}'
    )
    runtime = AgentRuntime(boundary, registry, limits=AgentLimits(max_replans=0), llm=_FixedPlanLLM(plan_json))
    monkeypatch.setattr(runtime, "_shortlisted_tool_names", lambda goal: None)
    result = runtime.run("what's on my list")
    assert result.status == AgentStatus.COMPLETED
