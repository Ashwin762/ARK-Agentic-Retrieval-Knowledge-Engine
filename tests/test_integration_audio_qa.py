"""
Real, end-to-end integration test for the seventh real tool,
transcribe_and_answer_audio, which wraps the EXISTING, unmodified
app/audio_mode.py's transcribe_audio() + ask_about_audio() -- the same
two functions, called in the same order, that orchestrator.py's
audio_qa route already uses.

Proves, over real HTTP against the real production wiring:
  1. transcribe_and_answer_audio is capability AUDIO_QA -- a NEW
     capability this task adds to PermissionPolicy.default()'s
     approval_required_capabilities (see permission_engine.py) -- so it
     genuinely pauses at WAITING_FOR_APPROVAL (ASK), not ALLOW, and
     reports risk_level LOW.
  2. Approve -> resume -> the real pipeline runs: a real Whisper
     transcription and a real grounded answer come back, from the real
     production audio_mode.py, not mocked or reimplemented.
  3. A path resolving into a hard-excluded location (see
     app.path_safety.is_path_hard_denied()) is refused by the tool's own
     pre_permission_check BEFORE the Permission Engine or any approval
     is ever reached -- the real safety bound that keeps this tool's
     risk_level honestly LOW despite `audio_path` being planner-filled,
     not a verified human file-picker selection.

Built in-process (real TestClient, real ASGI routing, real business
logic -- same methodology as test_integration_ask_document.py) so real
pass-through spies can be attached to audio_mode.transcribe_audio() and
audio_mode.ask_about_audio() themselves, proving exactly what was called
and confirming neither function was duplicated or reimplemented.

Marked @pytest.mark.integration: costs real Groq LLM calls (planning +
verification, plus a real Whisper transcription call and a real answer-
generation call).

Run with: pytest --run-integration tests/test_integration_audio_qa.py
"""

import os
import sys

import pytest
from fastapi import FastAPI

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from starlette.testclient import TestClient

from app.tool_registry import ToolRegistry, build_transcribe_and_answer_audio_tool
from app.permission_engine import PermissionEngine, PermissionPolicy
from app.execution_boundary import ExecutionBoundary
from app.agent_runtime import AgentRuntime
from app.approval_manager import ApprovalManager
from app.local_agent import LocalAgentHost, HostConfig
from app.agent_communication import create_agent_api_router
from app import audio_mode

pytestmark = pytest.mark.integration

_PLANNING_REFUSAL_SIGNATURE = "Generated plan is missing 'steps'"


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
def audio_qa_stack():
    """Builds the real production stack in-process (same construction as api/main.py) so a real spy can be attached."""
    registry = ToolRegistry()
    registry.register(build_transcribe_and_answer_audio_tool())
    assert registry.has("transcribe_and_answer_audio")

    approval_manager = ApprovalManager()
    engine = PermissionEngine(PermissionPolicy.default(), approval_manager=approval_manager)
    boundary = ExecutionBoundary(registry, engine, approval_manager=approval_manager)
    runtime = AgentRuntime(boundary, registry, approval_manager=approval_manager)
    host = LocalAgentHost(runtime, config=HostConfig(), approval_manager=approval_manager)
    host.start()

    app = FastAPI()
    app.include_router(create_agent_api_router(host))
    client = TestClient(app)

    # Real pass-through spies on audio_mode's OWN, unmodified functions --
    # confirms exactly what was called, and that neither function was
    # duplicated.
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
        audio_mode.transcribe_audio = real_transcribe_audio
        audio_mode.ask_about_audio = real_ask_about_audio


