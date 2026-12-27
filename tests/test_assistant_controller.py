"""
M11 Windows assistant: controller behaviour with mocked mic / STT / TTS /
backend. No network, no Groq, no audio device.
"""

import json
import threading
import time

import numpy as np
import pytest

from ark.assistant.controller import CONFIRM_ON_SCREEN, AssistantController
from ark.assistant.turn_log import LOGGED_FIELDS, TurnLogger


class FakeClient:
    def __init__(self, route="agent", task=None, approval=None, resumed=None, chat_reply="Hello there."):
        self.route = route
        self.task = task or {"task_id": "t1", "status": "completed", "result": {"final_answer": "Done it."}}
        self.approval = approval
        self.resumed = resumed or {"task_id": "t1", "status": "completed", "result": {"final_answer": "All done."}}
        self.chat_reply = chat_reply
        self.calls = []
        self.styles = []

    def route_intent(self, message):
        self.calls.append(("route_intent", message))
        return self.route

    def submit_task(self, goal, response_style=None):
        self.styles.append(response_style)
        self.calls.append(("submit_task", goal))
        return self.task

    def get_approval(self, approval_id):
        self.calls.append(("get_approval", approval_id))
        return self.approval

    def approve(self, approval_id, reason):
        self.calls.append(("approve", approval_id))
        return {}

    def deny(self, approval_id, reason):
        self.calls.append(("deny", approval_id))
        return {}

    def resume_task(self, task_id, approval_id, response_style=None):
        self.calls.append(("resume_task", task_id))
        return self.resumed

    def cancel_task(self, task_id, reason):
        self.calls.append(("cancel_task", task_id))
        return {}

    def chat(self, message, response_style=None):
        self.styles.append(response_style)
        self.calls.append(("chat", message))
        return {"success": True, "message": self.chat_reply}

    def names(self):
        return [c[0] for c in self.calls]


class FakeRecorder:
    def __init__(self):
        self.recorded = 0

    def record_while_held(self, is_held):
        self.recorded += 1
        return np.ones(16000, dtype=np.int16)

    def start_chime(self):
        pass

    def stop_chime(self):
        pass


class FakeSTT:
    def __init__(self, *transcripts):
        self.transcripts = list(transcripts)

    def transcribe(self, audio):
        return {"success": True, "text": self.transcripts.pop(0)}


class FakeTTS:
    def __init__(self):
        self.spoken = []

    def speak(self, text, on_start=None):
        if on_start is not None:
            on_start()
        self.spoken.append(text)

    def stop(self):
        pass


class FakeUI:
    def __init__(self):
        self.states = []
        self.approvals = []
        self.cleared = 0

    def set_state(self, state):
        self.states.append(state)

    def show_transcript(self, text):
        pass

    def show_reply(self, text):
        pass

    def show_approval(self, approval, on_approve, on_deny):
        self.approvals.append((approval, on_approve, on_deny))

    def clear_approval(self):
        self.cleared += 1


def make(client, *transcripts, tmp_path):
    tts, ui = FakeTTS(), FakeUI()
    log_path = tmp_path / "assistant.jsonl"
    controller = AssistantController(client=client, recorder=FakeRecorder(), stt=FakeSTT(*transcripts), tts=tts,
                                     ui=ui, turn_logger=TurnLogger(str(log_path)))
    return controller, tts, ui, log_path


def ask_task(risk):
    task = {"task_id": "t1", "status": "waiting_for_approval", "pending_approval_id": "a1",
            "result": {"plan": {"steps": [{"tool_name": "launch_application"}]}}}
    approval = {"approval_id": "a1", "tool_name": "launch_application", "risk_level": risk,
                "arguments": {"app_id": "notepad"}}
    return task, approval


HELD = lambda: False  # recorder is faked, so is_held is never consulted


def test_allowed_task_speaks_final_answer_and_logs_turn(tmp_path):
    client = FakeClient()
    c, tts, ui, log_path = make(client, "summarize my meeting notes", tmp_path=tmp_path)
    record = c.run_turn(HELD)

    assert client.names() == ["route_intent", "submit_task"]
    assert tts.spoken == ["Done it."]
    assert record["decision"] == "allow" and record["status"] == "completed"
    assert ui.states[0] == "listening" and "thinking" in ui.states and ui.states[-1] == "idle"


def test_chat_route_speaks_chat_reply(tmp_path):
    client = FakeClient(route="chat", chat_reply="Paris is the capital of France.")
    c, tts, _, _ = make(client, "what is the capital of France", tmp_path=tmp_path)
    c.run_turn(HELD)
    assert "submit_task" not in client.names()
    assert tts.spoken == ["Paris is the capital of France."]


@pytest.mark.parametrize("risk", ["high", "critical", "HIGH", "unknown", ""])
def test_high_or_critical_ask_never_resolves_from_spoken_yes(tmp_path, risk):
    task, approval = ask_task(risk)
    client = FakeClient(task=task, approval=approval)
    c, tts, ui, _ = make(client, "open notepad", "yes", "yes approve it", tmp_path=tmp_path)

    c.run_turn(HELD)
    assert tts.spoken == [f"Open Notepad? {CONFIRM_ON_SCREEN}"]  # never invites a "yes"
    assert "yes" not in tts.spoken[0].lower()
    assert len(ui.approvals) == 1  # the card is shown on screen

    c.run_turn(HELD)
    c.run_turn(HELD)
    assert tts.spoken[1:] == [CONFIRM_ON_SCREEN] * 2
    for forbidden in ("approve", "deny", "resume_task", "cancel_task"):
        assert forbidden not in client.names()
    assert c.pending is not None and c.pending.approval_id == "a1"


