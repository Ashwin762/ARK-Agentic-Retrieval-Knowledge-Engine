"""
P2.5: torch out of the shipped product (ONNX Runtime embeddings and
re-ranking, matched against the original torch pipeline's outputs),
requirements split, bundle closure, and packaged first-start fixes.
No network: ONNX model tests run only when the pinned models are already
in <repo>/models (they skip otherwise rather than downloading).
"""

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

REPO = Path(__file__).resolve().parent.parent
GOLDEN = json.loads((REPO / "tests" / "fixtures" / "onnx_golden.json").read_text(encoding="utf-8"))
MODELS = REPO / "models"
HAVE_MODELS = (MODELS / "all-MiniLM-L6-v2" / "onnx" / "model.onnx").exists() and \
              (MODELS / "ms-marco-MiniLM-L-6-v2" / "onnx" / "model.onnx").exists()
needs_models = pytest.mark.skipif(not HAVE_MODELS, reason="pinned ONNX models not downloaded into models/")


# ═══ ONNX matches the original pipeline ═════════════════════════════════
@needs_models
def test_onnx_embeddings_match_sentence_transformers_reference():
    from app.onnx_models import OnnxSentenceEmbedder
    emb = OnnxSentenceEmbedder(MODELS / "all-MiniLM-L6-v2")
    got = emb.encode(GOLDEN["sentences"])
    want = np.array(GOLDEN["embeddings"], dtype=np.float32)
    assert got.shape == want.shape == (3, 384)
    assert np.abs(got - want).max() < 1e-5
    assert np.allclose(np.linalg.norm(got, axis=1), 1.0, atol=1e-5)  # normalised like the original


@needs_models
def test_onnx_cross_encoder_matches_reference_scores_and_order():
    from app.onnx_models import OnnxCrossEncoder
    ce = OnnxCrossEncoder(MODELS / "ms-marco-MiniLM-L-6-v2")
    got = ce.predict([tuple(p) for p in GOLDEN["pairs"]])
    want = np.array(GOLDEN["scores"], dtype=np.float32)
    assert np.abs(got - want).max() < 1e-3
    assert list(np.argsort(-got)) == list(np.argsort(-want))


@needs_models
def test_long_inputs_are_truncated_not_rejected():
    from app.onnx_models import OnnxCrossEncoder, OnnxSentenceEmbedder
    long = "retrieval " * 2000
    assert OnnxSentenceEmbedder(MODELS / "all-MiniLM-L6-v2").encode([long]).shape == (1, 384)
    assert OnnxCrossEncoder(MODELS / "ms-marco-MiniLM-L-6-v2").predict([("q", long)]).shape == (1,)


