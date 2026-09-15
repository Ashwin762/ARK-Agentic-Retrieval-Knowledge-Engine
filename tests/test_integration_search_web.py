"""
Real, end-to-end integration test for the seventh real tool, search_web,
which wraps the EXISTING, already-working app/web_mode.py's ask_web() --
the same Serper-backed live search + LLM synthesis + real evaluator
scoring already used by orchestrator.py's web_search route, unmodified
and un-duplicated here.

Proves, over real HTTP against the real production wiring:
  1. search_web is capability WEB_SEARCH -- a NEW capability this task
     adds to PermissionPolicy.default()'s approval_required_capabilities
     (see permission_engine.py) -- so it genuinely pauses at
     WAITING_FOR_APPROVAL (ASK, not ALLOW).
  2. Approve -> resume -> a real Serper API call happens, real sources
     (real URLs) come back, and a real LLM-synthesized answer grounded
     in those live results is produced.
  3. The goal is genuinely time-sensitive ("today's top news headline")
     -- not something a static, training-data-only answer could get
     right -- so a real, non-empty set of real URLs is the actual proof
     this hit live search, not memory.

Built in-process (real TestClient, real ASGI routing, real business
logic -- same methodology as every prior tool's integration test) so a
real pass-through spy can be attached to web_mode.ask_web() itself,
proving web_mode.py's real function was genuinely called (not
duplicated or reimplemented) and confirming exactly what it returned.

Marked @pytest.mark.integration: costs a real Serper API call and real
Groq LLM calls (planning + verification + the pipeline's own answer
generation and evaluation calls).
"""

import sys

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from app.tool_registry import ToolRegistry, build_search_web_tool
from app.permission_engine import PermissionEngine, PermissionPolicy
from app.execution_boundary import ExecutionBoundary
from app.agent_runtime import AgentRuntime
from app.approval_manager import ApprovalManager
from app.local_agent import LocalAgentHost, HostConfig
from app.agent_communication import create_agent_api_router
from app import web_mode

pytestmark = pytest.mark.integration

_PLANNING_REFUSAL_SIGNATURE = "Generated plan is missing 'steps'"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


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
def search_web_stack():
    """Builds the real production stack in-process (same construction as api/main.py) so a real spy can be attached."""
    registry = ToolRegistry()
    registry.register(build_search_web_tool())
    assert registry.has("search_web")

    approval_manager = ApprovalManager()
    engine = PermissionEngine(PermissionPolicy.default(), approval_manager=approval_manager)
    boundary = ExecutionBoundary(registry, engine, approval_manager=approval_manager)
    runtime = AgentRuntime(boundary, registry, approval_manager=approval_manager)
    host = LocalAgentHost(runtime, config=HostConfig(), approval_manager=approval_manager)
    host.start()

    app = FastAPI()
    app.include_router(create_agent_api_router(host))
    client = TestClient(app)

    # Real pass-through spy on web_mode's OWN, unmodified function --
    # confirms it was genuinely called (and with what), not duplicated.
    calls = []
    real_ask_web = web_mode.ask_web

    def _spy_ask_web(question, *args, **kwargs):
        result = real_ask_web(question, *args, **kwargs)
        calls.append({"question": question, "result": result})
        return result

    web_mode.ask_web = _spy_ask_web

    try:
        yield {"client": client, "calls": calls}
    finally:
        web_mode.ask_web = real_ask_web


def test_search_web_allow_path_returns_real_live_results_after_approval(search_web_stack):
    client = search_web_stack["client"]
    calls = search_web_stack["calls"]

    # ── 1. Submit a task requiring a genuinely time-sensitive search --
    # not something a static, training-data-only answer could get right ─
    task_data = _submit_task_with_retry(
        client,
        {"goal": "Use the search_web tool to find out today's top news headline."},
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
    assert approval["tool_name"] == "search_web"
    assert approval["capability"] == "web.search"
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

    # ── 5. web_mode.ask_web() was genuinely called, real result ─────────
    assert calls, "web_mode.ask_web was never actually invoked"
    real_result = calls[0]["result"]
    print("\n=== Real spy call into web_mode.ask_web ===")
    print({"question": calls[0]["question"], "result": real_result})
    assert real_result["answer"].strip() != ""
    assert 0.0 <= real_result["confidence"] <= 1.0

    # ── 6. Real citations -- genuine URLs, not fabricated placeholders.
    # This is the actual proof of a live search, not a memory-based answer ─
    sources = real_result["sources"]
    print("\n=== 6. Real sources (citations) ===")
    for s in sources:
        print(f"  - {s.get('title')!r} -> {s.get('url')!r}")
    assert len(sources) > 0, "expected real web sources, got none -- this would mean no live search actually happened"
    assert all(s.get("url", "").startswith("http") for s in sources), (
        "expected real, well-formed URLs from a genuine live search"
    )

    # ── 7. The actual structured tool output survived intact through the
    # Agent Runtime -- not a summary or reformatting ─────────────────────
    observation = resumed_task["result"]["observations"][-1]
    assert observation["success"] is True
    tool_output = observation["output"]
    assert tool_output["answer"] == real_result["answer"]
    assert tool_output["sources"] == real_result["sources"]
    assert tool_output["confidence"] == real_result["confidence"]
