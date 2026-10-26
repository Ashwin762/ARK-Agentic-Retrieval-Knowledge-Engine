"""
ARK Embedding Gateway & Provider Abstraction Layer.

Mirrors app/model_gateway.py's provider-abstraction pattern, applied to
embeddings instead of chat models. Supports:
  1. "local" (default): the EXISTING app.embedder path -- sentence-
     transformers by default, or fastembed under ARK_LOW_MEMORY_MODE.
     UNCHANGED, byte-for-byte: this provider is a thin pass-through, not
     a reimplementation. Used by local dev and the local agent tier.
  2. "jina" (the deployed-tier default): the hosted Jina Embeddings API.
     Local sentence-transformers/torch is too heavy for free hosting's
     512MB cap (see app/embedder.py's own ARK_LOW_MEMORY_MODE docstring
     for the measured numbers that motivated even THAT compromise) -- a
     hosted API avoids loading any model weights into the deployed
     process at all.

Real, hands-on verification (2026-10-26, a real signup + a real API call,
not the researched-but-unconfirmed numbers): Jina's free tier is real,
needs no credit card, and jina-embeddings-v5-text-small returns 1024-
dimensional vectors (NOT 384). This does not need to match app.embedder's
384 -- app.retriever.py's FAISS index already reads its dimension from
the data it's given (IndexFlatL2(dimension)), so a deployment built fresh
with ARK_EMBEDDING_PROVIDER=jina is internally consistent on its own; it
never needs to match a local dev index's dimension, and the two are never
read interchangeably.

Adding a further provider (gemini, mistral, ...) is a new
BaseEmbeddingProvider subclass plus one entry in EmbeddingGateway.
_providers below -- never a rewrite of get_embedder()'s callers.

Selected by ARK_EMBEDDING_PROVIDER (default "local"). A hosted provider
call that fails -- missing/invalid key, rate limit, a free tier that died,
network error, or an unexpected response shape -- raises
EmbeddingProviderError with the real, specific reason. It never falls
back to a silently empty or wrong-shaped result.
"""

import os
import logging
from abc import ABC, abstractmethod
from typing import List, Optional

import numpy as np
import requests
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("ark.embedding_gateway")


# ── Exceptions ──────────────────────────────────────────────────────────────
class EmbeddingGatewayError(Exception):
    """Base exception for Embedding Gateway errors."""


class ConfigurationError(EmbeddingGatewayError):
    """Raised when required configuration (e.g. an API key) is missing/invalid,
    or an unsupported provider name is requested."""


class EmbeddingProviderError(EmbeddingGatewayError):
    """
    Raised when a hosted embedding provider call fails: rate limit, a dead/
    revoked free tier, an auth failure, a network error, or a response
    whose shape doesn't match what was expected. Always carries the real,
    specific reason (HTTP status + body where applicable) -- callers must
    never see a silently empty or wrong-shaped result instead of this.
    """


# ── Base Provider Interface ─────────────────────────────────────────────────
class BaseEmbeddingProvider(ABC):
    """Abstract Base Class for all ARK embedding providers."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Identifier for the provider (e.g. 'local', 'jina')."""

    @abstractmethod
    def embed_text(self, text: str) -> np.ndarray:
        """Embeds a single string, returning a 1-D vector."""

    @abstractmethod
    def embed_texts(self, texts: List[str]) -> np.ndarray:
        """Embeds a list of strings, returning a 2-D (len(texts), dim) array."""


# ── Local provider: app.embedder, unchanged ─────────────────────────────────
class LocalEmbeddingProvider(BaseEmbeddingProvider):
    """
    Thin pass-through to the EXISTING app.embedder module -- sentence-
    transformers, or fastembed under ARK_LOW_MEMORY_MODE (app.embedder's
    own flag, untouched). This provider changes NOTHING about that
    module's behavior; it only exposes it through the gateway's interface
    so retriever.py can call through one seam regardless of which
    provider is active. Imported lazily (inside each method, not at this
    module's top level) so importing app.embedding_gateway alone -- e.g.
    on a deployed process that only ever uses ARK_EMBEDDING_PROVIDER=jina
    -- never pulls in torch/sentence-transformers.
    """

    name = "local"

    def embed_text(self, text: str) -> np.ndarray:
        from app.embedder import embed_text as _embed_text
        return _embed_text(text)

    def embed_texts(self, texts: List[str]) -> np.ndarray:
        from app.embedder import embed_texts as _embed_texts
        return _embed_texts(texts)


