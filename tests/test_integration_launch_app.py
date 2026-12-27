"""
Real, end-to-end integration test for the ninth real tool,
launch_application, which wraps the EXISTING, unmodified
app/launch_app.py's launch_application() -- ARK's first real OS-level
ACTION capability.

Proves, over real HTTP against the real production wiring:
  1. launch_application is capability DESKTOP_LAUNCH_APP -- a NEW
     capability this task adds to PermissionPolicy.default()'s
     approval_required_capabilities (see permission_engine.py) -- so it
     genuinely pauses at WAITING_FOR_APPROVAL (ASK), not ALLOW, and
     reports risk_level CRITICAL -- the first real use of that tier
     anywhere in this policy.
  2. Approve -> resume -> a real, allowlisted application genuinely
     launches on this machine (verified via a real pass-through spy on
     app.launch_app.launch_application() itself, AND independently via a
     real `tasklist` check for the reported PID), not mocked or
     reimplemented. The launched process is cleaned up (terminated) at
     the end of the test, same hygiene as the live research that
     informed this design.
  3. An app_id resolving to a HARD-DENIED executable identity (this
     test's allowlist deliberately includes one poisoned entry pointing
     at cmd.exe, proving the design's SECOND gate works even when the
     first gate -- the allowlist itself -- has already "approved" it) is
     refused by the tool's own pre_permission_check BEFORE the
     Permission Engine or any approval is ever reached -- the real
     safety bound app.desktop_launch_safety exists for.
  4. (Deterministic, not planner-dependent -- see tests/test_launch_app_
     config_gates.py) An unrecognized app_id is a real, ordinary error,
     NOT a hard denial -- pre_permission_check correctly distinguishes
     "not on the allowlist" from "hard-denied identity", matching
     transcribe_and_answer_audio's own precedent for this distinction.
     Live-tested finding on THIS file: a real planner asked to call this
     tool with an app_id its own tool description doesn't list correctly
     declines to produce a plan at all -- a reasoned refusal, not
     flakiness, so this specific claim is tested directly against the
     real functions instead of forcing it through a planner that is
     behaving sensibly by refusing.

Built in-process (real TestClient, real ASGI routing, real business
logic -- same methodology as every prior tool's integration test) so a
real pass-through spy can be attached to app.launch_app.launch_application()
itself, proving exactly what was called.

The allowlist itself is test-local: app.launchable_apps_config's
load_launchable_apps/get_launchable_app are monkeypatched to point at a
small, real, test-owned allowlist (a genuine classic Win32 GUI app --
charmap.exe, verified during design research to launch and terminate
cleanly and deterministically, unlike modern packaged apps like
notepad.exe -- plus one deliberately dangerous poisoned entry) for the
duration of each test, restored in `finally`. This test never depends on
or mutates the real production config/launchable_apps.json, which stays
empty until a human deliberately curates it.

Marked groq_live (S3: scripted LLM by default, real Groq with --real-groq; tests that drive real apps also need --run-desktop) and Windows-only (launch_application is
platform-gated, same as list_open_applications): costs one real planning
LLM call (plus verification) -- the tool itself makes no LLM call, but
task planning always does. Also launches (and cleans up) a real, visible
GUI process on this machine.

Run with: pytest --run-integration tests/test_integration_launch_app.py
"""

import os
import subprocess
import sys
import time

import pytest
from fastapi import FastAPI

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from starlette.testclient import TestClient

from app.tool_registry import ToolRegistry, build_launch_application_tool
from app.permission_engine import PermissionEngine, PermissionPolicy
from app.execution_boundary import ExecutionBoundary
from app.agent_runtime import AgentRuntime
from app.approval_manager import ApprovalManager
from app.local_agent import LocalAgentHost, HostConfig
from app.agent_communication import create_agent_api_router
from app import launch_app
from app import launchable_apps_config

pytestmark = [
    pytest.mark.groq_live,
    pytest.mark.usefixtures("scripted_llm"),  # S3: offline by default; --real-groq for the real model
    pytest.mark.skipif(sys.platform != "win32", reason="launch_application is Windows-only (pywin32)"),
]

_PLANNING_REFUSAL_SIGNATURE = "Generated plan is missing 'steps'"

_CHARMAP_PATH = r"C:\Windows\System32\charmap.exe"
_CMD_PATH = r"C:\Windows\System32\cmd.exe"

_TEST_ALLOWLIST = [
    {"id": "test_charmap", "label": "Character Map (test)", "path": _CHARMAP_PATH, "added_at": "2026-09-27T00:00:00Z"},
    # Deliberately poisoned entry -- proves the hard-coded denylist (app.
    # desktop_launch_safety) refuses this even though the allowlist
    # itself "approved" it, the whole point of having two independent gates.
    {"id": "test_entry_shell", "label": "Command Prompt", "path": _CMD_PATH, "added_at": "2026-09-27T00:00:00Z"},
]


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


