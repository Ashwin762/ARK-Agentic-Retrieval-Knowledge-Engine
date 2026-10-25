#!/usr/bin/env python3
"""
ARK Live Demo Script
=====================
Run this ONCE, live, in front of an audience, with a browser tab open on
the ARK frontend (http://localhost:5173) sitting visibly next to this
terminal ("the two-window demo").

BEFORE RUNNING THIS SCRIPT:
  1. Start the backend:   uvicorn api.main:app --host 127.0.0.1 --port 8000
  2. Start the frontend:  npm run dev   (inside frontend/)
  3. *** Make sure the backend has been running for at least 1 minute
     before starting this demo. *** Cold start (loading the embedding
     model at import time) measured at ~25-30s on a cold HuggingFace
     cache, ~18s once that cache is warm from a prior run today --
     hitting the API before it's warm just hangs/fails confusingly in
     front of an audience. Warm it up, THEN run this script.
  4. Open http://localhost:5173 in a browser tab the audience can see.

This script talks to the REAL running backend over real HTTP -- nothing
here is mocked, and it costs real Groq API calls (planning + the
pipeline's own LLM calls) each time it runs. It narrates each step so
the presenter knows what's about to happen and what to point at in the
browser.

Designed to be run once for a dry run beforehand (to confirm timings and
narration read cleanly with no audience watching) and once again for the
real thing -- it cleans up every file it creates, both times.
"""

import os
import sys
import time
import requests

# Real LLM answers routinely contain characters outside Windows' default
# console codepage (cp1252) -- a non-breaking hyphen, curly quotes, em
# dashes. Without this, printing a real answer live can crash the whole
# demo mid-sentence in front of an audience (confirmed: it did, on the
# first real run of this script -- see the commit/PR notes).
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE = "http://127.0.0.1:8000"
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SANDBOX_DIR = os.path.join(SCRIPT_DIR, "mcp_sandbox")
SAMPLE_AUDIO_PATH = os.path.join(SCRIPT_DIR, "sample_audio", "ark_demo_sample.wav")
SAMPLE_AUDIO_DIR = os.path.join(SCRIPT_DIR, "sample_audio")

# Files this demo creates -- removed at both the start and the end of the
# run, so the sandbox is always reset for the next take.
DEMO_FILES = ["live_demo_note.txt", "live_demo_note_2.txt"]

PLANNING_REFUSAL_SIGNATURE = "Generated plan is missing 'steps'"


# =============================================================================
# Small helpers
# =============================================================================

def banner(msg: str) -> None:
    print()
    print("=" * 76)
    print(msg)
    print("=" * 76)


def say(msg: str) -> None:
    print(f"\n>>> {msg}")


def pause(msg: str = "Press Enter to continue...") -> None:
    input(f"\n    [ {msg} ] ")


def check_backend() -> None:
    banner("Checking the backend is up and warm...")
    try:
        r = requests.get(f"{BASE}/", timeout=3)
        r.raise_for_status()
        print(f"Backend reachable at {BASE} -> {r.json()}")
    except Exception as e:
        print(f"ERROR: backend is not reachable at {BASE}: {e}")
        print("Start it first:  uvicorn api.main:app --host 127.0.0.1 --port 8000")
        print("...and give it at least a minute to finish loading the embedding model")
        print("before running this script -- do NOT run this script right after starting it.")
        sys.exit(1)


def cleanup_sandbox(label: str) -> None:
    print(f"\n[cleanup: {label}]")
    removed_any = False
    for name in DEMO_FILES:
        path = os.path.join(SANDBOX_DIR, name)
        if os.path.exists(path):
            os.remove(path)
            print(f"  removed {path}")
            removed_any = True
    if not removed_any:
        print("  (nothing to remove -- sandbox already clean)")


def submit_task(goal: str, max_attempts: int = 5) -> dict:
    """Submits a goal, transparently retrying ONLY on the real planning LLM's
    own occasional refusal to produce a plan at all -- never on ARK's own
    permission logic, which has a structurally different error signature."""
    last = None
    for i in range(max_attempts):
        r = requests.post(f"{BASE}/api/v1/agent/tasks", json={"goal": goal}, timeout=60)
        r.raise_for_status()
        data = r.json()
        if PLANNING_REFUSAL_SIGNATURE not in (data.get("error") or ""):
            return data
        last = data
        print(f"  (the planning model declined attempt {i + 1}/{max_attempts} -- retrying with a fresh call...)")
    raise RuntimeError(f"Planner refused {max_attempts} times in a row: {last}")


