"""
Real, end-to-end integration test for Phase 2 multi-document storage
(app/multi_doc_store.py) and multi-document reasoning
(app.doc_mode.ask_across_documents), plus discover_and_answer's new
multi-file selection branch in app/tool_registry.py.

Proves two distinct things, both for real (real PDFs, real embedding
pipeline, real Groq LLM calls, nothing mocked):

  1. ask_across_documents() genuinely combines facts from TWO separate,
     independently-processed documents -- each with a fact the other
     document does not contain -- and the real answer draws on both,
     with source_documents correctly attributing which document each
     fact came from. Neither document's fact is present in any other
     shared test fixture in this suite (deliberately distinct from
     sample_pdf_path's France/mitochondria/photosynthesis content and
     from test_integration_discover_and_answer.py's Vault Seven /
     pancake / budget content), so a correct answer can only come from
     actually retrieving and merging both real documents.

  2. discover_and_answer's real LLM file-selection call, given a watched
     folder with three real files (two relevant, one a decoy), genuinely
     selects BOTH relevant files (not the decoy, not just one) when the
     goal requires combining them, and routes to ask_across_documents --
     proving the new multi-file branch fires correctly end to end, not
     just that the underlying function works when called directly.

Marked @pytest.mark.integration: costs real Groq LLM calls (file
selection + routing/planning/generation/verification) and processes
real PDFs via retriever.py's real embedding pipeline via
multi_doc_store.py.
"""

import asyncio
import json
import os
import shutil
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import multi_doc_store
from app.doc_mode import ask_across_documents
from app.tool_registry import build_discover_and_answer_tool
from app import watched_dirs_config

pytestmark = pytest.mark.integration

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _make_minimal_pdf(text_lines: list) -> bytes:
    """Same hand-rolled minimal-PDF technique as tests/conftest.py's make_minimal_pdf()."""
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


def _cleanup_indexed_document(doc_id: str) -> None:
    """Removes a doc_id's namespaced folder AND its documents_registry.json
    entry -- real cleanup of real on-disk state this test creates in the
    actual project vector_store/documents/, not a temp/isolated location
    (multi_doc_store.py has no env-var override for this, unlike
    graph_store.py's ARK_GRAPH_STORE_PATH)."""
    doc_dir = multi_doc_store._doc_dir(doc_id)
    if os.path.isdir(doc_dir):
        shutil.rmtree(doc_dir)

    data = multi_doc_store._load_registry()
    data["documents"] = [d for d in data.get("documents", []) if d.get("doc_id") != doc_id]
    multi_doc_store._save_registry(data)


@pytest.fixture
def two_distinct_fact_pdfs(tmp_path):
    """Two real PDFs with genuinely distinct, non-overlapping facts --
    neither fact appears in any other fixture in this test suite."""
    alpha_path = tmp_path / "project_greenlight_schedule.pdf"
    alpha_path.write_bytes(_make_minimal_pdf([
        "Project Greenlight Schedule",
        "The target launch date for Project Greenlight is March 3rd, 2027.",
        "All engineering milestones must be complete by February 2027.",
    ]))

    beta_path = tmp_path / "project_greenlight_staffing.pdf"
    beta_path.write_bytes(_make_minimal_pdf([
        "Project Greenlight Staffing",
        "The project lead for Project Greenlight is Dr. Elena Vasquez.",
        "The engineering team reports directly to her.",
    ]))

    return str(alpha_path), str(beta_path)


