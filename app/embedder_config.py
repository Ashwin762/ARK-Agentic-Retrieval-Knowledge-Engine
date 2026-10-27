"""
Lightweight, import-safe configuration for ARK's embedding layer.

Reads ONLY environment variables -- imports nothing heavy (no torch,
sentence-transformers, fastembed, numpy). Exists so that modules which
need LOW_MEMORY_MODE / LOW_MEMORY_MAX_CHUNKS for THEIR OWN unrelated
logic (retriever.py's cross-encoder skip; multi_doc_store.py's and
doc_mode.py's chunk-count cap) never have to import app.embedder itself
just to read a flag.

Real, confirmed bug this fixes: `from app.embedder import LOW_MEMORY_MODE`
is an ordinary Python import -- it runs app/embedder.py top-to-bottom as a
side effect, which used to unconditionally instantiate a real local
embedding model (SentenceTransformer or fastembed.TextEmbedding) at
import time, regardless of which embedding PROVIDER is actually
configured. Confirmed live: with ARK_EMBEDDING_PROVIDER=jina (where the
local model is never used at all), importing retriever.py still pulled
in torch+sentence_transformers (or fastembed, under
ARK_LOW_MEMORY_MODE=1) purely because it needed this module's two
constants. Same bug CLASS as the langchain_core/torch transitive-import
finding from the earlier memory consolidation -- a module imported for
one small, unrelated reason dragging in an entire heavy dependency as an
uncontrolled side effect.

app/embedder.py itself imports these same constants from here (single
source of truth, no duplicated/driftable definitions) -- its own local-
mode model instantiation is UNCHANGED, still governed by LOW_MEMORY_MODE
exactly as before; only the places that needed just the flag no longer
pay the model-loading cost to get it.
"""

import os

LOW_MEMORY_MODE = os.getenv("ARK_LOW_MEMORY_MODE", "").strip().lower() in ("1", "true", "yes", "on")

# Real, measured document-size safety cap for ARK_LOW_MEMORY_MODE -- see
# DEPLOYMENT.md for the full measurement history behind this number (the
# ONNX Runtime memory-arena plateau finding).
LOW_MEMORY_MAX_CHUNKS = 10

# When set, app.doc_mode and app.multi_doc_store skip BOTH build_graph()
# and build_citation_graph() entirely -- no per-chunk LLM calls for graph
# construction. Real, measured cost this exists to avoid: up to ~20
# sequential LLM calls for a 10-chunk document (one per chunk, per graph),
# ~170-210s real wall-clock -- a real collision risk with a free host's
# request timeout. Document Q&A, retrieval, reranking, and verification
# are all unaffected; only graph-based query expansion
# (app.knowledge_graph.expand_query_with_graph) and the provenance view
# (app/source_explorer.py) are absent. Default OFF -- graph construction
# runs exactly as before unless this is explicitly set.
SKIP_KNOWLEDGE_GRAPH = os.getenv("ARK_SKIP_KNOWLEDGE_GRAPH", "").strip().lower() in ("1", "true", "yes", "on")
