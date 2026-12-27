"""
Shared fixtures for the whole test suite: the fast/deterministic/
zero-API-cost unit tests, and the @pytest.mark.integration tests that
make real Groq/MCP calls. See tests/README.md for how to run each.

Fixtures that need disk I/O use pytest's built-in tmp_path machinery
under the hood.
"""

import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# P1.5: the backend loads the embedding model and cross-encoder in a
# background thread on startup (app.model_warmup). Tests that enter
# `with TestClient(app)` run startup events, and must never load real models.
os.environ.setdefault("ARK_WARM_MODELS", "0")
# P2: never load the developer's real Groq key (Credential Manager) or
# ~/.ark/settings.json into the test process when api.main is imported.
os.environ.setdefault("ARK_SKIP_USER_SETTINGS", "1")
# S2: tests never write to the real audit log (vector_store/activity_log.json).
# The env var covers backends tests start as subprocesses; the autouse
# fixture below gives every in-process test its own empty log.
import tempfile as _tempfile

os.environ["ARK_ACTIVITY_LOG_PATH"] = os.path.join(_tempfile.mkdtemp(prefix="ark-test-audit-"), "activity_log.json")

import pytest


@pytest.fixture(autouse=True)
def _isolated_activity_log(tmp_path, monkeypatch):
    from app import activity_log
    monkeypatch.setattr(activity_log, "LOG_PATH", str(tmp_path / "activity_log.json"))
    yield


@pytest.fixture(autouse=True)
def _blast_radius_sees_no_real_machine(monkeypatch):
    """B2: the default suite never scans this PC's real Desktop/Start Menu
    shortcuts, cloud-sync registry, Recycle Bin settings or Restart Manager;
    tests/test_blast_radius_b2.py puts real (seeded) ones back where it needs
    them. Git and path checks stay real: they only look upward from the
    test's own temp files."""
    from app import blast_radius
    monkeypatch.setattr(blast_radius, "shortcut_roots", lambda: [])
    monkeypatch.setattr(blast_radius, "cloud_roots", lambda: [])
    monkeypatch.setattr(blast_radius, "bin_quota", lambda root: None)
    monkeypatch.setattr(blast_radius, "open_files_provider", lambda paths, deadline: {})
    yield


# B3: rehearsal shadows go to a temp folder in the default suite (the real
# default, %LOCALAPPDATA%\ARK\rehearsal, is checked on its own by the B3 tests).
os.environ.setdefault("ARK_REHEARSAL_ROOT", os.path.join(_tempfile.mkdtemp(prefix="ark-test-rehearsal-"), "rehearsal"))


@pytest.fixture(autouse=True)
def _rehearsal_mode_is_the_default(monkeypatch):
    """B3: the default suite never reads the developer's real Settings for
    "Rehearse plans before showing them"; it is Automatic (the default) unless
    a test sets it."""
    from app import rehearsal
    monkeypatch.setattr(rehearsal, "current_mode", lambda: "automatic")
    yield


@pytest.fixture(autouse=True)
def _reset_process_wide_safety_state():
    """The F8 input lock (2 s tail after a desktop-input action) and the taint
    tracker are process-wide by design; without this, one test's last click
    would refuse the next test's first approval."""
    from app import input_lock, taint
    input_lock._reset_for_tests()
    taint.tracker().reset()
    yield


@pytest.fixture
def click_proof_key():
    """S2: makes this test process act like a launcher-started backend (a
    click-proof key is configured) and returns a function that builds the
    body ARK's own approval card sends: channel "click" plus a valid proof."""
    from app import click_proof
    click_proof.set_key(click_proof.generate_key())

    def body(approval_id, reason="integration test approval"):
        return {"reason": reason, "channel": "click", "click_proof": click_proof.proof_for(approval_id)}

    yield body
    click_proof.set_key(None)


@pytest.fixture(autouse=True)
def _reset_rate_limiter():
    """
    app.rate_limiter.task_submission_limiter and route_intent_limiter are
    real, process-wide, in-memory singletons (by design -- they have to
    persist across requests within one real deployment to actually rate-
    limit anything). Starlette's TestClient always reports request.client.
    host as the literal string "testclient" (see agent_communication.py's
    own ALLOWED_LOOPBACK_ORIGINS), so every TestClient-based test across
    the whole suite would otherwise share ONE rate-limit bucket per
    limiter and start tripping it after a handful of calls -- a real
    regression, but purely a testing artifact: real deployments see
    genuinely distinct client IPs, so this collision never happens outside
    tests. Reset both limiters before every test so each one starts with a
    clean budget, same as it would against a real, distinct real-world
    client. route_intent_limiter is included here for the same reason
    task_submission_limiter already was: shared limiter state across tests
    caused false 429s once before (that's why this fixture exists at all);
    the same mistake for the newer, separate bucket would reproduce it.
    """
    from app.rate_limiter import task_submission_limiter, route_intent_limiter
    task_submission_limiter.reset()
    route_intent_limiter.reset()
    yield
    task_submission_limiter.reset()
    route_intent_limiter.reset()


