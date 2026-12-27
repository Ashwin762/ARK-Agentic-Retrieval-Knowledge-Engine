"""
Tests the ask_about_screen approval card's privacy notice (STEP 3 of
the "fix tool-selection scaling and routing" task) -- the card must
plainly say the screenshot is sent to the model provider by default,
and must switch to a "stays local" notice when
ARK_SCREEN_READ_VISION_PROVIDER=ollama is configured. Also proves
app.screen_qa actually routes to the local provider in that case
(mocked -- no real Ollama server required).
"""

import pytest

from app.tool_registry import build_ask_about_screen_tool
import app.screen_qa as screen_qa


@pytest.fixture(autouse=True)
def _clear_vision_provider_env(monkeypatch):
    monkeypatch.delenv(screen_qa.VISION_PROVIDER_ENV_VAR, raising=False)


def test_default_approval_warning_says_sent_to_model_provider():
    tool = build_ask_about_screen_tool()
    warning = tool.definition.approval_warning
    assert "model provider" in warning.lower()
    assert "sent" in warning.lower()


def test_ollama_configured_approval_warning_says_local_not_sent(monkeypatch):
    monkeypatch.setenv(screen_qa.VISION_PROVIDER_ENV_VAR, "ollama")
    tool = build_ask_about_screen_tool()
    warning = tool.definition.approval_warning
    assert "locally" in warning.lower() or "local" in warning.lower()
    assert "not" in warning.lower() and "external" in warning.lower()


def test_approval_warning_is_live_not_cached_at_build_time(monkeypatch):
    """The SAME tool instance must reflect a later env change -- proves this is a live provider, not baked in at construction."""
    tool = build_ask_about_screen_tool()
    before = tool.definition.approval_warning
    monkeypatch.setenv(screen_qa.VISION_PROVIDER_ENV_VAR, "ollama")
    after = tool.definition.approval_warning
    assert before != after
    assert "local" in after.lower()


def test_uses_local_vision_provider_flag(monkeypatch):
    assert screen_qa.uses_local_vision_provider() is False
    monkeypatch.setenv(screen_qa.VISION_PROVIDER_ENV_VAR, "ollama")
    assert screen_qa.uses_local_vision_provider() is True
    monkeypatch.setenv(screen_qa.VISION_PROVIDER_ENV_VAR, "OLLAMA")  # case-insensitive
    assert screen_qa.uses_local_vision_provider() is True


def test_describe_image_routes_to_ollama_provider_when_configured(monkeypatch):
    monkeypatch.setenv(screen_qa.VISION_PROVIDER_ENV_VAR, "ollama")
    calls = {}

    class _FakeOllamaProvider:
        def describe_image_bytes(self, image_bytes, mime_type="image/png", prompt=None):
            calls["image_bytes"] = image_bytes
            calls["prompt"] = prompt
            return "local answer"

    monkeypatch.setattr("app.model_gateway.get_provider", lambda name: _FakeOllamaProvider())
    result = screen_qa._describe_image(b"PNGDATA", "what is this?")
    assert result == "local answer"
    assert calls["image_bytes"] == b"PNGDATA"
    assert calls["prompt"] == "what is this?"


def test_describe_image_routes_to_default_provider_when_not_configured(monkeypatch):
    calls = {}

    def fake_describe_image_bytes(image_bytes, mime_type="image/png", question=None):
        calls["image_bytes"] = image_bytes
        calls["question"] = question
        return "groq answer"

    monkeypatch.setattr("app.model_gateway.describe_image_bytes", fake_describe_image_bytes)
    result = screen_qa._describe_image(b"PNGDATA", "what is this?")
    assert result == "groq answer"
    assert calls["question"] == "what is this?"
