"""
Deterministic tests of app/embedding_gateway.py (the swappable embedding-
provider layer, mirroring app/model_gateway.py's pattern).

Proves, without ever calling a real network/model:
  - get_embedder() returns the "local" provider by default and honors
    ARK_EMBEDDING_PROVIDER -- same env-var-driven selection as
    app.model_gateway.get_llm()'s ARK_MODEL_PROVIDER.
  - an unsupported provider name raises ConfigurationError.
  - the local provider's embed_text/embed_texts are a pure pass-through
    to app.embedder's EXISTING functions (never a reimplementation).
  - a mocked Jina API failure (429, 401, network error, unexpected
    response shape, mismatched vector count) surfaces a clear
    EmbeddingProviderError -- never a crash, never a silent empty/wrong
    result.
  - JinaEmbeddingProvider refuses with ConfigurationError if JINA_API_KEY
    is unset, before ever making a network call.

The real Jina API call (gated, needs a real JINA_API_KEY) is in
tests/test_integration_embedding_gateway.py.
"""

import numpy as np
import pytest
import requests

import app.embedding_gateway as eg


# ---------------------------------------------------------------------------
# Provider selection
# ---------------------------------------------------------------------------
def test_default_provider_is_local(monkeypatch):
    monkeypatch.delenv("ARK_EMBEDDING_PROVIDER", raising=False)
    provider = eg.get_embedder()
    assert provider.name == "local"


def test_env_var_selects_jina(monkeypatch):
    monkeypatch.setenv("ARK_EMBEDDING_PROVIDER", "jina")
    provider = eg.get_embedder()
    assert provider.name == "jina"


def test_env_var_is_case_insensitive_and_trimmed(monkeypatch):
    monkeypatch.setenv("ARK_EMBEDDING_PROVIDER", "  JINA  ")
    assert eg.get_embedder().name == "jina"


def test_explicit_provider_name_overrides_env_var(monkeypatch):
    monkeypatch.setenv("ARK_EMBEDDING_PROVIDER", "jina")
    assert eg.get_embedder("local").name == "local"


def test_unsupported_provider_name_raises_configuration_error(monkeypatch):
    monkeypatch.setenv("ARK_EMBEDDING_PROVIDER", "openai")
    with pytest.raises(eg.ConfigurationError, match="Unsupported embedding provider 'openai'"):
        eg.get_embedder()


# ---------------------------------------------------------------------------
# Local provider: pure pass-through to app.embedder, unchanged
# ---------------------------------------------------------------------------
def test_local_provider_embed_text_delegates_to_app_embedder(monkeypatch):
    import app.embedder as embedder

    sentinel = np.array([1.0, 2.0, 3.0], dtype=np.float32)
    monkeypatch.setattr(embedder, "embed_text", lambda text: sentinel)

    provider = eg.get_embedder("local")
    result = provider.embed_text("hello")
    assert result is sentinel


def test_local_provider_embed_texts_delegates_to_app_embedder(monkeypatch):
    import app.embedder as embedder

    sentinel = np.zeros((2, 3), dtype=np.float32)
    monkeypatch.setattr(embedder, "embed_texts", lambda texts: sentinel)

    provider = eg.get_embedder("local")
    result = provider.embed_texts(["a", "b"])
    assert result is sentinel


# ---------------------------------------------------------------------------
# Jina provider: missing key refuses before any network call
# ---------------------------------------------------------------------------
def test_jina_provider_refuses_without_api_key(monkeypatch):
    monkeypatch.delenv("JINA_API_KEY", raising=False)

    def _fail(*a, **k):
        raise AssertionError("must not make a network call without an API key")
    monkeypatch.setattr(requests, "post", _fail)

    provider = eg.JinaEmbeddingProvider()
    with pytest.raises(eg.ConfigurationError, match="JINA_API_KEY is not set"):
        provider.embed_text("hello")


# ---------------------------------------------------------------------------
# Jina provider: mocked failures surface a clear error, never a crash or
# silent wrong/empty result
# ---------------------------------------------------------------------------
class _FakeResponse:
    def __init__(self, status_code, json_data=None, text="", raise_on_json=False):
        self.status_code = status_code
        self._json_data = json_data
        self.text = text
        self._raise_on_json = raise_on_json

    def json(self):
        if self._raise_on_json:
            raise ValueError("not valid json")
        return self._json_data


def _provider_with_key(monkeypatch, key="jina_test_key"):
    monkeypatch.setenv("JINA_API_KEY", key)
    return eg.JinaEmbeddingProvider()


