"""
Integration smoke tests for doc_mode.py's real pipeline: process a real
PDF, ask real questions, get real LLM-generated answers and evaluator
scores back. Makes real Groq API calls.

Run with: pytest --run-integration tests/test_integration_document_pipeline.py
"""

import pytest

from app.doc_mode import process_document, ask_document

pytestmark = pytest.mark.integration


def test_full_pipeline_real_pdf_real_question(sample_pdf_path):
    process_result = process_document(sample_pdf_path)
    assert process_result["success"] is True
    assert process_result["chunks"] > 0

    result = ask_document("What is the capital of France, according to this document?")

    assert result["answer"].strip() != ""
    assert 0.0 <= result["confidence"] <= 1.0
    assert len(result["sources"]) > 0
    assert isinstance(result["reflection_triggered"], bool)


def test_reflection_field_present_for_a_likely_low_confidence_question(sample_pdf_path):
    """
    Asks something the tiny sample document almost certainly doesn't
    cover, to exercise the low-confidence path. reflection_triggered is
    genuinely non-deterministic (depends on the evaluator's real score),
    so this only asserts the field exists and is a bool, and that the
    pipeline completes without raising -- not that reflection MUST fire.
    """
    process_result = process_document(sample_pdf_path)
    assert process_result["success"] is True

    result = ask_document("What was the exact GDP of Japan in 1987 according to this document?")

    assert isinstance(result["reflection_triggered"], bool)
    assert 0.0 <= result["confidence"] <= 1.0
    assert isinstance(result["knowledge_gap"], bool)
    assert result["answer"].strip() != ""
