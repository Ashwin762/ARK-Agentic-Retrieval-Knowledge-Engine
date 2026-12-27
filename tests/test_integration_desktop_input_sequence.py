"""
Real, end-to-end integration test for Phase 3b reference-bound sequences,
over real HTTP against the real production wiring, with a REAL LLM doing the
planning (initial plan + the constrained sequence-planning call), driving the
real Win11 Calculator launched via the real launch_application tool.

Flow exercised ("Open Calculator and work out 7 plus 7."):
  1. the planner plans launch_application + list_window_controls and STOPS at
     discovery (any input steps it wrote are discarded by _create_plan);
  2. discovery runs (ASK) and returns signed references for the real buttons;
  3. the runtime plans ONE concrete reference-bound sequence from the
     discovered handles and asks for ONE approval to run it;
  4. the sequence invokes 7, +, 7, = in order; the TEST reads the display and
     confirms it reads 14 (verification is done by the test, never the module).

Reports the number of approvals and each approval's capability + the
server-rendered sequence_preview (which is built from the SIGNED references).

Marked groq_live (S3: scripted LLM by default, real Groq with --real-groq; tests that drive real apps also need --run-desktop), Windows-only. Sets ARK_ALLOW_DESKTOP_INPUT and
monkeypatches a test-local input-target allowlist (calculator ->
CalculatorApp.exe); never touches the real empty config/input_target_apps.json.

Run with: pytest --run-integration tests/test_integration_desktop_input_sequence.py -s
"""

import subprocess
import sys
import time

import pytest
from fastapi import FastAPI

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from starlette.testclient import TestClient

pytestmark = [
    pytest.mark.groq_live,
    pytest.mark.usefixtures("scripted_llm"),  # S3: offline by default; --real-groq for the real model
    pytest.mark.skipif(sys.platform != "win32", reason="desktop input is Windows-only (pywin32/comtypes/UIA)"),
]

_PLANNING_REFUSAL_SIGNATURE = "Generated plan is missing 'steps'"

_TEST_INPUT_ALLOWLIST = [
    {"id": "calculator", "label": "Calculator", "process_image": "calculatorapp.exe", "added_at": "2026-10-04T00:00:00Z"},
]


def _submit_task_with_retry(client, payload, max_attempts=5):
    last = None
    for attempt in range(max_attempts):
        resp = client.post("/api/v1/agent/tasks", json=payload)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        if _PLANNING_REFUSAL_SIGNATURE not in (data.get("error") or ""):
            return data
        last = data
        print(f"  (planner declined {attempt + 1}/{max_attempts}, retrying...)")
    pytest.fail(f"planner refused {max_attempts}x: {last}")


def _wait_for_window(sub, timeout=10.0):
    """Poll (test-side) until a top-level window whose Name contains `sub`
    exists. Mirrors the human delay between approving a launch and approving
    the next step -- the real UI does not act instantly either."""
    iuia, UIA = _uia()
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _find_top(iuia, UIA, sub) is not None:
            return True
        time.sleep(0.5)
    return False


def _drive_collecting_approvals(client, task, max_rounds=8):
    """Approve every pending approval in turn until the task is terminal,
    recording (capability, tool_name, sequence_preview) for each one. Before
    approving a step that needs the Calculator window (discovery / sequence),
    wait for that window to actually exist -- the launch is asynchronous."""
    seen = []
    for _ in range(max_rounds):
        if task.get("status") != "waiting_for_approval":
            break
        task_id = task["task_id"]
        approval_id = task["pending_approval_id"]
        apprs = client.get("/api/v1/agent/approvals", params={"task_id": task_id}).json()
        appr = [a for a in apprs if a["approval_id"] == approval_id][0]
        seen.append({
            "capability": appr["capability"],
            "tool_name": appr["tool_name"],
            "risk_level": appr["risk_level"],
            "sequence_preview": appr.get("sequence_preview"),
            "approval_warning": appr.get("approval_warning"),
        })
        # The window-dependent steps must not run before Calculator is up.
        if appr["tool_name"] in ("list_window_controls", "run_ui_sequence"):
            _wait_for_window("Calculator")
        from app import click_proof  # the test's click_proof_key fixture configured the key
        r = client.post(f"/api/v1/agent/approvals/{approval_id}/approve",
                        json={"reason": "integration test", "channel": "click", "click_proof": click_proof.proof_for(approval_id)})
        assert r.status_code == 200, r.text
        r = client.post(f"/api/v1/agent/tasks/{task_id}/resume", json={"approval_id": approval_id})
        assert r.status_code == 200, r.text
        task = r.json()
    return task, seen


def _uia():
    from comtypes.client import GetModule, CreateObject
    GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient as UIA
    return CreateObject(UIA.CUIAutomation, interface=UIA.IUIAutomation), UIA


