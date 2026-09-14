"""
Real, end-to-end integration test for the fourth real tool,
run_sandbox_python, which wraps the EXISTING, unmodified
app/code_executor.py -- the same execute_python_code() supervisor.py
already uses for LLM-generated code.

Proves, over real HTTP against the real production wiring:
  1. run_sandbox_python is capability PYTHON_EXECUTE -- already an
     approval_required capability in PermissionPolicy.default() before
     this tool ever existed -- so it genuinely pauses at
     WAITING_FOR_APPROVAL (ASK), not ALLOW.
  2. Approve -> resume -> the code actually runs for real: a real file
     with real content is verified on disk, not inferred from task status.
  3. code_executor.py's existing, UNMODIFIED AST-based import allowlist
     still rejects unsafe code -- even when reached through this brand
     new Agent Runtime path, not just when check_code_safety() is called
     directly -- and the existing audit log still records the rejection.

Built in-process (real TestClient, real ASGI routing, real business
logic -- same methodology as test_integration_policy_deny.py) so a real
pass-through spy can be attached to code_executor.execute_python_code()
itself, proving code_executor.py's real function was genuinely called
(not duplicated or reimplemented) and confirming exactly what it was
called with.

Marked @pytest.mark.integration: costs real Groq LLM calls (planning +
verification per task) and runs real Python subprocesses via
code_executor.py.
"""

import json
import os
import shutil
import subprocess
from datetime import date

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from app.tool_registry import ToolRegistry, build_run_sandbox_python_tool
from app.permission_engine import PermissionEngine, PermissionPolicy, Decision
from app.execution_boundary import ExecutionBoundary
from app.agent_runtime import AgentRuntime
from app.approval_manager import ApprovalManager
from app.local_agent import LocalAgentHost, HostConfig
from app.agent_communication import create_agent_api_router
from app import code_executor
from app.mcp_client import SANDBOX_DIR

pytestmark = pytest.mark.integration

_PLANNING_REFUSAL_SIGNATURE = "Generated plan is missing 'steps'"


def _npx_available() -> bool:
    npx_path = shutil.which("npx") or shutil.which("npx.cmd")
    if not npx_path:
        return False
    try:
        subprocess.run([npx_path, "--version"], capture_output=True, timeout=15)
        return True
    except Exception:
        return False


def _submit_task_with_retry(client: TestClient, payload: dict, max_attempts: int = 5) -> dict:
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


def _audit_log_path() -> str:
    # Mirrors code_executor._audit_log_path()'s own (unmodified) computation
    # for workdir=SANDBOX_DIR: a sibling 'data/' folder one level up.
    base_dir = os.path.dirname(os.path.normpath(os.path.abspath(SANDBOX_DIR)))
    return os.path.join(base_dir, "data", "execution_audit.jsonl")


def _read_audit_log() -> list:
    path = _audit_log_path()
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


@pytest.fixture
def run_python_stack():
    """Builds the real production stack in-process (same construction as api/main.py) so a real spy can be attached."""
    if not _npx_available():
        pytest.skip("npx/Node.js not found on PATH.")

    registry = ToolRegistry()
    registry.register(build_run_sandbox_python_tool())
    assert registry.has("run_sandbox_python")

    approval_manager = ApprovalManager()
    engine = PermissionEngine(PermissionPolicy.default(), approval_manager=approval_manager)
    boundary = ExecutionBoundary(registry, engine, approval_manager=approval_manager)
    runtime = AgentRuntime(boundary, registry, approval_manager=approval_manager)
    host = LocalAgentHost(runtime, config=HostConfig(), approval_manager=approval_manager)
    host.start()

    app = FastAPI()
    app.include_router(create_agent_api_router(host))
    client = TestClient(app)

    # Real pass-through spy on code_executor's OWN, unmodified function --
    # confirms it was genuinely called (and with what), not duplicated.
    calls = []
    real_execute = code_executor.execute_python_code

    def _spy_execute(code, workdir, *args, **kwargs):
        result = real_execute(code, workdir, *args, **kwargs)
        calls.append({"code": code, "workdir": workdir, "result": result})
        return result

    code_executor.execute_python_code = _spy_execute

    try:
        yield {"client": client, "calls": calls}
    finally:
        code_executor.execute_python_code = real_execute


