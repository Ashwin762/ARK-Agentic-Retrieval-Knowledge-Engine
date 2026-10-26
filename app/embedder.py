import numpy as np

# LOW_MEMORY_MODE / LOW_MEMORY_MAX_CHUNKS now live in app/embedder_config.py
# (a module that imports nothing heavier than `os`) and are re-exported
# here for backward compatibility -- anything that still does
# `from app.embedder import LOW_MEMORY_MODE` gets the identical value, but
# anything that only needs the FLAG (not an embed call) should import it
# from app.embedder_config directly instead, so it never pulls in this
# module's own heavy, provider-specific imports below as a side effect.
# See app/embedder_config.py's docstring for the real, confirmed bug this
# split fixes.
from app.embedder_config import LOW_MEMORY_MODE, LOW_MEMORY_MAX_CHUNKS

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
#
# LOW_MEMORY_MAX_CHUNKS's real measurement history (the ONNX Runtime
# memory-arena plateau finding: a 20-chunk document's first call peaks at
# ~494.5MB, but a SECOND one in the same long-running process pushes
# steady-state RSS to ~539MB -- over Render's 512MB cap, and it stays
# there) is documented in full in DEPLOYMENT.md and app/embedder_config.py.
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
