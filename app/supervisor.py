"""
Supervisor Agent — an LLM writes Python code to accomplish a goal against
a user-supplied data file, actually executes it locally via
code_executor.execute_python_code(), and self-corrects on failure by
feeding the real stderr back to the LLM, capped at max_attempts.

Produces a REAL artifact (chart PNGs, a written report) on disk, not
just retrieved/summarized text. Isolated from doc_mode.py, retriever.py,
evaluator.py, and knowledge_graph.py — nothing here is imported by them
and nothing here imports them.

SAFETY — read before running this against anything you care about:
This executes LLM-generated code as a real local subprocess with the
SAME OS-level permissions as the ARK process itself: same filesystem
access, same network access, same user account. The dedicated workdir
below is a *convention* the generated code is asked to write into, not
an enforced sandbox boundary — code_executor.py adds no container,
seccomp, or restricted-user isolation. Before running anything,
code_executor.check_code_safety() statically rejects code that imports
outside a small data-analysis allowlist (pandas/matplotlib/numpy/json/
csv/datetime/math/statistics/collections), calls eval/exec/compile/
__import__, or references absolute/parent-traversal file paths, and a
combined stdout+stderr size cap kills runaway output alongside the
existing wall-clock timeout. This meaningfully narrows the risk but is
NOT a sandbox — it's a fixed-pattern allowlist check, not sandboxing by
construction, so a sufficiently obfuscated bypass isn't guaranteed to be
caught. Treat this the same way you'd treat running any other untrusted
script you downloaded from the internet — don't point it at a machine
or account you can't afford to have misbehave.
"""

import os
import re
import shutil
import uuid
from datetime import datetime

from langchain_core.messages import HumanMessage
from dotenv import load_dotenv

from app.code_executor import execute_python_code
from app.model_gateway import get_llm

load_dotenv()

SUPERVISOR_WORKDIR = os.path.abspath("./supervisor_workdir")
EXECUTION_TIMEOUT = 15


def _make_run_id() -> str:
    """Timestamp + short uuid suffix — sorts chronologically in a file browser and can't collide."""
    return f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"


def _notify(on_progress, stage: str, detail: str = "") -> None:
    """Fires the optional progress callback; a broken callback must never break the loop."""
    if on_progress is None:
        return
    try:
        on_progress(stage, detail)
    except Exception as e:
        print(f"[supervisor] on_progress callback failed for stage '{stage}': {e}")


def _extract_code(raw: str) -> str:
    """Pulls code out of a ```python ... ``` fenced block if present, else returns raw as-is."""
    match = re.search(r"```(?:python)?\s*\n(.*?)```", raw, re.DOTALL)
    return match.group(1).strip() if match else raw.strip()


def _write_code(goal: str, data_filename: str) -> str:
    """First-attempt code generation."""
    prompt = f"""Write a complete, self-contained Python script that accomplishes this goal:

Goal: {goal}

A data file named "{data_filename}" is in the current working directory when this
script runs — load and use it directly (pandas is fine).

Requirements:
- Save any charts as PNG files using matplotlib with a non-interactive backend
  (`import matplotlib; matplotlib.use("Agg")` before `import matplotlib.pyplot as plt`),
  written into the current working directory.
- Save any written summary/report as a .txt or .md file into the current working directory.
- Do NOT use df.to_markdown() — it requires the optional 'tabulate' package,
  which may not be installed. Use df.to_string() or manual string formatting
  for any tabular output instead.
- The script must run standalone via `python script.py` — no interactive input,
  no undefined variables, no placeholders.
- Print a short summary of what it did to stdout.

Respond with ONLY the Python code in a single ```python code block, no other text."""

    llm = get_llm("code_generation", text_length=len(prompt), temperature=0.2)
    response = llm.invoke([HumanMessage(content=prompt)])
    return _extract_code(response.content)


def _extract_error_line_info(stderr: str) -> str:
    """
    Pulls a short 'line N: <source text>' hint out of a Python traceback,
    if one can be found, so the fix-prompt can point the LLM straight at
    the failing line instead of just the exception message.
    """
    lines = stderr.splitlines()
    line_no = None
    source_line = None
    for i, line in enumerate(lines):
        match = re.search(r'File ".*", line (\d+)', line)
        if match:
            line_no = match.group(1)
            if i + 1 < len(lines) and lines[i + 1].strip() and not lines[i + 1].strip().startswith("^"):
                source_line = lines[i + 1].strip()

    if line_no and source_line:
        return f"Line {line_no}: {source_line}"
    if line_no:
        return f"Line {line_no}"
    return ""


