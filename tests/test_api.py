"""
Unit tests for the FastAPI API layer (api/main.py, api/ark_adapter.py).
Fast, zero-API-cost tests verifying synchronous and SSE streaming contracts and error handling.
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


def test_chat_endpoint_document_qa_shape():
    mock_routed = {
        "category": "document_qa",
        "routing_reason": "Question about document",
        "result": {
            "answer": "The transformer architecture uses self-attention.",
            "confidence": 0.92,
            "sources": ["Chunk 1 text..."],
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
        assert data["message"] == "The transformer architecture uses self-attention."
        assert data["category"] == "document_qa"
        assert data["confidence"] == 0.92
        assert len(data["metadata"]["sources"]) == 1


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
    def mock_route_and_execute(user_input, uploaded_file_path=None, on_progress=None, conversation_history=None):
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
