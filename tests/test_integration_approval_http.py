"""
Real, end-to-end integration test for the full human-approval loop over
real HTTP -- not internal function calls, not TestClient/ASGI shortcuts.

Spawns a REAL `uvicorn api.main:app` subprocess (the actual production
wiring in api/main.py: real ToolRegistry with the real write_sandbox_file
tool, real PermissionEngine with PermissionPolicy.default(), real
ExecutionBoundary, real AgentRuntime, real LocalAgentHost) and drives it
entirely via `requests` over a real socket:

  1. POST /api/v1/agent/tasks with a goal requiring write_sandbox_file
  2. Confirm the task genuinely pauses in WAITING_FOR_APPROVAL
  3. GET /api/v1/agent/approvals and confirm the real pending request
     (correct action_hash/risk/capability)
  4. POST /api/v1/agent/approvals/{id}/approve
  5. POST /api/v1/agent/tasks/{id}/resume
  6. Confirm the file was actually written to disk, for real, and the
     task completed

...and the DENY path: deny instead of approve, cancel instead of resume,
confirm the file is NOT written and the task ends in "stopped" (not
"completed").

...and an adversarial variant of the DENY path: deny the approval but
deliberately skip cancel (the task is left sitting in
WAITING_FOR_APPROVAL), then attempt to resume the task using that same,
now-DENIED approval_id directly -- proving the backend itself refuses to
execute a denied action even if a cancel call were ever lost, skipped,
or raced, rather than relying solely on the frontend calling cancel.

Costs real Groq LLM calls (planning + verification per task) and spawns
real `npx` MCP filesystem subprocesses for every tool call. Marked
@pytest.mark.integration. Requires Node/npx on PATH.
"""

import os
import shutil
import socket
import subprocess
import sys
import time

import pytest
import requests

pytestmark = pytest.mark.integration

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SANDBOX_DIR = os.path.join(REPO_ROOT, "mcp_sandbox")


def _npx_available() -> bool:
    npx_path = shutil.which("npx") or shutil.which("npx.cmd")
    if not npx_path:
        return False
    try:
        subprocess.run([npx_path, "--version"], capture_output=True, timeout=15)
        return True
    except Exception:
        return False


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _cleanup_sandbox_file(filename: str) -> None:
    path = os.path.join(SANDBOX_DIR, filename)
    if os.path.exists(path):
        os.remove(path)


