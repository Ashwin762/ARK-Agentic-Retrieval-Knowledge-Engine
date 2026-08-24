"""
Runs Python code as a real local subprocess and captures its result.

No sandboxing beyond a working directory argument and a hard wall-clock
timeout — see the SAFETY note in supervisor.py, which is the only
intended caller of this module.
"""

import os
import subprocess
import sys
import uuid


def execute_python_code(code: str, workdir: str, timeout: int = 15) -> dict:
    """
    Writes `code` to a temp .py file inside `workdir` and runs it with
    the current Python interpreter, cwd=workdir, and a hard timeout.

    Returns {"success": bool, "stdout": str, "stderr": str}. Never
    raises — a timeout or any subprocess-launch failure both become a
    clean failure result instead of an exception.
    """
    script_path = None

    try:
        os.makedirs(workdir, exist_ok=True)
        script_name = f"_attempt_{uuid.uuid4().hex[:8]}.py"
        script_path = os.path.join(workdir, script_name)

        with open(script_path, "w", encoding="utf-8") as f:
            f.write(code)

        result = subprocess.run(
            [sys.executable, script_name],
            cwd=workdir,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

        return {
            "success": result.returncode == 0,
            "stdout": result.stdout,
            "stderr": result.stderr,
        }

    except subprocess.TimeoutExpired as e:
        stdout = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        stderr = e.stderr.decode("utf-8", "replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
        return {
            "success": False,
            "stdout": stdout,
            "stderr": stderr + f"\n[Execution timed out after {timeout}s]",
        }
    except Exception as e:
        return {
            "success": False,
            "stdout": "",
            "stderr": f"Failed to execute generated code: {type(e).__name__}: {e}",
        }
    finally:
        if script_path:
            try:
                os.remove(script_path)
            except OSError:
                pass
