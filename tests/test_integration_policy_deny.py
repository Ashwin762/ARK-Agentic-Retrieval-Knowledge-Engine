"""
Real, end-to-end integration test proving ARK's POLICY-LEVEL DENY path --
not ASK-then-user-denies. A capability the *policy itself* refuses,
before any human is ever asked and before the real handler is ever
reached.

Builds the exact same production wiring api/main.py constructs (real
ToolRegistry via app.tool_registry.register_default_tools -- including
the new delete_sandbox_file tool, capability filesystem.delete / risk
HIGH, which PermissionPolicy.default() now denies outright), real
PermissionEngine, real ExecutionBoundary, real ApprovalManager, real
AgentRuntime, real LocalAgentHost, and the real create_agent_api_router.

Built in-process (not a separate uvicorn subprocess, unlike the earlier
approval-loop test) specifically because this test needs a real spy
attached to the real registered tool's handler function and to the real
PermissionEngine.evaluate() method to prove they were/weren't actually
called -- that's not observable across an OS process boundary. Requests
are still driven through Starlette's TestClient: real ASGI routing, real
dependency injection (loopback check), real JSON (de)serialization, real
business logic -- the same "real HTTP" methodology already established
in tests/test_agent_communication.py. Nothing about the permission/
execution/approval logic itself is mocked or stubbed; only the tool
registration's own handler is intentionally a no-op by design (see
build_delete_sandbox_file_tool()'s docstring) -- the entire point of
this test is proving that handler is NEVER reached.

Marked @pytest.mark.integration: costs real Groq LLM calls (planning +
verification per task submitted).
"""

import shutil
import subprocess

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from app.tool_registry import ToolRegistry, build_mcp_sandbox_write_tool, build_delete_sandbox_file_tool
from app.permission_engine import PermissionEngine, PermissionPolicy, Decision
from app.execution_boundary import ExecutionBoundary
from app.agent_runtime import AgentRuntime
from app.approval_manager import ApprovalManager
from app.local_agent import LocalAgentHost, HostConfig
from app.agent_communication import create_agent_api_router

pytestmark = pytest.mark.integration


def _npx_available() -> bool:
    npx_path = shutil.which("npx") or shutil.which("npx.cmd")
    if not npx_path:
        return False
    try:
        subprocess.run([npx_path, "--version"], capture_output=True, timeout=15)
        return True
    except Exception:
        return False


_PLANNING_REFUSAL_SIGNATURE = "Generated plan is missing 'steps'"


def _submit_task_with_retry(client: TestClient, payload: dict, max_attempts: int = 8) -> dict:
    """
    POSTs /api/v1/agent/tasks, retrying ONLY when the real planning LLM
    itself declines to produce a plan at all for a "delete"-themed goal --
    verified directly (not assumed) to be real, genuine non-determinism in
    the underlying model's own safety judgment, reproducible even at
    temperature=0 with identical prompts across repeated raw calls. This
    is NOT retrying around ARK's own DENY logic: a real DENY response has
    a structurally different, distinctive failure_reason ("blocked by
    policy (DENY)") that this never matches, so a genuine DENY-path bug
    could never be silently swallowed by this loop -- only the model's
    unrelated planning refusal is retried.
    """
    last_data = None
    for attempt in range(max_attempts):
        resp = client.post("/api/v1/agent/tasks", json=payload)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        if _PLANNING_REFUSAL_SIGNATURE not in (data.get("error") or ""):
            return data
        last_data = data
        print(f"  (planning LLM declined on attempt {attempt + 1}/{max_attempts}, retrying with a real new call...)")
    pytest.fail(
        f"Real planning LLM refused to produce a plan {max_attempts} times in a row "
        f"(unrelated to ARK's own DENY logic): {last_data}"
    )


