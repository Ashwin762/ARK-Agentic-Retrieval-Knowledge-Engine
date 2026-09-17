import os

import numpy as np

# ARK_LOW_MEMORY_MODE swaps the embedding engine from local torch +
# sentence-transformers (the default -- unchanged, still what every local
# dev workflow and the existing test suite uses) to fastembed's ONNX
# Runtime backend, running the SAME model ('sentence-transformers/
# all-MiniLM-L6-v2', confirmed present in fastembed's supported-model list)
# so the embedding space itself doesn't change, only the runtime engine.
# Measured real RSS impact (see DEPLOYMENT.md): ~493MB -> ~213MB idle,
# ~584MB -> ~394MB after embedding a real 200-chunk batch, with tuned
# ONNX Runtime settings (arena_extend_strategy="kSameAsRequested" instead
# of the default kNextPowerOfTwo, which was measured to make peak memory
# *worse* than the torch path, not better -- threads=2 and batch_size=32
# also matter, see the tuning history in DEPLOYMENT.md).
#
# fastembed itself is an OPTIONAL dependency (see requirements-lowmem.txt)
# -- importing it only happens here, only when the flag is actually set,
# so local dev / the default test suite never needs it installed.
LOW_MEMORY_MODE = os.getenv("ARK_LOW_MEMORY_MODE", "").strip().lower() in ("1", "true", "yes", "on")

# Real, measured document-size safety cap for ARK_LOW_MEMORY_MODE (see
# DEPLOYMENT.md for the full data table).
#
# IMPORTANT, non-obvious finding this cap is based on: a single document's
# FIRST-call peak isn't the number that matters -- ONNX Runtime's memory
# arena does not shrink back down between separate document-processing
# calls in the same long-running server process (the real deployed
# scenario: one process handles many users' uploads over its lifetime,
# not one document then a restart). Real measurement: processing a 20-
# chunk document once peaked at ~494.5MB (looked safe in isolation), but
# processing a SECOND 20-chunk document in the same process pushed steady-
# state RSS to ~539MB -- over Render's 512MB cap -- and it stayed there
# for every call after that (a genuine plateau, not a slow leak: rounds
# 3-5 of a 5-round repeated-upload test were identical to the decimal MB).
# The same plateau shows up identically whether it's one document
# reprocessed repeatedly (app/doc_mode.py's single-document path) or
# several different documents processed in one discover_and_answer multi-
# file call (app/multi_doc_store.py's per-document-namespaced path) -- so
# ONE per-document cap, applied consistently in both places, is enough;
# no separate running-total/aggregate cap across documents was needed
# (verified: 5 separate documents at the chosen cap size plateaued at
# ~484MB, matching 5 repeated calls on a single document at the same
# size -- real margin either way, not just for the first call):
#   10 chunks/doc, steady state (2nd+ call) -> ~483-484MB (~28MB real margin)
#   12 chunks/doc, steady state              -> ~478MB (~34MB margin)
#   15 chunks/doc, steady state              -> ~527MB (OVER the cap)
#   20 chunks/doc, steady state              -> ~539MB (OVER the cap)
# 10 is chosen: clean, real margin at steady state (not just first call),
# consistent across both the single- and multi-document paths (see
# app/doc_mode.py's process_document() and app/multi_doc_store.py's
# process_document_indexed() for where this is enforced, and
# DEPLOYMENT.md for the full data table and the plateau finding).
LOW_MEMORY_MAX_CHUNKS = 10

_MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"

if LOW_MEMORY_MODE:
    try:
        from fastembed import TextEmbedding
    except ImportError as e:
        raise ImportError(
            "ARK_LOW_MEMORY_MODE is set but fastembed isn't installed. "
            "Install it with `pip install -r requirements-lowmem.txt`."
        ) from e

    _BATCH_SIZE = 32
    model = TextEmbedding(
        model_name=_MODEL_NAME,
        threads=2,
        providers=[("CPUExecutionProvider", {"arena_extend_strategy": "kSameAsRequested"})],
    )

    def embed_text(text: str) -> np.ndarray:
        """Convert a single text string into an embedding vector"""
        return next(iter(model.embed([text], batch_size=_BATCH_SIZE)))

    def embed_texts(texts: list) -> np.ndarray:
        """Convert a list of text strings into embedding vectors"""
        return np.array(list(model.embed(texts, batch_size=_BATCH_SIZE)))

else:
    from sentence_transformers import SentenceTransformer

    # Load the embedding model once
    # This model runs locally — no API needed
    model = SentenceTransformer(_MODEL_NAME)

    def embed_text(text: str) -> np.ndarray:
        """Convert a single text string into an embedding vector"""
        return model.encode(text, convert_to_numpy=True)

    def embed_texts(texts: list) -> np.ndarray:
        """Convert a list of text strings into embedding vectors"""
        return model.encode(texts, convert_to_numpy=True, show_progress_bar=True)
