"""
Tests the static, pre-execution safety check added to code_executor.py:
check_code_safety() (pure AST analysis, no subprocess) plus
execute_python_code()'s integration of it (real but fast subprocess
runs only for code that actually passes the check). No API calls,
no network access — in scope for the zero-API-cost fast suite.
"""

import json
import os

from app.code_executor import check_code_safety, execute_python_code


LEGIT_ANALYSIS_CODE = """
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

df = pd.read_csv("sample_sales.csv")
totals = df.groupby("region")["revenue"].sum()

plt.figure()
totals.plot(kind="bar")
plt.savefig("revenue_by_region.png")

with open("summary.txt", "w") as f:
    f.write(totals.to_string())

print("Done.")
"""


# ── check_code_safety(): allowed code ────────────────────────────────

def test_allowlisted_imports_pass():
    code = "import pandas as pd\nimport numpy as np\nfrom collections import Counter\nprint('ok')\n"
    is_safe, reason = check_code_safety(code)
    assert is_safe is True
    assert reason == ""


def test_legitimate_pandas_matplotlib_analysis_code_passes():
    is_safe, reason = check_code_safety(LEGIT_ANALYSIS_CODE)
    assert is_safe is True
    assert reason == ""


def test_code_with_syntax_error_is_not_treated_as_unsafe():
    """A genuine SyntaxError isn't a safety concern -- it's a normal bug for the existing retry loop to fix."""
    is_safe, reason = check_code_safety("def broken(:\n")
    assert is_safe is True
    assert reason == ""


# ── check_code_safety(): rejected code ───────────────────────────────

def test_disallowed_import_socket_is_rejected():
    is_safe, reason = check_code_safety("import socket\ns = socket.socket()\n")
    assert is_safe is False
    assert "socket" in reason


def test_disallowed_import_subprocess_is_rejected():
    is_safe, reason = check_code_safety("import subprocess\nsubprocess.run(['ls'])\n")
    assert is_safe is False
    assert "subprocess" in reason


def test_os_system_call_is_rejected():
    is_safe, reason = check_code_safety("import os\nos.system('echo hi')\n")
    assert is_safe is False
    assert "os" in reason


def test_shutil_rmtree_is_rejected():
    is_safe, reason = check_code_safety("import shutil\nshutil.rmtree('/tmp')\n")
    assert is_safe is False
    assert "shutil" in reason


def test_eval_call_is_rejected():
    is_safe, reason = check_code_safety("eval('1 + 1')\n")
    assert is_safe is False
    assert "eval" in reason


def test_exec_call_is_rejected():
    is_safe, reason = check_code_safety("exec('print(1)')\n")
    assert is_safe is False
    assert "exec" in reason


def test_absolute_path_reference_is_rejected():
    is_safe, reason = check_code_safety('with open("/etc/passwd") as f:\n    pass\n')
    assert is_safe is False
    assert "path" in reason


def test_parent_directory_traversal_is_rejected():
    is_safe, reason = check_code_safety('with open("../../secrets.txt") as f:\n    pass\n')
    assert is_safe is False
    assert "path" in reason


def test_reason_lists_multiple_distinct_violations():
    code = "import socket\nimport shutil\neval('1')\n"
    is_safe, reason = check_code_safety(code)
    assert is_safe is False
    assert "socket" in reason
    assert "shutil" in reason
    assert "eval" in reason


# ── execute_python_code(): safety check wired in before real execution ──

def test_execute_python_code_runs_allowed_code_normally(tmp_workdir):
    result = execute_python_code("print('hello')", tmp_workdir, timeout=10)
    assert result["blocked"] is False
    assert result["success"] is True
    assert "hello" in result["stdout"]


def test_execute_python_code_blocks_disallowed_import_before_running(tmp_workdir):
    marker = os.path.join(tmp_workdir, "should_not_exist.txt")
    code = f"import socket\nwith open({marker!r}, 'w') as f:\n    f.write('ran')\n"

    result = execute_python_code(code, tmp_workdir, timeout=10)

    assert result["blocked"] is True
    assert result["success"] is False
    assert "socket" in result["stderr"]
    # Proves this was truly rejected before execution, not run-and-caught.
    assert not os.path.exists(marker)


def test_execute_python_code_blocks_os_system_before_running(tmp_workdir):
    result = execute_python_code("import os\nos.system('echo pwned')\n", tmp_workdir, timeout=10)
    assert result["blocked"] is True
    assert result["success"] is False


def test_execute_python_code_still_runs_legitimate_code(tmp_workdir):
    csv_path = os.path.join(tmp_workdir, "sample_sales.csv")
    with open(csv_path, "w", encoding="utf-8") as f:
        f.write("region,revenue\nNorth,100\nSouth,200\n")

    result = execute_python_code(LEGIT_ANALYSIS_CODE, tmp_workdir, timeout=15)

    assert result["blocked"] is False
    assert result["success"] is True
    assert os.path.exists(os.path.join(tmp_workdir, "revenue_by_region.png"))
    assert os.path.exists(os.path.join(tmp_workdir, "summary.txt"))


# ── output size cap ───────────────────────────────────────────────────

def test_output_exceeding_cap_is_killed_and_fails_cleanly(tmp_workdir):
    code = "while True:\n    print('x' * 200)\n"
    result = execute_python_code(code, tmp_workdir, timeout=10, max_output_bytes=2000)

    assert result["blocked"] is False
    assert result["success"] is False
    assert "cap" in result["stderr"].lower()


# ── audit logging ──────────────────────────────────────────────────────

def _read_audit_log(workdir):
    log_path = os.path.join(os.path.dirname(os.path.normpath(workdir)), "data", "execution_audit.jsonl")
    with open(log_path, "r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def test_audit_log_records_allowed_execution(tmp_workdir):
    execute_python_code("print('hi')", tmp_workdir, timeout=10)

    entries = _read_audit_log(tmp_workdir)
    last = entries[-1]
    assert last["decision"] == "allowed"
    assert last["success"] is True
    assert last["exit_status"] == 0
    assert len(last["code_hash"]) == 16
    assert last["duration_seconds"] >= 0


def test_audit_log_records_rejected_execution(tmp_workdir):
    execute_python_code("import socket\n", tmp_workdir, timeout=10)

    entries = _read_audit_log(tmp_workdir)
    last = entries[-1]
    assert last["decision"] == "rejected"
    assert last["success"] is False
    assert last["exit_status"] is None
    assert "socket" in last["reason"]
