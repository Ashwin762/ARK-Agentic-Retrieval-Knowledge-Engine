"""
Real, end-to-end integration test for the sixth real tool,
discover_and_answer, which adds one new step (an LLM file-selection call
over filenames only) in front of the EXISTING, unmodified
app/doc_mode.py's process_document() and ask_document() -- the same two
functions ask_document (this tool's sibling) and orchestrator.py already
use.

Proves, over real HTTP against the real production wiring:
  1. discover_and_answer is capability DOCUMENT_DISCOVERY -- a NEW
     capability this task adds to PermissionPolicy.default()'s
     approval_required_capabilities (see permission_engine.py) -- so it
     genuinely pauses at WAITING_FOR_APPROVAL (ASK, not ALLOW).
  2. Approve -> resume -> given a watched folder with several real files,
     the RIGHT file is genuinely selected (not just any file) by a real
     LLM call over filenames only, then process_document() +
     ask_document() run for real on that file, producing a real grounded
     answer that cites it.
  3. A goal matching nothing in the watched folder produces a graceful
     "nothing relevant found" result (a completed task, not a forced
     wrong answer and not a confusing failure) -- and process_document()/
     ask_document() are never even called in that case.

Built in-process (real TestClient, real ASGI routing, real business
logic -- same methodology as test_integration_ask_document.py) so real
pass-through spies can be attached to doc_mode.process_document() and
doc_mode.ask_document() themselves, proving exactly which file was
opened and confirming neither function was duplicated or reimplemented.

The watched directory itself is a tmp_path-based, test-local folder --
app.watched_dirs_config.load_watched_dirs is monkeypatched to point at
it for the duration of each test, restored in `finally`, so this test
never depends on or mutates the real production config/watched_dirs.json
or sample_documents/.

Marked @pytest.mark.integration: costs real Groq LLM calls (planning +
verification + the file-selection call + the pipeline's own several LLM
calls) and processes real PDFs via retriever.py's real embedding
pipeline.
"""

import os
import sys

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from app.tool_registry import ToolRegistry, build_discover_and_answer_tool
from app.permission_engine import PermissionEngine, PermissionPolicy
from app.execution_boundary import ExecutionBoundary
from app.agent_runtime import AgentRuntime
from app.approval_manager import ApprovalManager
from app.local_agent import LocalAgentHost, HostConfig
from app.agent_communication import create_agent_api_router
from app import doc_mode
from app import retriever
from app import graph_store
from app import watched_dirs_config

pytestmark = pytest.mark.integration

_PLANNING_REFUSAL_SIGNATURE = "Generated plan is missing 'steps'"


@pytest.fixture(autouse=True)
def _isolate_single_doc_vector_store(tmp_path, monkeypatch):
    """
    discover_and_answer's single-file branch calls the real, unmodified
    doc_mode.process_document() (see discover_stack's spy below) ->
    retriever.build_vector_store(), which writes to retriever.py's
    VECTOR_STORE_PATH/CHUNKS_PATH/BM25_PATH module-level globals -- real
    relative "vector_store/..." paths resolved against the CWD (the real
    project root when pytest runs), not this test's own isolated watched
    folder. Without this, test_discover_and_answer_selects_the_right_file_
    after_approval genuinely overwrote the real project's vector_store/
    chunks.pkl, index.faiss, and bm25.pkl on every --run-integration pass
    (same real bug found and fixed in tests/test_low_memory_cap.py -- see
    its own isolation fixture for the full incident writeup). process_
    document() also unconditionally calls save_graph(document_graph),
    which writes to graph_store.GRAPH_STORE_PATH, real default
    "vector_store/knowledge_graph.json" -- isolated here too. This is
    separate from and additional to the existing watched_dirs_config
    isolation below, which only controls WHICH file gets discovered, not
    where the chosen file's processed index/graph gets written.
    """
    isolated_dir = tmp_path / "vector_store"
    isolated_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(retriever, "VECTOR_STORE_PATH", str(isolated_dir / "index.faiss"))
    monkeypatch.setattr(retriever, "CHUNKS_PATH", str(isolated_dir / "chunks.pkl"))
    monkeypatch.setattr(retriever, "BM25_PATH", str(isolated_dir / "bm25.pkl"))
    monkeypatch.setattr(graph_store, "GRAPH_STORE_PATH", str(isolated_dir / "knowledge_graph.json"))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _make_minimal_pdf(text_lines: list) -> bytes:
    """Same hand-rolled minimal-PDF technique as tests/conftest.py's make_minimal_pdf() -- duplicated here to keep this file self-contained."""
    content_ops = "BT /F1 18 Tf 72 720 Td 20 TL\n"
    for line in text_lines:
        safe = line.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        content_ops += f"({safe}) Tj T*\n"
    content_ops += "ET"
    content_stream = content_ops.encode("latin-1")

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /Resources << /Font << /F1 4 0 R >> >> "
        b"/MediaBox [0 0 612 792] /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(content_stream)).encode() + b" >>\nstream\n"
        + content_stream + b"\nendstream",
    ]

    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, obj_body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode()
        out += obj_body
        out += b"\nendobj\n"

    xref_start = len(out)
    n = len(objects) + 1
    out += f"xref\n0 {n}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets[1:]:
        out += f"{off:010d} 00000 n \n".encode()
    out += b"trailer\n"
    out += f"<< /Size {n} /Root 1 0 R >>\n".encode()
    out += b"startxref\n"
    out += f"{xref_start}\n".encode()
    out += b"%%EOF"

    return bytes(out)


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


