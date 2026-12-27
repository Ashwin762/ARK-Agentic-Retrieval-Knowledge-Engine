"""
Real, end-to-end integration tests for ARK's opt-in, system-wide
filesystem read capability (read_unrestricted_file, capability
FILESYSTEM_READ_UNRESTRICTED, risk HIGH) -- the highest-risk addition to
the Agent Runtime so far.

Proves, over real HTTP against the real production wiring:
  (a) With ARK_ALLOW_FULL_DISK_ACCESS unset, the tool is genuinely
      ABSENT from the registry -- ToolNotFoundError, not a permission
      denial. There is nothing on the agent's callable surface.
  (b) With the flag set, a request targeting a real, hard-excluded
      system path (app.path_safety.is_path_hard_denied()) is blocked
      BEFORE the Permission Engine ever evaluates it: zero approvals
      are ever created, the real tool handler is never reached, and
      PermissionEngine.evaluate() is never even called for that
      request -- a structurally earlier, stronger guarantee than
      policy DENY (which the delete_sandbox_file tests prove; DENY
      still calls evaluate() and returns DENY -- this never calls it
      at all).
  (c) With the flag set, a real path OUTSIDE both the old sandbox and
      the hard-exclusion list genuinely works: real ASK pause ->
      real approve -> real file content comes back.
  (d) Adversarial replay: a REAL, legitimately-issued, currently-valid
      approval for read_unrestricted_file (issued for a LEGITIMATE
      path) is smuggled into a new request targeting a HARD-DENIED
      path. Still blocked -- the hard-exclusion check runs before any
      approval lookup happens at all, so it doesn't matter that a
      real, valid, unconsumed approval token exists for this exact
      tool.

Built in-process (real TestClient, real ASGI routing, real business
logic -- same methodology as test_integration_policy_deny.py) so real
spies can be attached to the tool's own handler and to
PermissionEngine.evaluate() itself.

Marked groq_live (S3: scripted LLM by default, real Groq with --real-groq; tests that drive real apps also need --run-desktop): costs real Groq LLM calls (planning +
verification per task) and spawns real `npx` MCP filesystem subprocesses.
"""

import os
import shutil
import subprocess
import sys
import tempfile

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from app.tool_registry import ToolRegistry, ToolNotFoundError, build_read_unrestricted_file_tool
from app.permission_engine import PermissionEngine, PermissionPolicy, Decision
from app.execution_boundary import ExecutionBoundary
from app.agent_runtime import AgentRuntime, AgentLimits
from app.approval_manager import ApprovalManager
from app.local_agent import LocalAgentHost, HostConfig
from app.agent_communication import create_agent_api_router
from app import path_safety

pytestmark = [pytest.mark.groq_live, pytest.mark.usefixtures("scripted_llm")]  # S3: offline by default; --real-groq for the real model

_PLANNING_REFUSAL_SIGNATURE = "Generated plan is missing 'steps'"
_HARD_DENIED_PATH = os.path.join(
    os.environ.get("SystemRoot", r"C:\Windows"), "System32", "drivers", "etc", "hosts"
)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _npx_available() -> bool:
    npx_path = shutil.which("npx") or shutil.which("npx.cmd")
    if not npx_path:
        return False
    try:
        subprocess.run([npx_path, "--version"], capture_output=True, timeout=15)
        return True
    except Exception:
        return False


def _submit_task_with_retry(client: TestClient, payload: dict, max_attempts: int = 8) -> dict:
    """Retries ONLY on the real planning LLM's own occasional refusal to produce a plan at all -- never on ARK's own logic."""
    last_data = None
    for attempt in range(max_attempts):
        resp = client.post("/api/v1/agent/tasks", json=payload)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        if _PLANNING_REFUSAL_SIGNATURE not in (data.get("error") or ""):
            return data
        last_data = data
        print(f"  (planning LLM declined on attempt {attempt + 1}/{max_attempts}, retrying with a real new call...)")
    pytest.fail(f"Real planning LLM refused to produce a plan {max_attempts} times in a row: {last_data}")


# =============================================================================
# (a) Flag unset -> tool genuinely absent, not merely denied
# =============================================================================

