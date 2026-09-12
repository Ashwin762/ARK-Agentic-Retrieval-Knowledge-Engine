"""
Unit tests for the FastAPI API layer (api/main.py, api/ark_adapter.py).
Fast, zero-API-cost tests verifying request/response contracts and error handling.
"""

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
