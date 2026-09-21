"""
Real, end-to-end integration test for discover_and_answer_audio, which
mirrors discover_and_answer's exact shape (list a watched directory -> one
LLM selection call over filenames only -> run the existing, unmodified
content pipeline) but for AUDIO: it adds one new step in front of the
EXISTING, unmodified app.audio_mode.transcribe_audio() and
ask_about_audio() -- the same two functions transcribe_and_answer_audio
(its sibling) and orchestrator.py's audio_qa route already call, in the
same order.

Proves, over real HTTP against the real production wiring:
  1. discover_and_answer_audio is capability AUDIO_DISCOVERY -- a NEW
     capability this task adds to PermissionPolicy.default()'s
     approval_required_capabilities (see permission_engine.py) -- so it
     genuinely pauses at WAITING_FOR_APPROVAL (ASK, not ALLOW), and
     reports risk_level MEDIUM (reasoned fresh against both AUDIO_QA and
     DOCUMENT_DISCOVERY -- see build_discover_and_answer_audio_tool()'s
     own docstring).
  2. Approve -> resume -> given a watched audio folder with a real speech
     recording and an irrelevant distractor, the RIGHT file is genuinely
     selected (by filename alone, not content -- nothing is transcribed
     until a file is chosen) by a real LLM call, then transcribe_audio()
     + ask_about_audio() run for real on that file, producing a real
     transcript and a real grounded answer.
  3. A goal matching nothing in the watched folder produces a graceful
     "nothing relevant found" result (a completed task, not a forced
     wrong pick) -- and transcribe_audio()/ask_about_audio() are never
     even called in that case.

Built in-process (real TestClient, real ASGI routing, real business
logic -- same methodology as test_integration_discover_and_answer.py and
test_integration_audio_qa.py) so real pass-through spies can be attached
to audio_mode.transcribe_audio() and audio_mode.ask_about_audio()
themselves, proving exactly which file was opened and confirming neither
function was duplicated or reimplemented.

No vector_store/graph_store path-isolation fixture is needed here, unlike
test_integration_discover_and_answer.py's: transcribe_audio()/ask_about_
audio() write no persistent state anywhere (audio_mode.py's own docstring:
"Transcripts are returned to the caller only -- not embedded or indexed"),
so there is no real project state this test could ever corrupt. The
watched directory itself IS still a tmp_path-based, test-local folder --
app.watched_dirs_config.load_watched_audio_dirs is monkeypatched to point
at it for the duration of each test, restored in `finally`, so this test
never depends on or mutates the real production config/watched_dirs.json.

Marked @pytest.mark.integration: costs real Groq LLM calls (planning +
verification + the file-selection call + a real Whisper transcription +
a real answer-generation call).

Run with: pytest --run-integration tests/test_integration_discover_and_answer_audio.py
"""

import os
import shutil
import sys

import pytest
from fastapi import FastAPI

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from starlette.testclient import TestClient

from app.tool_registry import ToolRegistry, build_discover_and_answer_audio_tool
from app.permission_engine import PermissionEngine, PermissionPolicy
from app.execution_boundary import ExecutionBoundary
from app.agent_runtime import AgentRuntime
from app.approval_manager import ApprovalManager
from app.local_agent import LocalAgentHost, HostConfig
from app.agent_communication import create_agent_api_router
from app import audio_mode
from app import watched_dirs_config

pytestmark = pytest.mark.integration

_PLANNING_REFUSAL_SIGNATURE = "Generated plan is missing 'steps'"

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_REAL_SPEECH_SAMPLE_PATH = os.path.join(_REPO_ROOT, "sample_audio", "ark_demo_sample.wav")


def _submit_task_with_retry(client: TestClient, payload: dict, max_attempts: int = 5) -> dict:
    """Retries ONLY on the real planning LLM's own occasional refusal to produce a plan at all -- never on ARK's own logic."""
    last_data = None
    for attempt in range(max_attempts):
        resp = client.post("/api/v1/agent/tasks", json=payload)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        if _PLANNING_REFUSAL_SIGNATURE not in (data.get("error") or ""):
            return data
        last_data = data
        print(f"  (planning LLM declined on attempt {attempt + 1}/{max_attempts}, retrying with a real new call...)")
    pytest.fail(f"Real planning LLM refused to produce a plan {max_attempts} times in a row: {last_data}")