def _error_signature(stderr: str) -> tuple:
    """
    A coarse (exception_type, failing_line_hint) signature used to detect
    when two attempts failed with essentially the same error, so the loop
    can break the pattern instead of repeating a failed fix.
    """
    exception_type = None
    for line in reversed(stderr.splitlines()):
        match = re.match(r'^(\w+(?:Error|Exception|Warning)):', line.strip())
        if match:
            exception_type = match.group(1)
            break
    return (exception_type, _extract_error_line_info(stderr))


def _fix_code(goal: str, previous_code: str, stderr: str) -> str:
    """Retry code generation: feeds the FULL previous code + real stderr back to the LLM to fix."""
    error_line_hint = _extract_error_line_info(stderr)
    line_hint_block = f"\nThe failure is at: {error_line_hint}\n" if error_line_hint else ""

    prompt = f"""The following Python script failed when actually executed.

Goal: {goal}

Full previous code (this is exactly what was run — fix it, don't rewrite from scratch):
```python
{previous_code}
```

Real error output (stderr) from running it:
{stderr}
{line_hint_block}
Fix the script so it runs successfully and still accomplishes the goal.

Common cause to watch for: "unterminated string literal" errors usually come
from complex multi-line f-strings or triple-quoted strings that mix quote
types or nest braces/quotes awkwardly. Avoid that pattern — build any
report/output text with simple string concatenation or "\\n".join([...])
instead of one large multi-line f-string or triple-quoted block.

Respond with ONLY the corrected Python code in a single ```python code block, no other text."""

    llm = get_llm("code_generation", text_length=len(prompt), temperature=0.2)
    response = llm.invoke([HumanMessage(content=prompt)])
    return _extract_code(response.content)


def _fallback_code(goal: str, data_filename: str, stderr: str) -> str:
    """
    Last-resort prompt used when two consecutive attempts failed with the
    same error signature — breaks the loop by asking for the simplest
    possible script instead of another patch on the same broken pattern.
    """
    prompt = f"""Your last 2 attempts to write a Python script for this goal failed with
the SAME error, so patching them further isn't working:

Goal: {goal}

Repeated error:
{stderr}

Write the SIMPLEST possible version of this script that avoids this pattern
entirely. A data file named "{data_filename}" is in the current working
directory when this script runs. Prefer the most basic, safest constructs:
- Use plain string concatenation or "\\n".join([...]) for any text output —
  no multi-line f-strings, no triple-quoted strings with mixed quote types.
- Use df.to_string() (never df.to_markdown()) for any tabular output.
- Save any chart as a PNG via matplotlib (Agg backend) and any report as a
  .txt or .md file, both into the current working directory.
- Keep the logic as short and straightforward as possible — correctness
  and simplicity matter more than completeness here.

Respond with ONLY the Python code in a single ```python code block, no other text."""

    llm = get_llm("code_generation", text_length=len(prompt), temperature=0.2)
    response = llm.invoke([HumanMessage(content=prompt)])
    return _extract_code(response.content)


def _fix_unsafe_code(goal: str, data_filename: str, block_reason: str) -> str:
    """
    Retry prompt used after execute_python_code() rejects code via its
    pre-execution safety check (code_executor.check_code_safety), instead
    of _fix_code's normal "here's a runtime bug, fix it" prompt — the
    code never ran, so there's no traceback, just a rule it broke.
    """
    prompt = f"""Your previous script was BLOCKED before it ran because it violated a safety rule:

{block_reason}

Goal: {goal}

Rewrite the script to accomplish the same goal using ONLY these modules:
pandas, matplotlib, numpy, json, csv, datetime, math, statistics, collections.

Do NOT import os, sys, subprocess, shutil, socket, or any other module outside
that list. Do NOT call eval(), exec(), compile(), or __import__(). Do NOT
reference absolute file paths or parent-directory paths (e.g. "../") — only
plain relative filenames in the current working directory.

A data file named "{data_filename}" is in the current working directory when
this script runs — load and use it directly. Save any charts as PNG via
matplotlib (Agg backend) and any written report as .txt/.md, both as plain
relative filenames in the current working directory.

Respond with ONLY the corrected Python code in a single ```python code block, no other text."""

    llm = get_llm("code_generation", text_length=len(prompt), temperature=0.2)
    response = llm.invoke([HumanMessage(content=prompt)])
    return _extract_code(response.content)


