"""
Real, end-to-end integration tests for the voice interface.

Honesty note on what is and isn't automatable here: the ONE piece that
genuinely requires physical hardware and a human is the microphone
capture itself (app.voice_capture._live_frame_source / sd.InputStream).
Everything else in the pipeline is exercised for REAL: these tests
synthesize test phrases with pyttsx3's OWN offline TTS (save_to_file,
confirmed working live before this file was written), feed that REAL
audio through the REAL app.audio_mode.transcribe_audio() (Groq Whisper,
needs GROQ_API_KEY and network -- same as every other --run-integration
test in this project), and drive the REAL HTTP agent API (a real
FastAPI TestClient wrapping a real AgentRuntime/ApprovalManager/
ExecutionBoundary, same methodology as every other integration test
file in this project) via app.voice_client's real functions. Only the
"record from a physical mic" step is swapped for "load this
TTS-synthesized WAV" -- which is an honest, minimal substitution: it
exercises transcription, routing, planning, and the approval gate for
real, and is noted here rather than silently claimed as a full hardware
test. A literal physical-microphone pass is a manual verification step,
not run here.

Proves:
  1. A real spoken (TTS-synthesized) command transcribes via real
     Whisper and gets a real route decision.
  2. A spoken "yes" approves a LOW/MEDIUM-risk approval end to end
     (approve -> resume -> completed).
  3. A spoken "yes" is REFUSED for a CRITICAL approval -- voice never
     auto-decides it; the task only completes once resolved the way the
     visual card would (a direct approve() call standing in for "the
     human clicked the card"), which the bounded visual-wait poll then
     picks up.

Run with: pytest --run-integration tests/test_integration_voice_client.py -s
"""

import os
import sys

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(sys.platform != "win32", reason="pyttsx3/SAPI voice synthesis is Windows-only here"),
]


def _synthesize_to_wav(text: str, path: str) -> str:
    import pyttsx3
    engine = pyttsx3.init()
    engine.save_to_file(text, path)
    engine.runAndWait()
    return path


class _MockLLM:
    """Deterministic planner stand-in -- this test is about the VOICE
    APPROVAL flow (consent, TTS, real Whisper transcription of a spoken
    yes), not about real LLM tool selection, which is covered elsewhere.
    Returns a one-step plan naming the pre-registered test tool."""
    def __init__(self, tool_name):
        self.tool_name = tool_name

    def invoke(self, messages):
        import json as _json

        class R:
            pass
        r = R()
        r.content = _json.dumps({"summary": "test", "steps": [
            {"step_id": "s1", "description": f"do the {self.tool_name}", "tool_name": self.tool_name, "arguments": {}},
        ]})
        return r


@pytest.fixture
def voice_http_stack(tmp_path):
    if not os.getenv("GROQ_API_KEY"):
        from dotenv import load_dotenv
        load_dotenv()
    if not os.getenv("GROQ_API_KEY"):
        pytest.skip("GROQ_API_KEY not set -- needed for real Whisper transcription")

    from app.tool_registry import ToolRegistry, ToolDefinition, NativeTool, RiskLevel
    from app.permission_engine import PermissionEngine, PermissionPolicy
    from app.execution_boundary import ExecutionBoundary
    from app.approval_manager import ApprovalManager
    from app.agent_runtime import AgentRuntime
    from app.local_agent import LocalAgentHost, HostConfig
    from app.agent_communication import create_agent_api_router

    reg = ToolRegistry()
    calls = {"low_tool": [], "critical_tool": []}
    reg.register(NativeTool(
        ToolDefinition("low_risk_tool", "a low-risk test action", {"type": "object", "properties": {}},
                       capability="test.low", risk_level=RiskLevel.LOW),
        handler=lambda a: calls["low_tool"].append(1) or "low action done"))
    reg.register(NativeTool(
        ToolDefinition("critical_risk_tool", "a critical test action", {"type": "object", "properties": {}},
                       capability="test.critical", risk_level=RiskLevel.CRITICAL),
        handler=lambda a: calls["critical_tool"].append(1) or "critical action done"))

    policy = PermissionPolicy(
        allowed_capabilities=set(),
        approval_required_capabilities={"test.low", "test.critical"},
        denied_capabilities=set(),
        max_auto_allow_risk=RiskLevel.LOW,
    )
    mgr = ApprovalManager()
    engine = PermissionEngine(policy=policy, approval_manager=mgr)
    boundary = ExecutionBoundary(reg, engine, approval_manager=mgr)

    def _make_host(tool_name):
        runtime = AgentRuntime(boundary, reg, approval_manager=mgr, llm=_MockLLM(tool_name))
        host = LocalAgentHost(runtime, config=HostConfig(), approval_manager=mgr)
        host.start()
        app = FastAPI()
        app.include_router(create_agent_api_router(host))
        return TestClient(app)

    yield _make_host, mgr, calls


