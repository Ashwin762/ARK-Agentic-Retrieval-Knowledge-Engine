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
seccomp, or restricted-user isolation. Nothing stops generated code from
reading/writing files elsewhere on disk, making network calls, or
running arbitrary commands; only the wall-clock timeout is actually
enforced. Treat this the same way you'd treat running any other
untrusted script you downloaded from the internet — don't point it at a
machine or account you can't afford to have misbehave.
"""

import os
import re
import shutil

from langchain_groq import ChatGroq
from langchain_core.messages import HumanMessage
from dotenv import load_dotenv

from app.code_executor import execute_python_code

load_dotenv()

SUPERVISOR_WORKDIR = os.path.abspath("./supervisor_workdir")
EXECUTION_TIMEOUT = 15

# Same ChatGroq instantiation pattern used in doc_mode.py / knowledge_graph.py
llm = ChatGroq(
    api_key=os.getenv("GROQ_API_KEY"),
    model_name="openai/gpt-oss-120b",
    temperature=0.2
)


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
- The script must run standalone via `python script.py` — no interactive input,
  no undefined variables, no placeholders.
- Print a short summary of what it did to stdout.

Respond with ONLY the Python code in a single ```python code block, no other text."""

    response = llm.invoke([HumanMessage(content=prompt)])
    return _extract_code(response.content)


def _fix_code(goal: str, previous_code: str, stderr: str) -> str:
    """Retry code generation: feeds the real stderr back to the LLM to fix."""
    prompt = f"""The following Python script failed when actually executed.

Goal: {goal}

Previous code:
```python
{previous_code}
```

Real error output (stderr) from running it:
{stderr}

Fix the script so it runs successfully and still accomplishes the goal.
Respond with ONLY the corrected Python code in a single ```python code block, no other text."""

    response = llm.invoke([HumanMessage(content=prompt)])
    return _extract_code(response.content)


def run_supervisor_task(goal: str, data_file_path: str, workdir: str = None,
                         on_progress=None, max_attempts: int = 3) -> dict:
    """
    Attempt loop: LLM writes code -> execute it for real -> on failure,
    feed the actual stderr back to the LLM to fix -> retry, capped at
    max_attempts.

    Returns {"success", "attempts", "final_code", "output",
    "generated_files", "error"}. Never raises.
    """
    workdir = os.path.abspath(workdir or SUPERVISOR_WORKDIR)
    os.makedirs(workdir, exist_ok=True)

    if not os.path.isfile(data_file_path):
        error = f"Data file not found: '{data_file_path}'"
        _notify(on_progress, "Failed", error)
        return {"success": False, "attempts": 0, "final_code": "", "output": "",
                "generated_files": [], "error": error}

    data_filename = os.path.basename(data_file_path)
    staged_path = os.path.join(workdir, data_filename)
    try:
        if os.path.abspath(data_file_path) != os.path.abspath(staged_path):
            shutil.copy2(data_file_path, staged_path)
    except Exception as e:
        error = f"Could not stage data file into the sandboxed workdir: {type(e).__name__}: {e}"
        _notify(on_progress, "Failed", error)
        return {"success": False, "attempts": 0, "final_code": "", "output": "",
                "generated_files": [], "error": error}

    files_before = set(os.listdir(workdir))

    code = ""
    stderr = ""
    last_result = None

    for attempt in range(1, max_attempts + 1):
        try:
            if attempt == 1:
                _notify(on_progress, "Writing Code", f"attempt {attempt}")
                code = _write_code(goal, data_filename)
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

        _notify(on_progress, "Executing", f"attempt {attempt}")
        last_result = execute_python_code(code, workdir, timeout=EXECUTION_TIMEOUT)

        if last_result["success"]:
            _notify(on_progress, "Success", f"attempt {attempt}")
            files_after = set(os.listdir(workdir)) - {data_filename}
            generated_files = sorted(files_after - (files_before - {data_filename}))
            return {
                "success": True,
                "attempts": attempt,
                "final_code": code,
                "output": last_result["stdout"],
                "generated_files": generated_files,
                "error": None
            }

        stderr = last_result["stderr"] or "(no stderr captured)"
        if attempt < max_attempts:
            _notify(on_progress, "Error — Retrying", stderr)
        else:
            _notify(on_progress, "Failed", stderr)

    files_after = set(os.listdir(workdir)) - {data_filename}
    generated_files = sorted(files_after - (files_before - {data_filename}))
    return {
        "success": False,
        "attempts": max_attempts,
        "final_code": code,
        "output": last_result["stdout"] if last_result else "",
        "generated_files": generated_files,
        "error": stderr or "Unknown failure"
    }
