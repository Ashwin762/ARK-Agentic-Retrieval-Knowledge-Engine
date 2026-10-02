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

import pytest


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
    parser.addoption(
        "--run-integration",
        action="store_true",
        default=False,
        help="Also run tests marked @pytest.mark.integration (real Groq/MCP calls — costs time and API tokens).",
    )


def pytest_collection_modifyitems(config, items):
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
