"""
Unit tests for the Model Gateway and Model Provider Abstraction (app/model_gateway.py).
Fast, zero-API-cost tests verifying provider selection, configuration,
GroqProvider, OllamaProvider, NativeOllamaChatModel, capabilities, error handling,
and usage statistics tracking with mocked network calls.
"""

import os
from unittest.mock import MagicMock, patch
import pytest
import requests

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from app.model_gateway import (
    BaseModelProvider,
    CAPABILITY_STRUCTURED_OUTPUT,
    CAPABILITY_TEXT,
    CAPABILITY_VISION,
    CapabilityNotSupportedError,
    ConfigurationError,
    GroqProvider,
    ModelGateway,
    ModelGatewayError,
    ModelUnavailableError,
    NativeOllamaChatModel,
    OllamaProvider,
    ProviderUnavailableError,
    classify_task,
    describe_image,
    get_active_provider,
    get_capabilities,
    get_llm,
    get_provider,
    get_usage_stats,
    reset_usage_stats,
)


# ── Configuration & Provider Selection Tests ─────────────────────────────────
def test_default_provider_is_groq():
    with patch.dict(os.environ, {}, clear=True):
        gateway = ModelGateway()
        provider = gateway.get_active_provider()
        assert isinstance(provider, GroqProvider)
        assert provider.name == "groq"


def test_provider_selection_via_env():
    with patch.dict(os.environ, {"ARK_MODEL_PROVIDER": "ollama"}):
        gateway = ModelGateway()
        provider = gateway.get_active_provider()
        assert isinstance(provider, OllamaProvider)
        assert provider.name == "ollama"


def test_unsupported_provider_raises_configuration_error():
    with patch.dict(os.environ, {"ARK_MODEL_PROVIDER": "non_existent_provider"}):
        gateway = ModelGateway()
        with pytest.raises(ConfigurationError) as exc_info:
            gateway.get_active_provider()
        assert "Unsupported model provider" in str(exc_info.value)


# ── Groq Provider Tests ──────────────────────────────────────────────────────
def test_groq_capabilities():
    provider = GroqProvider()
    caps = provider.capabilities
    assert CAPABILITY_TEXT in caps
    assert CAPABILITY_STRUCTURED_OUTPUT in caps
    assert CAPABILITY_VISION in caps


def test_groq_availability():
    with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_test_key"}):
        provider = GroqProvider()
        assert provider.is_available() is True

    with patch.dict(os.environ, {}, clear=True):
        provider = GroqProvider()
        assert provider.is_available() is False


def test_groq_missing_api_key_raises_configuration_error():
    with patch.dict(os.environ, {}, clear=True):
        provider = GroqProvider()
        with pytest.raises(ConfigurationError) as exc_info:
            provider.get_chat_model("simple_chat")
        assert "GROQ_API_KEY environment variable is not set" in str(exc_info.value)


def test_groq_tier_classification():
    provider = GroqProvider()
    with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_test_key"}):
        # Short simple_chat -> FAST tier
        tier, model, temp = provider._classify_model("simple_chat", text_length=50)
        assert tier == "FAST"
        assert temp == 0.7

        # Long simple_chat (>2000 chars) -> bumps to STRONG tier
        tier, model, temp = provider._classify_model("simple_chat", text_length=2500)
        assert tier == "STRONG"

        # answer_generation -> STRONG tier
        tier, model, temp = provider._classify_model("answer_generation", text_length=50)
        assert tier == "STRONG"
        assert temp == 0.3


def test_groq_describe_image_missing_key():
    with patch.dict(os.environ, {}, clear=True):
        provider = GroqProvider()
        res = provider.describe_image("test.png")
        assert "Error: GROQ_API_KEY is not set" in res


def test_groq_describe_image_missing_file():
    with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_test_key"}):
        provider = GroqProvider()
        res = provider.describe_image("non_existent_file.png")
        assert "Error: image file not found" in res