@pytest.mark.parametrize("risk", ["low", "medium"])
def test_low_or_medium_ask_accepts_spoken_yes(tmp_path, risk):
    task, approval = ask_task(risk)
    client = FakeClient(task=task, approval=approval)
    c, tts, _, _ = make(client, "open notepad", "yes", tmp_path=tmp_path)

    c.run_turn(HELD)
    assert tts.spoken[0] == "Open Notepad? Say yes or tap confirm."
    c.run_turn(HELD)
    assert client.names()[-2:] == ["approve", "resume_task"]
    assert tts.spoken[-1] == "All done."
    assert c.pending is None


def test_low_ask_spoken_no_denies_and_cancels(tmp_path):
    task, approval = ask_task("low")
    client = FakeClient(task=task, approval=approval)
    c, tts, _, _ = make(client, "open notepad", "no", tmp_path=tmp_path)
    c.run_turn(HELD)
    c.run_turn(HELD)
    assert client.names()[-2:] == ["deny", "cancel_task"]
    assert "approve" not in client.names()
    assert tts.spoken[-1] == "Okay, I won't do that."


def test_ambiguous_reply_to_low_ask_leaves_it_pending(tmp_path):
    task, approval = ask_task("low")
    client = FakeClient(task=task, approval=approval)
    c, tts, _, _ = make(client, "open notepad", "maybe later", tmp_path=tmp_path)
    c.run_turn(HELD)
    c.run_turn(HELD)
    assert "approve" not in client.names() and "deny" not in client.names()
    assert c.pending is not None


def test_high_ask_is_resolved_by_click_on_card(tmp_path):
    task, approval = ask_task("high")
    client = FakeClient(task=task, approval=approval)
    c, tts, ui, _ = make(client, "open notepad", tmp_path=tmp_path)
    c.run_turn(HELD)

    _, on_approve, _ = ui.approvals[0]
    on_approve()
    deadline = time.time() + 5
    while "resume_task" not in client.names() and time.time() < deadline:
        time.sleep(0.01)
    while tts.spoken[-1] != "All done." and time.time() < deadline:
        time.sleep(0.01)
    assert client.names()[-2:] == ["approve", "resume_task"]
    assert tts.spoken[-1] == "All done."


def test_denied_delete_is_spoken_as_refusal(tmp_path):
    task = {"task_id": "t1", "status": "stopped",
            "error": "Step s1 blocked by policy (DENY): capability 'filesystem.delete' is denied.",
            "result": {"plan": {"steps": [{"tool_name": "delete_file"}]}}}
    client = FakeClient(task=task)
    c, tts, _, log_path = make(client, "delete my report", tmp_path=tmp_path)
    record = c.run_turn(HELD)

    assert len(tts.spoken) == 1
    assert "can't" in tts.spoken[0] and "Delete file" in tts.spoken[0]
    assert "about to" not in tts.spoken[0]
    assert "approve" not in client.names()
    assert record["decision"] == "deny" and record["tool"] == "delete_file"


def test_unusable_transcript_never_reaches_the_runtime(tmp_path):
    client = FakeClient()
    c, tts, _, _ = make(client, "  .  ", tmp_path=tmp_path)
    record = c.run_turn(HELD)
    assert client.calls == []
    assert record["status"] == "no_transcript"
    assert tts.spoken == ["Sorry, I didn't catch that."]


def test_backend_error_is_spoken_plainly_and_logged(tmp_path):
    client = FakeClient()
    client.route_intent = lambda m: (_ for _ in ()).throw(ConnectionError("refused"))
    c, tts, _, _ = make(client, "summarize my meeting notes", tmp_path=tmp_path)
    record = c.run_turn(HELD)
    assert record["status"] == "error" and "ConnectionError" in record["error"]
    assert tts.spoken == ["I can't reach ARK's engine right now. If it's restarting, try again in a moment."]


def test_turn_log_has_only_whitelisted_fields_and_no_audio(tmp_path):
    client = FakeClient()
    c, _, _, log_path = make(client, "set a timer", tmp_path=tmp_path)
    c.run_turn(HELD)
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert set(entry) == {"event", "timestamp", *LOGGED_FIELDS}
    assert entry["event"] == "turn" and entry["trigger"] == "hotkey"
    for key in ("stt_ms", "runtime_ms", "tts_ms", "total_ms"):
        assert isinstance(entry[key], int)
    assert entry["transcript"] == "set a timer"
    assert isinstance(entry["latency_ms"], int)
    assert "audio" not in entry  # no audio field, and every value is a plain scalar
    assert all(isinstance(v, (str, int, float, bool, type(None))) for v in entry.values())


def test_turn_logger_rejects_non_scalar_values(tmp_path):
    logger = TurnLogger(str(tmp_path / "x.jsonl"))
    with pytest.raises(TypeError):
        logger.log(transcript=np.zeros(10, dtype=np.int16))


def test_paused_controller_ignores_hotkey(tmp_path):
    client = FakeClient()
    c, _, _, _ = make(client, "anything", tmp_path=tmp_path)
    c.paused = True
    c.on_hotkey(HELD)
    time.sleep(0.05)
    assert c.recorder.recorded == 0


def test_press_during_running_turn_is_ignored(tmp_path):
    client = FakeClient()
    c, _, _, _ = make(client, "first", tmp_path=tmp_path)
    gate = threading.Event()
    original = c.recorder.record_while_held

    def slow_record(is_held):
        gate.wait(2)
        return original(is_held)

    c.recorder.record_while_held = slow_record
    c.on_hotkey(HELD)
    c.on_hotkey(HELD)  # second press while the first turn is recording
    gate.set()
    deadline = time.time() + 5
    while c._turn_lock.locked() and time.time() < deadline:
        time.sleep(0.01)
    assert c.recorder.recorded == 1
