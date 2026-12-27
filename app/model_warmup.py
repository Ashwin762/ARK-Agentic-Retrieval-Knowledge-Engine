"""
Background warm-up of the heavy RAG models (P1.5).

The backend now answers /health in a few seconds (see app.fast_startup).
The embedding model (sentence-transformers, which pulls in transformers +
torch) and the reranking cross-encoder are then loaded on a background
thread, so the tray/hotkey and simple commands work while they load.
GET /api/v1/status/models reports progress; the assistant uses it to say
"One moment, still loading" when a request arrives before they're ready.

A request that needs a model before warm-up finished simply loads it on
demand (both loaders are idempotent, guarded by their own module-level
caches), so nothing ever fails because warm-up hadn't finished.

ARK_WARM_MODELS=0 skips the background load (models then load on first use).
Load times are logged and kept in status() for the startup report.
"""

import logging
import os
import threading
import time
from typing import Callable, Dict, Optional

log = logging.getLogger("ark.model_warmup")

PENDING, LOADING, READY, ERROR, SKIPPED = "pending", "loading", "ready", "error", "skipped"

_lock = threading.Lock()
_state: Dict[str, Dict] = {}
_thread: Optional[threading.Thread] = None


def _load_embeddings() -> None:
    from app.embedding_gateway import get_embedder
    get_embedder().embed_text("warm up")


def _load_cross_encoder() -> None:
    from app.retriever import _get_cross_encoder
    _get_cross_encoder().predict([("warm up", "warm up")])


DEFAULT_LOADERS: Dict[str, Callable[[], None]] = {
    "embeddings": _load_embeddings,
    "cross_encoder": _load_cross_encoder,
}


def _set(name: str, **fields) -> None:
    with _lock:
        _state.setdefault(name, {"state": PENDING, "seconds": None, "error": None}).update(fields)


def status() -> Dict:
    with _lock:
        models = {k: dict(v) for k, v in _state.items()}
    ready = bool(models) and all(v["state"] in (READY, SKIPPED) for v in models.values())
    return {"ready": ready, "models": models}


def warm_all(loaders: Optional[Dict[str, Callable[[], None]]] = None) -> Dict:
    loaders = loaders or DEFAULT_LOADERS
    for name in loaders:
        _set(name, state=PENDING)
    for name, load in loaders.items():
        _set(name, state=LOADING)
        started = time.perf_counter()
        try:
            load()
            seconds = round(time.perf_counter() - started, 2)
            _set(name, state=READY, seconds=seconds)
            log.info("model warm-up: %s ready in %.2f s", name, seconds)
            print(f"[startup] model {name} loaded in {seconds:.2f} s", flush=True)
        except Exception as e:
            seconds = round(time.perf_counter() - started, 2)
            _set(name, state=ERROR, seconds=seconds, error=f"{type(e).__name__}: {e}"[:300])
            log.error("model warm-up: %s failed after %.2f s: %s", name, seconds, e)
    return status()


def start_background_warmup(loaders: Optional[Dict[str, Callable[[], None]]] = None) -> bool:
    """Starts warm-up once per process. Returns False if disabled or already started."""
    global _thread
    loaders = loaders or DEFAULT_LOADERS
    if os.getenv("ARK_WARM_MODELS", "1").strip().lower() in {"0", "false", "no"}:
        for name in loaders:
            _set(name, state=SKIPPED)
        return False
    with _lock:
        if _thread is not None:
            return False
        _thread = threading.Thread(target=warm_all, args=(loaders,), name="ark-model-warmup", daemon=True)
    for name in loaders:
        _set(name, state=PENDING)
    _thread.start()
    return True


def _reset_for_tests() -> None:
    global _thread
    with _lock:
        _state.clear()
        _thread = None
