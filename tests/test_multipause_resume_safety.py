"""
Deterministic (no LLM, no UIA, no network) safety tests for tasks that pause
for approval MORE THAN ONCE -- the flow the local_agent.py resume fix enabled
(launch -> discovery -> the Phase 3b action sequence is the first such task).

Covers:
  1. A consumed first approval cannot satisfy a second, different pending
     approval: resuming with it does not execute the second step (and
     consume_approval refuses it outright).
  2. An approval issued for a different task cannot drive this task's step
     (the action hash binds task_id, so it mismatches and nothing runs).
  3. Tool-call counters ACCUMULATE across resumes -- a task that pauses twice
     is capped by max_tool_calls in total, not per-resume.
  4. (documentation) max_runtime restarts at each resume -- it is enforced
     per resume segment, not cumulatively across the whole task. This test
     pins the CURRENT behaviour; it is reported, not changed.

Harness: two ASK-gated tools and a MockLLM plan, driven through the real
AgentRuntime / ExecutionBoundary / ApprovalManager, and through LocalAgentHost
for the multi-pause counter accumulation.
"""

import json
import time
from typing import Any, Dict

from app.tool_registry import ToolRegistry, ToolDefinition, NativeTool, RiskLevel
from app.permission_engine import PermissionEngine, PermissionPolicy
from app.execution_boundary import ExecutionBoundary
from app.approval_manager import ApprovalManager
from app.agent_runtime import AgentRuntime, AgentStatus, AgentLimits
from app.local_agent import LocalAgentHost, HostConfig, LocalTaskStatus


_CAP = "ui_act"


class MockLLM:
    def __init__(self, plan_json: Dict[str, Any]):
        self.plan_json = plan_json

    def invoke(self, messages):
        class R:
            def __init__(self, text): self.content = text
        return R(json.dumps(self.plan_json))


def _two_ask_tools():
    """A registry with two distinct ASK-gated tools recording their calls."""
    reg = ToolRegistry()
    calls = {"one": [], "two": []}
    reg.register(NativeTool(
        ToolDefinition("step_one", "first", {"type": "object", "properties": {"n": {"type": "integer"}}},
                       capability=_CAP, risk_level=RiskLevel.HIGH),
        handler=lambda a: calls["one"].append(a) or "did one"))
    reg.register(NativeTool(
        ToolDefinition("step_two", "second", {"type": "object", "properties": {"n": {"type": "integer"}}},
                       capability=_CAP, risk_level=RiskLevel.HIGH),
        handler=lambda a: calls["two"].append(a) or "did two"))
    return reg, calls


def _stack(limits=None):
    reg, calls = _two_ask_tools()
    mgr = ApprovalManager()
    policy = PermissionPolicy(
        allowed_capabilities={"fs_read"},
        approval_required_capabilities={_CAP},
        denied_capabilities=set(),
        max_auto_allow_risk=RiskLevel.LOW,
    )
    engine = PermissionEngine(policy=policy, approval_manager=mgr)
    boundary = ExecutionBoundary(registry=reg, permission_engine=engine, approval_manager=mgr)
    plan = {"summary": "two asks", "steps": [
        {"step_id": "s1", "description": "one", "tool_name": "step_one", "arguments": {"n": 1}},
        {"step_id": "s2", "description": "two", "tool_name": "step_two", "arguments": {"n": 2}},
    ]}
    runtime = AgentRuntime(boundary, reg, llm=MockLLM(plan), approval_manager=mgr,
                           limits=limits or AgentLimits())
    return reg, calls, mgr, engine, boundary, runtime


def _pending_id(mgr, task_id):
    pend = mgr.list_requests(task_id=task_id, status="pending")
    assert len(pend) == 1, f"expected one pending approval, saw {[p.approval_id for p in pend]}"
    return pend[0].approval_id


