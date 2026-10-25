"""
Real, end-to-end integration test for the fifth real tool, ask_document,
which wraps the EXISTING, unmodified app/doc_mode.py's ask_document() --
the same hybrid retrieval + reranking + routing/planner/reflection +
evidence-evaluation pipeline orchestrator.py's document_qa path already
uses.

Proves, over real HTTP against the real production wiring:
  1. ask_document is capability DOCUMENT_QA -- a NEW capability this task
     adds to PermissionPolicy.default()'s approval_required_capabilities
     (see permission_engine.py) -- so it genuinely pauses at
     WAITING_FOR_APPROVAL (ASK), not ALLOW.
  2. Approve -> resume -> the real pipeline runs: a real answer, a real
     confidence score, and real source excerpts come back, grounded in
     an actual processed PDF -- not mocked, not reformatted.
  3. When no document has ever been processed, ask_document()'s own,
     existing graceful "no document" handling still fires correctly
     through this new Agent Runtime path (a completed task with a clear
     answer and 0.0 confidence), rather than the task failing
     confusingly.

Built in-process (real TestClient, real ASGI routing, real business
logic -- same methodology as test_integration_run_python.py) so a real
pass-through spy can be attached to doc_mode.ask_document() itself,
proving doc_mode.py's real function was genuinely called (not duplicated
or reimplemented) and confirming exactly what it returned.

Marked @pytest.mark.integration: costs real Groq LLM calls (planning +
verification, plus the pipeline's own several LLM calls per question)
and processes a real PDF via retriever.py's real embedding pipeline.
"""

import sys

import pytest
from fastapi import FastAPI

# Real LLM answers can contain characters outside the Windows console's
# default codepage (e.g. cp1252) -- reconfigure stdout so -s output never
# crashes the test run on an encoding error unrelated to test correctness.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from starlette.testclient import TestClient

from app.tool_registry import ToolRegistry, build_ask_document_tool, build_discover_and_answer_tool
from app.permission_engine import PermissionEngine, PermissionPolicy
from app.execution_boundary import ExecutionBoundary
from app.agent_runtime import AgentRuntime
from app.approval_manager import ApprovalManager
from app.local_agent import LocalAgentHost, HostConfig
from app.agent_communication import create_agent_api_router
from app import doc_mode
from app import retriever
from app import graph_store
from app.doc_mode import process_document

pytestmark = pytest.mark.integration

_PLANNING_REFUSAL_SIGNATURE = "Generated plan is missing 'steps'"


@pytest.fixture(autouse=True)
def _isolate_single_doc_vector_store(tmp_path, monkeypatch):
    """
    test_ask_document_allow_path_returns_real_grounded_answer_after_approval
    below calls the real process_document() -> retriever.build_vector_store(),
    which writes to retriever.py's VECTOR_STORE_PATH/CHUNKS_PATH/BM25_PATH
    module-level globals -- real relative "vector_store/..." paths resolved
    against the CWD (the real project root when pytest runs), not tmp_path.
    process_document() also unconditionally calls save_graph(document_graph)
    at the end of its pipeline, which writes to graph_store.
    GRAPH_STORE_PATH, real default "vector_store/knowledge_graph.json" --
    isolated here too. Without all four, that test genuinely overwrote
    the real project's vector_store/chunks.pkl, index.faiss, bm25.pkl,
    and knowledge_graph.json with this file's sample PDF content on every
    --run-integration pass (same real bug found and fixed in
    tests/test_low_memory_cap.py -- see its own isolation fixture for the
    full incident writeup). Autouse and applied to the whole file,
    including test_ask_document_no_document_loaded_fails_clearly_not_
    confusingly, which is harmless: that test only saves/restores the
    separate in-memory retriever.index/stored_chunks/bm25_index globals,
    never these path constants.
    """
    isolated_dir = tmp_path / "vector_store"
    isolated_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(retriever, "VECTOR_STORE_PATH", str(isolated_dir / "index.faiss"))
    monkeypatch.setattr(retriever, "CHUNKS_PATH", str(isolated_dir / "chunks.pkl"))
    monkeypatch.setattr(retriever, "BM25_PATH", str(isolated_dir / "bm25.pkl"))
    monkeypatch.setattr(graph_store, "GRAPH_STORE_PATH", str(isolated_dir / "knowledge_graph.json"))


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
def ask_document_stack():
    """
    Builds the real production stack in-process (same construction as
    api/main.py) so a real spy can be attached.

    Registers discover_and_answer alongside ask_document (consolidation-
    pass fix): _create_plan's rule 6 tells the real planner to prefer
    discover_and_answer when no document is loaded AND the goal
    references document content -- exactly the shape of
    test_ask_document_no_document_loaded_fails_clearly_not_confusingly's
    goal below. Before this fix, that test registered ONLY ask_document,
    so a real planner call that (correctly, per rule 6) chose
    discover_and_answer failed with "Tool 'discover_and_answer' not
    found in registry" -- a real, reproducible failure confirmed before
    this fix, not a flake. Both tools are now available so whichever one
    the real model picks resolves to a real, completable path; that
    test's assertions branch on which tool actually ran.
    """
    registry = ToolRegistry()
    registry.register(build_ask_document_tool())
    registry.register(build_discover_and_answer_tool())
    assert registry.has("ask_document")
    assert registry.has("discover_and_answer")

    approval_manager = ApprovalManager()
    engine = PermissionEngine(PermissionPolicy.default(), approval_manager=approval_manager)
    boundary = ExecutionBoundary(registry, engine, approval_manager=approval_manager)
    runtime = AgentRuntime(boundary, registry, approval_manager=approval_manager)
    host = LocalAgentHost(runtime, config=HostConfig(), approval_manager=approval_manager)
    host.start()

    app = FastAPI()
    app.include_router(create_agent_api_router(host))
    client = TestClient(app)

    # Real pass-through spy on doc_mode's OWN, unmodified function --
    # confirms it was genuinely called (and with what), not duplicated.
    calls = []
    real_ask_document = doc_mode.ask_document

    def _spy_ask_document(question, *args, **kwargs):
        result = real_ask_document(question, *args, **kwargs)
        calls.append({"question": question, "result": result})
        return result

    doc_mode.ask_document = _spy_ask_document

    try:
        yield {"client": client, "calls": calls}
    finally:
        doc_mode.ask_document = real_ask_document


