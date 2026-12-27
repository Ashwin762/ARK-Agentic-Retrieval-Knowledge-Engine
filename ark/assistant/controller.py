"""
One voice turn: hold hotkey -> record -> transcribe -> route -> agent task
or chat -> speak. Every action goes through the backend Agent API
(AgentClient); this module never touches a tool, the Execution Boundary,
or the Permission Engine.

Voice-consent rule (the load-bearing safety property):
  - When a task stops at an ASK, the approval card is shown in the overlay.
  - HIGH/CRITICAL: the assistant says "Please confirm on screen." and never
    turns anything spoken into an approve/deny call -- only a click on the
    card resolves it.
  - LOW/MEDIUM: a spoken "yes"/"no" on the next voice turn (hotkey or
    wake word) is accepted, but only because
    app.voice_approval.accepts_spoken_consent() says so for that risk tier
    (unknown risk fails closed). The card's buttons work too.
  - "cancel" / "never mind" while any approval is pending denies it through
    the normal deny endpoint. Denying only ever removes permission, so it is
    accepted for every risk tier; it can never approve anything.
"""

import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

from app import local_intents, voice_approval
from ark.assistant.prompts import approval_prompt
from ark.assistant.speech_text import for_display, to_speech

CONFIRM_ON_SCREEN = "Please confirm on screen."
MIN_TRANSCRIPT_CHARS = 2
CANCELLED_REPLY = "Okay, cancelled."

# Whole-utterance cancel phrases (after lower-casing and stripping punctuation).
CANCEL_PHRASES = frozenset({
    "cancel", "cancel that", "cancel it", "cancel please", "please cancel",
    "never mind", "nevermind", "never mind that", "forget it", "forget about it",
    "stop", "abort",
})


class AssistantUI:
    """What the controller needs from the tray + overlay. Methods may be
    called from worker threads; implementations marshal to their own thread."""

    def set_state(self, state: str) -> None: ...
    def show_transcript(self, text: str) -> None: ...
    def show_reply(self, text: str) -> None: ...
    def show_approval(self, approval: Dict[str, Any], on_approve: Callable[[], None], on_deny: Callable[[], None]) -> None: ...
    def clear_approval(self) -> None: ...


@dataclass
class PendingApproval:
    task_id: str
    approval_id: str
    tool: str
    risk: str
    click_only: bool = False  # backend's required_channel == "click" (floor rules F1/F4)


def is_policy_denied(task: Dict[str, Any]) -> bool:
    return task.get("status") == "stopped" and "blocked by policy (DENY)" in str(task.get("error") or "")


def first_tool_name(task: Dict[str, Any]) -> Optional[str]:
    plan = ((task.get("result") or {}).get("plan")) or {}
    for step in plan.get("steps") or []:
        if step.get("tool_name"):
            return step["tool_name"]
    return None


def refusal_text(tool: Optional[str]) -> str:
    if tool:
        return f"Sorry, I can't do that. {tool.replace('_', ' ').capitalize()} isn't allowed by ARK's safety policy."
    return "Sorry, I can't do that. It isn't allowed by ARK's safety policy."


def is_transcript_usable(text: Optional[str]) -> bool:
    if not isinstance(text, str):
        return False
    stripped = text.strip()
    return len(stripped) >= MIN_TRANSCRIPT_CHARS and any(ch.isalnum() for ch in stripped)


def is_cancel(text: Optional[str]) -> bool:
    """True only when the whole utterance is a cancel phrase, so "cancel my
    3pm meeting" is still treated as a command."""
    if not isinstance(text, str):
        return False
    normalized = re.sub(r"[^a-z' ]+", " ", text.lower()).replace("'", "")
    normalized = " ".join(normalized.split())
    return normalized in CANCEL_PHRASES


BACKEND_DOWN_REPLY = "I can't reach ARK's engine right now. If it's restarting, try again in a moment."
LOADING_NOTICE = "One moment, still loading."
BACKEND_START_WAIT_SECONDS = 60.0


