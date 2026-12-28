"""Demo voice VERIFY fixes, found in the real-window quick-command runs.

1. Every quick command's Done line said "1 step didn't work": the first attempt of a
   step that stops to ask for approval is logged as blocked, then it runs again after
   the yes. That pause is not a failure. The line now repeats what the tool reported
   ("Opened GitHub.") and offers no Rewind for things that cannot be put back.
2. ARK's own per-client limit (10 goals a minute) showed "Rate limit reached. Retrying
   in a fews..." plus a hint to switch to a local model: nothing retries, the seconds
   were missing, and a local model would not help. The message now says what to do.

Both are TypeScript; they are bundled with the frontend's own esbuild and run in node.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FRONT = ROOT / "frontend"
ESBUILD = FRONT / "node_modules" / ".bin" / ("esbuild.cmd" if shutil.which("cmd") else "esbuild")


def _run_ts(module: str, call: str, tmp_path) -> object:
    node = shutil.which("node")
    if not node or not ESBUILD.exists():
        pytest.skip("node or the frontend's esbuild is not installed")
    entry = tmp_path / "entry.ts"
    entry.write_text(f"import * as m from {json.dumps(str(FRONT / 'src' / 'utils' / module).replace(chr(92), '/'))};\n"
                     f"console.log(JSON.stringify({call}));\n", encoding="utf-8")
    out = tmp_path / "out.js"
    subprocess.run([str(ESBUILD), str(entry), "--bundle", "--platform=node", f"--outfile={out}", "--log-level=error"],
                   check=True, cwd=FRONT, timeout=60)
    res = subprocess.run([node, str(out)], capture_output=True, text=True, encoding="utf-8", check=True, timeout=30)
    return json.loads(res.stdout.strip().splitlines()[-1])


BLOCKED = {"tool_name": "open_link", "success": False, "output": None,
           "error": {"message": "Tool invocation blocked by policy: Capability 'desktop.open_url' requires user approval by policy.",
                     "type": "PermissionDenied"}}


def test_a_step_that_waited_for_approval_is_not_a_failed_step(tmp_path):
    ran = {"tool_name": "open_link", "success": True, "output": {"message": "Opened GitHub.", "opened": True}}
    done = _run_ts("runSummary.ts", f"m.summariseRun('t1', {json.dumps([BLOCKED, ran])})", tmp_path)
    assert done["text"] == "Done. Opened GitHub."
    assert done["rewind"] is False                      # a browser tab cannot be put back


def test_spotify_music_names_the_app_and_says_what_is_playing(tmp_path):
    obs = [{"tool_name": "approve_plan_click", "success": True, "output": {}},
           {"tool_name": "launch_known_application", "success": True, "output": {}},
           {"tool_name": "media_control", "success": True, "output": {"message": "Playing \u201cX\u201d in Spotify."}}]
    done = _run_ts("runSummary.ts", f"m.summariseRun('t2', {json.dumps(obs)})", tmp_path)
    assert done["text"] == "Done. Opened 1 app. Playing \u201cX\u201d in Spotify."


def test_a_real_failure_is_still_counted_and_file_changes_still_offer_rewind(tmp_path):
    denied = {"tool_name": "move_file", "success": False, "output": None,
              "error": {"message": "Tool invocation blocked by policy: denied", "type": "PermissionDenied"}}
    moved = {"tool_name": "move_file", "success": True, "output": {}}
    done = _run_ts("runSummary.ts", f"m.summariseRun('t3', {json.dumps([moved, moved, denied])})", tmp_path)
    assert done["text"] == "Done. Moved 2 files. 1 step didn't work."
    assert done["rewind"] is True


def test_arks_own_limit_says_what_to_do_and_never_claims_a_retry(tmp_path):
    detail = "Rate limit exceeded: max 10 requests per 60s per client. Please slow down and try again shortly."
    msg = _run_ts("friendlyError.ts", f"m.friendlyErrorMessageWithHint({json.dumps(detail)})", tmp_path)
    assert msg == "That's a lot of requests in one minute. Wait a few seconds and try again."


def test_the_models_limit_keeps_the_local_model_hint_and_reads_properly(tmp_path):
    msg = _run_ts("friendlyError.ts", "[m.friendlyErrorMessageWithHint('HTTP 429'),"
                  " m.friendlyErrorMessage('429 rate_limit: please try again in 7.2s').message]", tmp_path)
    assert msg[0].startswith("The model's rate limit was reached. Wait a few seconds and try again.")
    assert "Ollama" in msg[0] and "fews" not in msg[0] and "Retrying" not in msg[0]
    assert msg[1] == "The model's rate limit was reached. Try again in 8 s."


def test_the_server_reason_reaches_the_message():
    api = (FRONT / "src" / "services" / "api.ts").read_text(encoding="utf-8")
    assert api.count('typeof errData.detail === "string" ? errData.detail : ""') == 3


def test_quick_command_tools_are_hidden_from_the_model_and_open_url_keeps_its_fast_path():
    """Found by the full suite: the new open_link tool outranked open_url for "open youtube.com",
    so the fast path picked it and fell back to the model. The quick-command tools are now
    hidden from the planner and from tool ranking; only _try_quick_plan (the user's words) uses them."""
    from app.agent_runtime import PLANNER_HIDDEN_TOOLS, QUICK_COMMAND_TOOLS
    assert QUICK_COMMAND_TOOLS == {"open_link", "compose_email", "media_control"}
    assert QUICK_COMMAND_TOOLS <= PLANNER_HIDDEN_TOOLS
    src = (ROOT / "app" / "agent_runtime.py").read_text(encoding="utf-8")
    assert "plan.runtime_tools = {st.tool_name for st in steps} & QUICK_COMMAND_TOOLS" in src
