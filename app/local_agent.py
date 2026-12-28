"""
ARK Local Agent Host — Phase 0.6.

The Local Agent Host is the execution plane container for the ARK Autonomous Platform.
It owns the lifecycle of the local Agent Runtime, manages task submission, tracks
task states, records structured events, and enforces a strict local security boundary.

Core Responsibilities:
  1. Owns the local Agent Runtime lifecycle (STOPPED, STARTING, RUNNING, STOPPING, FAILED).
  2. Provides a controlled local interface for task submission and retrieval.
  3. Maintains a bounded in-memory task registry and structured event history.
  4. Dispatches task execution exclusively to AgentRuntime.
  5. Strictly restricts network binding to local loopback (127.0.0.1 / localhost).
  6. Dispatches structured events to registered subscribers (for Web App live trace).

Architectural Invariants:
  - The Host NEVER directly invokes NativeTool handlers, MCP sessions, subprocesses, or shell commands.
  - ALL tool executions flow through AgentRuntime -> ExecutionBoundary -> ToolRegistry.
  - Zero permission bypass: ASK and DENY decisions are strictly respected.
  - Zero provider-specific imports (Groq, Ollama, ChatGroq).
  - No unmanaged persistent background loops or worker pools.
"""

from enum import Enum
import json
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Union

from app.agent_runtime import AgentRuntime, AgentResult, AgentStatus, AgentRuntimeError


# =============================================================================
# 1. State Machine & Status Enums
# =============================================================================

def _shown_error(error) -> str:
    """The task's error as the window shows it: a model failure (unreachable,
    rate-limited, no key) becomes one friendly sentence; anything else is kept."""
    from app import model_errors
    return model_errors.friendly(error) or str(error)


class HostStatus(str, Enum):
    """Explicit lifecycle states for the Local Agent Host."""
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    FAILED = "failed"


class LocalTaskStatus(str, Enum):
    """Status of tasks managed by the Local Agent Host."""
    PENDING = "pending"
    RUNNING = "running"
    WAITING_FOR_APPROVAL = "waiting_for_approval"
    COMPLETED = "completed"
    FAILED = "failed"
    STOPPED = "stopped"


class HostEventType(str, Enum):
    """Structured event types emitted by the Local Agent Host."""
    HOST_STATE_CHANGED = "host_state_changed"
    TASK_SUBMITTED = "task_submitted"
    TASK_STARTED = "task_started"
    TASK_COMPLETED = "task_completed"
    TASK_FAILED = "task_failed"
    TASK_STOPPED = "task_stopped"
    RUNTIME_TRACE_EVENT = "runtime_trace_event"
    APPROVAL_REQUESTED = "approval_requested"
    APPROVAL_APPROVED = "approval_approved"
    APPROVAL_DENIED = "approval_denied"
    APPROVAL_EXPIRED = "approval_expired"
    APPROVAL_CANCELLED = "approval_cancelled"
    APPROVAL_CONSUMED = "approval_consumed"


# Valid state transitions for the host lifecycle
_VALID_HOST_TRANSITIONS = {
    HostStatus.STOPPED: {HostStatus.STARTING, HostStatus.FAILED},
    HostStatus.STARTING: {HostStatus.RUNNING, HostStatus.FAILED, HostStatus.STOPPING, HostStatus.STOPPED},
    HostStatus.RUNNING: {HostStatus.STOPPING, HostStatus.FAILED},
    HostStatus.STOPPING: {HostStatus.STOPPED, HostStatus.FAILED},
    HostStatus.FAILED: {HostStatus.STOPPED, HostStatus.STARTING},
}


# =============================================================================
# 2. Error Hierarchy
# =============================================================================

class LocalAgentError(Exception):
    """Base exception for all Local Agent Host operations."""
    pass


class HostLifecycleError(LocalAgentError):
    """Raised when an illegal host lifecycle transition is attempted."""
    pass


class HostNotRunningError(LocalAgentError):
    """Raised when an operation requires the host to be in RUNNING state."""
    pass


class InvalidTaskError(LocalAgentError):
    """Raised when a submitted task is invalid or malformed."""
    pass


class TaskNotFoundError(LocalAgentError):
    """Raised when a requested task ID is not found in the host."""
    pass


class HostStartupError(LocalAgentError):
    """Raised when host initialization or startup fails."""
    pass


class HostShutdownError(LocalAgentError):
    """Raised when host stopping or shutdown fails."""
    pass


class HostConfigError(LocalAgentError):
    """Raised when host configuration violates safety or loopback boundaries."""
    pass


# =============================================================================
# 3. Domain Models
# =============================================================================