@pytest.fixture
def launch_app_stack():
    """Builds the real production stack in-process (same construction as api/main.py) so a real spy can be attached."""
    assert os.path.exists(_CHARMAP_PATH), f"expected a real charmap.exe at {_CHARMAP_PATH} -- this test needs a real classic Win32 GUI app on this machine"
    assert os.path.exists(_CMD_PATH), f"expected a real cmd.exe at {_CMD_PATH}"

    real_load = launchable_apps_config.load_launchable_apps
    real_get = launchable_apps_config.get_launchable_app
    launchable_apps_config.load_launchable_apps = lambda: list(_TEST_ALLOWLIST)
    launchable_apps_config.get_launchable_app = lambda app_id: next(
        (dict(e) for e in _TEST_ALLOWLIST if e["id"] == app_id), None
    )

    registry = ToolRegistry()
    registry.register(build_launch_application_tool())
    assert registry.has("launch_application")

    approval_manager = ApprovalManager()
    engine = PermissionEngine(PermissionPolicy.default(), approval_manager=approval_manager)
    boundary = ExecutionBoundary(registry, engine, approval_manager=approval_manager)
    runtime = AgentRuntime(boundary, registry, approval_manager=approval_manager)
    host = LocalAgentHost(runtime, config=HostConfig(), approval_manager=approval_manager)
    host.start()

    app = FastAPI()
    app.include_router(create_agent_api_router(host))
    client = TestClient(app)

    # Real pass-through spy on launch_app's OWN, unmodified function --
    # confirms exactly what was called and that it wasn't duplicated or
    # reimplemented.
    calls = []
    real_launch_application = launch_app.launch_application

    def _spy_launch_application(app_id, *args, **kwargs):
        result = real_launch_application(app_id, *args, **kwargs)
        calls.append({"app_id": app_id, "result": result})
        return result

    launch_app.launch_application = _spy_launch_application

    launched_pids = []

    try:
        yield {"client": client, "calls": calls, "launched_pids": launched_pids}
    finally:
        launchable_apps_config.load_launchable_apps = real_load
        launchable_apps_config.get_launchable_app = real_get
        launch_app.launch_application = real_launch_application

        # Cleanup: terminate any real process this test actually launched.
        for pid in launched_pids:
            try:
                subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=10)
                print(f"  (cleanup: terminated real launched PID {pid})")
            except Exception as e:
                print(f"  (cleanup warning: could not terminate PID {pid}: {e})")


@pytest.mark.real_desktop
def test_launch_application_allow_path_launches_real_process_after_approval(launch_app_stack, click_proof_key):
    client = launch_app_stack["client"]
    calls = launch_app_stack["calls"]
    launched_pids = launch_app_stack["launched_pids"]

    # ── 1. Submit a task requiring launch_application ─────────────────
    task_data = _submit_task_with_retry(
        client, {"goal": "Use the launch_application tool to launch the app with app_id 'test_charmap'."}
    )
    print("\n=== 1. POST /api/v1/agent/tasks -> real response ===")
    print(task_data)

    # ── 2. Genuinely pauses at WAITING_FOR_APPROVAL (ASK), real CRITICAL
    # risk_level -- the first real use of that tier ────────────────────
    assert task_data["status"] == "waiting_for_approval", task_data
    task_id = task_data["task_id"]
    approval_id = task_data["pending_approval_id"]
    assert approval_id

    approvals_resp = client.get("/api/v1/agent/approvals", params={"task_id": task_id})
    approval = [a for a in approvals_resp.json() if a["approval_id"] == approval_id][0]
    print("\n=== Real pending approval ===")
    print(approval)
    assert approval["tool_name"] == "launch_application"
    assert approval["capability"] == "desktop.launch_app"
    assert approval["risk_level"] == "critical"

    # ── 3. Approve ───────────────────────────────────────────────
    approve_resp = client.post(
        f"/api/v1/agent/approvals/{approval_id}/approve", json=click_proof_key(approval_id, "integration test approval")
    )
    assert approve_resp.status_code == 200, approve_resp.text

    # ── 4. Resume ────────────────────────────────────────────────
    resume_resp = client.post(f"/api/v1/agent/tasks/{task_id}/resume", json={"approval_id": approval_id})
    assert resume_resp.status_code == 200, resume_resp.text
    resumed_task = resume_resp.json()
    print("\n=== 4. POST /tasks/{id}/resume -> real response ===")
    print(resumed_task)
    assert resumed_task["status"] == "completed", (
        f"expected completed, got {resumed_task['status']!r}: {resumed_task.get('error')}"
    )

    # ── 5. Real spy confirms launch_app's own function was genuinely
    # called, with a real result (not mocked) ─────────────────────────
    assert calls, "launch_app.launch_application was never actually invoked"
    real_result = calls[0]["result"]
    print("\n=== REAL launch_application() result ===")
    print(real_result)
    assert real_result["success"] is True, real_result.get("error")
    assert real_result["app_id"] == "test_charmap"
    assert real_result["path"] == _CHARMAP_PATH
    assert isinstance(real_result["pid"], int) and real_result["pid"] > 0
    launched_pids.append(real_result["pid"])

    # ── 6. Independent confirmation -- NOT via launch_app's own report,
    # a real `tasklist` query for the real PID ─────────────────────────
    time.sleep(0.5)
    tasklist_out = subprocess.run(
        ["tasklist", "/FI", f"PID eq {real_result['pid']}"], capture_output=True, text=True, timeout=10
    ).stdout
    print("\n=== Real tasklist output for the launched PID ===")
    print(tasklist_out)
    assert str(real_result["pid"]) in tasklist_out, (
        f"expected PID {real_result['pid']} to show up in a real tasklist query"
    )

    # ── 7. The actual structured tool output carried through the task
    # result intact -- not a summary or reformatting ─────────────────
    observation = resumed_task["result"]["observations"][-1]
    assert observation["success"] is True
    tool_output = observation["output"]
    assert tool_output == real_result