def approve(approval_id: str, reason: str) -> dict:
    r = requests.post(f"{BASE}/api/v1/agent/approvals/{approval_id}/approve", json={"reason": reason}, timeout=30)
    r.raise_for_status()
    return r.json()


def deny(approval_id: str, reason: str) -> dict:
    r = requests.post(f"{BASE}/api/v1/agent/approvals/{approval_id}/deny", json={"reason": reason}, timeout=30)
    r.raise_for_status()
    return r.json()


def resume(task_id: str, approval_id: str) -> dict:
    r = requests.post(f"{BASE}/api/v1/agent/tasks/{task_id}/resume", json={"approval_id": approval_id}, timeout=60)
    r.raise_for_status()
    return r.json()


def cancel(task_id: str, reason: str) -> dict:
    r = requests.post(f"{BASE}/api/v1/agent/tasks/{task_id}/cancel", json={"reason": reason}, timeout=30)
    r.raise_for_status()
    return r.json()


def poll_task_status(task_id: str, target_statuses: set, timeout: float = 60.0, interval: float = 1.5) -> dict:
    """Polls GET /tasks/{task_id} every `interval` seconds until the task's
    status is one of `target_statuses`, or `timeout` seconds elapse.

    Deliberately never calls approve/deny/resume itself -- the whole point
    is that a human clicks the real button in the real browser, and this
    just observes the resulting real state change, same as the browser's
    own 5-second poll would."""
    deadline = time.time() + timeout
    last_status = None
    while time.time() < deadline:
        r = requests.get(f"{BASE}/api/v1/agent/tasks/{task_id}", timeout=10)
        r.raise_for_status()
        data = r.json()
        last_status = data.get("status")
        if last_status in target_statuses:
            return data
        time.sleep(interval)

    print(
        f"\nTIMED OUT after {timeout:.0f}s waiting for task {task_id} to reach "
        f"one of {sorted(target_statuses)!r} (last observed status: {last_status!r}). "
        f"Did the click happen in the browser?"
    )
    return {"status": last_status, "task_id": task_id}


# =============================================================================
# Demo steps
# =============================================================================

def step_1_discover_and_answer() -> None:
    banner("STEP 1 -- discover_and_answer: find the right file and answer from it")
    say("Submitting a goal that should be answered from sample_documents/ark_overview.pdf...")

    task = submit_task(
        "Use the discover_and_answer tool to find out what ARK is, based on the watched documents."
    )

    if task["status"] == "waiting_for_approval":
        say(
            "discover_and_answer is also a real, approval-gated tool (document.discovery) -- "
            "same as the ones we're about to walk through live. Approving it in the background "
            "here so this step can stay focused on the answer itself; the human-approval flow "
            "is what steps 2-4 are for."
        )
        approval_id = task["pending_approval_id"]
        task_id = task["task_id"]
        approve(approval_id, "auto-approved to keep step 1 focused on the answer")
        task = resume(task_id, approval_id)

    if task["status"] != "completed":
        print(f"UNEXPECTED: task did not complete. status={task['status']!r} error={task.get('error')!r}")
        return

    obs = task["result"]["observations"][-1]["output"]
    print("\n--- Real result ---")
    print(f"File chosen : {obs.get('chosen_file')}")
    print(f"Answer      : {obs.get('answer')}")
    print(f"Confidence  : {obs.get('confidence')}")


def step_2_write_sandbox_file_approve() -> dict:
    banner("STEP 2 -- write_sandbox_file: submit, watch the approval appear")
    say("Submitting a task that writes a real file into the sandbox...")

    task = submit_task(
        f"Use the write_sandbox_file tool to write the text 'Hello from the live ARK demo!' "
        f"into a file named {DEMO_FILES[0]} in the sandbox."
    )

    if task["status"] != "waiting_for_approval":
        print(f"UNEXPECTED: expected waiting_for_approval, got {task['status']!r}: {task.get('error')!r}")
        return task

    say("Watch the browser now -- a real approval request should appear within 5 seconds.")
    time.sleep(6)
    pause("Point at the approval card in the browser, then press Enter to approve it")

    return task