class HostConfig:
    """
    Configuration for the Local Agent Host.
    Enforces strict loopback binding to protect user machine security.
    """
    _ALLOWED_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8765,
        max_stored_tasks: int = 100,
        max_stored_events: int = 1000,
        auth_token: Optional[str] = None,
    ):
        if not isinstance(host, str) or host.strip().lower() not in self._ALLOWED_LOOPBACK_HOSTS:
            raise HostConfigError(
                f"LocalAgentHost must bind strictly to loopback (127.0.0.1 / localhost); "
                f"external host '{host}' is prohibited for security."
            )
        if not isinstance(port, int) or not (1024 <= port <= 65535):
            raise HostConfigError(f"port must be an integer between 1024 and 65535, got {port}.")
        if not isinstance(max_stored_tasks, int) or max_stored_tasks <= 0:
            raise HostConfigError(f"max_stored_tasks must be a positive integer, got {max_stored_tasks}.")
        if not isinstance(max_stored_events, int) or max_stored_events <= 0:
            raise HostConfigError(f"max_stored_events must be a positive integer, got {max_stored_events}.")

        self.host = host.strip().lower()
        self.port = port
        self.max_stored_tasks = max_stored_tasks
        self.max_stored_events = max_stored_events
        self.auth_token = auth_token

    def to_dict(self) -> Dict[str, Any]:
        return {
            "host": self.host,
            "port": self.port,
            "max_stored_tasks": self.max_stored_tasks,
            "max_stored_events": self.max_stored_events,
            "auth_configured": bool(self.auth_token),
        }


class HostEvent:
    """A timestamped, serializable event produced by the Local Agent Host."""
    def __init__(
        self,
        event_type: Union[HostEventType, str],
        detail: str,
        task_id: Optional[str] = None,
        data: Optional[Dict[str, Any]] = None,
        event_id: Optional[str] = None,
        timestamp: Optional[float] = None,
    ):
        self.event_id = event_id or f"evt_{uuid.uuid4().hex[:8]}"
        self.event_type = event_type.value if isinstance(event_type, HostEventType) else str(event_type)
        self.timestamp = timestamp if timestamp is not None else time.time()
        self.task_id = str(task_id) if task_id else None
        self.detail = str(detail)
        self.data = data or {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "event_type": self.event_type,
            "timestamp": self.timestamp,
            "task_id": self.task_id,
            "detail": self.detail,
            "data": self.data,
        }


class LocalAgentTask:
    """
    Serializable representation of an agent task submitted to the Local Agent Host.
    """
    def __init__(
        self,
        task_id: str,
        goal: str,
        status: LocalTaskStatus = LocalTaskStatus.PENDING,
        created_at: Optional[float] = None,
        started_at: Optional[float] = None,
        completed_at: Optional[float] = None,
        result: Optional[Union[AgentResult, Dict[str, Any]]] = None,
        error: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None,
        pending_approval_id: Optional[str] = None,
    ):
        if not isinstance(task_id, str) or not task_id.strip():
            raise InvalidTaskError("task_id must be a non-empty string.")
        if not isinstance(goal, str) or not goal.strip():
            raise InvalidTaskError("goal must be a non-empty string.")

        self.task_id = task_id.strip()
        self.goal = goal.strip()
        self.status = status if isinstance(status, LocalTaskStatus) else LocalTaskStatus(str(status))
        self.created_at = created_at if created_at is not None else time.time()
        self.started_at = started_at
        self.completed_at = completed_at
        self.result = result
        self.error = error
        self.context = context or {}
        self.pending_approval_id = pending_approval_id

    @property
    def is_terminal(self) -> bool:
        return self.status in {LocalTaskStatus.COMPLETED, LocalTaskStatus.FAILED, LocalTaskStatus.STOPPED}

    def to_dict(self) -> Dict[str, Any]:
        result_dict = None
        if self.result is not None:
            if hasattr(self.result, "to_dict") and callable(self.result.to_dict):
                result_dict = self.result.to_dict()
            elif isinstance(self.result, dict):
                result_dict = self.result
            else:
                result_dict = {"raw": str(self.result)}

        return {
            "task_id": self.task_id,
            "goal": self.goal,
            "status": self.status.value,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "result": result_dict,
            "error": self.error,
            "context": self.context,
            "pending_approval_id": self.pending_approval_id,
        }


# =============================================================================
# 4. Local Agent Host
# =============================================================================