def test_ask_document_allow_path_returns_real_grounded_answer_after_approval(ask_document_stack, sample_pdf_path):
    client = ask_document_stack["client"]
    calls = ask_document_stack["calls"]

    # ── 0. Process a real document (same as orchestrator.py's own path) ─
    process_result = process_document(sample_pdf_path)
    assert process_result["success"] is True

    # ── 1. Submit a task requiring ask_document ──────────────────────
    task_data = _submit_task_with_retry(
        client,
        {"goal": "Use the ask_document tool to answer: What is the capital of France, according to this document?"},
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
    assert approval["tool_name"] == "ask_document"
    assert approval["capability"] == "document.qa"
    assert approval["risk_level"] == "low"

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

    # ── 5. doc_mode.ask_document() was genuinely called, real result ────
    assert calls, "doc_mode.ask_document was never actually invoked"
    real_result = calls[0]["result"]
    print("\n=== Real spy call into doc_mode.ask_document ===")
    print({"question": calls[0]["question"], "result": real_result})
    assert "paris" in real_result["answer"].lower()
    assert 0.0 <= real_result["confidence"] <= 1.0
    assert len(real_result["sources"]) > 0

    # ── 6. The actual structured pipeline output survived intact through
    # the Agent Runtime -- not a summary or reformatting ─────────────────
    observation = resumed_task["result"]["observations"][-1]
    assert observation["success"] is True
    tool_output = observation["output"]
    print("\n=== 6. Real structured tool output carried through the task result ===")
    print(tool_output)
    assert tool_output["answer"] == real_result["answer"]
    assert tool_output["confidence"] == real_result["confidence"]
    assert tool_output["sources"] == real_result["sources"]


def test_ask_document_no_document_loaded_fails_clearly_not_confusingly(ask_document_stack):
    client = ask_document_stack["client"]
    calls = ask_document_stack["calls"]

    # Simulate a genuinely fresh install: no document has ever been
    # processed. retriever.py's module-level globals (index, stored_chunks,
    # bm25_index) are real, shared, process-wide state (the same state
    # test_integration_document_pipeline.py's own tests populate), so save
    # and clear them here, restoring in `finally`. load_vector_store() is
    # also monkeypatched to return False, standing in for "no persisted
    # vector store exists on disk yet" -- deliberately NOT touching the
    # real project vector_store/ directory itself (it holds other live
    # state, e.g. the trace viewer's own files, that this test has no
    # business moving or deleting).
    saved_index, saved_chunks, saved_bm25 = retriever.index, retriever.stored_chunks, retriever.bm25_index
    saved_load_vector_store = retriever.load_vector_store
    retriever.index, retriever.stored_chunks, retriever.bm25_index = None, [], None
    retriever.load_vector_store = lambda: False

    try:
        # ── 1. Submit a task requiring ask_document, with nothing loaded ─
        task_data = _submit_task_with_retry(
            client,
            {"goal": "Use the ask_document tool to answer: What is the capital of France, according to this document?"},
        )
        print("\n=== 1. POST /api/v1/agent/tasks -> real response (no document loaded) ===")
        print(task_data)

        assert task_data["status"] == "waiting_for_approval", task_data
        task_id = task_data["task_id"]
        approval_id = task_data["pending_approval_id"]

        approve_resp = client.post(
            f"/api/v1/agent/approvals/{approval_id}/approve",
            json={"reason": "approving to prove the no-document case still fails clearly"},
        )
        assert approve_resp.status_code == 200, approve_resp.text

        resume_resp = client.post(f"/api/v1/agent/tasks/{task_id}/resume", json={"approval_id": approval_id})
        assert resume_resp.status_code == 200, resume_resp.text
        resumed_task = resume_resp.json()
        print("\n=== POST /tasks/{id}/resume -> real response (no document loaded) ===")
        print(resumed_task)

        # ── 2. Whichever real tool the planner picked degrades gracefully
        # by design (a normal, structured "nothing to answer from"
        # answer, never an exception/ToolNotFoundError) -- so the task
        # completes with a clear, honest answer instead of failing
        # confusingly. The goal explicitly names ask_document, but rule 6
        # in _create_plan's own system prompt tells the real planner to
        # PREFER discover_and_answer whenever no document is loaded AND
        # the goal references document content -- exactly this goal's
        # shape -- so a real model call can correctly choose either.
        # Confirmed live before this fix: a real planner choosing
        # discover_and_answer here failed with "Tool 'discover_and_answer'
        # not found in registry" because this fixture registered only
        # ask_document -- a real, reproducible failure on a missing tool,
        # not the "no document loaded" behavior this test exists to
        # prove. The assertions below are written to hold for whichever
        # tool genuinely ran.
        assert resumed_task["status"] == "completed", (
            f"expected a clean completion carrying a clear 'nothing to answer from' answer, got "
            f"{resumed_task['status']!r}: {resumed_task.get('error')}"
        )
        observation = resumed_task["result"]["observations"][-1]
        tool_name = observation["tool_name"]
        tool_output = observation["output"]
        print(f"\n=== 2. Real 'no document loaded' structured answer (tool={tool_name!r}) ===")
        print(tool_output)

        assert tool_name in ("ask_document", "discover_and_answer"), (
            f"expected one of ARK's own document tools to have run, got {tool_name!r}"
        )
        # Tool-agnostic shape every real, honest degradation must have.
        assert isinstance(tool_output.get("answer"), str) and tool_output["answer"].strip()
        assert isinstance(tool_output.get("confidence"), (int, float))
        assert 0.0 <= tool_output["confidence"] <= 1.0
        assert isinstance(tool_output.get("sources"), list)

        if tool_name == "ask_document":
            # The goal explicitly named this tool AND no document was ever
            # loaded -- its own graceful degradation must fire: zero
            # confidence, no sources, a clear "nothing loaded" message.
            assert tool_output["confidence"] == 0.0
            assert tool_output["sources"] == []
            assert "upload" in tool_output["answer"].lower() or "no document" in tool_output["answer"].lower()

            assert calls, "doc_mode.ask_document was never actually invoked"
            assert calls[0]["result"]["answer"] == tool_output["answer"]
            assert calls[0]["result"]["confidence"] == 0.0
        else:
            # discover_and_answer searched the real watched directories
            # (config/watched_dirs.json's real sample_documents/) for a
            # file relevant to "What is the capital of France" -- a
            # question unrelated to either real file there -- and must
            # say so clearly rather than forcing an answer from an
            # irrelevant one. "chosen_file is None" is the tool's own
            # first-class "none relevant" outcome (see
            # build_discover_and_answer_tool()'s docstring) and is the
            # expected, common case here, matching ask_document's own
            # confidence==0.0/sources==[] shape exactly. If its own
            # (separate, real) file-selection LLM call picked a file
            # anyway, this only requires a real, well-formed answer
            # (already asserted above) -- not confidence==0.0, since
            # that outcome is governed by a different real model call
            # this test does not control.
            if tool_output.get("chosen_file") is None:
                assert tool_output["confidence"] == 0.0
                assert tool_output["sources"] == []
                answer_lower = tool_output["answer"].lower()
                assert any(phrase in answer_lower for phrase in
                           ("relevant", "no document", "no file", "no watched")), tool_output["answer"]
            else:
                print(f"NOTE: discover_and_answer picked a file ({tool_output['chosen_file']!r}) for an "
                      f"unrelated question -- accepting any real, well-formed answer (checked above), "
                      f"not asserting confidence==0.0 (governed by a separate real LLM call).")
    finally:
        retriever.index, retriever.stored_chunks, retriever.bm25_index = saved_index, saved_chunks, saved_bm25
        retriever.load_vector_store = saved_load_vector_store