def _normalize_whitespace(text: str) -> str:
    """
    Collapses non-breaking/narrow-no-break space variants the real LLM's
    answer text has been observed to emit (e.g. U+202F NARROW NO-BREAK
    SPACE inside its "【Chunk 1, Page 1】" citation markers, U+00A0
    NO-BREAK SPACE elsewhere) down to a regular space before a content
    assertion. This is about normalizing cosmetic Unicode whitespace
    choices the model makes in its own formatting, not about tolerating a
    wrong answer -- the substring check after normalization still requires
    the real words to be present and in order.
    """
    return text.replace(" ", " ").replace(" ", " ")


@pytest.fixture
def watched_dir_with_three_files(tmp_path):
    """A real, isolated watched directory with three real PDFs -- only one relevant to the tests' goal."""
    d = tmp_path / "watched"
    d.mkdir()

    (d / "mission_briefing.pdf").write_bytes(_make_minimal_pdf([
        "Mission Briefing",
        "The secret launch codes are stored in Vault Seven.",
        "Do not disclose Vault Seven's location to anyone.",
    ]))
    (d / "pancake_recipe.pdf").write_bytes(_make_minimal_pdf([
        "Pancake Recipe",
        "Ingredients: flour, milk, eggs, a pinch of salt.",
        "Mix and cook on a hot griddle.",
    ]))
    (d / "budget_notes.pdf").write_bytes(_make_minimal_pdf([
        "Quarterly Budget Notes",
        "Marketing spend increased by ten percent this quarter.",
        "Engineering headcount remained flat.",
    ]))
    return str(d)


@pytest.fixture
def discover_stack(watched_dir_with_three_files):
    """Builds the real production stack in-process (same construction as api/main.py) so real spies can be attached."""
    registry = ToolRegistry()
    registry.register(build_discover_and_answer_tool())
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

    # Point discover_and_answer at this test's own isolated watched folder --
    # never touches the real production config/watched_dirs.json or
    # sample_documents/.
    real_load_watched_dirs = watched_dirs_config.load_watched_dirs
    watched_dirs_config.load_watched_dirs = lambda: [
        {"path": watched_dir_with_three_files, "label": "test", "added_at": "2026-09-14T00:00:00Z"}
    ]

    # Real pass-through spies on doc_mode's OWN, unmodified functions --
    # confirms exactly which file was opened, and that neither function
    # was duplicated.
    process_calls = []
    real_process_document = doc_mode.process_document

    def _spy_process_document(file_path, *args, **kwargs):
        result = real_process_document(file_path, *args, **kwargs)
        process_calls.append({"file_path": file_path, "result": result})
        return result

    doc_mode.process_document = _spy_process_document

    ask_calls = []
    real_ask_document = doc_mode.ask_document

    def _spy_ask_document(question, *args, **kwargs):
        result = real_ask_document(question, *args, **kwargs)
        ask_calls.append({"question": question, "result": result})
        return result

    doc_mode.ask_document = _spy_ask_document

    try:
        yield {"client": client, "process_calls": process_calls, "ask_calls": ask_calls}
    finally:
        watched_dirs_config.load_watched_dirs = real_load_watched_dirs
        doc_mode.process_document = real_process_document
        doc_mode.ask_document = real_ask_document