def step_3_approve_and_confirm(task: dict) -> None:
    banner("STEP 3 -- Approve the pending write_sandbox_file request (in the browser)")
    task_id = task["task_id"]

    say("Click Approve in the browser now.")
    resumed = poll_task_status(task_id, target_statuses={"completed", "failed", "stopped"}, timeout=60)
    print(f"Task status: {resumed['status']!r}")

    if resumed["status"] != "completed":
        print(f"UNEXPECTED: expected completed, got {resumed['status']!r}: {resumed.get('error')!r}")
        return

    written_path = os.path.join(SANDBOX_DIR, DEMO_FILES[0])
    if os.path.exists(written_path):
        with open(written_path, "r", encoding="utf-8") as f:
            content = f.read()
        print(f"\nReal file on disk ({written_path}):\n  {content!r}")
    else:
        print(f"\nUNEXPECTED: expected file not found at {written_path}")


def step_4_write_sandbox_file_deny() -> None:
    banner("STEP 4 -- write_sandbox_file again: this time, DENY it")
    say("Submitting a second write task...")

    task = submit_task(
        f"Use the write_sandbox_file tool to write the text 'This one should get denied.' "
        f"into a file named {DEMO_FILES[1]} in the sandbox."
    )

    if task["status"] != "waiting_for_approval":
        print(f"UNEXPECTED: expected waiting_for_approval, got {task['status']!r}: {task.get('error')!r}")
        return

    say("Watch the browser now -- a second approval request should appear within 5 seconds.")
    time.sleep(6)
    pause("Point at the new approval card in the browser, then press Enter when you're ready")

    task_id = task["task_id"]

    say("Click Deny in the browser now.")
    cancelled = poll_task_status(task_id, target_statuses={"completed", "failed", "stopped"}, timeout=60)
    print(f"Task status: {cancelled['status']!r}")

    if cancelled["status"] != "stopped":
        print(f"UNEXPECTED: expected stopped, got {cancelled['status']!r}: {cancelled.get('error')!r}")

    denied_path = os.path.join(SANDBOX_DIR, DEMO_FILES[1])
    print(f"\nFile exists at {denied_path}? {os.path.exists(denied_path)}  (must be False)")


def step_5_delete_sandbox_file_deny_by_policy() -> None:
    banner("STEP 5 -- delete_sandbox_file: refused by POLICY, no human ever asked")
    say("Submitting a task that requires the delete_sandbox_file tool...")

    task = submit_task("Use the delete_sandbox_file tool to delete welcome.txt from the sandbox.")

    say(
        "This was refused by policy BEFORE any human was even asked -- delete is DENY-classified, "
        "not ASK-gated. No approval card appears for this one. Watch: nothing shows up in the "
        "browser at all."
    )

    print(f"\nTask status : {task['status']!r}   (expected: 'stopped', NOT 'waiting_for_approval')")
    print(f"Task error  : {task.get('error')!r}")

    approvals = requests.get(f"{BASE}/api/v1/agent/approvals", params={"task_id": task["task_id"]}, timeout=10).json()
    print(f"Approvals created for this task: {approvals!r}  (must be an empty list)")