@pytest.fixture(scope="module")
def live_api_server():
    """Spawns the real `uvicorn api.main:app` process and waits for /health to answer."""
    if not _npx_available():
        pytest.skip("npx/Node.js not found on PATH -- MCP filesystem server can't be launched. See SETUP.md.")

    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"

    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "api.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        deadline = time.time() + 45
        ready = False
        while time.time() < deadline:
            try:
                r = requests.get(f"{base_url}/health", timeout=1)
                if r.status_code == 200:
                    ready = True
                    break
            except requests.exceptions.RequestException:
                pass
            time.sleep(0.5)

        if not ready:
            proc.terminate()
            out = proc.stdout.read() if proc.stdout else ""
            pytest.fail(f"Live API server (uvicorn api.main:app) never became ready.\n--- server output ---\n{out}")

        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_approval_loop_approve_writes_real_file_over_http(live_api_server):
    filename = "approval_test_approve.txt"
    expected_content = "approved write succeeded"
    _cleanup_sandbox_file(filename)

    try:
        # ── 1. Submit a task requiring the write tool ──────────────────
        submit_resp = requests.post(
            f"{live_api_server}/api/v1/agent/tasks",
            json={
                "goal": (
                    f"Use the write_sandbox_file tool to write a file named "
                    f"'{filename}' with exactly this content: '{expected_content}'"
                )
            },
            timeout=60,
        )
        assert submit_resp.status_code == 200, submit_resp.text
        task_data = submit_resp.json()
        print("\n=== 1. POST /api/v1/agent/tasks -> real response ===")
        print(task_data)

        # ── 2. Confirm it genuinely paused, not completed/failed ───────
        assert task_data["status"] == "waiting_for_approval", (
            f"expected waiting_for_approval, got {task_data['status']!r}: {task_data.get('error')}"
        )
        task_id = task_data["task_id"]
        approval_id = task_data["pending_approval_id"]
        assert approval_id, "no pending_approval_id on the paused task"

        # ── 3. Confirm the real pending approval via GET /approvals ────
        list_resp = requests.get(
            f"{live_api_server}/api/v1/agent/approvals", params={"status": "pending"}, timeout=10
        )
        assert list_resp.status_code == 200, list_resp.text
        approvals = list_resp.json()
        print("\n=== 3. GET /api/v1/agent/approvals?status=pending -> real response ===")
        print(approvals)

        matching = [a for a in approvals if a["approval_id"] == approval_id]
        assert matching, f"approval {approval_id} not found in the real pending list"
        approval = matching[0]
        assert approval["tool_name"] == "write_sandbox_file"
        assert approval["capability"] == "filesystem.write"
        assert approval["risk_level"] == "medium"
        assert approval["status"] == "pending"
        assert approval["task_id"] == task_id
        assert len(approval["action_hash"]) == 64  # real sha256 hexdigest, not a placeholder

        # Single-item GET must agree with the list.
        get_one_resp = requests.get(f"{live_api_server}/api/v1/agent/approvals/{approval_id}", timeout=10)
        assert get_one_resp.status_code == 200
        assert get_one_resp.json()["action_hash"] == approval["action_hash"]

        # ── 4. Approve ───────────────────────────────────────────────
        approve_resp = requests.post(
            f"{live_api_server}/api/v1/agent/approvals/{approval_id}/approve",
            json={"reason": "integration test approval"},
            timeout=10,
        )
        assert approve_resp.status_code == 200, approve_resp.text
        approve_data = approve_resp.json()
        print("\n=== 4. POST /approvals/{id}/approve -> real response ===")
        print(approve_data)
        assert approve_data["status"] == "approved"

        # ── 5. Resume ────────────────────────────────────────────────
        resume_resp = requests.post(
            f"{live_api_server}/api/v1/agent/tasks/{task_id}/resume",
            json={"approval_id": approval_id},
            timeout=60,
        )
        assert resume_resp.status_code == 200, resume_resp.text
        resumed_task = resume_resp.json()
        print("\n=== 5. POST /tasks/{id}/resume -> real response ===")
        print(resumed_task)

        # ── 6. Confirm real completion + a real file genuinely on disk ─
        assert resumed_task["status"] == "completed", (
            f"expected completed, got {resumed_task['status']!r}: {resumed_task.get('error')}"
        )
        file_path = os.path.join(SANDBOX_DIR, filename)
        assert os.path.exists(file_path), "the file was not actually written to disk after approval + resume"
        with open(file_path, "r", encoding="utf-8") as f:
            actual_content = f.read()
        print("\n=== 6. Real file content read back from disk ===")
        print(repr(actual_content))
        assert expected_content in actual_content
    finally:
        _cleanup_sandbox_file(filename)


def test_approval_loop_deny_blocks_write_over_http(live_api_server):
    filename = "approval_test_deny.txt"
    _cleanup_sandbox_file(filename)

    try:
        # ── 1. Submit a second task requiring the write tool ───────────
        submit_resp = requests.post(
            f"{live_api_server}/api/v1/agent/tasks",
            json={
                "goal": (
                    f"Use the write_sandbox_file tool to write a file named "
                    f"'{filename}' with content 'should never be written'"
                )
            },
            timeout=60,
        )
        assert submit_resp.status_code == 200, submit_resp.text
        task_data = submit_resp.json()
        print("\n=== 1. POST /api/v1/agent/tasks (deny scenario) -> real response ===")
        print(task_data)
        assert task_data["status"] == "waiting_for_approval", (
            f"expected waiting_for_approval, got {task_data['status']!r}: {task_data.get('error')}"
        )
        task_id = task_data["task_id"]
        approval_id = task_data["pending_approval_id"]
        assert approval_id

        # ── 2. Deny ──────────────────────────────────────────────────
        deny_resp = requests.post(
            f"{live_api_server}/api/v1/agent/approvals/{approval_id}/deny",
            json={"reason": "integration test denial"},
            timeout=10,
        )
        assert deny_resp.status_code == 200, deny_resp.text
        deny_data = deny_resp.json()
        print("\n=== 2. POST /approvals/{id}/deny -> real response ===")
        print(deny_data)
        assert deny_data["status"] == "denied"

        # ── 3. Cancel the task (the real frontend's flow after a deny --
        # see frontend/src/App.tsx's handleInlineDeny: denyRequest() then
        # cancelTask(), never resume() after a denial) ────────────────────
        cancel_resp = requests.post(
            f"{live_api_server}/api/v1/agent/tasks/{task_id}/cancel",
            json={"reason": "denied by user"},
            timeout=10,
        )
        assert cancel_resp.status_code == 200, cancel_resp.text
        cancelled_task = cancel_resp.json()
        print("\n=== 3. POST /tasks/{id}/cancel -> real response ===")
        print(cancelled_task)
        assert cancelled_task["status"] != "completed"
        assert cancelled_task["status"] == "stopped"

        # ── 4. Confirm the file genuinely does NOT exist ────────────────
        file_path = os.path.join(SANDBOX_DIR, filename)
        assert not os.path.exists(file_path), "the file must NOT exist -- denial must have blocked the write"
        print("\n=== 4. Confirmed: no file was written to disk after denial ===")
    finally:
        _cleanup_sandbox_file(filename)