# ── Opt-in gate for @pytest.mark.integration tests ──────────────────
# Plain `pytest` skips them (fast, free, deterministic default). Use
# `pytest --run-integration` to run everything, or `pytest -m integration`
# to run only the integration tests. See tests/README.md.

def pytest_addoption(parser):
    # S3: the former Groq-only integration files run on a scripted LLM by
    # default; --real-groq runs them against the real model instead, and
    # --run-desktop also runs the tests that drive real apps on this desktop.
    parser.addoption("--real-groq", action="store_true", default=False,
                     help="Use the real Groq model in tests marked groq_live (costs API calls).")
    parser.addoption("--run-desktop", action="store_true", default=False,
                     help="Also run tests marked real_desktop (they open and drive real apps on this PC).")
    parser.addoption("--run-slow", action="store_true", default=False,
                     help="Also run tests marked slow (e.g. the full 500-plan B3 rehearsal match-rate run).")
    parser.addoption(
        "--run-integration",
        action="store_true",
        default=False,
        help="Also run tests marked @pytest.mark.integration (real Groq/MCP calls — costs time and API tokens).",
    )


def pytest_configure(config):
    config.addinivalue_line("markers", "groq_live: runs on the scripted LLM by default, on real Groq with --real-groq")
    config.addinivalue_line("markers", "real_desktop: opens and drives real apps; skipped unless --run-desktop")
    config.addinivalue_line("markers", "llm_reliability: manual real-Groq plan reliability runs (R3.5); "
                                       "skipped unless --real-groq")
    config.addinivalue_line("markers", "slow: long deterministic runs (no model calls); skipped unless --run-slow")


@pytest.fixture
def scripted_llm(request, monkeypatch):
    """S3: the scripted LLM (tests/scripted_llm.py) in place of Groq, unless
    pytest runs with --real-groq."""
    if request.config.getoption("--real-groq"):
        yield None
        return
    from tests.scripted_llm import ScriptedLLM
    llm = ScriptedLLM()
    import app.agent_runtime as runtime_module
    import app.model_gateway as gateway
    monkeypatch.setattr(runtime_module, "get_llm", lambda *a, **k: llm)
    monkeypatch.setattr(gateway, "get_llm", lambda *a, **k: llm)
    yield llm


def pytest_collection_modifyitems(config, items):
    if not config.getoption("--real-groq"):
        skip_llm = pytest.mark.skip(reason="real-Groq reliability runs -- manual only, with --real-groq")
        for item in items:
            if "llm_reliability" in item.keywords:
                item.add_marker(skip_llm)
    if not config.getoption("--run-desktop"):
        skip_desktop = pytest.mark.skip(reason="drives real apps on this PC -- run with --run-desktop")
        for item in items:
            if "real_desktop" in item.keywords:
                item.add_marker(skip_desktop)
    if not config.getoption("--run-slow"):
        skip_slow = pytest.mark.skip(reason="long run -- use --run-slow")
        for item in items:
            if "slow" in item.keywords:
                item.add_marker(skip_slow)
    if config.getoption("--run-integration"):
        return
    if config.option.markexpr:
        # User explicitly passed -m ... themselves (e.g. `-m integration`) —
        # respect their selection instead of overriding it with a skip.
        return
    skip_integration = pytest.mark.skip(reason="needs --run-integration (real API calls) — see tests/README.md")
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip_integration)