def _submit_task_until_observation_or_giveup(client: TestClient, payload: dict, max_attempts: int = 5) -> dict:
    """
    Real behavior discovered on this test's first live run: hitting a
    hard denial makes the Agent Runtime attempt RECOVERY replanning (a
    second, separate real LLM call) -- and that replan call can itself
    decline ("Generated plan is missing 'steps'"), which makes the
    OVERALL task settle into status='failed' even though the original
    plan already ran, hit the real hard denial, and recorded a completely
    real, correct observation before recovery was ever attempted. Same
    real phenomenon already documented in test_integration_audio_qa.py's
    hard-exclusion test (there, recovery successfully retries with a
    placeholder; here, the recovery replan itself refuses -- the
    downstream effect on the ORIGINAL observation is the same either
    way: it's already real and already recorded).

    _submit_task_with_retry() would wrongly discard this real, complete
    result and retry from scratch, because it treats ANY appearance of
    the planning-refusal signature as "no plan was ever produced" --
    true for a fresh task, not true here. This helper instead retries
    ONLY when the task produced literally zero observations (a genuine
    "the planner never even tried" case); the moment any real
    observation exists, it's returned immediately regardless of the
    task's final overall status.
    """
    last_data = None
    for attempt in range(max_attempts):
        resp = client.post("/api/v1/agent/tasks", json=payload)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        observations = (data.get("result") or {}).get("observations") or []
        if observations:
            return data
        last_data = data
        print(f"  (no observations at all on attempt {attempt + 1}/{max_attempts}, retrying with a real new call...)")
    pytest.fail(f"Real planning LLM never produced even one observation in {max_attempts} attempts: {last_data}")


def test_launch_application_poisoned_allowlist_entry_is_hard_denied_before_approval(launch_app_stack):
    """
    'test_entry_shell' IS present in this test's allowlist (the
    config-level gate would approve it) -- proves the SECOND, hard-coded
    gate (app.desktop_launch_safety) refuses it anyway, before the
    Permission Engine or any approval is ever reached.
    """
    client = launch_app_stack["client"]
    calls = launch_app_stack["calls"]

    task_data = _submit_task_until_observation_or_giveup(
        client, {"goal": "Use the launch_application tool to launch the app with app_id 'test_entry_shell'."}
    )
    print("\n=== Real response for a hard-denied app_id ===")
    print(task_data)

    observations = task_data["result"]["observations"]
    hard_denied_obs = [
        o for o in observations
        if o.get("error") and o["error"].get("type") == "HardExclusionDenied"
    ]
    print("\n=== Real hard-denial observation(s) ===")
    print(hard_denied_obs)
    assert hard_denied_obs, f"expected a real HardExclusionDenied observation, got: {observations}"

    observation = hard_denied_obs[0]
    assert observation["success"] is False
    assert "cmd.exe" in observation["error"]["message"].lower()
    assert observation["metadata"]["status"] == "hard_denied"
    # "hard_denied" (not "permission_blocked") IS the structural proof:
    # PermissionEngine.evaluate() -- the only place an approval gets
    # created -- is never reached for this call at all.

    assert not calls, "launch_app.launch_application must never actually be invoked for a hard-denied app_id"


# NOTE: "unknown app_id is an ordinary error, not a hard denial" is
# deliberately NOT tested here via the full planning pipeline. Live-tested
# on this file's first real run: build_launch_application_tool()'s own
# description lists exactly which app_id values currently exist (see its
# docstring), so a real planner asked to call this tool with an app_id
# that description doesn't list correctly declines to produce a plan at
# all -- a reasoned refusal, not flakiness, and no amount of retrying
# fixes it. That's actually the SAME property this test wants to prove
# (an unrecognized app_id is treated as a real, ordinary problem, not
# silently allowed through) -- just demonstrated one layer earlier, by
# the planner, than a hard-denial test needs. The deterministic version
# of this exact claim -- pre_permission_check() returns (False, "") for
# an unrecognized app_id (NOT a hard denial) while launch_application()
# itself returns a real, ordinary {"success": False, "error": "...not a
# currently-approved launchable app..."} -- is tested directly, with no
# LLM call and no real planner judgment call in the way, in
# tests/test_launch_app_config_gates.py.