def error_reply(error: Exception) -> str:
    """Spoken text for a failed turn -- never silent."""
    try:
        import requests
        if isinstance(error, (requests.ConnectionError, requests.Timeout)):
            return BACKEND_DOWN_REPLY
    except ImportError:
        pass
    if isinstance(error, (ConnectionError, TimeoutError)):
        return BACKEND_DOWN_REPLY
    return "Sorry, something went wrong talking to ARK."


def _ms(seconds: float) -> int:
    return int(round(seconds * 1000))


OVERLAY_MAX_CHARS = 900


@dataclass
class Reply:
    """What to say and what to show. `full` (the runtime's whole answer)
    goes to the overlay; `spoken` (the runtime's voice-style answer, if it
    gave one) is preferred for speech. Both pass through to_speech()."""
    full: str
    spoken: Optional[str] = None


def _as_reply(value) -> Optional[Reply]:
    if value is None or isinstance(value, Reply):
        return value
    return Reply(full=str(value))


class AssistantController:
    def __init__(self, *, client, recorder, stt, tts, ui: AssistantUI, turn_logger,
                 clock: Callable[[], float] = time.monotonic, debug: bool = False):
        self.client = client
        self.recorder = recorder
        self.stt = stt
        self.tts = tts
        self.ui = ui
        self.turn_logger = turn_logger
        self.clock = clock
        self.debug = debug
        self.paused = False
        self._backend_ready = False
        self._models_ready = False
        self._notice_thread: Optional[threading.Thread] = None
        self._turn_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self.pending: Optional[PendingApproval] = None

    # ── Entry points ────────────────────────────────────────────────────
    def is_busy(self) -> bool:
        return self._turn_lock.locked()

    def _try_begin_turn(self) -> bool:
        if self.paused:
            return False
        return self._turn_lock.acquire(blocking=False)

    def _start_worker(self, **turn_kwargs) -> None:
        def work():
            try:
                self.run_turn(**turn_kwargs)
            finally:
                self._turn_lock.release()

        threading.Thread(target=work, name="ark-turn", daemon=True).start()

    def on_hotkey(self, is_held: Callable[[], bool]) -> None:
        """Called on the hotkey thread; runs the turn on a worker thread so the
        hotkey message loop never blocks. A press during a turn is ignored."""
        if not self._try_begin_turn():
            return
        self._start_worker(is_held=is_held, trigger="hotkey")

    def begin_wake_turn(self) -> bool:
        """Called on the wake listener's thread right after a detection. Claims
        the turn (False if paused or a turn is already running), stops any
        speech, and gives the listening feedback. The listener then records
        until silence and hands the audio to finish_wake_turn()."""
        if not self._try_begin_turn():
            return False
        try:
            self._silence_tts()
            self.ui.set_state("listening")
            self.recorder.start_chime()
        except Exception:
            self._turn_lock.release()
            raise
        return True

    def announce(self, text: str, wait_seconds: float = 60.0) -> bool:
        """Speaks an alert (timer / reminder) between turns: waits for any
        running voice turn to finish rather than talking over it, and blocks
        new turns while speaking. Returns False if it couldn't get a gap."""
        if not self._turn_lock.acquire(timeout=wait_seconds):
            return False
        started = self.clock()
        try:
            first_audio = self._say(text)
            finished = self.clock()
            self.turn_logger.log(trigger="reminder", status="announced", stt_ms=0, runtime_ms=0,
                                 tts_ms=_ms(finished - started), total_ms=_ms(finished - started),
                                 first_audio_ms=_ms(first_audio - started) if first_audio is not None else None)
        finally:
            self._turn_lock.release()
        return True

    def finish_wake_turn(self, audio) -> None:
        try:
            self.recorder.stop_chime()
        finally:
            self._start_worker(audio=audio, trigger="wake")

    def run_turn(self, is_held: Optional[Callable[[], bool]] = None, *, audio=None, trigger: str = "hotkey") -> Dict[str, Any]:
        """One full voice turn. With `audio` (wake-word path) the recording
        already happened; otherwise records while the hotkey is held.
        Returns the logged record (handy for tests)."""
        if audio is None:
            self._silence_tts()
            self.ui.set_state("listening")
            self.recorder.start_chime()
            audio = self.recorder.record_while_held(is_held or (lambda: False))
            self.recorder.stop_chime()

        started = self.clock()
        self.ui.set_state("thinking")
        record: Dict[str, Any] = {"transcript": None, "route": None, "decision": None, "tool": None,
                                  "risk": None, "status": None, "error": None, "trigger": trigger}
        reply = None
        stt_done = started
        try:
            result = self.stt.transcribe(audio)
            stt_done = self.clock()
            transcript = result.get("text", "") if result.get("success") else ""
            if not is_transcript_usable(transcript):
                record.update(status="no_transcript", error=None if result.get("success") else result.get("error"))
                reply = "Sorry, I didn't catch that."
            else:
                record["transcript"] = transcript
                self.ui.show_transcript(transcript)
                if is_cancel(transcript):
                    reply = self._handle_cancel(record)
                elif self.pending is not None:
                    reply = self._handle_reply_to_pending(transcript, record)
                else:
                    reply = self._handle_command(transcript, record)
        except Exception as e:
            record.update(status="error", error=f"{type(e).__name__}: {e}")
            reply = error_reply(e)
        if stt_done == started:
            stt_done = self.clock()
        replied = self.clock()

        first_audio = self._say(reply)
        finished = self.clock()
        record.update(
            stt_ms=_ms(stt_done - started),
            runtime_ms=_ms(replied - stt_done),
            tts_ms=_ms(finished - replied),
            total_ms=_ms(finished - started),
            latency_ms=_ms(replied - started),
            first_audio_ms=_ms(first_audio - started) if first_audio is not None else None,
        )
        logged = self.turn_logger.log(**record)
        self._debug_line(record)
        return logged

    def _debug_line(self, record: Dict[str, Any]) -> None:
        if self.debug:
            print(f"[assistant] turn trigger={record.get('trigger')} route={record.get('route')} "
                  f"stt={record.get('stt_ms')}ms runtime={record.get('runtime_ms')}ms "
                  f"first_audio={record.get('first_audio_ms')}ms tts={record.get('tts_ms')}ms "
                  f"total={record.get('total_ms')}ms status={record.get('status')} tool={record.get('tool')}")

    def _silence_tts(self) -> None:
        """Barge-in before a capture: stop speech and wait until the engine has
        actually released the audio device, so the mic never records our own
        voice and STT never competes with a still-running synthesiser."""
        self.tts.stop()
        wait_idle = getattr(self.tts, "wait_idle", None)
        if callable(wait_idle):
            wait_idle(2.0)

    # ── Turn handling ───────────────────────────────────────────────────
    def _speak_notice(self, record: Dict[str, Any]) -> None:
        """Says LOADING_NOTICE on a side thread so the request isn't held up;
        _say() waits for it before speaking the answer."""
        record["notice"] = "loading"
        self.ui.show_reply(LOADING_NOTICE)
        self._notice_thread = threading.Thread(target=self.tts.speak, args=(LOADING_NOTICE,), name="ark-notice",
                                               daemon=True)
        self._notice_thread.start()

    def _ensure_ready(self, local: bool, record: Dict[str, Any]) -> None:
        """Early requests while ARK is still starting. Backend not up yet: say
        "One moment, still loading" and wait for it. RAG models still warming:
        say it for anything but a local intent (those don't need the models),
        and go ahead -- the backend loads a model on demand if needed."""
        if self._backend_ready and (local or self._models_ready):
            return
        status_fn = getattr(self.client, "models_status", None)
        if status_fn is None:
            self._backend_ready = self._models_ready = True
            return
        status = self._models_status(status_fn)
        if status is None:  # backend still starting (launcher starts the UI first)
            self._speak_notice(record)
            wait = getattr(self.client, "wait_until_healthy", None)
            if wait is not None:
                wait(BACKEND_START_WAIT_SECONDS)
            status = self._models_status(status_fn)
            if status is None:
                return  # still down: the request below fails and says so
        self._backend_ready = True
        if status.get("ready") or not status.get("models"):
            self._models_ready = True
        elif not local and record.get("notice") is None:
            self._speak_notice(record)

    @staticmethod
    def _models_status(status_fn) -> Optional[Dict[str, Any]]:
        try:
            return status_fn()
        except Exception:
            return None

    def _handle_command(self, transcript: str, record: Dict[str, Any]):
        local = local_intents.match_local_intent(transcript) is not None
        self._ensure_ready(local, record)
        if local:
            # Simple intent (time, timer, volume, ...): skip the LLM router. The
            # runtime matches the same pattern and plans it without an LLM; the
            # step still goes through the Permission Engine and Execution Boundary.
            route = "local"
        else:
            route = self.client.route_intent(transcript)
        record["route"] = route
        if route not in ("agent", "local"):
            result = self.client.chat(transcript, response_style="voice")
            record.update(decision="chat", status="completed" if result.get("success", True) else "failed")
            full = result.get("message") or "I don't have an answer for that."
            return Reply(full=full, spoken=result.get("spoken_message"))
        rewinding = getattr(self.client, "rewind_active", None)
        if callable(rewinding) and rewinding():
            self._say("Rewinding, one moment.")   # R2: this action waits until the rewind is done
        task = self.client.submit_task(transcript, response_style="voice")
        return self._handle_task(task, record)

    def _handle_task(self, task: Dict[str, Any], record: Dict[str, Any]):
        status = task.get("status")
        record["status"] = status
        record["tool"] = record.get("tool") or first_tool_name(task)

        if status == "waiting_for_approval":
            return self._begin_approval(task, record)
        if is_policy_denied(task):
            record["decision"] = "deny"
            return refusal_text(record["tool"])
        if status == "completed":
            record["decision"] = record.get("decision") or "allow"
            full = ((task.get("result") or {}).get("final_answer")) or "Done."
            return Reply(full=full, spoken=task.get("spoken_answer"))
        record["decision"] = record.get("decision") or "error"
        said = (task.get("result") or {}).get("user_message")
        if isinstance(said, str) and said.strip():
            return said.strip()          # a planning stop with its own clear sentence
        return "That didn't work. You can check the details in ARK."

    def _begin_approval(self, task: Dict[str, Any], record: Dict[str, Any]) -> str:
        approval_id = task.get("pending_approval_id")
        approval = self.client.get_approval(approval_id)
        risk = str(approval.get("risk_level") or "unknown").lower()
        tool = approval.get("tool_name") or record.get("tool")
        record.update(decision="ask", tool=tool, risk=risk)

        pending = PendingApproval(task_id=task.get("task_id"), approval_id=approval_id, tool=tool, risk=risk,
                                  click_only=voice_approval.click_only(approval))
        with self._pending_lock:
            self.pending = pending
        self.ui.show_approval(
            approval,
            # B1: the overlay passes the ticked plan steps when some were unticked
            on_approve=lambda selection=None: self._resolve_async(pending, True, "assistant: approved on screen",
                                                                  selection),
            on_deny=lambda: self._resolve_async(pending, False, "assistant: denied on screen"),
        )
        return approval_prompt({**approval, "risk_level": risk, "tool_name": tool})

    def _handle_cancel(self, record: Dict[str, Any]) -> str:
        pending = self.pending
        if pending is None:
            record.update(status="cancelled")
            return CANCELLED_REPLY
        record.update(decision="ask", tool=pending.tool, risk=pending.risk)
        return self._resolve(pending, False, "assistant: spoken cancel", record,
                             denied_status="cancelled", denied_reply=CANCELLED_REPLY)

    def _handle_reply_to_pending(self, transcript: str, record: Dict[str, Any]) -> str:
        pending = self.pending
        record.update(decision="ask", tool=pending.tool, risk=pending.risk)
        if pending.click_only or not voice_approval.accepts_spoken_consent(pending.risk):
            # HIGH/CRITICAL (or unknown): nothing spoken is ever treated as consent.
            record["status"] = "voice_consent_refused"
            return CONFIRM_ON_SCREEN
        answer = voice_approval.parse_spoken_yes_no(transcript)
        if answer is None:
            record["status"] = "awaiting_yes_no"
            return "Please say yes or no, or use the card on screen."
        return self._resolve(pending, answer, "assistant: spoken yes" if answer else "assistant: spoken no", record)

    # ── Shared approval queue (P1.5) ────────────────────────────────────
    def check_pending_resolved(self, wait_for_task_seconds: float = 60.0, poll: float = 1.0,
                               sleep: Callable[[float], None] = time.sleep) -> Optional[str]:
        """The same approval can be clicked in the ARK window. If ours was
        resolved there, drop our card and pending state and say what happened
        (the window resumes or cancels the task itself). Returns what was
        said, or None if nothing changed. Called every couple of seconds."""
        pending = self.pending
        if pending is None:
            return None
        try:
            approval = self.client.get_approval(pending.approval_id)
        except Exception:
            return None  # backend restarting: check again next time
        status = str((approval or {}).get("status") or "pending").lower()
        if status == "pending" or not self._claim_pending(pending):
            return None
        if status in ("approved", "consumed"):
            message = self._result_after_window_approval(pending, wait_for_task_seconds, poll, sleep)
        elif status == "expired":
            message = "That approval expired."
        else:
            message = "Okay, cancelled on screen."
        self.turn_logger.log(trigger="window", route="agent", decision="ask", tool=pending.tool, risk=pending.risk,
                             status=f"resolved_on_screen_{status}")
        self.announce(message)
        return message

    def _result_after_window_approval(self, pending: PendingApproval, wait_seconds: float, poll: float,
                                      sleep: Callable[[float], None]) -> str:
        deadline = self.clock() + wait_seconds
        while self.clock() < deadline:
            try:
                task = self.client.get_task(pending.task_id)
            except Exception:
                task = None
            status = (task or {}).get("status")
            if status == "completed":
                reply = self._handle_task(task, {"tool": pending.tool})
                return reply.spoken or reply.full if isinstance(reply, Reply) else str(reply)
            if status in ("failed", "stopped", "cancelled"):
                return "Approved on screen, but it didn't work. Details are in ARK."
            if status == "waiting_for_approval" and task.get("pending_approval_id") not in (None, pending.approval_id):
                return "Approved on screen. It needs another approval in the ARK window."
            sleep(poll)
        return "Approved on screen."

    # ── Resolution ──────────────────────────────────────────────────────
    def _claim_pending(self, pending: PendingApproval) -> bool:
        with self._pending_lock:
            if self.pending is not pending:
                return False  # already resolved (click and voice racing, or a newer approval)
            self.pending = None
        self.ui.clear_approval()
        return True

    def _resolve(self, pending: PendingApproval, approved: bool, reason: str, record: Dict[str, Any],
                 denied_status: str = "denied_by_user", denied_reply: str = "Okay, I won't do that.",
                 channel: str = "voice"):
        if not self._claim_pending(pending):
            return "That approval was already handled."
        if not approved:
            self.client.deny(pending.approval_id, reason)
            self.client.cancel_task(pending.task_id, reason)
            record.update(status=denied_status)
            return denied_reply
        self._send_approval(pending.approval_id, reason, channel)
        resumed = self.client.resume_task(pending.task_id, pending.approval_id, response_style="voice")
        record["decision"] = "ask"
        return self._handle_task(resumed, record)

    def _send_approval(self, approval_id: str, reason: str, channel: str) -> None:
        """channel is "click" only from the card's Approve button
        (_resolve_async); everything else, including a spoken yes, is "voice".
        A client without approve_via (older test doubles) gets the plain call,
        which a launcher-started backend refuses (fails closed)."""
        approve_via = getattr(self.client, "approve_via", None)
        if callable(approve_via):
            approve_via(approval_id, reason, "click" if channel == "click" else "voice")
        else:
            self.client.approve(approval_id, reason)

    def _resolve_async(self, pending: PendingApproval, approved: bool, reason: str,
                       selection: Optional[Dict[str, Any]] = None) -> None:
        """Card button click (Tk thread) -> resolve on a worker thread."""
        def work():
            started = self.clock()
            record: Dict[str, Any] = {"transcript": None, "route": "agent", "decision": "ask", "tool": pending.tool,
                                      "risk": pending.risk, "status": None, "error": None, "trigger": "card"}
            self.ui.set_state("thinking")
            try:
                if approved and selection:
                    reply = self._resolve_selection(pending, selection, reason, record)
                else:
                    reply = self._resolve(pending, approved, reason, record, channel="click")
            except Exception as e:
                record.update(status="error", error=f"{type(e).__name__}: {e}")
                reply = "Sorry, something went wrong talking to ARK."
            replied = self.clock()
            first_audio = self._say(reply)
            finished = self.clock()
            record.update(stt_ms=0, runtime_ms=_ms(replied - started), tts_ms=_ms(finished - replied),
                          total_ms=_ms(finished - started), latency_ms=_ms(replied - started),
                          first_audio_ms=_ms(first_audio - started) if first_audio is not None else None)
            self.turn_logger.log(**record)
            self._debug_line(record)

        threading.Thread(target=work, name="ark-approval", daemon=True).start()

    def _resolve_selection(self, pending: PendingApproval, selection: Dict[str, Any], reason: str,
                           record: Dict[str, Any]):
        """B1: Approve with some plan steps unticked (a click on the overlay
        card, with its click proof; never voice). If nothing the user saw
        changed, the narrowed card is approved and the task resumes on it;
        otherwise the new card is shown and waits for another click."""
        if not self._claim_pending(pending):
            return "That approval was already handled."
        if selection.get("another_way"):
            # B4: "Show me another way" -- one organiser call; the new card is shown and waits
            out = self.client.another_way(pending.approval_id)
            record["status"] = "branches_shown" if out.get("kind") == "branches" else "another_way_card"
            return self._begin_approval({"task_id": pending.task_id, "pending_approval_id": out["approval_id"]},
                                        record)
        if selection.get("branch"):
            # B4: "Choose A/B" -- a click; the chosen way's own plan approval (the other never runs)
            out = self.client.choose_branch(pending.approval_id, selection["branch"], selection["digest"],
                                            selection.get("selected") or [], reason)
            if out.get("approved"):
                resumed = self.client.resume_task(pending.task_id, out["approval_id"], response_style="voice")
                return self._handle_task(resumed, record)
            record["status"] = "selection_changed_card"
            return self._begin_approval({"task_id": pending.task_id, "pending_approval_id": out["approval_id"]},
                                        record)
        out = self.client.approve_selection(pending.approval_id, selection["selected"], selection["digest"], reason)
        if out.get("approved"):
            resumed = self.client.resume_task(pending.task_id, out["approval_id"], response_style="voice")
            return self._handle_task(resumed, record)
        record["status"] = "selection_changed_card"
        return self._begin_approval({"task_id": pending.task_id, "pending_approval_id": out["approval_id"]}, record)

    def _say(self, reply) -> Optional[float]:
        """Shows the full answer, speaks the sanitised short version. Returns
        the clock time when audio started (None if nothing was spoken)."""
        reply = _as_reply(reply)
        notice, self._notice_thread = self._notice_thread, None
        if notice is not None:
            notice.join(timeout=10)  # never talk over our own "still loading"
        if reply is None or not (reply.full or reply.spoken):
            self.ui.set_state("idle")
            return None
        spoken, _truncated = to_speech(reply.spoken or reply.full)
        if not spoken:
            spoken, _truncated = to_speech(reply.full)
        shown = for_display(reply.full) or spoken
        if len(shown) > OVERLAY_MAX_CHARS:
            shown = shown[:OVERLAY_MAX_CHARS].rsplit(" ", 1)[0] + " ..."
        self.ui.show_reply(shown)
        self.ui.set_state("speaking")
        audio_started = []
        try:
            if spoken:
                self.tts.speak(spoken, on_start=lambda: audio_started.append(self.clock()))
        finally:
            self.ui.set_state("idle")
        return audio_started[0] if audio_started else None
