"""
Integration smoke tests: route_and_execute() end-to-end, for real, for
every one of the 6 categories. These make real Groq API calls (and, for
code_analysis, a real MCP/npx subprocess). The goal is confirming the
full Orchestrator -> backend wiring actually works, not re-verifying
logic already covered by the fast unit suite.

Run with: pytest --run-integration tests/test_integration_orchestrator.py
"""

import pytest

from app.orchestrator import route_and_execute

pytestmark = pytest.mark.integration


def test_general_chat_end_to_end():
    routed = route_and_execute("What is 2 + 2? Answer with just the number.")

    assert routed["category"] in ("general_chat",)  # unambiguous, no file, no special signal
    assert isinstance(routed["result"], str)
    assert routed["result"].strip() != ""


def test_web_search_end_to_end():
    routed = route_and_execute("What is today's top headline on the news right now?")

    assert routed["category"] in ("web_search", "general_chat")  # allow the documented fallback
    result = routed["result"]
    if routed["category"] == "web_search":
        assert isinstance(result, dict)
        assert result.get("answer", "").strip() != ""
        assert "sources" in result
        assert "confidence" in result
    else:
        assert isinstance(result, str) and result.strip() != ""


def test_image_analysis_end_to_end(sample_image_path):
    routed = route_and_execute("What does this image show?", uploaded_file_path=sample_image_path)

    assert routed["category"] == "image_analysis"
    result = routed["result"]
    assert isinstance(result, str)
    assert result.strip() != ""
    assert not result.startswith("Error:")


def test_code_analysis_end_to_end():
    routed = route_and_execute("Find potential security risks in this codebase")

    assert routed["category"] in ("code_analysis", "general_chat")
    result = routed["result"]
    if routed["category"] == "code_analysis":
        assert isinstance(result, dict)
        # Either a real analysis came back, or it failed cleanly (e.g. no npx) --
        # both are acceptable outcomes for this smoke test; a silent empty
        # success is not.
        if result.get("success"):
            assert result.get("analysis", "").strip() != ""
        else:
            assert result.get("error", "").strip() != ""


def test_data_task_end_to_end(sample_csv_path):
    routed = route_and_execute(
        "Analyze this data and write a one-line summary to a text file",
        uploaded_file_path=sample_csv_path,
    )

    assert routed["category"] == "data_task"
    result = routed["result"]
    assert isinstance(result, dict)
    assert isinstance(result.get("success"), bool)
    if result["success"]:
        assert isinstance(result.get("generated_files"), list)
    else:
        assert result.get("error", "").strip() != ""


def test_document_qa_end_to_end(sample_pdf_path):
    routed = route_and_execute(
        "What is the capital of France, according to this document?",
        uploaded_file_path=sample_pdf_path,
    )

    assert routed["category"] == "document_qa"
    result = routed["result"]
    assert isinstance(result, dict)
    assert result.get("answer", "").strip() != ""
    assert 0.0 <= result.get("confidence", -1) <= 1.0
    assert "sources" in result