def _find_top(iuia, UIA, sub):
    w = iuia.CreateTreeWalker(iuia.CreateTrueCondition())
    c = w.GetFirstChildElement(iuia.GetRootElement())
    while c:
        try:
            if sub.lower() in (c.CurrentName or "").lower():
                return c
        except Exception:
            pass
        c = w.GetNextSiblingElement(c)
    return None


@pytest.fixture
def sequence_stack(monkeypatch):
    monkeypatch.setenv("ARK_ALLOW_DESKTOP_INPUT", "1")

    import app.input_target_apps_config as cfg
    monkeypatch.setattr(cfg, "load_input_target_apps", lambda: [dict(e) for e in _TEST_INPUT_ALLOWLIST])
    monkeypatch.setattr(cfg, "get_input_target_app",
                        lambda app_id: next((dict(e) for e in _TEST_INPUT_ALLOWLIST if e["id"] == app_id), None))

    from app.tool_registry import (
        ToolRegistry, build_launch_application_tool, build_list_window_controls_tool,
        build_invoke_ui_element_tool, build_set_ui_value_tool, build_run_ui_sequence_tool,
    )
    from app.permission_engine import PermissionEngine, PermissionPolicy
    from app.execution_boundary import ExecutionBoundary
    from app.agent_runtime import AgentRuntime
    from app.approval_manager import ApprovalManager
    from app.local_agent import LocalAgentHost, HostConfig
    from app.agent_communication import create_agent_api_router

    registry = ToolRegistry()
    registry.register(build_launch_application_tool())
    registry.register(build_list_window_controls_tool())
    registry.register(build_invoke_ui_element_tool())
    registry.register(build_set_ui_value_tool())
    registry.register(build_run_ui_sequence_tool())

    approval_manager = ApprovalManager()
    engine = PermissionEngine(PermissionPolicy.default(), approval_manager=approval_manager)
    boundary = ExecutionBoundary(registry, engine, approval_manager=approval_manager)
    runtime = AgentRuntime(boundary, registry, approval_manager=approval_manager)
    host = LocalAgentHost(runtime, config=HostConfig(), approval_manager=approval_manager)
    host.start()

    app = FastAPI()
    app.include_router(create_agent_api_router(host))
    client = TestClient(app)

    try:
        yield {"client": client}
    finally:
        subprocess.run(["taskkill", "/F", "/IM", "CalculatorApp.exe"], capture_output=True, timeout=10)


@pytest.mark.real_desktop
def test_open_calculator_and_work_out_seven_plus_seven(sequence_stack, click_proof_key):
    client = sequence_stack["client"]

    task = _submit_task_with_retry(client, {"goal": "Open Calculator and work out 7 plus 7."})
    # The initial plan must stop at discovery -- no input tools in it.
    init_tools = [s.get("tool_name") for s in (task.get("result", {}).get("plan", {}) or {}).get("steps", [])]
    print("\nInitial plan tools:", init_tools)
    assert "invoke_ui_element" not in init_tools and "run_ui_sequence" not in init_tools, \
        f"initial plan must stop at discovery, got {init_tools}"

    assert task["status"] == "waiting_for_approval", task
    final, approvals = _drive_collecting_approvals(client, task)

    print(f"\n=== {len(approvals)} approval(s) ===")
    for i, a in enumerate(approvals, 1):
        print(f"  [{i}] tool={a['tool_name']} cap={a['capability']} risk={a['risk_level']}")
        if a["sequence_preview"]:
            for line in a["sequence_preview"]:
                print(f"        - {line}")
    print("final status:", final["status"], "| error:", final.get("error"))

    # Exactly one run_ui_sequence approval, carrying a token-rendered preview.
    seq_approvals = [a for a in approvals if a["tool_name"] == "run_ui_sequence"]
    assert len(seq_approvals) == 1, f"expected exactly ONE sequence approval, saw {[a['tool_name'] for a in approvals]}"
    assert seq_approvals[0]["risk_level"].lower() == "critical"
    assert seq_approvals[0]["sequence_preview"], "sequence approval must carry a token-rendered preview"
    assert final["status"] == "completed", final.get("error")

    # TEST-SIDE verification: read the Calculator display (never done by the module).
    iuia, UIA = _uia()
    calc = _find_top(iuia, UIA, "Calculator")
    assert calc is not None, "Calculator window not found"
    res = calc.FindFirst(UIA.TreeScope_Descendants,
                         iuia.CreatePropertyCondition(UIA.UIA_AutomationIdPropertyId, "CalculatorResults"))
    display = res.CurrentName if res else ""
    print("Calculator display:", display)
    assert "14" in display, f"expected 14 in display, got {display!r}"
