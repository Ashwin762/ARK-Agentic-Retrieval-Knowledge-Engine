"""
Shared fixtures for the fast/deterministic/zero-API-cost unit test suite.

Nothing in here makes a network call, spawns a subprocess, or touches a
real LLM — that's deliberate for this phase (see tests/README intent in
the task description). Fixtures that need disk I/O use pytest's built-in
tmp_path machinery under the hood.
"""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest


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