def test_jina_rate_limit_raises_clear_provider_error(monkeypatch):
    monkeypatch.setattr(requests, "post", lambda *a, **k: _FakeResponse(429, text="rate limited"))
    provider = _provider_with_key(monkeypatch)
    with pytest.raises(eg.EmbeddingProviderError, match="rate limit"):
        provider.embed_text("hello")


def test_jina_auth_failure_raises_clear_provider_error(monkeypatch):
    monkeypatch.setattr(requests, "post", lambda *a, **k: _FakeResponse(401, text="invalid key"))
    provider = _provider_with_key(monkeypatch)
    with pytest.raises(eg.EmbeddingProviderError, match="rejected the request"):
        provider.embed_text("hello")


def test_jina_dead_free_tier_403_raises_clear_provider_error(monkeypatch):
    """The scenario this whole layer exists for: a free tier dies mid-project."""
    monkeypatch.setattr(requests, "post", lambda *a, **k: _FakeResponse(403, text="forbidden"))
    provider = _provider_with_key(monkeypatch)
    with pytest.raises(eg.EmbeddingProviderError, match="free tier may have been revoked"):
        provider.embed_texts(["doc one", "doc two"])


def test_jina_network_error_raises_clear_provider_error(monkeypatch):
    def _raise(*a, **k):
        raise requests.exceptions.ConnectionError("DNS resolution failed")
    monkeypatch.setattr(requests, "post", _raise)
    provider = _provider_with_key(monkeypatch)
    with pytest.raises(eg.EmbeddingProviderError, match="unreachable"):
        provider.embed_text("hello")


def test_jina_unexpected_response_shape_raises_clear_provider_error(monkeypatch):
    monkeypatch.setattr(requests, "post", lambda *a, **k: _FakeResponse(200, json_data={"oops": "no data key"}))
    provider = _provider_with_key(monkeypatch)
    with pytest.raises(eg.EmbeddingProviderError, match="unexpected response shape"):
        provider.embed_text("hello")


def test_jina_malformed_json_raises_clear_provider_error(monkeypatch):
    monkeypatch.setattr(requests, "post", lambda *a, **k: _FakeResponse(200, raise_on_json=True, text="<html>not json</html>"))
    provider = _provider_with_key(monkeypatch)
    with pytest.raises(eg.EmbeddingProviderError, match="unexpected response shape"):
        provider.embed_text("hello")


def test_jina_mismatched_vector_count_refuses_rather_than_returning_wrong_shape(monkeypatch):
    """2 inputs but only 1 vector back -- must refuse, never silently zip-truncate."""
    monkeypatch.setattr(
        requests, "post",
        lambda *a, **k: _FakeResponse(200, json_data={"data": [{"embedding": [0.1, 0.2]}]}),
    )
    provider = _provider_with_key(monkeypatch)
    with pytest.raises(eg.EmbeddingProviderError, match="refusing a mismatched result"):
        provider.embed_texts(["doc one", "doc two"])


def test_jina_success_returns_real_shaped_array(monkeypatch):
    fake_vectors = [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]]
    monkeypatch.setattr(
        requests, "post",
        lambda *a, **k: _FakeResponse(200, json_data={"data": [{"embedding": v} for v in fake_vectors]}),
    )
    provider = _provider_with_key(monkeypatch)
    result = provider.embed_texts(["doc one", "doc two"])
    assert isinstance(result, np.ndarray)
    assert result.shape == (2, 3)
    np.testing.assert_array_almost_equal(result, np.array(fake_vectors, dtype=np.float32))


def test_jina_embed_text_sends_query_task_and_returns_one_vector(monkeypatch):
    captured = {}

    def _post(url, headers, json, timeout):
        captured["task"] = json["task"]
        captured["model"] = json["model"]
        return _FakeResponse(200, json_data={"data": [{"embedding": [0.1, 0.2]}]})

    monkeypatch.setattr(requests, "post", _post)
    provider = _provider_with_key(monkeypatch)
    result = provider.embed_text("a search query")
    assert captured["task"] == "retrieval.query"
    assert captured["model"] == eg.JINA_MODEL
    assert result.shape == (2,)


def test_jina_embed_texts_sends_passage_task(monkeypatch):
    captured = {}

    def _post(url, headers, json, timeout):
        captured["task"] = json["task"]
        return _FakeResponse(200, json_data={"data": [{"embedding": [0.1]}]})

    monkeypatch.setattr(requests, "post", _post)
    provider = _provider_with_key(monkeypatch)
    provider.embed_texts(["a document chunk"])
    assert captured["task"] == "retrieval.passage"