class LocalAgentHost:
    """
    Host container for the ARK Local Agent.
    Manages the lifecycle, receives task submissions, tracks state and events,
    and dispatches execution strictly to the Agent Runtime.
    """
    def __init__(
        self,
        agent_runtime: AgentRuntime,
        config: Optional[HostConfig] = None,
        approval_manager: Optional[Any] = None,
    ):
        if not isinstance(agent_runtime, AgentRuntime):
            # Allow duck typing for testing/fakes while verifying presence of core execution methods
            if not (hasattr(agent_runtime, "run") and hasattr(agent_runtime, "run_async")):
                raise LocalAgentError(
                    f"agent_runtime must be an AgentRuntime instance or compatible interface, "
                    f"got '{type(agent_runtime).__name__}'."
                )

        self.agent_runtime = agent_runtime
        self.config = config or HostConfig()
        self.approval_manager = approval_manager or getattr(agent_runtime, "approval_manager", None)
        self._status = HostStatus.STOPPED
        self._tasks: Dict[str, LocalAgentTask] = {}
        self._events: List[HostEvent] = []
        self._listeners: List[Callable[[HostEvent], None]] = []

    # -------------------------------------------------------------------------
    # Lifecycle Management
    # -------------------------------------------------------------------------

    @property
    def status(self) -> HostStatus:
        """Current lifecycle status of the host."""
        return self._status

    @property
    def is_running(self) -> bool:
        """Returns True if the host is actively RUNNING and accepting tasks."""
        return self._status == HostStatus.RUNNING

    def _transition(self, target_status: HostStatus, detail: str = "") -> None:
        """Internal state transition validator."""
        allowed = _VALID_HOST_TRANSITIONS.get(self._status, set())
        if target_status not in allowed:
            raise HostLifecycleError(
                f"Illegal host lifecycle transition from '{self._status.value}' to '{target_status.value}'."
            )
        old_status = self._status
        self._status = target_status
        self._emit_event(
            event_type=HostEventType.HOST_STATE_CHANGED,
            detail=detail or f"Host transitioned from {old_status.value} to {target_status.value}",
            data={"from_state": old_status.value, "to_state": target_status.value},
        )

    def start(self) -> None:
        """Starts the Local Agent Host synchronously."""
        if self._status == HostStatus.RUNNING:
            return  # Already running, idempotent
        self._transition(HostStatus.STARTING, detail="Initializing Local Agent Host")
        try:
            # Startup validation / resource readiness
            self._transition(HostStatus.RUNNING, detail="Local Agent Host is now RUNNING")
        except Exception as e:
            self._transition(HostStatus.FAILED, detail=f"Startup failed: {e}")
            raise HostStartupError(f"Failed to start Local Agent Host: {e}")

    async def start_async(self) -> None:
        """Starts the Local Agent Host asynchronously."""
        self.start()

    def stop(self) -> None:
        """Stops the Local Agent Host cleanly."""
        if self._status == HostStatus.STOPPED:
            return  # Already stopped, idempotent
        self._transition(HostStatus.STOPPING, detail="Stopping Local Agent Host")
        try:
            self._transition(HostStatus.STOPPED, detail="Local Agent Host is STOPPED")
        except Exception as e:
            self._transition(HostStatus.FAILED, detail=f"Shutdown failed: {e}")
            raise HostShutdownError(f"Failed to stop Local Agent Host: {e}")

    async def stop_async(self) -> None:
        """Stops the Local Agent Host asynchronously."""
        self.stop()

    # -------------------------------------------------------------------------
    # Event System
    # -------------------------------------------------------------------------

    def add_event_listener(self, listener: Callable[[HostEvent], None]) -> None:
        """Registers a callback listener for host and runtime events."""
        if not callable(listener):
            raise LocalAgentError("Listener must be a callable.")
        if listener not in self._listeners:
            self._listeners.append(listener)

    def remove_event_listener(self, listener: Callable[[HostEvent], None]) -> None:
        """Unregisters an event listener."""
        if listener in self._listeners:
            self._listeners.remove(listener)

    def _emit_event(
        self,
        event_type: Union[HostEventType, str],
        detail: str,
        task_id: Optional[str] = None,
        data: Optional[Dict[str, Any]] = None,
    ) -> HostEvent:
        """Emits an event, stores it in bounded history, and notifies listeners."""
        event = HostEvent(
            event_type=event_type,
            detail=detail,
            task_id=task_id,
            data=data,
        )
        self._events.append(event)
        # Enforce bounded event history
        if len(self._events) > self.config.max_stored_events:
            self._events = self._events[-self.config.max_stored_events:]

        for listener in list(self._listeners):
            try:
                listener(event)
            except Exception:
                # Event listeners must not break host operation
                pass
        return event

    def get_events(
        self,
        task_id: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[HostEvent]:
        """Retrieves recorded host events, optionally filtered by task_id."""
        if task_id:
            filtered = [e for e in self._events if e.task_id == task_id]
        else:
            filtered = list(self._events)

        if limit is not None and limit > 0:
            return filtered[-limit:]
        return filtered

    # -------------------------------------------------------------------------
    # Task Management & Execution Routing
    # -------------------------------------------------------------------------

    def _prepare_task(
        self,
        goal: str,
        context: Optional[Dict[str, Any]] = None,
        task_id: Optional[str] = None,
    ) -> LocalAgentTask:
        """Validates submission and creates task record."""
        if not self.is_running:
            raise HostNotRunningError(
                f"Cannot submit task; host is currently in '{self._status.value}' state."
            )
        if not isinstance(goal, str) or not goal.strip():
            raise InvalidTaskError("Task goal must be a non-empty string.")

        tid = task_id or f"task_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        task = LocalAgentTask(
            task_id=tid,
            goal=goal,
            status=LocalTaskStatus.PENDING,
            created_at=time.time(),
            context=context,
        )

        # Store task with bounded eviction if necessary
        if len(self._tasks) >= self.config.max_stored_tasks:
            # Evict oldest completed/failed/stopped task first
            terminal_keys = [k for k, t in self._tasks.items() if t.is_terminal]
            if terminal_keys:
                del self._tasks[terminal_keys[0]]
            else:
                # Evict oldest key
                first_key = next(iter(self._tasks))
                del self._tasks[first_key]

        self._tasks[tid] = task
        self._emit_event(
            event_type=HostEventType.TASK_SUBMITTED,
            detail=f"Task '{tid}' submitted with goal: {goal}",
            task_id=tid,
            data={"goal": goal},
        )
        return task

    def _ingest_runtime_trace(self, task_id: str, result: AgentResult) -> None:
        """Translates runtime trace events into host events."""
        if hasattr(result, "trace") and isinstance(result.trace, list):
            for t_event in result.trace:
                if hasattr(t_event, "to_dict"):
                    t_dict = t_event.to_dict()
                elif isinstance(t_event, dict):
                    t_dict = t_event
                else:
                    continue
                self._emit_event(
                    event_type=HostEventType.RUNTIME_TRACE_EVENT,
                    detail=t_dict.get("detail", "Runtime trace event"),
                    task_id=task_id,
                    data=t_dict,
                )

    def submit_task(
        self,
        goal: str,
        context: Optional[Dict[str, Any]] = None,
        task_id: Optional[str] = None,
    ) -> LocalAgentTask:
        """
        Submits and synchronously executes a goal through AgentRuntime.
        """
        routed = self._route_branch_request(goal, context)
        if routed is not None:
            return routed
        task = self._prepare_task(goal=goal, context=context, task_id=task_id)

        task.status = LocalTaskStatus.RUNNING
        task.started_at = time.time()
        self._emit_event(
            event_type=HostEventType.TASK_STARTED,
            detail=f"Execution started for task '{task.task_id}'",
            task_id=task.task_id,
        )

        try:
            result: AgentResult = self.agent_runtime.run(
                goal=goal,
                context=context,
                task_id=task.task_id,
            )
            task.result = result
            task.completed_at = time.time()

            # Record runtime trace events into host event log
            self._ingest_runtime_trace(task.task_id, result)

            if result.status == AgentStatus.COMPLETED:
                task.status = LocalTaskStatus.COMPLETED
                self._emit_event(
                    event_type=HostEventType.TASK_COMPLETED,
                    detail=f"Task '{task.task_id}' completed successfully",
                    task_id=task.task_id,
                    data={"final_answer": result.final_answer},
                )
            elif result.status == AgentStatus.WAITING_FOR_APPROVAL:
                task.status = LocalTaskStatus.WAITING_FOR_APPROVAL
                task.error = result.failure_reason or "Awaiting user approval."
                # Extract approval_id from trace events if present
                for evt in reversed(result.trace):
                    if getattr(evt, "event_type", "") == "approval_requested" and getattr(evt, "data", None):
                        task.pending_approval_id = evt.data.get("approval_id")
                        break
                self._emit_event(
                    event_type=HostEventType.APPROVAL_REQUESTED,
                    detail=f"Task '{task.task_id}' is waiting for user consent (approval: {task.pending_approval_id})",
                    task_id=task.task_id,
                    data={"approval_id": task.pending_approval_id},
                )
            elif result.status == AgentStatus.STOPPED:
                task.status = LocalTaskStatus.STOPPED
                task.error = result.failure_reason or "Task execution was stopped."
                self._emit_event(
                    event_type=HostEventType.TASK_STOPPED,
                    detail=f"Task '{task.task_id}' was stopped: {task.error}",
                    task_id=task.task_id,
                    data={"reason": task.error},
                )
            else:
                task.status = LocalTaskStatus.FAILED
                task.error = _shown_error(result.failure_reason or "Task execution failed.")
                self._emit_event(
                    event_type=HostEventType.TASK_FAILED,
                    detail=f"Task '{task.task_id}' failed: {task.error}",
                    task_id=task.task_id,
                    data={"error": task.error},
                )
        except Exception as e:
            task.status = LocalTaskStatus.FAILED
            task.completed_at = time.time()
            task.error = _shown_error(e)
            self._emit_event(
                event_type=HostEventType.TASK_FAILED,
                detail=f"Task '{task.task_id}' raised unexpected error: {e}",
                task_id=task.task_id,
                data={"error": str(e)},
            )

        return task

    async def submit_task_async(
        self,
        goal: str,
        context: Optional[Dict[str, Any]] = None,
        task_id: Optional[str] = None,
    ) -> LocalAgentTask:
        """
        Submits and asynchronously executes a goal through AgentRuntime.run_async().
        """
        routed = self._route_branch_request(goal, context)
        if routed is not None:
            return routed
        task = self._prepare_task(goal=goal, context=context, task_id=task_id)

        task.status = LocalTaskStatus.RUNNING
        task.started_at = time.time()
        self._emit_event(
            event_type=HostEventType.TASK_STARTED,
            detail=f"Async execution started for task '{task.task_id}'",
            task_id=task.task_id,
        )

        try:
            result: AgentResult = await self.agent_runtime.run_async(
                goal=goal,
                context=context,
                task_id=task.task_id,
            )
            task.result = result
            task.completed_at = time.time()

            self._ingest_runtime_trace(task.task_id, result)

            if result.status == AgentStatus.COMPLETED:
                task.status = LocalTaskStatus.COMPLETED
                self._emit_event(
                    event_type=HostEventType.TASK_COMPLETED,
                    detail=f"Task '{task.task_id}' completed successfully",
                    task_id=task.task_id,
                    data={"final_answer": result.final_answer},
                )
            elif result.status == AgentStatus.WAITING_FOR_APPROVAL:
                task.status = LocalTaskStatus.WAITING_FOR_APPROVAL
                task.error = result.failure_reason or "Awaiting user approval."
                for evt in reversed(result.trace):
                    if getattr(evt, "event_type", "") == "approval_requested" and getattr(evt, "data", None):
                        task.pending_approval_id = evt.data.get("approval_id")
                        break
                self._emit_event(
                    event_type=HostEventType.APPROVAL_REQUESTED,
                    detail=f"Task '{task.task_id}' is waiting for user consent (approval: {task.pending_approval_id})",
                    task_id=task.task_id,
                    data={"approval_id": task.pending_approval_id},
                )
            elif result.status == AgentStatus.STOPPED:
                task.status = LocalTaskStatus.STOPPED
                task.error = result.failure_reason or "Task execution was stopped."
                self._emit_event(
                    event_type=HostEventType.TASK_STOPPED,
                    detail=f"Task '{task.task_id}' was stopped: {task.error}",
                    task_id=task.task_id,
                    data={"reason": task.error},
                )
            else:
                task.status = LocalTaskStatus.FAILED
                task.error = _shown_error(result.failure_reason or "Task execution failed.")
                self._emit_event(
                    event_type=HostEventType.TASK_FAILED,
                    detail=f"Task '{task.task_id}' failed: {task.error}",
                    task_id=task.task_id,
                    data={"error": task.error},
                )
        except Exception as e:
            task.status = LocalTaskStatus.FAILED
            task.completed_at = time.time()
            task.error = _shown_error(e)
            self._emit_event(
                event_type=HostEventType.TASK_FAILED,
                detail=f"Task '{task.task_id}' raised unexpected error: {e}",
                task_id=task.task_id,
                data={"error": str(e)},
            )

        return task

    def resume_task(self, task_id: str, approval_id: str) -> LocalAgentTask:
        """
        Resumes a task that was suspended in WAITING_FOR_APPROVAL status with a validated approval.
        """
        if not self.is_running:
            raise HostNotRunningError(f"Cannot resume task; host is in '{self._status.value}' state.")
        if task_id not in self._tasks:
            raise TaskNotFoundError(f"Task with ID '{task_id}' was not found.")

        task = self._tasks[task_id]
        if task.status != LocalTaskStatus.WAITING_FOR_APPROVAL:
            raise LocalAgentError(
                f"Cannot resume task '{task_id}' in state '{task.status.value}'. Must be 'waiting_for_approval'."
            )
        if task.pending_approval_id and approval_id != task.pending_approval_id:
            # B1: after the user ticked steps the task waits on a NEW card; resuming
            # with the replaced card's id is refused rather than failing the task.
            raise LocalAgentError(
                f"Task '{task_id}' is waiting on a different approval ('{task.pending_approval_id}')."
            )

        task.status = LocalTaskStatus.RUNNING
        self._emit_event(
            event_type=HostEventType.TASK_STARTED,
            detail=f"Resumed execution for task '{task_id}' with approval '{approval_id}'",
            task_id=task_id,
            data={"approval_id": approval_id},
        )

        try:
            plan = task.result.plan if task.result else None
            obs = task.result.observations if task.result else None
            trace = task.result.trace if task.result else None
            t_calls = task.result.tool_calls_count if task.result else 0
            steps = task.result.steps_count if task.result else 0
            replans = task.result.replans_count if task.result else 0

            result = self.agent_runtime.resume(
                task_id=task_id,
                approval_id=approval_id,
                goal=task.goal,
                plan=plan,
                context=task.context,
                observations=obs,
                trace=trace,
                tool_calls_count=t_calls,
                steps_count=steps,
                replans_count=replans,
            )
            task.result = result
            task.completed_at = time.time()
            self._ingest_runtime_trace(task.task_id, result)

            if result.status == AgentStatus.COMPLETED:
                task.status = LocalTaskStatus.COMPLETED
                task.pending_approval_id = None
                # Consolidation fix: a task that was ASK-gated earlier had
                # task.error set to a placeholder ("Awaiting user
                # approval.") by the ORIGINAL submit_task(_async) call --
                # never cleared on a later successful resume, so a terminal
                # COMPLETED task's .error field stayed stuck on that stale
                # text even with a real final_answer present. Found via a
                # real end-to-end check (document-question goal that got
                # ASK-gated then approved), not a unit test, since the
                # existing tests assert status == "completed" without also
                # asserting error is None.
                task.error = None
                self._emit_event(
                    event_type=HostEventType.TASK_COMPLETED,
                    detail=f"Task '{task.task_id}' completed successfully after approval",
                    task_id=task.task_id,
                    data={"final_answer": result.final_answer},
                )
            elif result.status == AgentStatus.WAITING_FOR_APPROVAL:
                # A resumed task can suspend AGAIN for a further approval -- e.g.
                # a plan whose steps are each ASK-gated (launch -> discovery ->
                # the Phase 3b action sequence). Surface it as a fresh pending
                # approval exactly as submit_task does, picking the NEWEST
                # approval_requested event from the accumulated trace; marking
                # it FAILED here (the old behaviour) would strand a perfectly
                # valid consent request.
                task.status = LocalTaskStatus.WAITING_FOR_APPROVAL
                task.error = result.failure_reason or "Awaiting user approval."
                task.pending_approval_id = None
                for evt in reversed(result.trace):
                    if getattr(evt, "event_type", "") == "approval_requested" and getattr(evt, "data", None):
                        task.pending_approval_id = evt.data.get("approval_id")
                        break
                self._emit_event(
                    event_type=HostEventType.APPROVAL_REQUESTED,
                    detail=f"Task '{task.task_id}' is waiting for further consent (approval: {task.pending_approval_id})",
                    task_id=task.task_id,
                    data={"approval_id": task.pending_approval_id},
                )
            elif result.status == AgentStatus.STOPPED:
                task.status = LocalTaskStatus.STOPPED
                task.error = result.failure_reason or "Task execution was stopped."
                self._emit_event(
                    event_type=HostEventType.TASK_STOPPED,
                    detail=f"Task '{task.task_id}' was stopped: {task.error}",
                    task_id=task.task_id,
                    data={"reason": task.error},
                )
            else:
                task.status = LocalTaskStatus.FAILED
                task.error = _shown_error(result.failure_reason or "Task execution failed.")
                self._emit_event(
                    event_type=HostEventType.TASK_FAILED,
                    detail=f"Task '{task.task_id}' failed: {task.error}",
                    task_id=task.task_id,
                    data={"error": task.error},
                )
        except Exception as e:
            task.status = LocalTaskStatus.FAILED
            task.completed_at = time.time()
            task.error = _shown_error(e)
            self._emit_event(
                event_type=HostEventType.TASK_FAILED,
                detail=f"Task '{task.task_id}' resume raised error: {e}",
                task_id=task.task_id,
                data={"error": str(e)},
            )

        return task

    async def resume_task_async(self, task_id: str, approval_id: str) -> LocalAgentTask:
        """
        Asynchronously resumes a task in WAITING_FOR_APPROVAL status.
        """
        if not self.is_running:
            raise HostNotRunningError(f"Cannot resume task; host is in '{self._status.value}' state.")
        if task_id not in self._tasks:
            raise TaskNotFoundError(f"Task with ID '{task_id}' was not found.")

        task = self._tasks[task_id]
        if task.status != LocalTaskStatus.WAITING_FOR_APPROVAL:
            raise LocalAgentError(
                f"Cannot resume task '{task_id}' in state '{task.status.value}'. Must be 'waiting_for_approval'."
            )
        if task.pending_approval_id and approval_id != task.pending_approval_id:
            # B1: after the user ticked steps the task waits on a NEW card; resuming
            # with the replaced card's id is refused rather than failing the task.
            raise LocalAgentError(
                f"Task '{task_id}' is waiting on a different approval ('{task.pending_approval_id}')."
            )

        task.status = LocalTaskStatus.RUNNING
        self._emit_event(
            event_type=HostEventType.TASK_STARTED,
            detail=f"Async resumed execution for task '{task_id}' with approval '{approval_id}'",
            task_id=task_id,
            data={"approval_id": approval_id},
        )

        try:
            plan = task.result.plan if task.result else None
            obs = task.result.observations if task.result else None
            trace = task.result.trace if task.result else None
            t_calls = task.result.tool_calls_count if task.result else 0
            steps = task.result.steps_count if task.result else 0
            replans = task.result.replans_count if task.result else 0

            result = await self.agent_runtime.resume_async(
                task_id=task_id,
                approval_id=approval_id,
                goal=task.goal,
                plan=plan,
                context=task.context,
                observations=obs,
                trace=trace,
                tool_calls_count=t_calls,
                steps_count=steps,
                replans_count=replans,
            )
            task.result = result
            task.completed_at = time.time()
            self._ingest_runtime_trace(task.task_id, result)

            if result.status == AgentStatus.COMPLETED:
                task.status = LocalTaskStatus.COMPLETED
                task.pending_approval_id = None
                # Consolidation fix: a task that was ASK-gated earlier had
                # task.error set to a placeholder ("Awaiting user
                # approval.") by the ORIGINAL submit_task(_async) call --
                # never cleared on a later successful resume, so a terminal
                # COMPLETED task's .error field stayed stuck on that stale
                # text even with a real final_answer present. Found via a
                # real end-to-end check (document-question goal that got
                # ASK-gated then approved), not a unit test, since the
                # existing tests assert status == "completed" without also
                # asserting error is None.
                task.error = None
                self._emit_event(
                    event_type=HostEventType.TASK_COMPLETED,
                    detail=f"Task '{task.task_id}' completed successfully after approval",
                    task_id=task.task_id,
                    data={"final_answer": result.final_answer},
                )
            elif result.status == AgentStatus.WAITING_FOR_APPROVAL:
                # See resume_task: a resumed task may suspend again for a
                # further approval (launch -> discovery -> the Phase 3b
                # sequence). Re-surface it as pending, not FAILED.
                task.status = LocalTaskStatus.WAITING_FOR_APPROVAL
                task.error = result.failure_reason or "Awaiting user approval."
                task.pending_approval_id = None
                for evt in reversed(result.trace):
                    if getattr(evt, "event_type", "") == "approval_requested" and getattr(evt, "data", None):
                        task.pending_approval_id = evt.data.get("approval_id")
                        break
                self._emit_event(
                    event_type=HostEventType.APPROVAL_REQUESTED,
                    detail=f"Task '{task.task_id}' is waiting for further consent (approval: {task.pending_approval_id})",
                    task_id=task.task_id,
                    data={"approval_id": task.pending_approval_id},
                )
            elif result.status == AgentStatus.STOPPED:
                task.status = LocalTaskStatus.STOPPED
                task.error = result.failure_reason or "Task execution was stopped."
                self._emit_event(
                    event_type=HostEventType.TASK_STOPPED,
                    detail=f"Task '{task.task_id}' was stopped: {task.error}",
                    task_id=task.task_id,
                    data={"reason": task.error},
                )
            else:
                task.status = LocalTaskStatus.FAILED
                task.error = _shown_error(result.failure_reason or "Task execution failed.")
                self._emit_event(
                    event_type=HostEventType.TASK_FAILED,
                    detail=f"Task '{task.task_id}' failed: {task.error}",
                    task_id=task.task_id,
                    data={"error": task.error},
                )
        except Exception as e:
            task.status = LocalTaskStatus.FAILED
            task.completed_at = time.time()
            task.error = _shown_error(e)
            self._emit_event(
                event_type=HostEventType.TASK_FAILED,
                detail=f"Task '{task.task_id}' async resume raised error: {e}",
                task_id=task.task_id,
                data={"error": str(e)},
            )

        return task

    def select_plan_steps(self, approval_id: str, selected, digest: str, channel: str) -> Dict[str, Any]:
        """B1: the user ticked some steps of a pending plan card and pressed
        Approve. The runtime checks and narrows the plan (see
        AgentRuntime.select_plan_steps); the task then waits on the new card's
        approval, already approved when nothing the user saw changed."""
        if not self.approval_manager:
            raise LocalAgentError("Approval manager not configured on host.")
        req = self.approval_manager.get_request(approval_id)
        task = self._tasks.get(req.task_id)
        if task is None:
            raise TaskNotFoundError(f"Task with ID '{req.task_id}' was not found.")
        if task.status != LocalTaskStatus.WAITING_FOR_APPROVAL or task.pending_approval_id != approval_id:
            raise LocalAgentError("That task isn't waiting on this card any more.")
        plan = task.result.plan if task.result else None
        trace = task.result.trace if task.result else []
        out = self.agent_runtime.select_plan_steps(plan, task.task_id, approval_id, selected, digest, channel,
                                                   task.context, trace)
        if out["approval_id"] != approval_id:
            task.pending_approval_id = out["approval_id"]
            self._emit_event(
                event_type=HostEventType.APPROVAL_REQUESTED,
                detail=f"Task '{task.task_id}' narrowed to the ticked steps (approval: {out['approval_id']})",
                task_id=task.task_id,
                data={"approval_id": out["approval_id"]},
            )
        return {**out, "task_id": task.task_id}

    # ── B4 branches ─────────────────────────────────────────────────────
    def _route_branch_request(self, goal: str, context: Optional[Dict[str, Any]]) -> Optional[LocalAgentTask]:
        """The user's own words ask for another way ("show me another way",
        "give me options") and aren't a new organise request: that's a request
        to see branches for the folder-organising card that's waiting (the
        newest one). Decided by code from the user's message only."""
        from app import bulk_intent
        from app.agent_runtime import BRANCH_TOOL, PLAN_APPROVAL_TOOLS, BranchError, _user_words
        if not (bulk_intent.asks_for_options(goal) and not bulk_intent.looks_like_bulk_request(goal)
                and _user_words(context)) or not self.approval_manager:
            return None
        waiting = []
        for task in self._tasks.values():
            if task.status != LocalTaskStatus.WAITING_FOR_APPROVAL or not task.pending_approval_id:
                continue
            try:
                req = self.approval_manager.get_request(task.pending_approval_id)
            except Exception:
                continue
            if req.status.value == "pending" and (req.tool_name == BRANCH_TOOL or
                                                  (req.tool_name in PLAN_APPROVAL_TOOLS and req.arguments.get("rules"))):
                waiting.append(task)
        if not waiting:
            return None
        task = max(waiting, key=lambda t: t.created_at or 0)
        origin = (context or {}).get("origin")
        try:
            self.request_branches(task.pending_approval_id, "voice" if origin == "voice" else "typed")
        except (BranchError, LocalAgentError) as e:
            task.error = str(e)              # the card that was showing stays as it was
        return task

    def request_branches(self, approval_id: str, channel: str) -> Dict[str, Any]:
        """B4: "Show me another way" for a waiting folder-organising card."""
        if not self.approval_manager:
            raise LocalAgentError("Approval manager not configured on host.")
        req = self.approval_manager.get_request(approval_id)
        task = self._tasks.get(req.task_id)
        if task is None:
            raise TaskNotFoundError(f"Task with ID '{req.task_id}' was not found.")
        if task.status != LocalTaskStatus.WAITING_FOR_APPROVAL or task.pending_approval_id != approval_id:
            raise LocalAgentError("That task isn't waiting on this card any more.")
        plan = task.result.plan if task.result else None
        trace = task.result.trace if task.result else []
        out = self.agent_runtime.request_branches(plan, task.task_id, approval_id, channel, task.context, trace)
        task.pending_approval_id = out["approval_id"]
        task.error = out.get("note") or "Awaiting user approval."
        self._emit_event(
            event_type=HostEventType.APPROVAL_REQUESTED,
            detail=f"Task '{task.task_id}' shows {'two ways' if out['kind'] == 'branches' else 'another way'} "
                   f"(approval: {out['approval_id']})",
            task_id=task.task_id,
            data={"approval_id": out["approval_id"]},
        )
        return {**out, "task_id": task.task_id}

    def choose_branch(self, approval_id: str, label: str, digest: str, channel: str, selected=None) -> Dict[str, Any]:
        """B4: the user clicked "Choose" on one branch of a branch card."""
        if not self.approval_manager:
            raise LocalAgentError("Approval manager not configured on host.")
        req = self.approval_manager.get_request(approval_id)
        task = self._tasks.get(req.task_id)
        if task is None:
            raise TaskNotFoundError(f"Task with ID '{req.task_id}' was not found.")
        if task.status != LocalTaskStatus.WAITING_FOR_APPROVAL or task.pending_approval_id != approval_id:
            raise LocalAgentError("That task isn't waiting on this card any more.")
        plan = task.result.plan if task.result else None
        trace = task.result.trace if task.result else []
        out = self.agent_runtime.choose_branch(plan, task.task_id, approval_id, label, digest, channel,
                                               task.context, trace, selected=selected)
        task.pending_approval_id = out["approval_id"]
        self._emit_event(
            event_type=HostEventType.APPROVAL_REQUESTED,
            detail=f"Task '{task.task_id}': branch {label} chosen (approval: {out['approval_id']})",
            task_id=task.task_id,
            data={"approval_id": out["approval_id"]},
        )
        return {**out, "task_id": task.task_id}

    def cancel_task(self, task_id: str, reason: str = "") -> LocalAgentTask:
        """
        Cancels an active or waiting task. If an approval request is pending, cancels it directly.
        """
        if task_id not in self._tasks:
            raise TaskNotFoundError(f"Task with ID '{task_id}' was not found.")
        task = self._tasks[task_id]

        if task.status == LocalTaskStatus.WAITING_FOR_APPROVAL and task.pending_approval_id and self.approval_manager:
            try:
                self.approval_manager.cancel(task.pending_approval_id, reason=reason or "Task cancelled by user.")
                self._emit_event(
                    event_type=HostEventType.APPROVAL_CANCELLED,
                    detail=f"Approval '{task.pending_approval_id}' cancelled with task '{task_id}'",
                    task_id=task_id,
                )
            except Exception:
                pass

        task.status = LocalTaskStatus.STOPPED
        task.completed_at = time.time()
        task.error = reason or "Task cancelled by user."
        task.pending_approval_id = None
        self._emit_event(
            event_type=HostEventType.TASK_STOPPED,
            detail=f"Task '{task_id}' was cancelled: {task.error}",
            task_id=task_id,
            data={"reason": task.error},
        )
        return task

    def get_task(self, task_id: str) -> LocalAgentTask:
        """Retrieves a stored task by task_id or raises TaskNotFoundError."""
        if not isinstance(task_id, str) or task_id not in self._tasks:
            raise TaskNotFoundError(f"Task with ID '{task_id}' was not found.")
        return self._tasks[task_id]

    def list_tasks(self, limit: Optional[int] = None) -> List[LocalAgentTask]:
        """Returns all recorded tasks, optionally limited to the latest N tasks."""
        tasks = list(self._tasks.values())
        if limit is not None and limit > 0:
            return tasks[-limit:]
        return tasks
