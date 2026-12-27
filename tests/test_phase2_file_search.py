"""
Real, deterministic tests of app.file_search against a REAL temporary
watched directory (monkeypatching app.watched_dirs_config.load_watched_dirs
-- never editing the real config/watched_dirs.json). Proves: name vs.
content search are genuinely separate, a path outside the watched
directory is never reachable, and app.path_safety's hard exclusions
are honored even for a path nominally inside a watched directory.
"""

import os

import pytest

import app.file_search as file_search
import app.watched_dirs_config as watched_dirs_config


@pytest.fixture
def watched_dir(tmp_path, monkeypatch):
    d = tmp_path / "watched"
    d.mkdir()
    (d / "resume_final.txt").write_text("My Resume\nSkills: Python, FastAPI\n", encoding="utf-8")
    (d / "notes.md").write_text("# Notes\nUnrelated content\n", encoding="utf-8")
    (d / "photo.png").write_bytes(b"\x89PNG\r\n\x1a\nnotarealpng")  # binary extension, must be skipped by content search

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret_resume.txt").write_text("resume outside the watched tree\n", encoding="utf-8")

    monkeypatch.setattr(watched_dirs_config, "load_watched_dirs", lambda: [{"path": str(d), "label": "test"}])
    return d, outside


def test_search_file_names_finds_only_watched_files(watched_dir):
    d, outside = watched_dir
    results = file_search.search_file_names("resume")
    paths = {r["path"] for r in results}
    assert os.path.join(str(d), "resume_final.txt") in paths
    assert not any("outside" in p for p in paths)  # the outside dir is never visited at all


def test_search_file_names_case_insensitive_and_no_match(watched_dir):
    assert len(file_search.search_file_names("RESUME")) == 1
    assert file_search.search_file_names("zzz_nope") == []


def test_search_file_contents_finds_substring_and_skips_binary(watched_dir):
    results = file_search.search_file_contents("python")
    assert len(results) == 1
    assert results[0]["name"] == "resume_final.txt"
    assert results[0]["matches"][0]["line_number"] == 2

    # photo.png is a known-binary extension -- never opened for content search.
    assert file_search.search_file_contents("notarealpng") == []


def test_search_file_contents_never_reaches_outside_the_watched_tree(watched_dir):
    results = file_search.search_file_contents("outside the watched tree")
    assert results == []


def test_hard_denied_path_inside_a_watched_dir_is_excluded(watched_dir, monkeypatch):
    """
    Defense in depth: even if a watched directory somehow contained a
    hard-excluded subpath (e.g. a symlink into it), app.path_safety's
    independent check must still exclude it -- proven here by forcing
    is_path_hard_denied to deny everything and confirming zero results,
    rather than file_search silently bypassing that layer.
    """
    import app.path_safety as path_safety

    monkeypatch.setattr(path_safety, "is_path_hard_denied", lambda p: (True, "forced for test"))
    assert file_search.search_file_names("resume") == []
    assert file_search.search_file_contents("python") == []


@pytest.mark.parametrize("fn", [file_search.search_file_names, file_search.search_file_contents])
def test_empty_query_rejected(watched_dir, fn):
    with pytest.raises(ValueError):
        fn("")


@pytest.mark.parametrize("fn", [file_search.search_file_names, file_search.search_file_contents])
def test_oversized_query_rejected(watched_dir, fn):
    with pytest.raises(ValueError):
        fn("x" * (file_search.MAX_QUERY_LENGTH + 1))


def test_no_watched_directories_returns_empty_not_an_error(monkeypatch):
    monkeypatch.setattr(watched_dirs_config, "load_watched_dirs", lambda: [])
    assert file_search.search_file_names("anything") == []
    assert file_search.search_file_contents("anything") == []