def test_onnx_is_the_default_engine_and_loads_no_torch():
    code = ("import sys\n"
            "import app.embedder, app.retriever, app.onnx_models\n"
            "print(app.embedder.EMBEDDING_ENGINE, 'torch' in sys.modules, 'sentence_transformers' in sys.modules,"
            " 'transformers' in sys.modules)\n")
    out = subprocess.run([sys.executable, "-c", code], cwd=str(REPO), capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().splitlines()[-1] == "onnx False False False"


def test_backend_import_loads_no_torch():
    code = "import sys, api.main\nprint('torch' in sys.modules, 'transformers' in sys.modules)\n"
    out = subprocess.run([sys.executable, "-c", code], cwd=str(REPO), capture_output=True, text=True, timeout=180,
                         env={**__import__("os").environ, "ARK_SKIP_USER_SETTINGS": "1", "ARK_WARM_MODELS": "0"})
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip().splitlines()[-1] == "False False"


def test_model_dir_comes_from_env_in_the_installed_app(monkeypatch, tmp_path):
    from app import onnx_models
    (tmp_path / "onnx").mkdir()
    monkeypatch.setenv("ARK_EMBEDDING_MODEL", str(tmp_path))
    assert onnx_models.resolve_model_dir("all-MiniLM-L6-v2", "ARK_EMBEDDING_MODEL") == tmp_path


# ═══ shipped dependencies ═══════════════════════════════════════════════
def test_requirements_ship_no_torch_and_dev_extra_keeps_it():
    reqs = (REPO / "requirements.txt").read_text(encoding="utf-8").splitlines()
    names = {l.split("==")[0].split(";")[0].strip().lower() for l in reqs if l.strip() and not l.startswith("#")}
    assert not names & {"torch", "transformers", "sentence-transformers", "pytest"}
    dev = (REPO / "requirements-dev.txt").read_text(encoding="utf-8")
    assert "sentence-transformers==" in dev and "torch==" in dev


def test_bundle_closure_has_no_torch():
    sys.path.insert(0, str(REPO / "installer"))
    try:
        import build_installer as b
    finally:
        sys.path.pop(0)
    closure = b.package_closure(b.requirement_names(REPO / "requirements.txt"))
    assert not closure & {"torch", "transformers", "sentence-transformers", "sympy"}
    assert {"onnxruntime", "tokenizers", "faster-whisper"} <= closure


def test_manifest_downloads_onnx_exports_not_torch_weights():
    m = json.loads((REPO / "ark" / "models_manifest.json").read_text(encoding="utf-8"))
    paths = {(f["group"], f["path"]) for f in m["files"]}
    for group in ("all-MiniLM-L6-v2", "ms-marco-MiniLM-L-6-v2"):
        assert (group, "onnx/model.onnx") in paths and (group, "model.safetensors") not in paths
        assert (group, "tokenizer.json") in paths
    for f in m["files"]:
        if f["path"] == "onnx/model.onnx":
            assert "/resolve/main/" not in f["url"] and len(f["sha256"]) == 64


# ═══ packaged first-start fixes ═════════════════════════════════════════
def test_wake_word_load_skips_scikit_learn():
    """openwakeword's package __init__ imported scikit-learn (14.3 s measured)
    only for training custom verifiers; ARK defers that import."""
    code = ("import sys\n"
            "from app.fast_startup import defer_openwakeword_training_import\n"
            "assert defer_openwakeword_training_import() is True\n"
            "from openwakeword.model import Model\n"
            "import openwakeword.custom_verifier_model as cvm\n"
            "print('sklearn' in sys.modules, callable(cvm.train_custom_verifier), getattr(cvm, '__ark_deferred__', False))\n")
    out = subprocess.run([sys.executable, "-c", code], cwd=str(REPO), capture_output=True, text=True, timeout=180)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip().splitlines()[-1] == "False True True"


def test_openwakeword_deferral_is_a_no_op_when_already_imported():
    import openwakeword  # noqa: F401
    from app.fast_startup import defer_openwakeword_training_import
    assert defer_openwakeword_training_import() is False


def test_wake_detector_uses_the_deferral():
    src = (REPO / "ark" / "assistant" / "wake.py").read_text(encoding="utf-8")
    assert src.index("defer_openwakeword_training_import()") < src.index("from openwakeword.model import Model")


def test_tray_and_hotkey_come_up_before_voice_models_load():
    src = (REPO / "ark" / "assistant" / "__main__.py").read_text(encoding="utf-8")
    tray_shown = src.index('TIMER.mark("tray shown")')
    loader = src.index("def load_voice_models():")
    assert src.index('refs["hotkey"] = start_hotkey(') < tray_shown < loader
    body = src[loader:src.index("threading.Thread(target=load_voice_models")]
    assert "stt.warm_up()" in body and "detector.load()" in body
    assert "stt.warm_up()" not in src[:loader] and "detector.load()" not in src[:loader]


def test_wake_status_says_loading_until_the_model_is_ready():
    from ark.assistant.__main__ import wake_status_text
    from ark.assistant.wake import WakeWordDetector
    d = WakeWordDetector("hey_jarvis")
    assert wake_status_text(d, False, loading=True) == "wake word loading..."
    assert wake_status_text(d, False) == "wake word unavailable - hotkey only"


def test_tray_wake_item_accepts_a_live_availability_check():
    src = (REPO / "ark" / "assistant" / "tray.py").read_text(encoding="utf-8")
    assert "wake_available() if callable(wake_available) else wake_available" in src


def test_startup_report_counts_from_process_creation():
    import time
    from ark.startup_timer import seconds_since_process_start
    first = seconds_since_process_start()
    time.sleep(0.2)
    assert first > 0 and seconds_since_process_start() >= first + 0.15


def test_launcher_marks_include_python_boot(monkeypatch):
    from ark import launcher
    from ark import startup_timer
    monkeypatch.setattr(startup_timer, "seconds_since_process_start", lambda: 2.5)
    events = []
    from tests.test_p1_product import make_launcher
    lch = make_launcher(events)
    lch.run()
    assert startup_timer.TIMER.summary()["launcher started (after Python boot + imports)"] >= 2.5