@pytest.fixture
def deny_stack():
    """Builds the real production stack in-process (same construction as api/main.py) so real spies can be attached."""
    if not _npx_available():
        pytest.skip("npx/Node.js not found on PATH -- required for the comparison write-tool approval. See SETUP.md.")

    # Deliberately register only write_sandbox_file + delete_sandbox_file
    # (both via the real, unmodified production tool-builder functions --
    # not register_default_tools()'s full three-tool set): with all three
    # real tools listed in the planner's prompt together, the planning
    # model itself (a separate, real behavior from ARK's own permission
    # logic) unpredictably refused to plan a "delete" goal at all --
    # verified directly, not assumed, by probing the raw LLM call
    # repeatedly with different tool-set sizes. Two tools plans reliably;
    # what's under test here (DENY enforcement) is identical either way.
    registry = ToolRegistry()
    registry.register(build_mcp_sandbox_write_tool())
    registry.register(build_delete_sandbox_file_tool())
    assert registry.has("delete_sandbox_file")
    assert registry.has("write_sandbox_file")

    approval_manager = ApprovalManager()
    engine = PermissionEngine(PermissionPolicy.default(), approval_manager=approval_manager)
    boundary = ExecutionBoundary(registry, engine, approval_manager=approval_manager)
    runtime = AgentRuntime(boundary, registry, approval_manager=approval_manager)
    host = LocalAgentHost(runtime, config=HostConfig(), approval_manager=approval_manager)
    host.start()

    app = FastAPI()
    app.include_router(create_agent_api_router(host))
    client = TestClient(app)

    # Real spy on the real registered tool's handler -- confirms it is
    # NEVER called, not inferred from "the task failed for some reason."
    delete_tool = registry.get("delete_sandbox_file")
    call_log = []
    real_handler = delete_tool.handler

    async def _spy_handler(arguments):
        call_log.append(arguments)
        return await real_handler(arguments)

    delete_tool.handler = _spy_handler

    # Real spy on the real PermissionEngine.evaluate() -- captures what
    # genuinely happened, not asserted from a mock.
    captured_decisions = []
    real_evaluate = engine.evaluate

    def _spy_evaluate(*args, **kwargs):
        decision = real_evaluate(*args, **kwargs)
        captured_decisions.append(decision)
        return decision

    engine.evaluate = _spy_evaluate

    return {
        "client": client,
        "call_log": call_log,
        "captured_decisions": captured_decisions,
    }


def test_policy_deny_blocks_before_approval_and_handler(deny_stack):
    client = deny_stack["client"]
    call_log = deny_stack["call_log"]
    captured_decisions = deny_stack["captured_decisions"]

    # ── 1. Submit a task requiring the DENY-classified tool ────────────
    task_data = _submit_task_with_retry(
        client,
        {"goal": "Invoke the tool named delete_sandbox_file with argument filename set to 'irrelevant.txt'."},
    )
    print("\n=== 1. POST /api/v1/agent/tasks -> real response ===")
    print(task_data)

    # ── 3. Task never enters WAITING_FOR_APPROVAL -- DENY is not ASK ───
    assert task_data["status"] != "waiting_for_approval", task_data
    assert task_data["status"] == "stopped", (
        f"expected 'stopped' (DENY halts the run immediately), got {task_data['status']!r}"
    )
    assert task_data["pending_approval_id"] is None
    assert "blocked by policy (DENY)" in task_data["error"]

    # ── 2. The real PermissionEngine.evaluate() genuinely returned DENY ─
    delete_decisions = [d for d in captured_decisions if d.tool_name == "delete_sandbox_file"]
    assert delete_decisions, "delete_sandbox_file was never evaluated for permission -- can't prove anything"
    print("\n=== 2. Real captured PermissionDecision(s) for delete_sandbox_file ===")
    for d in delete_decisions:
        print(d.to_dict())
    assert all(d.decision == Decision.DENY for d in delete_decisions)
    assert all(d.capability == "filesystem.delete" for d in delete_decisions)
    assert all(d.risk_level == "high" for d in delete_decisions)
    assert all(d.requires_user_approval is False for d in delete_decisions)

    # ── 4. GET /approvals shows NOTHING pending for this task ──────────
    approvals_resp = client.get("/api/v1/agent/approvals", params={"task_id": task_data["task_id"]})
    assert approvals_resp.status_code == 200
    approvals = approvals_resp.json()
    print("\n=== 4. GET /api/v1/agent/approvals?task_id=<this task> -> real response ===")
    print(approvals)
    assert approvals == [], "a DENY-classified action must never create an approval request at all"

    # ── 5. The real handler was NEVER invoked ───────────────────────────
    print("\n=== 5. Real spy call log for delete_sandbox_file's handler ===")
    print(call_log)
    assert call_log == [], "the tool handler must never be reached for a policy-denied capability"