def run_supervisor_task(goal: str, data_file_path: str, workdir: str = None,
                         on_progress=None, max_attempts: int = 3) -> dict:
    """
    Attempt loop: LLM writes code -> execute it for real -> on failure,
    feed the actual stderr back to the LLM to fix -> retry, capped at
    max_attempts.

    Each call gets its own namespaced subfolder under the base workdir
    (supervisor_workdir/run_<timestamp>_<id>/ by default), so one run's
    files never mix with or get overwritten by another's.

    Returns {"success", "attempts", "final_code", "output",
    "generated_files", "error", "run_dir"}. "generated_files" entries are
    bare filenames relative to "run_dir" (the run's absolute folder path).
    Never raises.
    """
    base_dir = os.path.abspath(workdir or SUPERVISOR_WORKDIR)
    os.makedirs(base_dir, exist_ok=True)

    if not os.path.isfile(data_file_path):
        error = f"Data file not found: '{data_file_path}'"
        _notify(on_progress, "Failed", error)
        return {"success": False, "attempts": 0, "final_code": "", "output": "",
                "generated_files": [], "error": error, "run_dir": None}

    run_dir = os.path.join(base_dir, _make_run_id())
    os.makedirs(run_dir, exist_ok=True)

    data_filename = os.path.basename(data_file_path)
    staged_path = os.path.join(run_dir, data_filename)
    try:
        if os.path.abspath(data_file_path) != os.path.abspath(staged_path):
            shutil.copy2(data_file_path, staged_path)
    except Exception as e:
        error = f"Could not stage data file into the sandboxed run folder: {type(e).__name__}: {e}"
        _notify(on_progress, "Failed", error)
        return {"success": False, "attempts": 0, "final_code": "", "output": "",
                "generated_files": [], "error": error, "run_dir": run_dir}

    files_before = set(os.listdir(run_dir))

    code = ""
    stderr = ""
    last_result = None
    error_history = []  # stderr of each failed execution, oldest first
    was_blocked = False  # True when the immediately preceding attempt was rejected by the safety check, not a runtime error

    for attempt in range(1, max_attempts + 1):
        try:
            if attempt == 1:
                _notify(on_progress, "Writing Code", f"attempt {attempt}")
                code = _write_code(goal, data_filename)
            elif was_blocked:
                _notify(on_progress, "Writing Code", f"attempt {attempt} (rewriting to comply with safety rules)")
                code = _fix_unsafe_code(goal, data_filename, stderr)
            elif len(error_history) >= 2 and _error_signature(error_history[-1]) == _error_signature(error_history[-2]):
                _notify(on_progress, "Writing Code", f"attempt {attempt} (same error repeated — trying simplest fallback)")
                code = _fallback_code(goal, data_filename, stderr)
            else:
                _notify(on_progress, "Writing Code", f"attempt {attempt} (fixing previous error)")
                code = _fix_code(goal, code, stderr)
        except Exception as e:
            stderr = f"LLM call failed while writing code: {type(e).__name__}: {e}"
            if attempt < max_attempts:
                _notify(on_progress, "Error — Retrying", stderr)
                continue
            else:
                _notify(on_progress, "Failed", stderr)
                break

        _notify(on_progress, "Code", code)

        _notify(on_progress, "Executing", f"attempt {attempt}")
        last_result = execute_python_code(code, run_dir, timeout=EXECUTION_TIMEOUT)

        if last_result.get("blocked"):
            was_blocked = True
            stderr = last_result["stderr"]
            _notify(on_progress, "Blocked — unsafe code", stderr)
            if attempt < max_attempts:
                continue
            _notify(on_progress, "Failed", stderr)
            break

        was_blocked = False
        console_text = last_result["stdout"]
        if last_result["stderr"]:
            console_text += ("\n" if console_text else "") + "--- stderr ---\n" + last_result["stderr"]
        _notify(on_progress, "Console Output", console_text or "(no output)")

        if last_result["success"]:
            _notify(on_progress, "Success", f"attempt {attempt}")
            files_after = set(os.listdir(run_dir)) - {data_filename}
            generated_files = sorted(files_after - (files_before - {data_filename}))
            return {
                "success": True,
                "attempts": attempt,
                "final_code": code,
                "output": last_result["stdout"],
                "generated_files": generated_files,
                "error": None,
                "run_dir": run_dir
            }

        stderr = last_result["stderr"] or "(no stderr captured)"
        error_history.append(stderr)
        if attempt < max_attempts:
            _notify(on_progress, "Error — Retrying", stderr)
        else:
            _notify(on_progress, "Failed", stderr)

    files_after = set(os.listdir(run_dir)) - {data_filename}
    generated_files = sorted(files_after - (files_before - {data_filename}))
    return {
        "success": False,
        "attempts": max_attempts,
        "final_code": code,
        "output": last_result["stdout"] if last_result else "",
        "generated_files": generated_files,
        "error": stderr or "Unknown failure",
        "run_dir": run_dir
    }
