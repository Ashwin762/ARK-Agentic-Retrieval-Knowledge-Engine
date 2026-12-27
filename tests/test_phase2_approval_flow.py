"""
Real end-to-end ExecutionBoundary tests for a Phase 2 tool
(create_reminder) -- the full ask -> approve -> execute -> replay-
refused round trip, with the REAL ToolRegistry/PermissionEngine/
ApprovalManager/ExecutionBoundary (same pattern as
eval/run_latency_approval_pass.py's own real harness), not mocks.
Proves two things this task explicitly requires:
  1. A replayed approval is refused (same real mechanism §1/§3 of
     docs/CORE_RESEARCH.md already proved for other tools, exercised
     here for a brand-new Phase 2 one).
  2. The hash-bound approval covers the EXACT arguments (reminder text
     and fire_at) -- approving one request and then trying to execute
     with DIFFERENT arguments must fail, proving the approval is bound
     to those specific values, not just to the tool name.
"""

from datetime import datetime, timedelta, timezone

import pytest

from app.tool_registry import ToolRegistry, register_default_tools
from app.permission_engine import PermissionEngine, PermissionPolicy
from app.approval_manager import ApprovalManager
from app.execution_boundary import ExecutionBoundary


def _iso_in(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


@pytest.fixture
def boundary(tmp_path, monkeypatch):
    import app.reminders_store as reminders_store
    monkeypatch.setattr(reminders_store, "REMINDERS_PATH", str(tmp_path / "reminders.json"))

    registry = ToolRegistry()
    register_default_tools(registry)
    approval_manager = ApprovalManager()
    engine = PermissionEngine(policy=PermissionPolicy.default(), approval_manager=approval_manager)
    return ExecutionBoundary(registry=registry, permission_engine=engine, approval_manager=approval_manager), approval_manager


def test_ask_approve_execute_round_trip(boundary):
    exec_boundary, approval_manager = boundary
    args = {"text": "call mom", "fire_at": _iso_in(3600)}
    task_id = "task_1"

    first = exec_boundary.execute(tool_name="create_reminder", arguments=args, context={"task_id": task_id})
    assert first.permission_decision["decision"] == "ask"

    decision = first.permission_decision
    approval = approval_manager.create_request(
        task_id=task_id, tool_name="create_reminder", capability=decision["capability"],
        risk_level=decision["risk_level"], arguments=args, reason=decision["reason"],
    )
    approval_manager.approve(approval.approval_id)

    second = exec_boundary.execute(
        tool_name="create_reminder", arguments=args,
        context={"task_id": task_id, "approval_id": approval.approval_id},
    )
    assert second.success is True
    assert second.output["text"] == "call mom"


def test_replayed_approval_is_refused(boundary):
    """The exact same approval_id, reused for a second execute() call, must be refused -- single-use consumption."""
    exec_boundary, approval_manager = boundary
    args = {"text": "water the plants", "fire_at": _iso_in(3600)}
    task_id = "task_2"

    first = exec_boundary.execute(tool_name="create_reminder", arguments=args, context={"task_id": task_id})
    decision = first.permission_decision
    approval = approval_manager.create_request(
        task_id=task_id, tool_name="create_reminder", capability=decision["capability"],
        risk_level=decision["risk_level"], arguments=args, reason=decision["reason"],
    )
    approval_manager.approve(approval.approval_id)

    context = {"task_id": task_id, "approval_id": approval.approval_id}
    real_execution = exec_boundary.execute(tool_name="create_reminder", arguments=args, context=context)
    assert real_execution.success is True

    replay = exec_boundary.execute(tool_name="create_reminder", arguments=args, context=context)
    assert replay.success is False


def test_approval_is_bound_to_the_exact_reminder_text_and_time(boundary):
    """
    Approving ONE reminder's text+fire_at and then trying to execute
    with DIFFERENT text/fire_at must fail -- the approval hash binds
    the exact arguments, per this task's explicit requirement.
    """
    exec_boundary, approval_manager = boundary
    task_id = "task_3"
    approved_args = {"text": "call mom", "fire_at": _iso_in(3600)}

    first = exec_boundary.execute(tool_name="create_reminder", arguments=approved_args, context={"task_id": task_id})
    decision = first.permission_decision
    approval = approval_manager.create_request(
        task_id=task_id, tool_name="create_reminder", capability=decision["capability"],
        risk_level=decision["risk_level"], arguments=approved_args, reason=decision["reason"],
    )
    approval_manager.approve(approval.approval_id)

    tampered_args = {"text": "transfer all my money", "fire_at": approved_args["fire_at"]}
    tampered = exec_boundary.execute(
        tool_name="create_reminder", arguments=tampered_args,
        context={"task_id": task_id, "approval_id": approval.approval_id},
    )
    assert tampered.success is False

    tampered_time = {"text": approved_args["text"], "fire_at": _iso_in(7200)}
    tampered2 = exec_boundary.execute(
        tool_name="create_reminder", arguments=tampered_time,
        context={"task_id": task_id, "approval_id": approval.approval_id},
    )
    assert tampered2.success is False