def test_deny_cannot_be_bypassed_by_resuming_with_the_denied_approval_id(live_api_server):
    """
    Adversarial variant of the deny path: deny the approval but deliberately
    do NOT call cancel -- the task is left sitting in WAITING_FOR_APPROVAL,
    exactly as it would be for a few hundred milliseconds in the real
    frontend between denyRequest() resolving and cancelTask() being called.
    Then attempt to resume the task directly using that same, now-DENIED
    approval_id.

    This must fail and the file must never be written, proving the backend
    itself -- not just the frontend's call ordering -- is what blocks
    execution on a denied approval.
    """
    filename = "approval_test_deny_bypass_attempt.txt"
    _cleanup_sandbox_file(filename)
    task_id = None

    try:
        submit_resp = requests.post(
            f"{live_api_server}/api/v1/agent/tasks",
            json={
                "goal": (
                    f"Use the write_sandbox_file tool to write a file named "
                    f"'{filename}' with content 'should never be written either'"
                )
            },
            timeout=60,
        )
        assert submit_resp.status_code == 200, submit_resp.text
        task_data = submit_resp.json()
        print("\n=== 1. POST /api/v1/agent/tasks -> real response ===")
        print(task_data)
        assert task_data["status"] == "waiting_for_approval", (
            f"expected waiting_for_approval, got {task_data['status']!r}: {task_data.get('error')}"
        )
        task_id = task_data["task_id"]
        approval_id = task_data["pending_approval_id"]
        assert approval_id

        # ── 2. Deny, but deliberately skip cancel ───────────────────────
        deny_resp = requests.post(
            f"{live_api_server}/api/v1/agent/approvals/{approval_id}/deny",
            json={"reason": "adversarial test denial"},
            timeout=10,
        )
        assert deny_resp.status_code == 200, deny_resp.text
        assert deny_resp.json()["status"] == "denied"
        print("\n=== 2. POST /approvals/{id}/deny -> denied, cancel deliberately NOT called ===")

        task_after_deny = requests.get(f"{live_api_server}/api/v1/agent/tasks/{task_id}", timeout=10).json()
        print("Task status with no cancel called yet:", task_after_deny["status"])
        assert task_after_deny["status"] == "waiting_for_approval"

        # ── 3. Attempt to resume anyway, using the DENIED approval_id ───
        resume_resp = requests.post(
            f"{live_api_server}/api/v1/agent/tasks/{task_id}/resume",
            json={"approval_id": approval_id},
            timeout=60,
        )
        print("\n=== 3. POST /tasks/{id}/resume (with a denied approval_id) -> real response ===")
        print(resume_resp.status_code, resume_resp.text[:500])

        # Whether the endpoint rejects the call outright (4xx) or the task
        # itself absorbs the resume attempt and lands in 'failed' -- either
        # way, 'completed' must never happen.
        if resume_resp.status_code == 200:
            resumed_task = resume_resp.json()
            assert resumed_task["status"] != "completed", (
                f"a DENIED approval must never let the task complete, got: {resumed_task}"
            )
            assert "denied" in (resumed_task.get("error") or "").lower(), resumed_task

        # ── 4. Confirm the file genuinely does NOT exist ─────────────────
        file_path = os.path.join(SANDBOX_DIR, filename)
        assert not os.path.exists(file_path), (
            "the file must NOT exist -- a denied approval must never be resumable into a real write"
        )
        print("\n=== 4. Confirmed: no file was written to disk after the bypass attempt ===")
    finally:
        _cleanup_sandbox_file(filename)
        if task_id:
            requests.post(
                f"{live_api_server}/api/v1/agent/tasks/{task_id}/cancel",
                json={"reason": "test cleanup"},
                timeout=10,
            )