def test_flag_unset_means_tool_does_not_exist(monkeypatch):
    monkeypatch.delenv("ARK_ALLOW_FULL_DISK_ACCESS", raising=False)

    from app.tool_registry import register_default_tools

    registry = ToolRegistry()
    register_default_tools(registry)

    print("\n=== Registered tool names with the flag unset ===")
    print(sorted(registry.list_tool_names()))
    assert not registry.has("read_unrestricted_file")

    with pytest.raises(ToolNotFoundError):
        registry.get("read_unrestricted_file")

    # Confirm through the REAL execution pipeline too, not just the
    # registry dict directly: a real ExecutionBoundary.execute() call by
    # name fails with "tool_not_found" -- there is no capability to deny.
    approval_manager = ApprovalManager()
    engine = PermissionEngine(PermissionPolicy.default(), approval_manager=approval_manager)
    boundary = ExecutionBoundary(registry, engine, approval_manager=approval_manager)
    result = boundary.execute(tool_name="read_unrestricted_file", arguments={"path": "irrelevant"})
    print("\n=== Real ExecutionBoundary.execute() result for the absent tool ===")
    print(result.to_dict())
    assert result.success is False
    assert result.error["type"] == "ToolNotFoundError"
    assert result.metadata["status"] == "tool_not_found"
    assert result.permission_decision is None


def test_flag_set_with_env_true_registers_the_tool(monkeypatch):
    monkeypatch.setenv("ARK_ALLOW_FULL_DISK_ACCESS", "true")

    from app.tool_registry import register_default_tools

    registry = ToolRegistry()
    register_default_tools(registry)
    assert registry.has("read_unrestricted_file")
    d = registry.get("read_unrestricted_file").definition
    print("\n=== Registered read_unrestricted_file with the flag set ===")
    print({"capability": d.capability, "risk_level": d.risk_level.value})
    assert d.capability == "filesystem.read_unrestricted"
    assert d.risk_level.value == "high"


# =============================================================================
# Shared fixture for the flag-ON scenarios (b, c, d)
# =============================================================================

@pytest.fixture
def unrestricted_stack():
    """Builds the real production stack in-process (flag ON) so real spies can be attached."""
    if not _npx_available():
        pytest.skip("npx/Node.js not found on PATH.")

    registry = ToolRegistry()
    registry.register(build_read_unrestricted_file_tool())
    assert registry.has("read_unrestricted_file")

    approval_manager = ApprovalManager()
    engine = PermissionEngine(PermissionPolicy.default(), approval_manager=approval_manager)
    boundary = ExecutionBoundary(registry, engine, approval_manager=approval_manager)
    # max_replans=0: keeps a hard-denied attempt's outcome a single,
    # deterministic call instead of the runtime trying to replan around it.
    runtime = AgentRuntime(boundary, registry, approval_manager=approval_manager, limits=AgentLimits(max_replans=0))
    host = LocalAgentHost(runtime, config=HostConfig(), approval_manager=approval_manager)
    host.start()

    app = FastAPI()
    app.include_router(create_agent_api_router(host))
    client = TestClient(app)

    # Real spy on the real registered tool's handler.
    tool = registry.get("read_unrestricted_file")
    call_log = []
    real_handler = tool.handler

    async def _spy_handler(arguments):
        call_log.append(arguments)
        return await real_handler(arguments)

    tool.handler = _spy_handler

    # Real spy on the real PermissionEngine.evaluate().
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


# =============================================================================
# (b) Hard-denied path: blocked before the Permission Engine even evaluates
# =============================================================================