# ---------------------------------------------------------------------------
# 1. A consumed first approval cannot satisfy the second pending approval
# ---------------------------------------------------------------------------
def test_consumed_first_approval_cannot_satisfy_second_pending():
    reg, calls, mgr, engine, boundary, runtime = _stack()

    res1 = runtime.run(goal="g", task_id="tA")
    assert res1.status == AgentStatus.WAITING_FOR_APPROVAL
    a1 = _pending_id(mgr, "tA")
    mgr.approve(a1, reason="ok")

    res2 = runtime.resume(task_id="tA", approval_id=a1, goal="g", plan=res1.plan,
                          observations=res1.observations, trace=res1.trace,
                          tool_calls_count=res1.tool_calls_count, steps_count=res1.steps_count,
                          replans_count=res1.replans_count)
    # First step executed; now paused again for the SECOND step.
    assert calls["one"] == [{"n": 1}]
    assert calls["two"] == []
    assert res2.status == AgentStatus.WAITING_FOR_APPROVAL

    # Direct: the already-consumed approval cannot be consumed again...
    ok, reason = mgr.consume_approval(approval_id=a1, task_id="tA", tool_name="step_two",
                                      capability=_CAP, risk_level=RiskLevel.HIGH, arguments={"n": 2})
    assert ok is False and "consumed" in reason.lower()

    # ...and resuming the task with it does NOT execute the second step: the
    # consumed approval fails to authorise step_two, so the resumed step is
    # refused (blocked -> FAILED) and the handler never runs.
    res3 = runtime.resume(task_id="tA", approval_id=a1, goal="g", plan=res2.plan,
                          observations=res2.observations, trace=res2.trace,
                          tool_calls_count=res2.tool_calls_count, steps_count=res2.steps_count,
                          replans_count=res2.replans_count)
    assert calls["two"] == [], "the consumed approval must not satisfy the second step"
    assert res3.status == AgentStatus.FAILED  # refused, not executed


# ---------------------------------------------------------------------------
# 2. An approval issued for a DIFFERENT task is refused
# ---------------------------------------------------------------------------
def test_approval_from_another_task_is_refused():
    reg, calls, mgr, engine, boundary, runtime = _stack()

    res_a = runtime.run(goal="g", task_id="tA")
    assert res_a.status == AgentStatus.WAITING_FOR_APPROVAL
    res_b = runtime.run(goal="g", task_id="tB")
    assert res_b.status == AgentStatus.WAITING_FOR_APPROVAL

    b1 = _pending_id(mgr, "tB")
    mgr.approve(b1, reason="ok for B")

    # Direct: consuming task B's approval under task A mismatches the hash.
    ok, reason = mgr.consume_approval(approval_id=b1, task_id="tA", tool_name="step_one",
                                      capability=_CAP, risk_level=RiskLevel.HIGH, arguments={"n": 1})
    assert ok is False and "binding mismatch" in reason.lower()

    # Behavioural: resuming task A with task B's approval runs nothing in A --
    # the binding mismatch blocks the step, so the resume is refused (FAILED).
    res = runtime.resume(task_id="tA", approval_id=b1, goal="g", plan=res_a.plan,
                         observations=res_a.observations, trace=res_a.trace,
                         tool_calls_count=res_a.tool_calls_count, steps_count=res_a.steps_count,
                         replans_count=res_a.replans_count)
    assert calls["one"] == [], "a foreign task's approval must not drive this task's step"
    assert res.status == AgentStatus.FAILED


# ---------------------------------------------------------------------------
# 3. Counters accumulate across resumes (host-driven, two real pauses)
# ---------------------------------------------------------------------------
def _host(limits):
    reg, calls, mgr, engine, boundary, runtime = _stack(limits=limits)
    host = LocalAgentHost(runtime, config=HostConfig(), approval_manager=mgr)
    host.start()
    return host, mgr, calls