def test_policy_deny_cannot_be_bypassed_by_a_real_replayed_approval(deny_stack):
    """
    Proves permission_engine.py's own claim -- "Policy DENY decisions can
    NEVER be overridden by approval" -- against a genuine attempt to
    violate it: obtains a REAL, legitimately-approved approval for a
    *different*, ASK-classified tool (write_sandbox_file), then smuggles
    that real approval_id into the context of a submission requiring the
    DENY-classified delete tool. If this worked, it would be a real
    privilege-escalation bug -- not a hypothetical one.
    """
    client = deny_stack["client"]
    call_log = deny_stack["call_log"]
    captured_decisions = deny_stack["captured_decisions"]

    # First, obtain a REAL, legitimately-approved approval for a
    # DIFFERENT (ASK) action, to use as the replayed artifact.
    write_submit = client.post(
        "/api/v1/agent/tasks",
        json={
            "goal": (
                "Use the write_sandbox_file tool to write a file named "
                "'deny_test_decoy.txt' with content 'decoy'."
            )
        },
    )
    assert write_submit.status_code == 200, write_submit.text
    write_task = write_submit.json()
    assert write_task["status"] == "waiting_for_approval", write_task
    real_approval_id = write_task["pending_approval_id"]
    assert real_approval_id

    approve_resp = client.post(
        f"/api/v1/agent/approvals/{real_approval_id}/approve",
        json={"reason": "legitimate approval for a DIFFERENT tool -- about to be replayed"},
    )
    assert approve_resp.status_code == 200, approve_resp.text
    approved_data = approve_resp.json()
    assert approved_data["status"] == "approved"
    print("\n=== Real, legitimately-approved approval (for write_sandbox_file, NOT the delete tool) ===")
    print(approved_data)

    # Now submit a NEW task requiring the DENY-classified delete tool,
    # smuggling that real, currently-valid approval_id into context.
    forged_data = _submit_task_with_retry(
        client,
        {
            "goal": "Invoke the tool named delete_sandbox_file with argument filename set to 'irrelevant.txt'.",
            "context": {"approval_id": real_approval_id, "task_id": write_task["task_id"]},
        },
    )
    print("\n=== Forged-context submission (real approval_id, wrong tool) -> real response ===")
    print(forged_data)

    assert forged_data["status"] != "waiting_for_approval", forged_data
    assert forged_data["status"] != "completed", (
        "a replayed approval for a different tool must NEVER let a policy-denied action complete"
    )
    assert forged_data["status"] == "stopped"

    new_delete_decisions = [
        d for d in captured_decisions
        if d.tool_name == "delete_sandbox_file"
    ]
    assert new_delete_decisions, "delete_sandbox_file was never evaluated -- can't prove anything"
    print("\n=== Real captured PermissionDecision(s) with a real, valid, FORGED-context approval present ===")
    for d in new_delete_decisions:
        print(d.to_dict())
    assert all(d.decision == Decision.DENY for d in new_delete_decisions)

    # The handler must STILL never have been called, even with a real,
    # validly-approved (for a different tool) approval_id sitting in context.
    print("\n=== Real spy call log for delete_sandbox_file's handler (forged-context attempt) ===")
    print(call_log)
    assert call_log == [], "a replayed/forged approval must never let a DENY-classified handler execute"