def test_ask_across_documents_combines_facts_from_both_real_documents(two_distinct_fact_pdfs):
    alpha_path, beta_path = two_distinct_fact_pdfs
    doc_ids = []

    try:
        # ── 1. Process both documents independently -- each gets its OWN
        # namespaced folder, neither touches the other's or the global
        # single-document state ──────────────────────────────────────────
        alpha_result = multi_doc_store.process_document_indexed(alpha_path)
        print("\n=== 1. process_document_indexed(alpha) -> real result ===")
        print(alpha_result)
        assert alpha_result["success"] is True
        doc_ids.append(alpha_result["doc_id"])

        beta_result = multi_doc_store.process_document_indexed(beta_path)
        print("\n=== 1. process_document_indexed(beta) -> real result ===")
        print(beta_result)
        assert beta_result["success"] is True
        doc_ids.append(beta_result["doc_id"])

        assert doc_ids[0] != doc_ids[1], "the two documents must get distinct doc_ids"

        # Each document's own folder genuinely exists on disk, independently.
        for doc_id in doc_ids:
            doc_dir = multi_doc_store._doc_dir(doc_id)
            assert os.path.exists(os.path.join(doc_dir, "index.faiss"))
            assert os.path.exists(os.path.join(doc_dir, "chunks.pkl"))
            assert os.path.exists(os.path.join(doc_dir, "meta.json"))

        registered = {d["doc_id"] for d in multi_doc_store.list_processed_documents()}
        assert set(doc_ids).issubset(registered)

        # ── 2. A single document's own retrieval only sees ITS OWN fact ──
        alpha_only = multi_doc_store.retrieve_from_document(doc_ids[0], "Who is the project lead?", top_k=3)
        print("\n=== 2. retrieve_from_document(alpha, 'Who is the project lead?') ===")
        print([r["chunk"] for r in alpha_only])
        assert not any("Vasquez" in r["chunk"] for r in alpha_only), (
            "alpha's own index must not contain beta's fact -- these must be genuinely separate stores"
        )

        # ── 3. Ask a question that can ONLY be correctly answered by
        # combining both documents ───────────────────────────────────────
        question = "According to the documents, who is the project lead for Project Greenlight, and what is its target launch date?"
        result = ask_across_documents(question, doc_ids)
        print("\n=== 3. ask_across_documents() -> real result ===")
        print(json.dumps(result, indent=2, ensure_ascii=False))

        answer_lower = result["answer"].lower()
        assert "vasquez" in answer_lower, "the answer must draw on beta's fact (the project lead)"
        assert "march 3" in answer_lower or "march 3rd" in answer_lower or "2027" in answer_lower, (
            "the answer must draw on alpha's fact (the launch date)"
        )

        # ── 4. Source attribution shows BOTH documents were actually used ──
        print("\n=== 4. source_documents (attribution) ===")
        print(result["source_documents"])
        assert os.path.basename(alpha_path) in result["source_documents"]
        assert os.path.basename(beta_path) in result["source_documents"]
        assert result["doc_ids"] == doc_ids

        assert 0.0 <= result["confidence"] <= 1.0
    finally:
        for doc_id in doc_ids:
            _cleanup_indexed_document(doc_id)


def test_discover_and_answer_selects_multiple_files_when_genuinely_needed(tmp_path, two_distinct_fact_pdfs):
    alpha_src, beta_src = two_distinct_fact_pdfs

    watched_dir = tmp_path / "watched_multi"
    watched_dir.mkdir()
    alpha_path = watched_dir / "project_greenlight_schedule.pdf"
    beta_path = watched_dir / "project_greenlight_staffing.pdf"
    shutil.copyfile(alpha_src, alpha_path)
    shutil.copyfile(beta_src, beta_path)

    # A decoy, irrelevant third file -- proves the selection is genuinely
    # picking the two relevant files, not just "select everything watched".
    decoy_path = watched_dir / "lunch_menu.pdf"
    decoy_path.write_bytes(_make_minimal_pdf([
        "Cafeteria Lunch Menu",
        "Monday: grilled cheese sandwich.",
        "Tuesday: tomato soup.",
    ]))

    real_load_watched_dirs = watched_dirs_config.load_watched_dirs
    watched_dirs_config.load_watched_dirs = lambda: [
        {"path": str(watched_dir), "label": "test", "added_at": "2026-09-15T00:00:00Z"}
    ]

    created_doc_ids = []
    try:
        tool = build_discover_and_answer_tool()
        goal = (
            "Using the watched documents, tell me who the project lead for "
            "Project Greenlight is and what its target launch date is."
        )
        tool_result = asyncio.run(tool.invoke_async({"goal": goal}))
        result = tool_result.to_dict()
        print("\n=== discover_and_answer (multi-file) -> real result ===")
        print(json.dumps(result, indent=2, ensure_ascii=False))
        assert result["success"] is True, result

        output = result["output"]

        # ── The real LLM selection must have picked BOTH relevant files,
        # and NOT the decoy ────────────────────────────────────────────
        chosen_files = output.get("chosen_files")
        print("\n=== chosen_files (real LLM selection) ===")
        print(chosen_files)
        assert chosen_files is not None, (
            f"expected the multi-file branch (chosen_files) to fire, got: {output}"
        )
        assert set(chosen_files) == {"project_greenlight_schedule.pdf", "project_greenlight_staffing.pdf"}
        assert "lunch_menu.pdf" not in chosen_files

        # ── The real answer draws on both real documents ─────────────────
        answer_lower = output["answer"].lower()
        assert "vasquez" in answer_lower
        assert "march 3" in answer_lower or "2027" in answer_lower

        # ── Source attribution ────────────────────────────────────────
        print("\n=== source_documents ===")
        print(output.get("source_documents"))
        assert "project_greenlight_schedule.pdf" in output.get("source_documents", [])
        assert "project_greenlight_staffing.pdf" in output.get("source_documents", [])

        created_doc_ids = output.get("doc_ids", [])
    finally:
        watched_dirs_config.load_watched_dirs = real_load_watched_dirs
        for doc_id in created_doc_ids:
            _cleanup_indexed_document(doc_id)