@pytest.fixture
def sample_chunks():
    """
    A small synthetic list of chunk dicts mimicking retriever.py's
    retrieve()/rerank() output shape: {"chunk", "score", "rank",
    "sem_rank", "bm25_rank"} before reranking, with "rerank_score"
    added afterward by rerank(). Useful for any test that needs
    retrieval-shaped data without actually running retrieval.
    """
    return [
        {
            "chunk": "Python is a general-purpose programming language created by Guido van Rossum.",
            "score": 0.0325, "rank": 1, "sem_rank": 1, "bm25_rank": 2,
        },
        {
            "chunk": "Django is a high-level web framework written in Python.",
            "score": 0.0310, "rank": 2, "sem_rank": 3, "bm25_rank": 1,
        },
        {
            "chunk": "NumPy provides fast array operations for numerical computing in Python.",
            "score": 0.0298, "rank": 3, "sem_rank": 2, "bm25_rank": 4,
        },
        {
            "chunk": "Guido van Rossum began working on Python in the late 1980s.",
            "score": 0.0281, "rank": 4, "sem_rank": 4, "bm25_rank": 3,
        },
    ]


@pytest.fixture
def tmp_workdir(tmp_path):
    """A fresh, empty temp directory (as a str path) for tests needing real disk I/O."""
    d = tmp_path / "ark_test_workdir"
    d.mkdir()
    return str(d)


def make_minimal_pdf(text_lines: list) -> bytes:
    """
    Hand-crafts a minimal single-page PDF containing the given lines of
    text, with correctly computed xref byte offsets. No PDF-generation
    library (reportlab/fpdf) is installed in this project, and pulling
    one in just for test fixtures felt heavier than writing ~30 lines of
    PDF structure directly — this is a well-known, standard minimal PDF
    layout. Verified against pypdf.PdfReader to actually extract the
    given text back out correctly.
    """
    content_ops = "BT /F1 18 Tf 72 720 Td 20 TL\n"
    for line in text_lines:
        safe = line.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        content_ops += f"({safe}) Tj T*\n"
    content_ops += "ET"
    content_stream = content_ops.encode("latin-1")

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /Resources << /Font << /F1 4 0 R >> >> "
        b"/MediaBox [0 0 612 792] /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(content_stream)).encode() + b" >>\nstream\n"
        + content_stream + b"\nendstream",
    ]

    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, obj_body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode()
        out += obj_body
        out += b"\nendobj\n"

    xref_start = len(out)
    n = len(objects) + 1
    out += f"xref\n0 {n}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets[1:]:
        out += f"{off:010d} 00000 n \n".encode()
    out += b"trailer\n"
    out += f"<< /Size {n} /Root 1 0 R >>\n".encode()
    out += b"startxref\n"
    out += f"{xref_start}\n".encode()
    out += b"%%EOF"

    return bytes(out)


@pytest.fixture
def sample_pdf_path(tmp_path):
    """A real, tiny, on-disk PDF with genuinely extractable, answerable content."""
    pdf_bytes = make_minimal_pdf([
        "ARK Integration Test Document",
        "The mitochondria is the powerhouse of the cell.",
        "Photosynthesis converts light energy into chemical energy in plants.",
        "The capital of France is Paris.",
    ])
    path = tmp_path / "sample.pdf"
    path.write_bytes(pdf_bytes)
    return str(path)


@pytest.fixture
def sample_image_path(tmp_path):
    """A real, tiny, on-disk PNG with simple shapes and text for the vision model to describe."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (200, 100), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([10, 10, 190, 90], outline=(0, 0, 0), width=3)
    draw.text((30, 40), "HELLO ARK", fill=(0, 0, 0))

    path = tmp_path / "sample.png"
    img.save(path)
    return str(path)


@pytest.fixture
def sample_csv_path(tmp_path):
    """A real, tiny, on-disk CSV for data-task-style tests."""
    path = tmp_path / "sample_sales.csv"
    path.write_text(
        "month,region,revenue,units\n"
        "Jan,North,12000,120\n"
        "Feb,North,13500,135\n"
        "Mar,North,11000,110\n"
    )
    return str(path)


@pytest.fixture
def sample_audio_path(tmp_path):
    """
    A real, tiny, on-disk WAV file for real Whisper API tests -- a
    synthesized tone (pure stdlib `wave`, no extra dependency, no
    platform-specific TTS), not real speech. Whisper is expected to
    return a real response for it (empty/best-effort text is fine --
    the point is exercising a genuine API round trip, not a specific
    transcript).
    """
    import math
    import struct
    import wave

    sample_rate = 16000
    duration_s = 2
    freq_hz = 440.0

    path = tmp_path / "sample_tone.wav"
    with wave.open(str(path), "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(sample_rate * duration_s):
            value = int(32767 * 0.3 * math.sin(2 * math.pi * freq_hz * i / sample_rate))
            frames += struct.pack("<h", value)
        wf.writeframes(bytes(frames))

    return str(path)