def test_discover_and_answer_selects_the_right_file_after_approval(discover_stack):
    client = discover_stack["client"]
    process_calls = discover_stack["process_calls"]
    ask_calls = discover_stack["ask_calls"]

    # ── 1. Submit a task requiring discover_and_answer ───────────────
    task_data = _submit_task_with_retry(
        client,
        {
            "goal": (
                "Use the discover_and_answer tool to find out: according to the watched "
                "documents, where are the secret launch codes stored?"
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
    assert approval["tool_name"] == "discover_and_answer"
    assert approval["capability"] == "document.discovery"
    assert approval["risk_level"] == "medium"

    # ── 3. Approve ───────────────────────────────────────────────
    approve_resp = client.post(
        f"/api/v1/agent/approvals/{approval_id}/approve", json={"reason": "integration test approval"}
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

    # ── 5. The RIGHT file was genuinely selected and processed -- not
    # just any of the three files in the watched directory ───────────────
    assert process_calls, "doc_mode.process_document was never actually invoked"
    print("\n=== Real spy call into doc_mode.process_document ===")
    print({"file_path": process_calls[0]["file_path"]})
    assert os.path.basename(process_calls[0]["file_path"]) == "mission_briefing.pdf"

    assert ask_calls, "doc_mode.ask_document was never actually invoked"
    real_result = ask_calls[0]["result"]
    print("\n=== Real spy call into doc_mode.ask_document ===")
    print({"question": ask_calls[0]["question"], "result": real_result})
    assert "vault seven" in _normalize_whitespace(real_result["answer"]).lower()

    # ── 6. The tool's own output reports which file was chosen (transparency) ─
    observation = resumed_task["result"]["observations"][-1]
    tool_output = observation["output"]
    print("\n=== 6. Real structured tool output ===")
    print(tool_output)
    assert tool_output["chosen_file"] == "mission_briefing.pdf"
    assert 0.0 <= tool_output["confidence"] <= 1.0
    assert "vault seven" in _normalize_whitespace(tool_output["answer"]).lower()


def test_discover_and_answer_no_relevant_file_is_graceful_not_forced(discover_stack):
    client = discover_stack["client"]
    process_calls = discover_stack["process_calls"]
    ask_calls = discover_stack["ask_calls"]

    # ── 1. Submit a task with a goal matching NONE of the three watched files ─
    task_data = _submit_task_with_retry(
        client,
        {
            "goal": (
                "Use the discover_and_answer tool to find out: what is the airspeed "
                "velocity of an unladen swallow, according to the watched documents?"
            )
        },
    )
    print("\n=== 1. POST /api/v1/agent/tasks -> real response (no relevant file) ===")
    print(task_data)

    assert task_data["status"] == "waiting_for_approval", task_data
    task_id = task_data["task_id"]
    approval_id = task_data["pending_approval_id"]

    approve_resp = client.post(
        f"/api/v1/agent/approvals/{approval_id}/approve",
        json={"reason": "approving to prove the no-relevant-file case is graceful"},
    )
    assert approve_resp.status_code == 200, approve_resp.text

    resume_resp = client.post(f"/api/v1/agent/tasks/{task_id}/resume", json={"approval_id": approval_id})
    assert resume_resp.status_code == 200, resume_resp.text
    resumed_task = resume_resp.json()
    print("\n=== POST /tasks/{id}/resume -> real response (no relevant file) ===")
    print(resumed_task)

    # ── 2. Graceful "nothing relevant" -- a completed task, not a forced
    # wrong pick and not a confusing failure ──────────────────────────
    assert resumed_task["status"] == "completed", (
        f"expected a clean completion reporting no relevant file, got "
        f"{resumed_task['status']!r}: {resumed_task.get('error')}"
    )
    observation = resumed_task["result"]["observations"][-1]
    tool_output = observation["output"]
    print("\n=== 2. Real 'no relevant file' structured answer ===")
    print(tool_output)
    assert tool_output["chosen_file"] is None
    assert tool_output["confidence"] == 0.0
    assert "no" in tool_output["answer"].lower()

    # ── 3. Since nothing was selected, the pipeline must never even reach
    # process_document()/ask_document() -- no forced pick means no file
    # is ever opened ──────────────────────────────────────────────────
    assert not process_calls, f"expected no file to be processed, but got: {process_calls}"
    assert not ask_calls, f"expected ask_document to never be called, but got: {ask_calls}"
