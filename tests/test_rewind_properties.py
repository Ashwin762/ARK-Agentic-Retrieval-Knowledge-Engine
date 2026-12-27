"""
R2 property tests (the core claim: a rewind never restores something
wrongly).

1. Random sequences of 1-30 reversible ARK actions (create / copy / move /
   rename / recycle in a temp tree, window moves, focus assist), then
   "rewind everything since the start": the tree must equal the starting
   snapshot exactly (paths, sizes, full SHA-256), the window and focus
   assist must be back, every item restored, no wrong restore.
2. The same with random external edits between ARK's actions (the user
   editing, creating, renaming, deleting files, moving the window, changing
   focus assist): no wrong restore; every external file content is still
   there; external files ARK never acted on are untouched; every item is
   classified (restored / skipped-changed / skipped-dependent / failed).

Examples per test: ARK_REWIND_EXAMPLES (default 15 in the fast suite). With
ARK_REWIND_STATS_FILE set, per-category counts are written there.
"""

import json
import os
from collections import Counter

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tests.rewind_harness import ACTIONS, EDITS, run_world

EXAMPLES = int(os.getenv("ARK_REWIND_EXAMPLES", "15"))
LONG_EXAMPLES = int(os.getenv("ARK_REWIND_LONG_EXAMPLES", "3"))
STATS = {"clean": Counter(), "edited": Counter(), "long_clean": Counter(), "long_edited": Counter()}
LONG_SETTINGS = settings(max_examples=LONG_EXAMPLES, deadline=None, derandomize=False,
                         suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
SETTINGS = settings(max_examples=EXAMPLES, deadline=None, derandomize=False,
                    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])

action = st.tuples(st.sampled_from(ACTIONS), st.integers(0, 50), st.integers(0, 50))
edit = st.one_of(st.none(), st.tuples(st.sampled_from(EDITS), st.integers(0, 50), st.integers(0, 50)))


def _record(kind, out):
    STATS[kind]["runs"] += 1
    STATS[kind]["actions_rewound"] += len(out["results"])
    for k, v in out["counts"].items():
        STATS[kind][k] += v
    path = os.getenv("ARK_REWIND_STATS_FILE")
    if path:
        with open(path, "w", encoding="utf-8") as f:
            json.dump({k: dict(v) for k, v in STATS.items()}, f, indent=1)


@pytest.mark.timeout(1800)   # property runs: many examples, each a fresh world on disk
@SETTINGS
@given(ops=st.lists(action, min_size=1, max_size=30))
def test_rewind_restores_the_exact_starting_state(ops):
    out = run_world(ops)
    _record("clean", out)
    assert out["counts"]["wrong-restore"] == 0, out["results"]
    assert out["final"] == out["start"], {"results": out["results"]}
    assert out["rect_ok"] and out["focus_ok"]
    assert all(r["result"] == "restored" for r in out["results"]), out["results"]


@pytest.mark.timeout(1800)
@SETTINGS
@given(ops=st.lists(action, min_size=1, max_size=30), edits=st.lists(edit, min_size=0, max_size=30))
def test_rewind_with_external_edits_never_restores_wrongly(ops, edits):
    out = run_world(ops, edits)
    _record("edited", out)
    assert out["counts"]["wrong-restore"] == 0, out["results"]
    assert all(r["result"] in ("restored", "skipped-changed", "skipped-dependent", "failed")
               for r in out["results"]), out["results"]
    assert out["external_blobs_kept"], "an external file's content was lost"
    assert out["untouched_external_ok"], "a file ARK never touched was changed"
    if not any(edits):
        assert out["final"] == out["start"]


# R3: long sequences -- forced 20-30 actions per run (hypothesis otherwise favours short lists)
@pytest.mark.timeout(3600)
@LONG_SETTINGS
@given(ops=st.lists(action, min_size=20, max_size=30))
def test_long_sequences_restore_exactly(ops):
    out = run_world(ops)
    _record("long_clean", out)
    assert out["counts"]["wrong-restore"] == 0, out["results"]
    assert out["final"] == out["start"], {"results": out["results"]}
    assert out["rect_ok"] and out["focus_ok"]


@pytest.mark.timeout(3600)
@LONG_SETTINGS
@given(ops=st.lists(action, min_size=20, max_size=30), edits=st.lists(edit, min_size=20, max_size=30))
def test_long_sequences_with_external_edits(ops, edits):
    out = run_world(ops, edits)
    _record("long_edited", out)
    assert out["counts"]["wrong-restore"] == 0, out["results"]
    assert out["external_blobs_kept"] and out["untouched_external_ok"]