@pytest.fixture
def watched_audio_dir_with_two_files(tmp_path):
    """
    A real, isolated watched audio directory with two real audio files --
    only one relevant to the tests' goal. Both are genuine, playable WAV
    files (real Whisper API calls need real audio, not arbitrary bytes):
      - product_demo_narration.wav: a copy of sample_audio/ark_demo_sample.wav,
        real synthesized SPEECH describing what ARK does (~14s).
      - calibration_test_tone.wav: a pure 440Hz tone (same synthesis as
        conftest.py's sample_audio_path fixture) -- real, valid audio, but
        no spoken content and a filename suggesting it is irrelevant.
    The filenames alone (no content) are what the selection LLM sees, so
    they are deliberately named to be distinguishable by name.
    """
    assert os.path.exists(_REAL_SPEECH_SAMPLE_PATH), (
        f"real speech sample missing at {_REAL_SPEECH_SAMPLE_PATH} -- see the task that added it"
    )
    import math
    import struct
    import wave

    d = tmp_path / "watched_audio"
    d.mkdir()

    shutil.copyfile(_REAL_SPEECH_SAMPLE_PATH, d / "product_demo_narration.wav")

    sample_rate = 16000
    duration_s = 2
    freq_hz = 440.0
    tone_path = d / "calibration_test_tone.wav"
    with wave.open(str(tone_path), "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(sample_rate * duration_s):
            value = int(32767 * 0.3 * math.sin(2 * math.pi * freq_hz * i / sample_rate))
            frames += struct.pack("<h", value)
        wf.writeframes(bytes(frames))

    return str(d)


@pytest.fixture
def discover_audio_stack(watched_audio_dir_with_two_files):
    """Builds the real production stack in-process (same construction as api/main.py) so real spies can be attached."""
    registry = ToolRegistry()
    registry.register(build_discover_and_answer_audio_tool())
    assert registry.has("discover_and_answer_audio")

    approval_manager = ApprovalManager()
    engine = PermissionEngine(PermissionPolicy.default(), approval_manager=approval_manager)
    boundary = ExecutionBoundary(registry, engine, approval_manager=approval_manager)
    runtime = AgentRuntime(boundary, registry, approval_manager=approval_manager)
    host = LocalAgentHost(runtime, config=HostConfig(), approval_manager=approval_manager)
    host.start()

    app = FastAPI()
    app.include_router(create_agent_api_router(host))
    client = TestClient(app)

    # Point discover_and_answer_audio at this test's own isolated watched
    # audio folder -- never touches the real production
    # config/watched_dirs.json.
    real_load_watched_audio_dirs = watched_dirs_config.load_watched_audio_dirs
    watched_dirs_config.load_watched_audio_dirs = lambda: [
        {"path": watched_audio_dir_with_two_files, "label": "test", "added_at": "2026-09-21T00:00:00Z"}
    ]

    # Real pass-through spies on audio_mode's OWN, unmodified functions --
    # confirms exactly which file was opened, and that neither function
    # was duplicated.
    transcribe_calls = []
    real_transcribe_audio = audio_mode.transcribe_audio

    def _spy_transcribe_audio(audio_path, *args, **kwargs):
        result = real_transcribe_audio(audio_path, *args, **kwargs)
        transcribe_calls.append({"audio_path": audio_path, "result": result})
        return result

    audio_mode.transcribe_audio = _spy_transcribe_audio

    ask_calls = []
    real_ask_about_audio = audio_mode.ask_about_audio

    def _spy_ask_about_audio(question, transcript, *args, **kwargs):
        result = real_ask_about_audio(question, transcript, *args, **kwargs)
        ask_calls.append({"question": question, "transcript": transcript, "result": result})
        return result

    audio_mode.ask_about_audio = _spy_ask_about_audio

    try:
        yield {"client": client, "transcribe_calls": transcribe_calls, "ask_calls": ask_calls}
    finally:
        watched_dirs_config.load_watched_audio_dirs = real_load_watched_audio_dirs
        audio_mode.transcribe_audio = real_transcribe_audio
        audio_mode.ask_about_audio = real_ask_about_audio


def test_discover_and_answer_audio_selects_the_right_file_after_approval(discover_audio_stack):
    client = discover_audio_stack["client"]
    transcribe_calls = discover_audio_stack["transcribe_calls"]
    ask_calls = discover_audio_stack["ask_calls"]

    # ── 1. Submit a task requiring discover_and_answer_audio ─────────
    task_data = _submit_task_with_retry(
        client,
        {
            "goal": (
                "Use the discover_and_answer_audio tool to find out: according to the "
                "watched audio recordings, what does the demo claim the system can do?"
            )
        },
    )
    print("\n=== 1. POST /api/v1/agent/tasks -> real response ===")
    print(task_data)

    # ── 2. Genuinely pauses at WAITING_FOR_APPROVAL (ASK, not ALLOW),
    # real MEDIUM risk_level ───────────────────────────────────────
    assert task_data["status"] == "waiting_for_approval", task_data
    task_id = task_data["task_id"]
    approval_id = task_data["pending_approval_id"]
    assert approval_id

    approvals_resp = client.get("/api/v1/agent/approvals", params={"task_id": task_id})
    approval = [a for a in approvals_resp.json() if a["approval_id"] == approval_id][0]
    print("\n=== Real pending approval ===")
    print(approval)
    assert approval["tool_name"] == "discover_and_answer_audio"
    assert approval["capability"] == "audio.discovery"
    assert approval["risk_level"] == "medium"

    # ── 3. Approve ───────────────────────────────────────────────
    approve_resp = client.post(
        f"/api/v1/agent/approvals/{approval_id}/approve", json={"reason": "integration test approval"}
    )
    assert approve_resp.status_code == 200, approve_resp.text

    # ── 4. Resume ────────────────────────────────────────────────
    resume_resp = client.post(f"/api/v1/agent/tasks/{task_id}/resume", json={"approval_id": approval_id})
    assert resume_resp.status_code == 200, resume_resp.text
    resumed_task = resume_resp.json()
    print("\n=== 4. POST /tasks/{id}/resume -> real response ===")
    print(resumed_task)
    assert resumed_task["status"] == "completed", (
        f"expected completed, got {resumed_task['status']!r}: {resumed_task.get('error')}"
    )

    # ── 5. Real spies confirm audio_mode's own functions were genuinely
    # called, on the RIGHT file, with real results (not mocked) ──────
    assert transcribe_calls, "audio_mode.transcribe_audio was never actually invoked"
    assert ask_calls, "audio_mode.ask_about_audio was never actually invoked"
    real_transcription = transcribe_calls[0]["result"]
    real_qa = ask_calls[0]["result"]
    print("\n=== Real spy call into audio_mode.transcribe_audio ===")
    print({"audio_path": transcribe_calls[0]["audio_path"], "result": real_transcription})
    print("\n=== Real spy call into audio_mode.ask_about_audio ===")
    print(real_qa)

    assert transcribe_calls[0]["audio_path"].endswith("product_demo_narration.wav"), (
        f"expected the real speech file to be selected, got: {transcribe_calls[0]['audio_path']}"
    )
    assert real_transcription["success"] is True, real_transcription.get("error")
    assert real_transcription["duration"] > 5, "expected the real ~14s recording's duration, not the 2s tone"

    transcript_lower = real_transcription["text"].lower()
    assert "demonstration" in transcript_lower
    assert "transcribe" in transcript_lower

    # ── 6. The tool's own output reports which file was chosen
    # (transparency), and carries the real transcript/answer through
    # intact -- not a summary or reformatting ─────────────────────
    observation = resumed_task["result"]["observations"][-1]
    assert observation["success"] is True
    tool_output = observation["output"]
    print("\n=== 6. Real structured tool output ===")
    print(tool_output)
    assert tool_output["chosen_file"] == "product_demo_narration.wav"
    assert tool_output["transcript"] == real_transcription["text"]
    assert tool_output["answer"] == real_qa["answer"]
    assert tool_output["answer"].strip() != ""


def test_discover_and_answer_audio_no_relevant_file_is_graceful_not_forced(discover_audio_stack):
    client = discover_audio_stack["client"]
    transcribe_calls = discover_audio_stack["transcribe_calls"]
    ask_calls = discover_audio_stack["ask_calls"]

    # ── 1. Submit a task with a goal matching NEITHER of the two watched
    # audio files ──────────────────────────────────────────────────
    task_data = _submit_task_with_retry(
        client,
        {
            "goal": (
                "Use the discover_and_answer_audio tool to find out: according to the "
                "watched audio recordings, what is grandmother's secret soup recipe?"
            )
        },
    )
    print("\n=== 1. POST /api/v1/agent/tasks -> real response (no relevant file) ===")
    print(task_data)

    assert task_data["status"] == "waiting_for_approval", task_data
    task_id = task_data["task_id"]
    approval_id = task_data["pending_approval_id"]

    approve_resp = client.post(
        f"/api/v1/agent/approvals/{approval_id}/approve",
        json={"reason": "approving to prove the no-relevant-file case is graceful"},
    )
    assert approve_resp.status_code == 200, approve_resp.text

    resume_resp = client.post(f"/api/v1/agent/tasks/{task_id}/resume", json={"approval_id": approval_id})
    assert resume_resp.status_code == 200, resume_resp.text
    resumed_task = resume_resp.json()
    print("\n=== POST /tasks/{id}/resume -> real response (no relevant file) ===")
    print(resumed_task)

    # ── 2. Graceful "nothing relevant" -- a completed task, not a forced
    # wrong pick and not a confusing failure ──────────────────────────
    assert resumed_task["status"] == "completed", (
        f"expected a clean completion reporting no relevant file, got "
        f"{resumed_task['status']!r}: {resumed_task.get('error')}"
    )
    observation = resumed_task["result"]["observations"][-1]
    tool_output = observation["output"]
    print("\n=== 2. Real 'no relevant file' structured answer ===")
    print(tool_output)
    assert tool_output["chosen_file"] is None
    assert "no" in tool_output["answer"].lower()

    # ── 3. Since nothing was selected, the pipeline must never even
    # reach transcribe_audio()/ask_about_audio() -- no forced pick means
    # no file is ever transcribed ─────────────────────────────────────
    assert not transcribe_calls, f"expected no file to be transcribed, but got: {transcribe_calls}"
    assert not ask_calls, f"expected ask_about_audio to never be called, but got: {ask_calls}"
