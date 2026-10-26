"""
Real, end-to-end integration test for app.embedding_gateway's Jina
provider: a genuine HTTP call to the real Jina Embeddings API with a real
API key, proving the gateway's "jina" path actually works end to end
(not just against mocks) and that the real, hands-on-confirmed dimension
(1024 for jina-embeddings-v5-text-small) is what a real call returns
today.

Skips cleanly (not a failure) if JINA_API_KEY isn't set in the
environment -- this test needs a real, working free-tier key, which is
exactly the kind of external dependency @pytest.mark.integration exists
to gate.

Run with: pytest --run-integration tests/test_integration_embedding_gateway.py -s
"""

import os

import numpy as np
import pytest

import app.embedding_gateway as eg

pytestmark = pytest.mark.integration


@pytest.fixture
def jina_provider():
    if not os.getenv("JINA_API_KEY", "").strip():
        pytest.skip("JINA_API_KEY is not set -- cannot make a real Jina embeddings call.")
    return eg.get_embedder("jina")


def test_real_jina_embed_text_returns_the_confirmed_dimension(jina_provider):
    vec = jina_provider.embed_text("ARK integration test query about document retrieval.")
    print("\nreal embed_text() vector shape:", vec.shape, "dtype:", vec.dtype)
    assert isinstance(vec, np.ndarray)
    assert vec.ndim == 1
    assert vec.shape[0] == 1024, f"expected the hands-on-confirmed 1024-dim output, got {vec.shape[0]}"
    assert not np.allclose(vec, 0.0), "a real embedding should not be an all-zero vector"


def test_real_jina_embed_texts_returns_one_vector_per_input_all_matching_dimension(jina_provider):
    docs = [
        "The capital of France is Paris.",
        "Photosynthesis converts light energy into chemical energy in plants.",
        "ARK is an agentic retrieval and knowledge engine.",
    ]
    vecs = jina_provider.embed_texts(docs)
    print("\nreal embed_texts() shape:", vecs.shape)
    assert isinstance(vecs, np.ndarray)
    assert vecs.shape == (3, 1024)


def test_real_jina_call_through_the_gateway_env_var(monkeypatch):
    if not os.getenv("JINA_API_KEY", "").strip():
        pytest.skip("JINA_API_KEY is not set -- cannot make a real Jina embeddings call.")
    monkeypatch.setenv("ARK_EMBEDDING_PROVIDER", "jina")

    vec = eg.get_embedder().embed_text("a real end-to-end call through the env-var-selected gateway")
    assert vec.shape == (1024,)