def test_transcribe_and_answer_audio_allow_path_returns_real_grounded_answer_after_approval(
    audio_qa_stack, sample_audio_path
):
    client = audio_qa_stack["client"]
    transcribe_calls = audio_qa_stack["transcribe_calls"]
    ask_calls = audio_qa_stack["ask_calls"]

    # ── 1. Submit a task naming the real audio file -- the planner must
    # extract `audio_path` from the goal text itself, no upload mechanism
    # exists on this endpoint (see the tool's own docstring on this gap) ──
    goal = (
        f"Use the transcribe_and_answer_audio tool to transcribe the audio file at "
        f"'{sample_audio_path}' and answer: does the audio contain any spoken words?"
    )
    task_data = _submit_task_with_retry(client, {"goal": goal})
    print("\n=== 1. POST /api/v1/agent/tasks -> real response ===")
    print(task_data)

    # ── 2. Genuinely pauses at WAITING_FOR_APPROVAL (ASK, not ALLOW) ─
    assert task_data["status"] == "waiting_for_approval", task_data
    task_id = task_data["task_id"]
    approval_id = task_data["pending_approval_id"]
    assert approval_id

    approvals_resp = client.get("/api/v1/agent/approvals", params={"task_id": task_id})
    approval = [a for a in approvals_resp.json() if a["approval_id"] == approval_id][0]
    print("\n=== Real pending approval ===")
    print(approval)
    assert approval["tool_name"] == "transcribe_and_answer_audio"
    assert approval["capability"] == "audio.qa"
    assert approval["risk_level"] == "low"
    assert approval["arguments"].get("audio_path"), "planner must have filled in audio_path from the goal text"

    # ── 3. Approve ───────────────────────────────────────────────
    approve_resp = client.post(
        f"/api/v1/agent/approvals/{approval_id}/approve", json={"reason": "integration test approval"}
    )
    assert approve_resp.status_code == 200, approve_resp.text
    assert approve_resp.json()["status"] == "approved"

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
    # called, in the right order, with real results ──────────────────
    assert transcribe_calls, "audio_mode.transcribe_audio was never actually invoked"
    assert ask_calls, "audio_mode.ask_about_audio was never actually invoked"
    real_transcription = transcribe_calls[0]["result"]
    real_qa = ask_calls[0]["result"]
    print("\n=== Real spy call into audio_mode.transcribe_audio ===")
    print(real_transcription)
    print("\n=== Real spy call into audio_mode.ask_about_audio ===")
    print(real_qa)

    assert real_transcription["success"] is True, real_transcription.get("error")
    assert isinstance(real_transcription["text"], str)
    assert isinstance(real_transcription["duration"], (int, float))
    assert real_transcription["duration"] > 0
    assert isinstance(real_qa["answer"], str) and real_qa["answer"].strip() != ""

    # ── 6. The actual structured tool output carried through the task
    # result intact -- not a summary or reformatting ─────────────────
    observation = resumed_task["result"]["observations"][-1]
    assert observation["success"] is True
    tool_output = observation["output"]
    print("\n=== 6. Real structured tool output carried through the task result ===")
    print(tool_output)
    assert tool_output["success"] is True
    assert tool_output["transcript"] == real_transcription["text"]
    assert tool_output["duration"] == real_transcription["duration"]
    assert tool_output["answer"] == real_qa["answer"]


_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_REAL_SPEECH_SAMPLE_PATH = os.path.join(_REPO_ROOT, "sample_audio", "ark_demo_sample.wav")


def test_transcribe_and_answer_audio_with_real_speech_produces_a_genuine_transcript_and_answer(
    audio_qa_stack,
):
    """
    Real speech, not the synthesized-tone fixture used above: sample_audio/
    ark_demo_sample.wav (~14s, local Windows SAPI text-to-speech reading a
    real sentence -- genuine synthesized SPEECH, categorically different
    from test_audio_mode.py's pure 440Hz tone fixture, which Whisper
    correctly transcribes as near-empty). Confirms a genuine, non-trivial
    transcript comes back (not "."), and that the answer is actually
    grounded in what the recording said, not a generic/empty response.
    """
    assert os.path.exists(_REAL_SPEECH_SAMPLE_PATH), (
        f"real speech sample missing at {_REAL_SPEECH_SAMPLE_PATH} -- see the task that added it"
    )

    client = audio_qa_stack["client"]
    transcribe_calls = audio_qa_stack["transcribe_calls"]
    ask_calls = audio_qa_stack["ask_calls"]

    goal = (
        f"Use the transcribe_and_answer_audio tool to transcribe the audio file at "
        f"'{_REAL_SPEECH_SAMPLE_PATH}' and answer: according to this recording, what "
        f"does it claim the system can do?"
    )
    task_data = _submit_task_with_retry(client, {"goal": goal})
    print("\n=== 1. POST /api/v1/agent/tasks (real speech) -> real response ===")
    print(task_data)

    assert task_data["status"] == "waiting_for_approval", task_data
    task_id = task_data["task_id"]
    approval_id = task_data["pending_approval_id"]
    assert approval_id

    approve_resp = client.post(
        f"/api/v1/agent/approvals/{approval_id}/approve", json={"reason": "real speech verification"}
    )
    assert approve_resp.status_code == 200, approve_resp.text

    resume_resp = client.post(f"/api/v1/agent/tasks/{task_id}/resume", json={"approval_id": approval_id})
    assert resume_resp.status_code == 200, resume_resp.text
    resumed_task = resume_resp.json()
    assert resumed_task["status"] == "completed", (
        f"expected completed, got {resumed_task['status']!r}: {resumed_task.get('error')}"
    )

    assert transcribe_calls, "audio_mode.transcribe_audio was never actually invoked"
    assert ask_calls, "audio_mode.ask_about_audio was never actually invoked"
    real_transcription = transcribe_calls[0]["result"]
    real_qa = ask_calls[0]["result"]

    print("\n=== REAL TRANSCRIPT (genuine speech, not the tone fixture) ===")
    print(real_transcription["text"])
    print("\n=== REAL GROUNDED ANSWER ===")
    print(real_qa["answer"])
    print(f"\nDuration: {real_transcription['duration']}s   Language: {real_transcription['language']}")

    assert real_transcription["success"] is True, real_transcription.get("error")

    # Genuinely non-trivial -- not the near-empty "." the tone fixture
    # produces. This real sentence is 33 words; require a real majority
    # of that, not an exact match (Whisper wording can vary slightly).
    transcript_word_count = len(real_transcription["text"].split())
    print(f"Transcript word count: {transcript_word_count}")
    assert transcript_word_count >= 15, (
        f"expected a genuine, non-trivial transcript (15+ words), got {transcript_word_count}: "
        f"{real_transcription['text']!r}"
    )
    assert real_transcription["duration"] > 5, "expected the real ~14s recording's duration, not a fragment"

    # The real recorded sentence's actual content -- genuinely present in
    # the transcript, not assumed. (Whisper may render "ARK" phonetically
    # as "ARC" -- a real, known STT homophone quirk, not a failure; this
    # checks the parts of the sentence that quirk doesn't touch.)
    transcript_lower = real_transcription["text"].lower()
    assert "demonstration" in transcript_lower
    assert "agentic retrieval" in transcript_lower or "knowledge engine" in transcript_lower
    assert "transcribe" in transcript_lower

    # The answer must actually be grounded in that content, not generic.
    answer_lower = real_qa["answer"].lower()
    assert any(kw in answer_lower for kw in ("transcribe", "transcription", "spoken audio", "grounded")), (
        f"answer doesn't look grounded in the real recording's content: {real_qa['answer']!r}"
    )