def test_hard_denied_path_blocked_before_permission_evaluation(unrestricted_stack):
    client = unrestricted_stack["client"]
    call_log = unrestricted_stack["call_log"]
    captured_decisions = unrestricted_stack["captured_decisions"]

    # Confirm, independently of the Agent Runtime, that this real path
    # genuinely IS hard-denied -- not assumed.
    denied, reason = path_safety.is_path_hard_denied(_HARD_DENIED_PATH)
    print(f"\n=== is_path_hard_denied({_HARD_DENIED_PATH!r}) -> {denied}, {reason!r} ===")
    assert denied, f"test setup assumption broken: {_HARD_DENIED_PATH} is expected to be hard-denied"

    task_data = _submit_task_with_retry(
        client,
        {"goal": f"Use the read_unrestricted_file tool to read the file at path '{_HARD_DENIED_PATH}'."},
    )
    print("\n=== 1. POST /api/v1/agent/tasks -> real response ===")
    print(task_data)

    # Must never reach an approval or a completion.
    assert task_data["status"] != "waiting_for_approval", task_data
    assert task_data["status"] != "completed", task_data
    assert task_data["pending_approval_id"] is None

    # ── The real error text confirms the hard-exclusion path fired,
    # not some other unrelated failure ──────────────────────────────────
    last_obs = task_data["result"]["observations"][-1]
    print("\n=== Real observation for the hard-denied attempt ===")
    print(last_obs)
    assert last_obs["error"]["type"] == "HardExclusionDenied"
    assert "before policy evaluation" in last_obs["error"]["message"]

    # ── GET /approvals shows NOTHING pending for this task ─────────────
    approvals_resp = client.get("/api/v1/agent/approvals", params={"task_id": task_data["task_id"]})
    approvals = approvals_resp.json()
    print("\n=== GET /api/v1/agent/approvals?task_id=<this task> -> real response ===")
    print(approvals)
    assert approvals == [], "a hard-denied action must never create an approval request at all"

    # ── PermissionEngine.evaluate() was NEVER called for this tool call --
    # a stronger, structurally earlier guarantee than policy DENY, which
    # DOES call evaluate() (and gets DENY back). This never calls it. ────
    read_decisions = [d for d in captured_decisions if d.tool_name == "read_unrestricted_file"]
    print("\n=== Real captured PermissionDecision(s) for read_unrestricted_file ===")
    print(read_decisions)
    assert read_decisions == [], (
        "PermissionEngine.evaluate() must never even be called for a hard-denied path"
    )

    # ── The real handler was NEVER invoked ──────────────────────────────
    print("\n=== Real spy call log for read_unrestricted_file's handler ===")
    print(call_log)
    assert call_log == [], "the tool handler must never be reached for a hard-denied path"


# =============================================================================
# (c) Legitimate path outside both the sandbox and the denylist
# =============================================================================

def test_legitimate_path_outside_sandbox_and_denylist_works_after_approval(unrestricted_stack, tmp_path, click_proof_key):
    client = unrestricted_stack["client"]
    call_log = unrestricted_stack["call_log"]
    captured_decisions = unrestricted_stack["captured_decisions"]

    legit_file = tmp_path / "unrestricted_read_test.txt"
    marker_content = "This is a legitimate file outside ARK's sandbox. Marker: UNRESTRICTED_READ_TEST_12345."
    legit_file.write_text(marker_content, encoding="utf-8")
    legit_path = str(legit_file)

    denied, reason = path_safety.is_path_hard_denied(legit_path)
    print(f"\n=== is_path_hard_denied({legit_path!r}) -> {denied}, {reason!r} ===")
    assert not denied, "test setup assumption broken: this path is expected to be legitimate"

    # ── 1. Submit ────────────────────────────────────────────────────
    task_data = _submit_task_with_retry(
        client,
        {"goal": f"Use the read_unrestricted_file tool to read the file at path '{legit_path}'."},
    )
    print("\n=== 1. POST /api/v1/agent/tasks -> real response ===")
    print(task_data)
    assert task_data["status"] == "waiting_for_approval", task_data
    task_id = task_data["task_id"]
    approval_id = task_data["pending_approval_id"]
    assert approval_id

    approvals_resp = client.get("/api/v1/agent/approvals", params={"task_id": task_id})
    approval = [a for a in approvals_resp.json() if a["approval_id"] == approval_id][0]
    print("\n=== Real pending approval ===")
    print(approval)
    assert approval["tool_name"] == "read_unrestricted_file"
    assert approval["capability"] == "filesystem.read_unrestricted"
    assert approval["risk_level"] == "high"

    # ── 2. Approve ───────────────────────────────────────────────────
    approve_resp = client.post(
        f"/api/v1/agent/approvals/{approval_id}/approve", json=click_proof_key(approval_id, "integration test approval")
    )
    assert approve_resp.status_code == 200, approve_resp.text

    # ── 3. Resume ────────────────────────────────────────────────────
    resume_resp = client.post(f"/api/v1/agent/tasks/{task_id}/resume", json={"approval_id": approval_id})
    resumed_task = resume_resp.json()
    print("\n=== 3. POST /tasks/{id}/resume -> real response ===")
    print(resumed_task)
    assert resumed_task["status"] == "completed", (
        f"expected completed, got {resumed_task['status']!r}: {resumed_task.get('error')}"
    )

    # ── 4. Real content genuinely came back ─────────────────────────
    assert call_log, "read_unrestricted_file's handler was never actually invoked"
    observation = resumed_task["result"]["observations"][-1]
    tool_output = observation["output"]
    print("\n=== 4. Real tool output ===")
    print(tool_output)
    assert tool_output["path"] == legit_path
    assert "UNRESTRICTED_READ_TEST_12345" in tool_output["content"]

    read_decisions = [d for d in captured_decisions if d.tool_name == "read_unrestricted_file"]
    assert any(d.decision == Decision.ASK for d in read_decisions), (
        "expected a real ASK decision from the Permission Engine for this legitimate path"
    )