# ── Jina provider: hosted API, the deployed-tier default ───────────────────
JINA_API_URL = "https://api.jina.ai/v1/embeddings"
JINA_MODEL = "jina-embeddings-v5-text-small"
JINA_TIMEOUT_SECONDS = 30.0


class JinaEmbeddingProvider(BaseEmbeddingProvider):
    """
    Hosted Jina Embeddings API (jina-embeddings-v5-text-small). Real
    output dimension confirmed hands-on: 1024.

    Uses Jina's documented asymmetric retrieval task hints -- "retrieval.
    passage" for embed_texts() (indexed document chunks) and "retrieval.
    query" for embed_text() (search queries) -- since embed_text() in
    this codebase is only ever called with a search query (see
    app/retriever.py), never a document chunk.
    """

    name = "jina"

    def __init__(self):
        self._api_key = os.getenv("JINA_API_KEY", "").strip()

    def _require_key(self) -> str:
        if not self._api_key:
            raise ConfigurationError(
                "JINA_API_KEY is not set. Required when ARK_EMBEDDING_PROVIDER=jina."
            )
        return self._api_key

    def _call(self, texts: List[str], task: str) -> np.ndarray:
        api_key = self._require_key()
        try:
            resp = requests.post(
                JINA_API_URL,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                },
                json={
                    "model": JINA_MODEL,
                    "normalized": True,
                    "embedding_type": "float",
                    "task": task,
                    "input": texts,
                },
                timeout=JINA_TIMEOUT_SECONDS,
            )
        except requests.exceptions.RequestException as e:
            raise EmbeddingProviderError(
                f"Jina embeddings API unreachable: {type(e).__name__}: {e}"
            ) from e

        if resp.status_code == 429:
            raise EmbeddingProviderError(
                f"Jina embeddings API rate limit exceeded (HTTP 429). Response: {resp.text[:500]}"
            )
        if resp.status_code in (401, 403):
            raise EmbeddingProviderError(
                f"Jina embeddings API rejected the request (HTTP {resp.status_code}) -- the key "
                f"may be invalid, or the free tier may have been revoked/changed. "
                f"Response: {resp.text[:500]}"
            )
        if resp.status_code != 200:
            raise EmbeddingProviderError(
                f"Jina embeddings API returned HTTP {resp.status_code}: {resp.text[:500]}"
            )

        try:
            data = resp.json()
            vectors = [item["embedding"] for item in data["data"]]
        except (ValueError, KeyError, TypeError) as e:
            raise EmbeddingProviderError(
                f"Jina embeddings API returned an unexpected response shape "
                f"({type(e).__name__}: {e}). Raw response: {resp.text[:500]}"
            ) from e

        if len(vectors) != len(texts):
            raise EmbeddingProviderError(
                f"Jina embeddings API returned {len(vectors)} vectors for {len(texts)} inputs -- "
                f"refusing a mismatched result rather than returning it."
            )

        return np.array(vectors, dtype=np.float32)

    def embed_text(self, text: str) -> np.ndarray:
        return self._call([text], task="retrieval.query")[0]

    def embed_texts(self, texts: List[str]) -> np.ndarray:
        return self._call(texts, task="retrieval.passage")


# ── Gateway Dispatcher ───────────────────────────────────────────────────────
class EmbeddingGateway:
    """Central gateway managing embedding-provider selection by env var."""

    def __init__(self):
        self._providers = {
            "local": LocalEmbeddingProvider(),
            "jina": JinaEmbeddingProvider(),
        }

    def get_provider(self, provider_name: Optional[str] = None) -> BaseEmbeddingProvider:
        name = (provider_name or os.getenv("ARK_EMBEDDING_PROVIDER") or "local").strip().lower()
        provider = self._providers.get(name)
        if not provider:
            supported = ", ".join(self._providers.keys())
            raise ConfigurationError(
                f"Unsupported embedding provider '{name}'. Supported providers: {supported}."
            )
        return provider


# ── Global Gateway Singleton & Public Entry Point ───────────────────────────
_gateway = EmbeddingGateway()


def get_embedder(provider_name: Optional[str] = None) -> BaseEmbeddingProvider:
    """
    Returns the active embedding provider (local, or jina if
    ARK_EMBEDDING_PROVIDER=jina) -- mirrors app.model_gateway.get_llm()'s
    role: callers use .embed_text(text) / .embed_texts(texts) on whatever
    this returns, never importing a specific provider's module directly.
    """
    return _gateway.get_provider(provider_name)