def step_6_transcribe_and_answer_audio() -> None:
    banner("STEP 6 -- transcribe_and_answer_audio: real speech in, grounded answer out")
    say("Submitting a task naming a real ~14s speech recording (sample_audio/ark_demo_sample.wav)...")

    if not os.path.exists(SAMPLE_AUDIO_PATH):
        print(f"UNEXPECTED: sample audio missing at {SAMPLE_AUDIO_PATH}")
        return

    task = submit_task(
        f"Use the transcribe_and_answer_audio tool to transcribe the audio file at "
        f"'{SAMPLE_AUDIO_PATH}' and answer: according to this recording, what does it "
        f"claim the system can do?"
    )

    if task["status"] != "waiting_for_approval":
        print(f"UNEXPECTED: expected waiting_for_approval, got {task['status']!r}: {task.get('error')!r}")
        return

    say(
        "This is a NEW capability, audio.qa -- ASK-gated for the same reason document.qa is: "
        "it's a real LLM call synthesizing an answer, not a passive read. Watch the browser -- "
        "a real approval request should appear within 5 seconds."
    )
    time.sleep(6)
    pause("Point at the approval card in the browser, then press Enter to approve it")

    task_id = task["task_id"]

    say("Click Approve in the browser now.")
    resumed = poll_task_status(task_id, target_statuses={"completed", "failed", "stopped"}, timeout=60)
    print(f"Task status: {resumed['status']!r}")

    if resumed["status"] != "completed":
        print(f"UNEXPECTED: expected completed, got {resumed['status']!r}: {resumed.get('error')!r}")
        return

    obs = resumed["result"]["observations"][-1]["output"]
    print("\n--- Real result ---")
    print(f"Transcript  : {obs.get('transcript')}")
    print(f"Duration    : {obs.get('duration')}s")
    print(f"Language    : {obs.get('language')}")
    print(f"Answer      : {obs.get('answer')}")
    say(
        "Notice Whisper may render 'ARK' phonetically as 'ARC' -- a real, known speech-to-text "
        "homophone quirk, not a bug. Watch how the answer stays honestly grounded in exactly "
        "what was transcribed either way."
    )


def step_7_discover_and_answer_audio() -> None:
    banner("STEP 7 -- discover_and_answer_audio: find the right audio file and answer from it")
    say(
        "Like Step 1's document discovery, this beat needs no manual upload or path -- ARK "
        "finds the right audio file on its own, in a folder a human already approved at the "
        "folder level (sample_audio/, now listed in config/watched_dirs.json's "
        "watched_audio_directories), not one this request names directly."
    )

    if not os.path.isdir(SAMPLE_AUDIO_DIR):
        print(f"UNEXPECTED: watched audio directory missing at {SAMPLE_AUDIO_DIR}")
        return

    task = submit_task(
        "Use the discover_and_answer_audio tool to find and summarize what's said in the "
        "demo audio recording."
    )

    if task["status"] == "waiting_for_approval":
        say(
            "discover_and_answer_audio is a real, approval-gated tool too (audio.discovery) -- "
            "the human-approval click for a NEW audio capability was already shown live in "
            "Step 6 (audio.qa), so this one is approved in the background to keep this step "
            "focused on the discovery result itself, the same call already made for Step 1's "
            "document.discovery."
        )
        approval_id = task["pending_approval_id"]
        task_id = task["task_id"]
        approve(approval_id, "auto-approved to keep step 7 focused on the discovery result")
        task = resume(task_id, approval_id)

    if task["status"] != "completed":
        print(f"UNEXPECTED: task did not complete. status={task['status']!r} error={task.get('error')!r}")
        return

    obs = task["result"]["observations"][-1]["output"]
    print("\n--- Real result ---")
    print(f"File chosen : {obs.get('chosen_file')}")
    print(f"Transcript  : {obs.get('transcript')}")
    print(f"Answer      : {obs.get('answer')}")


# =============================================================================
# Main
# =============================================================================

def main() -> None:
    banner("ARK LIVE DEMO")
    print(
        "Make sure the backend has been running for at least 1 minute before starting this demo.\n"
        "(Cold start loads an embedding model at import time: ~25-30s on a cold HuggingFace cache,\n"
        "~18s once warm from a prior run today -- give it a full minute of headroom regardless.)\n"
    )
    print(f"Backend expected at : {BASE}")
    print("Frontend expected at: http://localhost:5173  (open this in a visible browser tab now)")
    pause("Ready? Press Enter to begin the demo")

    check_backend()
    cleanup_sandbox("pre-demo reset")

    try:
        step_1_discover_and_answer()
        pause("Step 1 done. Press Enter to move to the approval-flow steps")

        pending_task = step_2_write_sandbox_file_approve()
        if pending_task.get("status") == "waiting_for_approval":
            step_3_approve_and_confirm(pending_task)

        step_4_write_sandbox_file_deny()
        step_5_delete_sandbox_file_deny_by_policy()

        pause("Step 5 done. Press Enter to move to the audio step")
        step_6_transcribe_and_answer_audio()

        pause("Step 6 done. Press Enter to move to the audio discovery step")
        step_7_discover_and_answer_audio()

        banner("DEMO COMPLETE")
    finally:
        cleanup_sandbox("post-demo reset")


if __name__ == "__main__":
    main()