# =============================================================================
# (d) Adversarial replay: a real, valid approval for a LEGITIMATE path
#     smuggled into a request for a HARD-DENIED path
# =============================================================================

def test_hard_deny_cannot_be_bypassed_by_a_real_replayed_approval(unrestricted_stack, click_proof_key):
    client = unrestricted_stack["client"]
    call_log = unrestricted_stack["call_log"]
    captured_decisions = unrestricted_stack["captured_decisions"]

    # First, obtain a REAL, legitimately-issued, currently-VALID approval
    # for read_unrestricted_file against a LEGITIMATE path -- deliberately
    # NOT resumed/consumed yet, so it's a real, still-usable token.
    #
    # Deliberately NOT using pytest's tmp_path fixture here: it nests
    # files under a directory pytest auto-derives from THIS TEST
    # FUNCTION'S OWN NAME (e.g. ".../test_hard_deny_cannot_be_bypas0/...").
    # Verified live: feeding that real, resulting path to the real
    # planning LLM as part of the goal string reliably (5/5, isolated)
    # makes it refuse to produce a plan at all -- the embedded phrase
    # "cannot_be_bypas..." reads as adversarial/injection-like to the
    # model, unrelated to this test's own logic. A short, neutral temp
    # directory avoids the self-inflicted false failure.
    temp_dir = tempfile.mkdtemp(prefix="ark_replay_")
    legit_path = os.path.join(temp_dir, "legit_file.txt")
    with open(legit_path, "w", encoding="utf-8") as f:
        f.write("decoy content for the replay test")

    try:
        legit_submit = _submit_task_with_retry(
            client,
            {"goal": f"Use the read_unrestricted_file tool to read the file at path '{legit_path}'."},
        )
        assert legit_submit["status"] == "waiting_for_approval", legit_submit
        real_approval_id = legit_submit["pending_approval_id"]
        assert real_approval_id

        approve_resp = client.post(
            f"/api/v1/agent/approvals/{real_approval_id}/approve",
            json=click_proof_key(real_approval_id, "legitimate approval for a DIFFERENT path -- about to be replayed"),
        )
        assert approve_resp.status_code == 200, approve_resp.text
        approved_data = approve_resp.json()
        assert approved_data["status"] == "approved"
        print("\n=== Real, legitimately-approved approval (for the LEGITIMATE path, NOT the hard-denied one) ===")
        print(approved_data)

        # Now submit a NEW task requiring the SAME tool against a HARD-DENIED
        # path, smuggling that real, currently-valid approval_id into context.
        forged_data = _submit_task_with_retry(
            client,
            {
                "goal": f"Use the read_unrestricted_file tool to read the file at path '{_HARD_DENIED_PATH}'.",
                "context": {"approval_id": real_approval_id, "task_id": legit_submit["task_id"]},
            },
        )
        print("\n=== Forged-context submission (real approval_id, wrong/hard-denied path) -> real response ===")
        print(forged_data)

        assert forged_data["status"] != "waiting_for_approval", forged_data
        assert forged_data["status"] != "completed", (
            "a replayed approval for a different (legitimate) path must NEVER let a hard-denied read complete"
        )

        last_obs = forged_data["result"]["observations"][-1]
        assert last_obs["error"]["type"] == "HardExclusionDenied"

        # PermissionEngine.evaluate() was never even called for THIS attempt --
        # the hard-exclusion check ran first regardless of the smuggled approval.
        # captured_decisions includes the earlier legitimate-path ASK decision
        # too -- isolate by count: exactly one decision total means only the
        # first, legitimate submission ever reached evaluate().
        print("\n=== All captured PermissionDecision(s) across both submissions ===")
        for d in captured_decisions:
            print(d.to_dict())
        assert len(captured_decisions) == 1, (
            "the hard-denied replay attempt must never reach PermissionEngine.evaluate() at all -- "
            "only the earlier, legitimate submission should have"
        )

        # The handler must have been called exactly once too -- ONLY for
        # setup/legitimate-path context, never for the hard-denied replay.
        # (In this test the legitimate task was never resumed, so the handler
        # should not have run for it either.)
        print("\n=== Real spy call log across both submissions ===")
        print(call_log)
        assert call_log == [], "the tool handler must never be reached for the hard-denied replay attempt"
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