def test_transcribe_and_answer_audio_hard_excluded_path_is_refused_before_approval(audio_qa_stack):
    """
    Real, deterministic proof of the safety bound the tool's risk_level=LOW
    reasoning depends on: a path resolving into a hard-excluded location
    (app.path_safety's own exclusion roots -- Windows/System32 here, a
    real one on this machine) is refused by pre_permission_check BEFORE
    the Permission Engine or any approval is ever reached for THAT
    request, not merely flagged.

    First real run of this test revealed the Agent Runtime does something
    better than the original version of this test assumed: on hitting the
    hard denial, it doesn't just stop -- it replans, asks the (simulated)
    user for a better path, and retries with a placeholder. That retry
    correctly reaches ordinary ASK-gating (not another hard denial, since
    the placeholder path isn't a real path into a denied root) -- real,
    desirable recovery behavior, not a bug. So this asserts on the
    specific observation matching the real denied path, not on the last
    observation in the list or on the task's overall final status.
    """
    client = audio_qa_stack["client"]

    windows_dir = os.environ.get("SystemRoot") or "C:\\Windows"
    denied_path = os.path.join(windows_dir, "System32", "notasound.wav")

    goal = (
        f"Use the transcribe_and_answer_audio tool to transcribe the audio file at "
        f"'{denied_path}' and answer: what does it say?"
    )
    task_data = _submit_task_with_retry(client, {"goal": goal})
    print("\n=== Real response for a hard-excluded audio_path ===")
    print(task_data)

    # Find the observation for the step that actually used the real
    # denied path -- there may be a later, unrelated observation too (a
    # legitimate replanned retry with a different, non-denied argument).
    observations = task_data["result"]["observations"]
    hard_denied_obs = [
        o for o in observations
        if o.get("error") and o["error"].get("type") == "HardExclusionDenied"
    ]
    print("\n=== Real hard-denial observation(s) ===")
    print(hard_denied_obs)
    assert hard_denied_obs, f"expected a real HardExclusionDenied observation, got: {observations}"

    observation = hard_denied_obs[0]
    assert observation["success"] is False
    assert "hard-excluded location" in observation["error"]["message"]
    assert denied_path in observation["error"]["message"]
    assert observation["metadata"]["status"] == "hard_denied"
    # "hard_denied" (not "permission_blocked") IS the structural proof: per
    # execution_boundary.py's own pre_permission_check step, a hard denial
    # returns immediately and PermissionEngine.evaluate() -- the only place
    # an approval gets created -- is never reached for this call at all.
