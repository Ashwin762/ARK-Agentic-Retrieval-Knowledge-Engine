"""
Unit tests for the FastAPI API layer (api/main.py, api/ark_adapter.py).
Fast, zero-API-cost tests verifying synchronous and SSE streaming contracts,
evidence items, verification metrics, knowledge gap indicators, and error handling.
"""

import json
from unittest.mock import patch
import pytest
from starlette.testclient import TestClient

from api.main import app

client = TestClient(app)


def test_health_check():
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["service"] == "ARK Engine API"


def test_chat_endpoint_success():
    mock_routed = {
        "category": "general_chat",
        "routing_reason": "Casual greeting",
        "result": "Hello! I am ARK, your AI assistant.",
    }

    with patch("api.ark_adapter.route_and_execute", return_value=mock_routed):
        payload = {
            "message": "Hello ARK",
            "conversation_history": [
                {"role": "user", "content": "Hi"}
            ]
        }
        response = client.post("/api/v1/chat", json=payload)
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        assert data["message"] == "Hello! I am ARK, your AI assistant."
        assert data["category"] == "general_chat"
        assert data["routing_reason"] == "Casual greeting"
        assert data["evidence"] == []
        assert data["verification"] is None
        assert data["knowledge_gap"] is None


def test_chat_endpoint_document_qa_evidence_and_verification():
    mock_routed = {
        "category": "document_qa",
        "routing_reason": "Question about document",
        "result": {
            "answer": "The transformer architecture uses self-attention mechanisms.",
            "confidence": 0.92,
            "sources": ["Chunk 1: Attention mechanisms...", "Chunk 2: Multi-head attention..."],
            "evaluation": {
                "passed": True,
                "scores": {
                    "faithfulness": 0.95,
                    "relevance": 0.90,
                    "completeness": 0.88,
                }
            },
            "knowledge_gap": False,
        },
    }

    with patch("api.ark_adapter.route_and_execute", return_value=mock_routed):
        payload = {
            "message": "How does transformer work?",
            "conversation_history": []
        }
        response = client.post("/api/v1/chat", json=payload)
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        assert data["message"] == "The transformer architecture uses self-attention mechanisms."
        assert data["category"] == "document_qa"
        assert data["confidence"] == 0.92

        # Evidence checks
        assert len(data["evidence"]) == 2
        assert data["evidence"][0]["source_type"] == "document"
        assert data["evidence"][0]["title"] == "Document Chunk #1"
        assert data["evidence"][0]["snippet"] == "Chunk 1: Attention mechanisms..."
        assert data["evidence"][0]["chunk_index"] == 1

        # Verification checks
        assert data["verification"] is not None
        assert data["verification"]["confidence"] == 0.92
        assert data["verification"]["faithfulness"] == 0.95
        assert data["verification"]["relevance"] == 0.90
        assert data["verification"]["completeness"] == 0.88
        assert data["verification"]["passed"] is True

        # Knowledge gap checks
        assert data["knowledge_gap"] is None  # No gap detected


def test_chat_endpoint_web_search_evidence():
    mock_routed = {
        "category": "web_search",
        "routing_reason": "Query requiring real-time web search",
        "result": {
            "answer": "Python 3.14 includes significant performance optimizations.",
            "confidence": 0.88,
            "sources": [
                {
                    "title": "Python 3.14 Release Notes",
                    "url": "https://docs.python.org/3.14/whatsnew",
                    "snippet": "Python 3.14 introduces new features including faster execution."
                }
            ],
            "knowledge_gap": False,
        },
    }

    with patch("api.ark_adapter.route_and_execute", return_value=mock_routed):
        payload = {
            "message": "What is new in Python 3.14?",
            "conversation_history": []
        }
        response = client.post("/api/v1/chat", json=payload)
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        assert data["category"] == "web_search"
        assert len(data["evidence"]) == 1
        assert data["evidence"][0]["source_type"] == "web"
        assert data["evidence"][0]["title"] == "Python 3.14 Release Notes"
        assert data["evidence"][0]["url"] == "https://docs.python.org/3.14/whatsnew"
        assert "faster execution" in data["evidence"][0]["snippet"]