def test_counters_accumulate_across_two_pauses_and_complete():
    # Generous cap: both pauses happen and the task completes; the running
    # tool-call total carries forward across resumes (it does not reset).
    host, mgr, calls = _host(AgentLimits(max_tool_calls=10))
    task = host.submit_task(goal="g", task_id="tAcc")
    assert task.status == LocalTaskStatus.WAITING_FOR_APPROVAL
    c_after_submit = task.result.tool_calls_count

    a1 = task.pending_approval_id
    mgr.approve(a1, reason="ok")
    task = host.resume_task("tAcc", a1)
    assert task.status == LocalTaskStatus.WAITING_FOR_APPROVAL  # paused a SECOND time
    c_after_resume1 = task.result.tool_calls_count

    a2 = task.pending_approval_id
    assert a2 != a1
    mgr.approve(a2, reason="ok")
    task = host.resume_task("tAcc", a2)
    assert task.status == LocalTaskStatus.COMPLETED
    c_after_resume2 = task.result.tool_calls_count

    assert calls["one"] == [{"n": 1}] and calls["two"] == [{"n": 2}]
    # Strictly increasing -> the counter accumulated across resumes.
    assert c_after_submit < c_after_resume1 < c_after_resume2
    assert c_after_resume2 == 4  # s1-ask(1), s1-exec(2), s2-ask(3), s2-exec(4)


def test_total_tool_calls_capped_across_pauses_not_per_resume():
    # With max_tool_calls=3 the task pauses twice, then the accumulated total
    # blocks the second step's execution on its resume. If the counter reset
    # per-resume, step_two would run and the task would complete.
    host, mgr, calls = _host(AgentLimits(max_tool_calls=3))
    task = host.submit_task(goal="g", task_id="tCap")
    assert task.status == LocalTaskStatus.WAITING_FOR_APPROVAL

    a1 = task.pending_approval_id
    mgr.approve(a1, reason="ok")
    task = host.resume_task("tCap", a1)
    assert task.status == LocalTaskStatus.WAITING_FOR_APPROVAL  # second pause
    assert calls["one"] == [{"n": 1}]

    a2 = task.pending_approval_id
    mgr.approve(a2, reason="ok")
    task = host.resume_task("tCap", a2)

    assert task.status == LocalTaskStatus.STOPPED
    assert "Max tool calls" in (task.error or "")
    assert calls["two"] == [], "the accumulated cap must block the second step, not reset per resume"
    assert task.result.tool_calls_count == 3


# ---------------------------------------------------------------------------
# 4. (documentation) max_runtime restarts at each resume -- reported, not changed
# ---------------------------------------------------------------------------
def test_max_runtime_clock_restarts_each_resume_documented():
    """
    DOCUMENTS CURRENT BEHAVIOUR (not a desired-state assertion): resume()
    starts its own perf_counter at entry, so the max_runtime_seconds deadline
    measures time WITHIN a single resume, not cumulative task wall-clock. A
    task that has already spent most of its budget in an earlier segment gets
    a fresh full budget on the next resume.

    Here: a tiny max_runtime, and the first resume completes its one step
    well within a freshly-started clock -> it is NOT stopped for runtime,
    proving the clock did not carry over any prior elapsed time.
    """
    reg, calls, mgr, engine, boundary, runtime = _stack(limits=AgentLimits(max_runtime_seconds=0.5))

    res1 = runtime.run(goal="g", task_id="tRt")
    a1 = _pending_id(mgr, "tRt")
    mgr.approve(a1, reason="ok")

    # Simulate a long human think-time between pause and resume.
    time.sleep(0.6)  # > max_runtime_seconds

    res2 = runtime.resume(task_id="tRt", approval_id=a1, goal="g", plan=res1.plan,
                          observations=res1.observations, trace=res1.trace,
                          tool_calls_count=res1.tool_calls_count, steps_count=res1.steps_count,
                          replans_count=res1.replans_count)
    # Had the clock been cumulative, the 0.6s wait alone would exceed 0.5s and
    # stop the resume. It does not: the first step runs on a fresh clock.
    assert calls["one"] == [{"n": 1}], "resume ran on a fresh runtime clock (restart behaviour)"
    assert res2.status in (AgentStatus.WAITING_FOR_APPROVAL, AgentStatus.COMPLETED)