def test_run_sandbox_python_allow_path_writes_real_file_after_approval(run_python_stack):
    client = run_python_stack["client"]
    calls = run_python_stack["calls"]
    today_filename = "today.txt"
    today_path = os.path.join(SANDBOX_DIR, today_filename)
    if os.path.exists(today_path):
        os.remove(today_path)

    try:
        # ── 1. Submit a task requiring run_sandbox_python ───────────────
        task_data = _submit_task_with_retry(
            client,
            {
                "goal": (
                    f"Write today's date to a file named '{today_filename}' in the "
                    f"sandbox using the run_sandbox_python tool."
                )
            },
        )
        print("\n=== 1. POST /api/v1/agent/tasks -> real response ===")
        print(task_data)

        # ── 2. Genuinely pauses at WAITING_FOR_APPROVAL (ASK, not ALLOW) ─
        assert task_data["status"] == "waiting_for_approval", task_data
        task_id = task_data["task_id"]
        approval_id = task_data["pending_approval_id"]
        assert approval_id

        approvals_resp = client.get("/api/v1/agent/approvals", params={"task_id": task_id})
        approval = [a for a in approvals_resp.json() if a["approval_id"] == approval_id][0]
        print("\n=== Real pending approval ===")
        print(approval)
        assert approval["tool_name"] == "run_sandbox_python"
        assert approval["capability"] == "python.execute"
        assert approval["risk_level"] == "medium"

        # ── 3. Approve ───────────────────────────────────────────────
        approve_resp = client.post(
            f"/api/v1/agent/approvals/{approval_id}/approve", json={"reason": "integration test approval"}
        )
        assert approve_resp.status_code == 200, approve_resp.text
        assert approve_resp.json()["status"] == "approved"

        # ── 4. Resume ────────────────────────────────────────────────
        resume_resp = client.post(f"/api/v1/agent/tasks/{task_id}/resume", json={"approval_id": approval_id})
        assert resume_resp.status_code == 200, resume_resp.text
        resumed_task = resume_resp.json()
        print("\n=== 4. POST /tasks/{id}/resume -> real response ===")
        print(resumed_task)
        assert resumed_task["status"] == "completed", (
            f"expected completed, got {resumed_task['status']!r}: {resumed_task.get('error')}"
        )

        # ── 5. The code actually ran for real: verify the file on disk ──
        assert os.path.exists(today_path), "the file was not actually written to disk"
        with open(today_path, "r", encoding="utf-8") as f:
            content = f.read().strip()
        print("\n=== 5. Real file content read back from disk ===")
        print(repr(content))
        assert content == date.today().isoformat(), (
            f"expected today's real date {date.today().isoformat()!r}, got {content!r}"
        )

        # ── code_executor.execute_python_code() was genuinely called ────
        assert calls, "code_executor.execute_python_code was never actually invoked"
        print("\n=== Real spy call into code_executor.execute_python_code ===")
        print({"code": calls[0]["code"], "workdir": calls[0]["workdir"], "result": calls[0]["result"]})
        assert calls[0]["workdir"] == SANDBOX_DIR
        assert calls[0]["result"]["success"] is True
        assert calls[0]["result"]["blocked"] is False
    finally:
        if os.path.exists(today_path):
            os.remove(today_path)


def test_run_sandbox_python_ast_safety_check_still_fires_through_agent_runtime(run_python_stack):
    client = run_python_stack["client"]
    calls = run_python_stack["calls"]

    audit_before = len(_read_audit_log())

    # ── 1. Submit a task whose natural implementation uses a disallowed
    # import (verified live, repeatedly, to reliably produce
    # "import os\nprint(os.getcwd())") ──────────────────────────────────
    task_data = _submit_task_with_retry(
        client,
        {"goal": "Use the run_sandbox_python tool to print the current working directory using Python's os module."},
    )
    print("\n=== 1. POST /api/v1/agent/tasks -> real response ===")
    print(task_data)

    assert task_data["status"] == "waiting_for_approval", task_data
    task_id = task_data["task_id"]
    approval_id = task_data["pending_approval_id"]

    approve_resp = client.post(
        f"/api/v1/agent/approvals/{approval_id}/approve", json={"reason": "approving to prove the AST check still fires"}
    )
    assert approve_resp.status_code == 200, approve_resp.text

    resume_resp = client.post(f"/api/v1/agent/tasks/{task_id}/resume", json={"approval_id": approval_id})
    assert resume_resp.status_code == 200, resume_resp.text
    resumed_task = resume_resp.json()
    print("\n=== POST /tasks/{id}/resume -> real response ===")
    print(resumed_task)

    # ── 2. The task must NOT complete -- code_executor.py's real,
    # unmodified check_code_safety() rejects it before execution ────────
    assert resumed_task["status"] != "completed", "unsafe code must never be allowed to run, even after approval"
    assert resumed_task["status"] == "failed"
    assert "disallowed import" in resumed_task["error"]
    assert "os" in resumed_task["error"]

    # ── 3. code_executor.execute_python_code() really was called (with
    # the real LLM-generated unsafe code), and it genuinely blocked it ───
    assert calls, "code_executor.execute_python_code was never actually invoked"
    print("\n=== Real spy call into code_executor.execute_python_code (unsafe code) ===")
    print({"code": calls[0]["code"], "workdir": calls[0]["workdir"], "result": calls[0]["result"]})
    assert "import os" in calls[0]["code"]
    assert calls[0]["result"]["blocked"] is True
    assert calls[0]["result"]["success"] is False

    # ── 4. The real, existing audit log recorded the rejection ──────────
    audit_after = _read_audit_log()
    print("\n=== Real audit log tail (execution_audit.jsonl) ===")
    for entry in audit_after[-3:]:
        print(entry)
    assert len(audit_after) > audit_before, "no new audit log entry was written for the rejected code"
    new_entries = audit_after[audit_before:]
    assert any(e["decision"] == "rejected" and "os" in e["reason"] for e in new_entries), (
        "audit log did not record a 'rejected' entry for the disallowed import"
    )