def test_chat_endpoint_knowledge_gap_detected():
    mock_routed = {
        "category": "document_qa",
        "routing_reason": "Question about document",
        "result": {
            "answer": "The provided document does not mention quarterly financial projections.",
            "confidence": 0.25,
            "sources": [],
            "knowledge_gap": True,
            "gap_message": "ARK could not find relevant passages in the document.",
        },
    }

    with patch("api.ark_adapter.route_and_execute", return_value=mock_routed):
        payload = {
            "message": "What are the Q4 revenue projections?",
            "conversation_history": []
        }
        response = client.post("/api/v1/chat", json=payload)
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        assert data["confidence"] == 0.25
        assert data["knowledge_gap"] is not None
        assert data["knowledge_gap"]["detected"] is True
        assert data["knowledge_gap"]["message"] == "ARK could not find relevant passages in the document."


def test_chat_endpoint_error_handling():
    with patch("api.ark_adapter.route_and_execute", side_effect=RuntimeError("Test backend failure")):
        payload = {
            "message": "Trigger failure",
            "conversation_history": []
        }
        response = client.post("/api/v1/chat", json=payload)
        assert response.status_code == 500
        data = response.json()
        assert data["success"] is False
        assert data["message"] == "ARK execution failed."
        assert "Test backend failure" in data["error"]


def test_chat_stream_endpoint_emits_progress_and_complete_events():
    def mock_route_and_execute(user_input, uploaded_file_path=None, on_progress=None, conversation_history=None, on_token=None):
        if on_progress:
            on_progress("Routing", "document_qa — question about doc")
            on_progress("Retrieval", "Retrieving relevant chunks")
            on_progress("Synthesizing", "Generating answer")
            on_progress("Done", "document_qa")
        return {
            "category": "document_qa",
            "routing_reason": "question about doc",
            "result": {
                "answer": "Grounded answer from document.",
                "confidence": 0.95,
                "sources": ["Source chunk 1"],
            },
        }

    with patch("api.ark_adapter.route_and_execute", side_effect=mock_route_and_execute):
        payload = {
            "message": "What is in the document?",
            "conversation_history": []
        }
        response = client.post("/api/v1/chat/stream", json=payload)
        assert response.status_code == 200
        assert "text/event-stream" in response.headers["content-type"]

        content = response.text
        lines = content.strip().split("\n\n")

        events = []
        for line in lines:
            if not line.strip() or line.strip().startswith(":"):
                continue
            event_type = None
            data_val = None
            for subline in line.split("\n"):
                if subline.startswith("event:"):
                    event_type = subline.replace("event:", "").strip()
                elif subline.startswith("data:"):
                    data_val = json.loads(subline.replace("data:", "").strip())
            if event_type and data_val is not None:
                events.append((event_type, data_val))

        progress_events = [e for e in events if e[0] == "progress"]
        complete_events = [e for e in events if e[0] == "complete"]

        assert len(progress_events) == 4
        stages = [e[1]["stage"] for e in progress_events]
        assert stages == ["Routing", "Retrieval", "Synthesizing", "Done"]

        assert len(complete_events) == 1
        complete_data = complete_events[0][1]
        assert complete_data["success"] is True
        assert complete_data["message"] == "Grounded answer from document."
        assert complete_data["category"] == "document_qa"
        assert complete_data["confidence"] == 0.95
        assert len(complete_data["trace"]) == 4
        assert len(complete_data["evidence"]) == 1
        assert complete_data["evidence"][0]["source_type"] == "document"


def test_chat_stream_endpoint_emits_error_event_on_failure():
    with patch("api.ark_adapter.route_and_execute", side_effect=ValueError("Invalid input parameters")):
        payload = {
            "message": "Failing stream query",
            "conversation_history": []
        }
        response = client.post("/api/v1/chat/stream", json=payload)
        assert response.status_code == 200
        assert "text/event-stream" in response.headers["content-type"]

        content = response.text
        lines = content.strip().split("\n\n")

        error_events = []
        for line in lines:
            if not line.strip() or line.strip().startswith(":"):
                continue
            event_type = None
            data_val = None
            for subline in line.split("\n"):
                if subline.startswith("event:"):
                    event_type = subline.replace("event:", "").strip()
                elif subline.startswith("data:"):
                    data_val = json.loads(subline.replace("data:", "").strip())
            if event_type == "error":
                error_events.append(data_val)

        assert len(error_events) == 1
        assert error_events[0]["success"] is False
        assert "Invalid input parameters" in error_events[0]["error"]
