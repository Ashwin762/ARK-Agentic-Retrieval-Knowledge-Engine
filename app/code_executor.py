"""
Runs Python code as a real local subprocess and captures its result.

No sandboxing beyond a working directory argument, a hard wall-clock
timeout, a static pre-execution safety check, and an output size cap
— see the SAFETY note in supervisor.py, which is the only intended
caller of this module, and check_code_safety()'s own docstring below
for exactly what the safety check does and does not cover.
"""

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone

MAX_OUTPUT_BYTES = 50 * 1024  # combined stdout+stderr cap

ALLOWED_MODULES = {
    "pandas", "matplotlib", "numpy", "json", "csv",
    "datetime", "math", "statistics", "collections",
}

# Calls that are dangerous regardless of which module (if any) they came
# from -- covers eval/exec/compile and __import__ used to dodge the
# import-based allowlist below.
DANGEROUS_CALL_NAMES = {"eval", "exec", "compile", "__import__"}

# String literals that look like an absolute filesystem path or a
# parent-directory traversal -- generated scripts should only ever
# reference plain relative filenames in the sandboxed run directory.
_ABS_PATH_RE = re.compile(r"^(/|[A-Za-z]:[\\/]|\\\\)")


class _SafetyVisitor(ast.NodeVisitor):
    def __init__(self):
        self.violations = []

    def visit_Import(self, node):
        for alias in node.names:
            root = alias.name.split(".")[0]
            if root not in ALLOWED_MODULES:
                self.violations.append(f"disallowed import '{alias.name}'")
        self.generic_visit(node)

    def visit_ImportFrom(self, node):
        root = (node.module or "").split(".")[0]
        if root not in ALLOWED_MODULES:
            self.violations.append(f"disallowed import 'from {node.module} import ...'")
        self.generic_visit(node)

    def visit_Call(self, node):
        func = node.func
        name = func.id if isinstance(func, ast.Name) else (
            func.attr if isinstance(func, ast.Attribute) else None
        )
        if name in DANGEROUS_CALL_NAMES:
            self.violations.append(f"disallowed call '{name}(...)'")
        self.generic_visit(node)

    def visit_Constant(self, node):
        if isinstance(node.value, str) and _looks_like_path_escape(node.value):
            self.violations.append(f"suspicious path reference {node.value!r}")
        self.generic_visit(node)


def _looks_like_path_escape(value: str) -> bool:
    if _ABS_PATH_RE.match(value):
        return True
    if ".." in value and ("/" in value or "\\" in value):
        return True
    return False


