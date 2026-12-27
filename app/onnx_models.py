"""
Embeddings and re-ranking on ONNX Runtime -- no torch, no transformers (P2.5).

Same pinned models as before, using their official ONNX exports
(onnx/model.onnx at the same Hugging Face revisions as the safetensors
weights ARK used through sentence-transformers):

  OnnxSentenceEmbedder  sentence-transformers/all-MiniLM-L6-v2
      tokenizer.json (truncate 256, as sentence_bert_config.json) ->
      ONNX BERT -> mean pooling over the attention mask -> L2 normalise.
      Exactly the model's modules.json pipeline (Transformer, Pooling, Normalize).
  OnnxCrossEncoder      cross-encoder/ms-marco-MiniLM-L-6-v2
      (query, passage) pairs, truncate 512 -> ONNX -> raw logit (the same
      score sentence-transformers' CrossEncoder.predict returns: identity
      activation for this 1-label model).

Model folders: the installed app passes them in (ARK_EMBEDDING_MODEL /
ARK_CROSS_ENCODER_MODEL, filled by the first-run download). A dev checkout
uses <repo>/models/<name>, downloading the pinned files from the manifest
once if they're missing (announced on the console, checksum-verified).
"""

import os
import threading
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
EMBEDDING_GROUP = "all-MiniLM-L6-v2"
CROSS_ENCODER_GROUP = "ms-marco-MiniLM-L-6-v2"
EMBEDDING_MAX_TOKENS = 256
CROSS_ENCODER_MAX_TOKENS = 512


def resolve_model_dir(group: str, env_name: str) -> Path:
    """Installed app: the env var. Dev: <repo>/models/<group>, fetched once."""
    configured = os.getenv(env_name)
    if configured and Path(configured).is_dir():
        return Path(configured)
    root = REPO_ROOT / "models"
    target = root / group
    if not (target / "onnx" / "model.onnx").exists():
        from ark import model_download as md
        files = [f for f in md.plan(root) if f.group == group]
        todo = md.missing(files)
        if todo:
            mb = round(sum(f.size for f in todo) / 2 ** 20)
            print(f"[onnx_models] Downloading the pinned ONNX model '{group}' once (~{mb} MB) into {target} ...",
                  flush=True)
            md.download_all(files)
    return target


def _session(model_path: Path):
    import onnxruntime as ort
    opts = ort.SessionOptions()
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    return ort.InferenceSession(str(model_path), sess_options=opts, providers=["CPUExecutionProvider"])


def _tokenizer(model_dir: Path, max_tokens: int):
    from tokenizers import Tokenizer
    tok = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
    tok.enable_truncation(max_length=max_tokens)
    pad_id = tok.token_to_id("[PAD]")
    tok.enable_padding(pad_id=0 if pad_id is None else pad_id, pad_token="[PAD]")
    return tok


def _feeds(session, encodings) -> dict:
    ids = np.array([e.ids for e in encodings], dtype=np.int64)
    mask = np.array([e.attention_mask for e in encodings], dtype=np.int64)
    types = np.array([e.type_ids for e in encodings], dtype=np.int64)
    available = {"input_ids": ids, "attention_mask": mask, "token_type_ids": types}
    return {i.name: available[i.name] for i in session.get_inputs() if i.name in available}


class OnnxSentenceEmbedder:
    def __init__(self, model_dir: Path, batch_size: int = 32):
        self.model_dir = Path(model_dir)
        self.batch_size = batch_size
        self.tokenizer = _tokenizer(self.model_dir, EMBEDDING_MAX_TOKENS)
        self.session = _session(self.model_dir / "onnx" / "model.onnx")

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        if isinstance(texts, str):
            return self.encode([texts])[0]
        out = []
        for start in range(0, len(texts), self.batch_size):
            batch = list(texts[start:start + self.batch_size])
            enc = self.tokenizer.encode_batch(batch)
            feeds = _feeds(self.session, enc)
            hidden = self.session.run(None, feeds)[0]  # last_hidden_state [batch, seq, dim]
            mask = feeds["attention_mask"][..., None].astype(np.float32)
            pooled = (hidden * mask).sum(axis=1) / np.clip(mask.sum(axis=1), 1e-9, None)
            norms = np.linalg.norm(pooled, axis=1, keepdims=True)
            out.append(pooled / np.clip(norms, 1e-12, None))
        if not out:
            return np.zeros((0, 384), dtype=np.float32)
        return np.vstack(out).astype(np.float32)


class OnnxCrossEncoder:
    def __init__(self, model_dir: Path, batch_size: int = 32):
        self.model_dir = Path(model_dir)
        self.batch_size = batch_size
        self.tokenizer = _tokenizer(self.model_dir, CROSS_ENCODER_MAX_TOKENS)
        self.session = _session(self.model_dir / "onnx" / "model.onnx")

    def predict(self, pairs: Sequence[Tuple[str, str]]) -> np.ndarray:
        scores = []
        for start in range(0, len(pairs), self.batch_size):
            batch = [(str(q), str(p)) for q, p in pairs[start:start + self.batch_size]]
            enc = self.tokenizer.encode_batch(batch)
            logits = self.session.run(None, _feeds(self.session, enc))[0]
            scores.append(np.asarray(logits, dtype=np.float32).reshape(len(batch), -1)[:, 0])
        return np.concatenate(scores) if scores else np.zeros(0, dtype=np.float32)


_lock = threading.Lock()
_embedder: Optional[OnnxSentenceEmbedder] = None
_cross_encoder: Optional[OnnxCrossEncoder] = None


def get_embedder() -> OnnxSentenceEmbedder:
    global _embedder
    with _lock:
        if _embedder is None:
            _embedder = OnnxSentenceEmbedder(resolve_model_dir(EMBEDDING_GROUP, "ARK_EMBEDDING_MODEL"))
        return _embedder


def get_cross_encoder() -> OnnxCrossEncoder:
    global _cross_encoder
    with _lock:
        if _cross_encoder is None:
            _cross_encoder = OnnxCrossEncoder(resolve_model_dir(CROSS_ENCODER_GROUP, "ARK_CROSS_ENCODER_MODEL"))
        return _cross_encoder