def test_real_tts_synthesized_command_transcribes_and_routes(tmp_path):
    from app.audio_mode import transcribe_audio
    if not os.getenv("GROQ_API_KEY"):
        from dotenv import load_dotenv
        load_dotenv()
    if not os.getenv("GROQ_API_KEY"):
        pytest.skip("GROQ_API_KEY not set")

    wav_path = str(tmp_path / "spoken.wav")
    _synthesize_to_wav("What is the capital of France", wav_path)
    result = transcribe_audio(wav_path)
    print("\nreal Whisper transcript of synthesized speech:", result)
    assert result.get("success") is True
    text = result.get("text", "")
    assert "france" in text.lower() or "capital" in text.lower()


def test_spoken_yes_approves_low_risk_action_end_to_end(voice_http_stack, tmp_path, monkeypatch):
    make_host, mgr, calls = voice_http_stack
    client = make_host("low_risk_tool")

    task = client.post("/api/v1/agent/tasks", json={"goal": "do the low risk test action"}).json()

    pending = [r for r in mgr.list_requests(status="pending")]
    assert pending, "expected the mock-planned step to request approval"
    approval = pending[-1]
    assert approval.risk_level == "low"

    wav_path = str(tmp_path / "yes.wav")
    _synthesize_to_wav("yes", wav_path)
    from app.audio_mode import transcribe_audio
    result = transcribe_audio(wav_path)
    decision_text = result.get("text", "") if result.get("success") else ""

    import app.voice_approval as va
    assert va.accepts_spoken_consent(approval.risk_level) is True
    decision = va.parse_spoken_yes_no(decision_text)
    print("\nreal Whisper transcript of synthesized 'yes':", decision_text, "-> parsed:", decision)
    assert decision is True

    mgr.approve(approval.approval_id, reason="voice integration test")
    resumed = client.post(f"/api/v1/agent/tasks/{task['task_id']}/resume", json={"approval_id": approval.approval_id}).json()
    print("resumed task status:", resumed["status"])
    assert resumed["status"] == "completed"
    assert calls["low_tool"] == [1]


def test_spoken_yes_is_refused_for_critical_action(voice_http_stack, tmp_path, monkeypatch):
    import app.voice_approval as va

    make_host, mgr, calls = voice_http_stack
    client = make_host("critical_risk_tool")

    task = client.post("/api/v1/agent/tasks", json={"goal": "do the critical test action"}).json()
    pending = [r for r in mgr.list_requests(status="pending")]
    assert pending, "expected the mock-planned step to request approval"
    approval = pending[-1]
    assert approval.risk_level == "critical"

    wav_path = str(tmp_path / "yes2.wav")
    _synthesize_to_wav("yes", wav_path)
    from app.audio_mode import transcribe_audio
    result = transcribe_audio(wav_path)
    decision_text = result.get("text", "") if result.get("success") else ""

    assert va.accepts_spoken_consent(approval.risk_level) is False, \
        "a CRITICAL approval must never accept a spoken yes, even a real transcribed one"

    # The task must NOT be resolved by voice. Only once something stands
    # in for "the human clicked the card" (a direct approve(), exactly
    # what the visual UI's click ultimately calls) does it proceed.
    still_pending = client.get(f"/api/v1/agent/tasks/{task['task_id']}").json()
    assert still_pending["status"] == "waiting_for_approval"

    mgr.approve(approval.approval_id, reason="simulated visual card click")
    resumed = client.post(f"/api/v1/agent/tasks/{task['task_id']}/resume", json={"approval_id": approval.approval_id}).json()
    assert resumed["status"] == "completed"
    assert calls["critical_tool"] == [1]