def check_code_safety(code: str) -> tuple:
    """
    Static, pre-execution allowlist check on generated code's AST.

    LIMITATION -- read before relying on this for anything but reducing
    accidental/obvious risk: this is NOT a sandbox. It is a source-level
    check for a known, fixed set of dangerous patterns (imports outside
    a small data-analysis allowlist, eval/exec/compile/__import__ calls,
    and absolute/parent-traversal path literals) run before the code
    ever executes. It does not run in a container, does not drop OS
    privileges, and cannot catch a sufficiently obfuscated bypass (e.g.
    building a disallowed module name from string concatenation and
    resolving it dynamically, or a bug in a package that *is*
    allowlisted). It narrows the attack surface for the common case of
    "the LLM's generated script does something clearly out of scope" —
    it does not eliminate the risk described in supervisor.py's SAFETY
    note.

    Code that fails to parse at all (a genuine SyntaxError in the
    generated script) is deliberately treated as safe here -- there are
    no imports/calls to inspect in code that can't be parsed, and a
    syntax error is a normal bug for the existing write-execute-observe-
    correct loop to fix, not a safety concern. It will surface as a
    real SyntaxError from actually running the script, unchanged from
    before this check existed.

    Returns (is_safe: bool, reason: str) -- reason is "" when safe, else
    a human-readable, semicolon-joined summary of every violation found.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return True, ""

    visitor = _SafetyVisitor()
    visitor.visit(tree)
    if visitor.violations:
        return False, "; ".join(dict.fromkeys(visitor.violations))
    return True, ""


def _audit_log_path(workdir: str) -> str:
    """
    Audit log lives in a `data/` folder alongside (one level up from) the
    per-run workdir, e.g. supervisor_workdir/data/execution_audit.jsonl
    for a workdir of supervisor_workdir/run_xxx/ -- a single, persistent
    trail across runs rather than one log per throwaway run folder.
    """
    base_dir = os.path.dirname(os.path.normpath(os.path.abspath(workdir)))
    return os.path.join(base_dir, "data", "execution_audit.jsonl")


def _log_execution(workdir: str, code: str, decision: str, reason: str,
                    exit_status, success: bool, duration: float) -> None:
    """Appends one real JSON-line audit record per execution attempt. Never raises."""
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "code_hash": hashlib.sha256(code.encode("utf-8")).hexdigest()[:16],
        "decision": decision,        # "allowed" | "rejected"
        "reason": reason,            # rejection reason; "" when allowed
        "exit_status": exit_status,  # subprocess return code, or None if rejected/never ran
        "success": success,
        "duration_seconds": round(duration, 3),
    }
    try:
        log_path = _audit_log_path(workdir)
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception:
        pass


def _stream_reader(stream, sink: list, cap_bytes: int, exceeded_event: threading.Event,
                    lock: threading.Lock, total_box: list) -> None:
    try:
        for line in iter(stream.readline, ""):
            sink.append(line)
            with lock:
                total_box[0] += len(line)
                over = total_box[0] > cap_bytes
            if over:
                exceeded_event.set()
                break
    finally:
        try:
            stream.close()
        except Exception:
            pass


def _run_subprocess_with_limits(cmd, cwd, timeout, max_output_bytes):
    """
    Runs `cmd`, enforcing both a wall-clock timeout and a combined
    stdout+stderr byte cap, killing the process cleanly if either is
    exceeded. Returns (returncode, stdout, stderr, timed_out, output_capped).
    """
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    proc = subprocess.Popen(
        cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", env=env,
    )

    stdout_chunks, stderr_chunks = [], []
    total_box = [0]
    lock = threading.Lock()
    exceeded_event = threading.Event()

    t_out = threading.Thread(target=_stream_reader, args=(proc.stdout, stdout_chunks, max_output_bytes, exceeded_event, lock, total_box), daemon=True)
    t_err = threading.Thread(target=_stream_reader, args=(proc.stderr, stderr_chunks, max_output_bytes, exceeded_event, lock, total_box), daemon=True)
    t_out.start()
    t_err.start()

    start = time.monotonic()
    timed_out = False
    while True:
        if proc.poll() is not None:
            break
        if exceeded_event.is_set():
            proc.kill()
            break
        if time.monotonic() - start > timeout:
            timed_out = True
            proc.kill()
            break
        time.sleep(0.05)

    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    t_out.join(timeout=2)
    t_err.join(timeout=2)

    returncode = proc.returncode if proc.returncode is not None else -1
    return returncode, "".join(stdout_chunks), "".join(stderr_chunks), timed_out, exceeded_event.is_set()


def execute_python_code(code: str, workdir: str, timeout: int = 15,
                         max_output_bytes: int = MAX_OUTPUT_BYTES) -> dict:
    """
    Writes `code` to a temp .py file inside `workdir` and runs it with
    the current Python interpreter, cwd=workdir, a hard timeout, and a
    combined stdout+stderr size cap -- but only after check_code_safety()
    clears it; unsafe code is rejected before anything is written to disk
    or executed.

    Returns {"success": bool, "blocked": bool, "stdout": str, "stderr": str}.
    "blocked" is True only when the safety check rejected the code before
    execution -- callers should treat that differently from a normal
    execution failure (see supervisor.py). Never raises.
    """
    t_start = time.monotonic()

    is_safe, reason = check_code_safety(code)
    if not is_safe:
        _log_execution(workdir, code, "rejected", reason, None, False, time.monotonic() - t_start)
        return {
            "success": False,
            "blocked": True,
            "stdout": "",
            "stderr": f"Blocked before execution -- unsafe code: {reason}",
        }

    script_path = None
    try:
        os.makedirs(workdir, exist_ok=True)
        script_name = f"_attempt_{uuid.uuid4().hex[:8]}.py"
        script_path = os.path.join(workdir, script_name)

        with open(script_path, "w", encoding="utf-8") as f:
            f.write(code)

        returncode, stdout, stderr, timed_out, output_capped = _run_subprocess_with_limits(
            [sys.executable, script_name], workdir, timeout, max_output_bytes
        )

        if output_capped:
            stderr += f"\n[Output exceeded {max_output_bytes}-byte cap -- process killed]"
        if timed_out:
            stderr += f"\n[Execution timed out after {timeout}s]"

        success = (returncode == 0) and not timed_out and not output_capped
        _log_execution(workdir, code, "allowed", "", returncode, success, time.monotonic() - t_start)

        return {"success": success, "blocked": False, "stdout": stdout, "stderr": stderr}

    except Exception as e:
        _log_execution(workdir, code, "allowed", "", None, False, time.monotonic() - t_start)
        return {
            "success": False,
            "blocked": False,
            "stdout": "",
            "stderr": f"Failed to execute generated code: {type(e).__name__}: {e}",
        }
    finally:
        if script_path:
            try:
                os.remove(script_path)
            except OSError:
                pass