# ── Native Ollama Chat Model Tests ───────────────────────────────────────────
def test_ollama_message_conversion():
    model = NativeOllamaChatModel(model_name="llama3.2")
    messages = [
        SystemMessage(content="You are a helpful assistant."),
        HumanMessage(content="Explain relativity."),
        AIMessage(content="Relativity relates space and time."),
    ]
    converted = model._convert_messages(messages)
    assert len(converted) == 3
    assert converted[0] == {"role": "system", "content": "You are a helpful assistant."}
    assert converted[1] == {"role": "user", "content": "Explain relativity."}
    assert converted[2] == {"role": "assistant", "content": "Relativity relates space and time."}


@patch("requests.post")
def test_ollama_chat_model_successful_generation(mock_post):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "model": "llama3.2",
        "message": {"role": "assistant", "content": "Hello from local Ollama!"},
        "total_duration": 1200000000,
        "eval_count": 25,
        "eval_duration": 800000000,
    }
    mock_post.return_value = mock_resp

    model = NativeOllamaChatModel(model_name="llama3.2", base_url="http://localhost:11434")
    result = model.invoke([HumanMessage(content="Hi")])

    assert isinstance(result, AIMessage)
    assert result.content == "Hello from local Ollama!"
    assert result.response_metadata.get("eval_count") == 25
    assert result.response_metadata.get("model") == "llama3.2"

    mock_post.assert_called_once()
    args, kwargs = mock_post.call_args
    assert args[0] == "http://localhost:11434/api/chat"
    assert kwargs["json"]["model"] == "llama3.2"
    assert kwargs["json"]["messages"] == [{"role": "user", "content": "Hi"}]


@patch("requests.post")
def test_ollama_chat_model_connection_error_raises_provider_unavailable(mock_post):
    mock_post.side_effect = requests.exceptions.ConnectionError("Connection refused")

    model = NativeOllamaChatModel(model_name="llama3.2", base_url="http://localhost:11434")
    with pytest.raises(ProviderUnavailableError) as exc_info:
        model.invoke([HumanMessage(content="Hi")])

    assert "Ollama server is unreachable" in str(exc_info.value)


@patch("requests.post")
def test_ollama_chat_model_model_not_found_raises_model_unavailable(mock_post):
    mock_resp = MagicMock()
    mock_resp.status_code = 404
    mock_resp.text = "model 'llama3.2' not found"
    mock_post.return_value = mock_resp

    model = NativeOllamaChatModel(model_name="llama3.2")
    with pytest.raises(ModelUnavailableError) as exc_info:
        model.invoke([HumanMessage(content="Hi")])

    assert "Ollama model 'llama3.2' was not found" in str(exc_info.value)


# ── Ollama Provider Tests ────────────────────────────────────────────────────
@patch("requests.get")
def test_ollama_provider_availability(mock_get):
    provider = OllamaProvider()

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_get.return_value = mock_resp
    assert provider.is_available() is True

    mock_get.side_effect = requests.exceptions.ConnectionError("Offline")
    assert provider.is_available() is False


def test_ollama_provider_capabilities():
    provider = OllamaProvider()
    caps = provider.capabilities
    assert CAPABILITY_TEXT in caps
    assert CAPABILITY_STRUCTURED_OUTPUT in caps
    assert CAPABILITY_VISION in caps


def test_ollama_get_chat_model_returns_native_model():
    provider = OllamaProvider()
    chat_model = provider.get_chat_model("simple_chat", temperature=0.5)
    assert isinstance(chat_model, NativeOllamaChatModel)
    assert chat_model.temperature == 0.5


# ── Model Gateway Public Functions Tests ─────────────────────────────────────
def test_get_capabilities_public():
    with patch.dict(os.environ, {"ARK_MODEL_PROVIDER": "groq"}):
        caps = get_capabilities()
        assert CAPABILITY_TEXT in caps

    with patch.dict(os.environ, {"ARK_MODEL_PROVIDER": "ollama"}):
        caps = get_capabilities()
        assert CAPABILITY_TEXT in caps


def test_classify_task_backward_compatibility():
    tier, task, temp = classify_task("simple_chat")
    assert tier == "FAST"
    assert task == "simple_chat"
    assert temp == 0.7


def test_usage_tracking_preservation():
    reset_usage_stats()
    stats = get_usage_stats()
    assert stats["total_calls"] == 0
    assert stats["fast_calls"] == 0
    assert stats["strong_calls"] == 0
