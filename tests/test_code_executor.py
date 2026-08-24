"""
Tests execute_python_code() with real (but small/fast) subprocess runs.
This is a local `python script.py` subprocess, not an LLM call or MCP
server spawn, so it's in scope for the "zero-API-cost" phase — no
network access, no API keys, fully deterministic.
"""

import os
import time

from app.code_executor import execute_python_code


def test_valid_code_succeeds(tmp_workdir):
    result = execute_python_code("print('hello from ark')", tmp_workdir, timeout=10)

    assert result["success"] is True
    assert "hello from ark" in result["stdout"]
    assert result["stderr"] == ""


def test_code_that_raises_is_captured_as_failure(tmp_workdir):
    code = "raise ValueError('boom')"
    result = execute_python_code(code, tmp_workdir, timeout=10)

    assert result["success"] is False
    assert "ValueError" in result["stderr"]
    assert "boom" in result["stderr"]


def test_infinite_loop_times_out_cleanly_and_promptly(tmp_workdir):
    code = "while True:\n    pass\n"
    started = time.monotonic()
    result = execute_python_code(code, tmp_workdir, timeout=2)
    elapsed = time.monotonic() - started

    assert result["success"] is False
    assert "timed out" in result["stderr"].lower()
    # Must actually return around the timeout, not hang the test suite.
    assert elapsed < 10


def test_uncreatable_workdir_fails_cleanly_without_raising(tmp_path):
    """
    A workdir whose parent path segment is a file (not a directory) can
    never be created. execute_python_code() must still return a clean
    failure dict per its documented contract, not raise.
    """
    blocking_file = tmp_path / "not_a_directory.txt"
    blocking_file.write_text("i am a file")
    impossible_workdir = str(blocking_file / "subdir")

    result = execute_python_code("print('unreachable')", impossible_workdir, timeout=5)

    assert result["success"] is False
    assert result["stdout"] == ""
    assert result["stderr"] != ""


def test_valid_but_nonexistent_workdir_is_created_automatically(tmp_path):
    """A workdir that simply doesn't exist yet (but is a valid, creatable path) should just work."""
    fresh_dir = str(tmp_path / "brand_new_subdir")
    assert not os.path.isdir(fresh_dir)

    result = execute_python_code("print('created on demand')", fresh_dir, timeout=10)

    assert result["success"] is True
    assert "created on demand" in result["stdout"]
    assert os.path.isdir(fresh_dir)


def test_temp_script_file_is_cleaned_up_after_execution(tmp_workdir):
    """The transient driver script should never be left behind in workdir."""
    execute_python_code("print('done')", tmp_workdir, timeout=10)
    leftover = [f for f in os.listdir(tmp_workdir) if f.startswith("_attempt_")]
    assert leftover == []
