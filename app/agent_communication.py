"""
ARK Secure Control Plane ↔ Local Agent Communication — Phase 0.7 & 0.8.

Provides the secure communication and transport adapter layer connecting
the ARK Control Plane (Web App) to the ARK Execution Plane (LocalAgentHost).

Core Responsibilities:
  1. Agent/Task level communication only (no tool/execution level interaction).
  2. Transport-independent client interface (ControlPlaneClient).
  3. Direct in-process adapter (DirectAgentClient).
  4. Loopback-restricted HTTP/SSE transport adapter (create_agent_api_router, HttpAgentClient).
  5. Strict local loopback enforcement (rejecting external / WAN connections).
  6. Constant-time secure local token authentication when configured.
  7. Forwarding bounded host and runtime trace events without unmanaged loops.
  8. Exposing secure human approval endpoints (GET, approve, deny, resume, cancel) for ASK decisions.

Architectural Invariants:
  - The communication layer is NOT an execution layer.
  - Zero direct tool execution routes or arbitrary code/eval endpoints.
  - Zero permission bypass: ASK and DENY decisions are strictly respected.
  - Zero provider-specific imports (Groq, Ollama, ChatGroq).
  - Loopback-only binding (127.0.0.1 / localhost / ::1).
"""

from abc import ABC, abstractmethod
import asyncio
import hmac
import json
import os
import time
import urllib.parse
from typing import Literal, Any, AsyncGenerator, Callable, Dict, List, Optional, Union

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.local_agent import (
    HostConfig,
    HostEvent,
    HostEventType,
    HostStatus,
    LocalAgentError,
    LocalAgentHost,
    LocalAgentTask,
    LocalTaskStatus,
    HostLifecycleError,
    HostNotRunningError,
    InvalidTaskError,
    TaskNotFoundError as HostTaskNotFoundError,
    HostConfigError,
)
from app.rate_limiter import enforce_task_submission_rate_limit, enforce_route_intent_rate_limit
from app.intent_router import decide_route as decide_route_intent
from app import click_proof, input_lock, policy_floor
from app.approval_manager import (
    ApprovalChannelError,
    ApprovalManager,
    ApprovalRequest,
    ApprovalStatus,
    ApprovalNotFoundError,
    ApprovalStateError,
    ActionBindingError,
)


# =============================================================================
# 1. Error Hierarchy
# =============================================================================

class AgentCommunicationError(Exception):
    """Base exception for Control Plane communication operations."""
    pass


class HostUnavailableError(AgentCommunicationError):
    """Raised when the Local Agent Host is stopped or unreachable."""
    pass


class MalformedRequestError(AgentCommunicationError):
    """Raised when a task or query request is invalid or malformed."""
    pass


class AuthenticationError(AgentCommunicationError):
    """Raised when local authentication fails or credentials are invalid."""
    pass


class TaskTransportError(AgentCommunicationError):
    """Raised when a task operation fails over the transport."""
    pass


class SecurityViolationError(AgentCommunicationError):
    """Raised when a non-loopback connection or forbidden action is attempted."""
    pass


# =============================================================================
# 2. Control Plane Client Interface (Abstract Base)
# =============================================================================

class ControlPlaneClient(ABC):
    """
    Abstract interface for Control Plane communication with the Local Agent.
    Decouples the transport implementation from Host/AgentRuntime logic.
    """

    @abstractmethod
    def get_status(self) -> Dict[str, Any]:
        """Queries host status, running state, and configuration summary."""
        pass

    @abstractmethod
    def submit_task(
        self,
        goal: str,
        context: Optional[Dict[str, Any]] = None,
        task_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Submits and synchronously executes an agent goal."""
        pass

    @abstractmethod
    async def submit_task_async(
        self,
        goal: str,
        context: Optional[Dict[str, Any]] = None,
        task_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Submits and asynchronously executes an agent goal."""
        pass

    @abstractmethod
    def get_task(self, task_id: str) -> Dict[str, Any]:
        """Retrieves task state and result by task_id."""
        pass

    @abstractmethod
    def list_tasks(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """Lists recent tasks."""
        pass

    @abstractmethod
    def get_events(
        self,
        task_id: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Retrieves recorded host and runtime events."""
        pass

    @abstractmethod
    def list_approvals(
        self,
        status: Optional[str] = None,
        task_id: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Lists pending or resolved approval requests."""
        pass

    @abstractmethod
    def get_approval(self, approval_id: str) -> Dict[str, Any]:
        """Retrieves an approval request by approval_id."""
        pass

    @abstractmethod
    def approve(self, approval_id: str, reason: Optional[str] = None) -> Dict[str, Any]:
        """Grants user approval for a pending consent request."""
        pass

    @abstractmethod
    def deny(self, approval_id: str, reason: Optional[str] = None) -> Dict[str, Any]:
        """Rejects user consent for a pending request."""
        pass

    @abstractmethod
    def resume_task(self, task_id: str, approval_id: str) -> Dict[str, Any]:
        """Resumes execution of a task suspended in WAITING_FOR_APPROVAL."""
        pass

    @abstractmethod
    async def resume_task_async(self, task_id: str, approval_id: str) -> Dict[str, Any]:
        """Asynchronously resumes execution of a task in WAITING_FOR_APPROVAL."""
        pass

    @abstractmethod
    def cancel_task(self, task_id: str, reason: Optional[str] = None) -> Dict[str, Any]:
        """Cancels an active or waiting task."""
        pass


# =============================================================================
# 3. Direct In-Process Adapter
# =============================================================================

class DirectAgentClient(ControlPlaneClient):
    """
    Direct in-process Control Plane adapter wrapping a LocalAgentHost.
    Zero-network overhead adapter for local Web App control plane.
    """

    def __init__(self, host: LocalAgentHost):
        if not isinstance(host, LocalAgentHost):
            raise AgentCommunicationError(
                f"Expected LocalAgentHost instance, got '{type(host).__name__}'."
            )
        self.host = host

    def get_status(self) -> Dict[str, Any]:
        return {
            "status": self.host.status.value,
            "is_running": self.host.is_running,
            "config": self.host.config.to_dict(),
        }

    def submit_task(
        self,
        goal: str,
        context: Optional[Dict[str, Any]] = None,
        task_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        try:
            task = self.host.submit_task(goal=goal, context=context, task_id=task_id)
            return task.to_dict()
        except HostNotRunningError as e:
            raise HostUnavailableError(str(e))
        except InvalidTaskError as e:
            raise MalformedRequestError(str(e))
        except Exception as e:
            raise TaskTransportError(f"Task submission failed: {e}")

    async def submit_task_async(
        self,
        goal: str,
        context: Optional[Dict[str, Any]] = None,
        task_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        try:
            task = await self.host.submit_task_async(goal=goal, context=context, task_id=task_id)
            return task.to_dict()
        except HostNotRunningError as e:
            raise HostUnavailableError(str(e))
        except InvalidTaskError as e:
            raise MalformedRequestError(str(e))
        except Exception as e:
            raise TaskTransportError(f"Async task submission failed: {e}")

    def get_task(self, task_id: str) -> Dict[str, Any]:
        try:
            task = self.host.get_task(task_id)
            return task.to_dict()
        except HostTaskNotFoundError as e:
            raise TaskTransportError(str(e))
        except Exception as e:
            raise TaskTransportError(f"Failed to get task: {e}")

    def list_tasks(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        return [t.to_dict() for t in self.host.list_tasks(limit=limit)]

    def get_events(
        self,
        task_id: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        return [e.to_dict() for e in self.host.get_events(task_id=task_id, limit=limit)]

    def list_approvals(
        self,
        status: Optional[str] = None,
        task_id: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        if not self.host.approval_manager:
            return []
        reqs = self.host.approval_manager.list_requests(task_id=task_id, status=status, limit=limit)
        return [r.to_dict() for r in reqs]

    def get_approval(self, approval_id: str) -> Dict[str, Any]:
        if not self.host.approval_manager:
            raise TaskTransportError("Approval manager not configured on host.")
        try:
            req = self.host.approval_manager.get_request(approval_id)
            return req.to_dict()
        except ApprovalNotFoundError as e:
            raise TaskTransportError(str(e))

    def approve(self, approval_id: str, reason: Optional[str] = None) -> Dict[str, Any]:
        if not self.host.approval_manager:
            raise TaskTransportError("Approval manager not configured on host.")
        try:
            req = self.host.approval_manager.approve(approval_id, reason=reason or "")
            self.host._emit_event(
                event_type=HostEventType.APPROVAL_APPROVED,
                detail=f"Approval '{approval_id}' approved by user",
                task_id=req.task_id,
                data={"approval_id": approval_id},
            )
            return req.to_dict()
        except Exception as e:
            raise TaskTransportError(f"Approval failed: {e}")

    def deny(self, approval_id: str, reason: Optional[str] = None) -> Dict[str, Any]:
        if not self.host.approval_manager:
            raise TaskTransportError("Approval manager not configured on host.")
        try:
            req = self.host.approval_manager.deny(approval_id, reason=reason or "")
            self.host._emit_event(
                event_type=HostEventType.APPROVAL_DENIED,
                detail=f"Approval '{approval_id}' denied by user: {reason or 'No reason given'}",
                task_id=req.task_id,
                data={"approval_id": approval_id, "reason": reason},
            )
            return req.to_dict()
        except Exception as e:
            raise TaskTransportError(f"Denial failed: {e}")

    def resume_task(self, task_id: str, approval_id: str) -> Dict[str, Any]:
        try:
            task = self.host.resume_task(task_id, approval_id)
            return task.to_dict()
        except HostNotRunningError as e:
            raise HostUnavailableError(str(e))
        except HostTaskNotFoundError as e:
            raise TaskTransportError(str(e))
        except Exception as e:
            raise TaskTransportError(f"Task resume failed: {e}")

    async def resume_task_async(self, task_id: str, approval_id: str) -> Dict[str, Any]:
        try:
            task = await self.host.resume_task_async(task_id, approval_id)
            return task.to_dict()
        except HostNotRunningError as e:
            raise HostUnavailableError(str(e))
        except HostTaskNotFoundError as e:
            raise TaskTransportError(str(e))
        except Exception as e:
            raise TaskTransportError(f"Async task resume failed: {e}")

    def cancel_task(self, task_id: str, reason: Optional[str] = None) -> Dict[str, Any]:
        try:
            task = self.host.cancel_task(task_id, reason=reason or "")
            return task.to_dict()
        except HostTaskNotFoundError as e:
            raise TaskTransportError(str(e))
        except Exception as e:
            raise TaskTransportError(f"Task cancellation failed: {e}")


# =============================================================================
# 4. HTTP / REST & SSE Transport Adapter (FastAPI Router)
# =============================================================================

class TaskSubmitRequest(BaseModel):
    """Request schema for task submission."""
    goal: str = Field(..., description="The user goal or task for the agent.")
    context: Optional[Dict[str, Any]] = Field(default=None, description="Optional execution context.")
    task_id: Optional[str] = Field(default=None, description="Optional custom task identifier.")
    response_style: Optional[Literal["voice"]] = Field(
        default=None,
        description="'voice' adds a short spoken_answer next to the full final_answer (Windows assistant). "
                    "Omitted by the web UI, whose answers are unchanged.",
    )


class ApprovalDecisionRequest(BaseModel):
    """Request schema for approving or denying an approval request."""
    reason: Optional[str] = Field(default=None, description="Optional human rationale for decision.")
    approved_by: Optional[str] = Field(default=None, description="Optional approver identity.")
    channel: Optional[str] = Field(default=None, description="How it was approved: 'click' or 'voice'.")
    click_proof: Optional[str] = Field(default=None, description="HMAC proof from ARK's own approval card.")


class TaskResumeRequest(BaseModel):
    """Request schema for resuming an approval-suspended task."""
    approval_id: str = Field(..., description="The ID of the approved consent request.")
    response_style: Optional[Literal["voice"]] = Field(default=None, description="See TaskSubmitRequest.")


class TaskCancelRequest(BaseModel):
    """Request schema for cancelling a task."""
    reason: Optional[str] = Field(default=None, description="Optional cancellation reason.")


class RouteIntentRequest(BaseModel):
    """Request schema for the plain-English routing decision (see /route-intent below)."""
    message: str = Field(..., description="The user's chat message, verbatim.")
    has_attachment: bool = Field(default=False, description="Whether a file is attached to this message.")


ALLOWED_LOOPBACK_ORIGINS = {"127.0.0.1", "localhost", "::1", "testclient"}


def _log_approval_decision_to_activity_log(req, human_decision: str) -> None:
    """
    Phase 5 item 3: records the human's own resolution of an ASK request
    (never the request's arguments, which may include a document path,
    recipient, or other tool-specific detail -- only tool/capability/
    risk/decision metadata, same enumerated-fields contract as
    app.activity_log.log_entry itself). This produces its own row,
    separate from whatever row AgentRuntime._execute_via_boundary logs
    when/if the resumed task actually executes -- an ask-approve-execute
    sequence is honestly 2-3 chronological rows, not one row this module
    would have to reach into agent_runtime.py state to unify. Wrapped so
    a logging failure can never affect the real approve/deny outcome,
    which has already been committed by the time this runs.
    """
    try:
        from app.activity_log import log_entry

        log_entry(
            tool_name=req.tool_name,
            capability=req.capability,
            risk_level=req.risk_level,
            decision="ask",
            human_decision=human_decision,
            result_status=human_decision,
            task_id=req.task_id,
        )
    except Exception as e:
        print(f"[agent_communication] activity log write failed (approval decision itself is unaffected): {type(e).__name__}: {e}")


def _log_approval_with_channel(req, channel: str) -> None:
    try:
        from app.activity_log import log_action

        log_action(
            tool_name=req.tool_name,
            capability=req.capability,
            risk_level=req.risk_level,
            decision="ask",
            human_decision="approved",
            result_status="approved",
            task_id=req.task_id,
            decision_source="approval",
            approval_channel=channel,
        )
    except Exception as e:
        print(f"[agent_communication] activity log write failed (approval decision itself is unaffected): {type(e).__name__}: {e}")


def resolve_approval_channel(approval_manager, approval_id: str, channel: Optional[str],
                             proof: Optional[str]) -> str:
    """Floor rules F4 and F8 for the agent API's approve endpoint. Returns
    the channel to record, or raises HTTPException:
      409 while ARK is acting on the screen (F8);
      400 for an unknown channel;
      403 for a click without a valid proof when this backend has a click
          key (started by the launcher), and for any floor (F1) action that
          isn't a verified click. Voice is checked by ApprovalManager.approve()."""
    if input_lock.active():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=input_lock.MESSAGE)
    if channel not in (None, "click", "voice"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="channel must be 'click' or 'voice'.")
    if channel == "voice":
        return "voice"
    if click_proof.is_configured():
        if channel != "click" or not click_proof.verify(approval_id, proof):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                detail="This approval needs a click on ARK's own approval card.")
        return "click"
    # No launcher key: the click can't be verified. ApprovalManager accepts
    # "click_unverified" only for LOW/MEDIUM non-floor actions (HIGH/CRITICAL
    # need ARK_DEV_ALLOW_UNVERIFIED_CLICK=1; F1 never).
    try:
        req = approval_manager.get_request(approval_id)
        if policy_floor.requires_click(req.capability):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                detail="This action can only be approved with a click on ARK's own approval card.")
    except ApprovalNotFoundError:
        pass  # approve() reports the 404
    return "click_unverified"


def perform_approval(host, approval_id: str, reason: str, channel: str):
    """Approves with an already-checked channel, emits the host event and
    writes the activity log. Shared by the agent API's approve endpoint and
    the Settings window's (api/settings_api.py)."""
    if not host.approval_manager:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Approval manager not configured on host.",
        )
    try:
        from app.agent_runtime import BRANCH_TOOL
        if host.approval_manager.get_request(approval_id).tool_name == BRANCH_TOOL:
            # B4: a branch card is answered only by choosing one branch (its own
            # approve_plan, bound to its own digest), never by a plain approval
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                detail="Pick one of the two ways on the card with its Choose button.")
    except ApprovalNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Approval request '{approval_id}' not found.")
    try:
        req = host.approval_manager.approve(approval_id=approval_id, reason=reason or "", channel=channel)
    except ApprovalNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Approval request '{approval_id}' not found.")
    except ApprovalChannelError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except ApprovalStateError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    host._emit_event(
        event_type=HostEventType.APPROVAL_APPROVED,
        detail=f"Approval '{approval_id}' approved by user",
        task_id=req.task_id,
        data={"approval_id": approval_id, "reason": reason, "channel": channel},
    )
    _log_approval_with_channel(req, channel)
    return req.to_dict()


class PlanSelectionRequest(BaseModel):
    """B1: the plan-card steps the user left ticked, by their card numbers."""
    selected: List[int] = Field(..., description="Card step numbers that stay ticked.")
    digest: str = Field(..., description="The digest of the card the user ticked on.")
    reason: Optional[str] = Field(default=None)
    channel: Optional[str] = Field(default=None, description="Must be 'click'.")
    click_proof: Optional[str] = Field(default=None, description="HMAC proof from ARK's own approval card.")


def perform_selection(host, approval_id: str, selected, digest: str, channel: str) -> Dict[str, Any]:
    """B1: approve some of a plan card's steps. Shared by the agent API (the
    overlay, with a click proof) and the Settings router (the window's own
    click). Voice can't choose steps. Returns {"approved", "approval_id",
    "task_id", "changes", "skipped", "approval"} where "approval" is the card
    now pending or approved, with its card_view."""
    from app.agent_runtime import PlanSelectionError
    from app.local_agent import LocalAgentError, TaskNotFoundError
    if channel not in ("click", "click_unverified"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Choosing steps needs a click on the card; it can't be done by voice.")
    if not host.approval_manager:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Approval manager not configured on host.")
    try:
        out = host.select_plan_steps(approval_id, selected, digest, channel)
    except ApprovalNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Approval request '{approval_id}' not found.")
    except ApprovalChannelError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except (PlanSelectionError, LocalAgentError, TaskNotFoundError, ApprovalStateError) as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT if isinstance(e, ApprovalStateError)
                            else status.HTTP_400_BAD_REQUEST, detail=str(e))
    req = host.approval_manager.get_request(out["approval_id"])
    data = req.to_dict()
    try:
        from app import card_view
        data["card_view"] = card_view.build(data)
    except Exception:
        data["card_view"] = None
    if out["approved"]:
        host._emit_event(
            event_type=HostEventType.APPROVAL_APPROVED,
            detail=f"Approval '{out['approval_id']}' approved by user with {len(selected)} ticked steps",
            task_id=req.task_id,
            data={"approval_id": out["approval_id"], "reason": "approved with the steps you ticked", "channel": channel},
        )
        _log_approval_with_channel(req, channel)
    return {**out, "approval": data}


def _card_payload(host, approval_id: str) -> Dict[str, Any]:
    req = host.approval_manager.get_request(approval_id)
    data = req.to_dict()
    try:
        from app import card_view
        data["card_view"] = card_view.build(data)
    except Exception:
        data["card_view"] = None
    return data


def perform_branch_request(host, approval_id: str, channel: str) -> Dict[str, Any]:
    """B4: "Show me another way" on a waiting folder-organising card (a click
    on the card; the typed/spoken phrase goes through submit_task). Runs no
    step: it makes one organiser call and replaces the card. Returns
    {"approval_id", "kind", "note", "task_id", "approval"}."""
    from app.agent_runtime import BranchError
    from app.local_agent import LocalAgentError, TaskNotFoundError
    if not host.approval_manager:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Approval manager not configured on host.")
    try:
        out = host.request_branches(approval_id, channel)
    except ApprovalNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Approval request '{approval_id}' not found.")
    except (BranchError, LocalAgentError, TaskNotFoundError, ApprovalStateError) as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    return {**out, "approval": _card_payload(host, out["approval_id"])}


def perform_branch_choice(host, approval_id: str, label: str, digest: str, channel: str,
                          selected=None) -> Dict[str, Any]:
    """B4: the user clicked "Choose" on branch `label` of a branch card. Always
    a click; voice can't pick a branch. Returns {"approved", "approval_id",
    "task_id", "branch", "changes", "approval"}."""
    from app.agent_runtime import BranchError, PlanSelectionError
    from app.local_agent import LocalAgentError, TaskNotFoundError
    if channel not in ("click", "click_unverified"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Picking a branch needs a click on the card; it can't be done by voice.")
    if not host.approval_manager:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Approval manager not configured on host.")
    if label not in ("A", "B") or not isinstance(digest, str):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="branch (A or B) and digest are needed.")
    try:
        out = host.choose_branch(approval_id, label, digest, channel, selected=selected)
    except ApprovalNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Approval request '{approval_id}' not found.")
    except ApprovalChannelError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except (BranchError, PlanSelectionError, LocalAgentError, TaskNotFoundError, ApprovalStateError) as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT if isinstance(e, ApprovalStateError)
                            else status.HTTP_400_BAD_REQUEST, detail=str(e))
    data = _card_payload(host, out["approval_id"])
    if out.get("approved"):
        req = host.approval_manager.get_request(out["approval_id"])
        host._emit_event(
            event_type=HostEventType.APPROVAL_APPROVED,
            detail=f"Approval '{out['approval_id']}' approved by user: branch {label} chosen",
            task_id=req.task_id,
            data={"approval_id": out["approval_id"], "reason": f"branch {label} chosen", "channel": channel},
        )
        _log_approval_with_channel(req, channel)
    return {**out, "approval": data}


class BranchRequest(BaseModel):
    """B4: "Show me another way" on a plan card."""
    channel: Optional[str] = Field(default=None, description="'click' (the card's button) or 'voice'.")


class BranchChoiceRequest(BaseModel):
    """B4: the branch the user clicked "Choose" on."""
    branch: str = Field(..., description="'A' or 'B'.")
    digest: str = Field(..., description="That branch's own card digest.")
    selected: Optional[List[int]] = Field(default=None, description="Ticked steps inside the branch (B1).")
    channel: Optional[str] = Field(default=None, description="Must be 'click'.")
    click_proof: Optional[str] = Field(default=None, description="HMAC proof from ARK's own approval card.")


def create_agent_api_router(
    host: LocalAgentHost,
    prefix: str = "/api/v1/agent",
    event_stream_poll_seconds: float = 0.5,
    event_stream_max_seconds: float = 300.0,
) -> APIRouter:
    """
    Creates a FastAPI APIRouter exposing safe, loopback-only Control Plane endpoints.
    Exposes only agent/task-level operations and approval management; zero tool execution routes.

    event_stream_poll_seconds/event_stream_max_seconds configure the /events/stream
    poll loop (see stream_events below) -- overridable so tests aren't stuck
    waiting on production-sized intervals.
    """
    router = APIRouter(prefix=prefix, tags=["Agent Control Plane"])

    def verify_loopback_and_auth(
        request: Request,
        x_ark_agent_token: Optional[str] = Header(None, alias="X-ARK-Agent-Token"),
        authorization: Optional[str] = Header(None),
    ):
        # 1. Strict Loopback Origin Check
        client_host = request.client.host if request.client else "testclient"
        if client_host not in ALLOWED_LOOPBACK_ORIGINS:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access forbidden: External network connections are prohibited. Loopback access only.",
            )

        # 2. Local Token Authentication Check (if configured)
        expected_token = host.config.auth_token
        if expected_token:
            provided_token = x_ark_agent_token
            if not provided_token and authorization:
                if authorization.startswith("Bearer "):
                    provided_token = authorization[7:]
                else:
                    provided_token = authorization

            if not provided_token or not hmac.compare_digest(provided_token, expected_token):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Unauthorized: Invalid or missing local agent token.",
                )

    @router.get("/status")
    def get_status(dependencies=Depends(verify_loopback_and_auth)):
        """
        Returns the Local Agent Host status and configuration.

        model_provider/permission_mode are read-only env reporting for the
        UI's status chips (Jarvis mode) -- plain os.getenv reads, no change
        to how either is actually decided (that logic stays entirely in
        app.model_gateway / app.permission_engine, untouched). sandbox_dir
        is likewise a read-only report of the real, existing
        app.mcp_client.SANDBOX_DIR constant -- not a new path, not a new
        capability, just surfacing it for the home panel's System Status
        card.
        """
        from app.mcp_client import SANDBOX_DIR

        return {
            "status": host.status.value,
            "is_running": host.is_running,
            "config": host.config.to_dict(),
            "model_provider": (os.getenv("ARK_MODEL_PROVIDER") or "groq").strip().lower(),
            "permission_mode": "public" if (os.getenv("ARK_DEPLOYMENT_MODE") or "").strip().lower() == "public" else "local",
            "sandbox_dir": SANDBOX_DIR,
        }

    @router.post("/route-intent")
    def route_intent(
        payload: RouteIntentRequest,
        dependencies=Depends(verify_loopback_and_auth),
        _rate_limit=Depends(enforce_route_intent_rate_limit),
    ):
        """
        Decides whether a chat message should be handled by the Agent
        Runtime task flow or the existing orchestrator chat flow -- see
        app.intent_router.decide_route()'s own docstring for the full
        reasoning. Built from the LIVE tool registry (host.agent_runtime.
        tool_registry), not a hardcoded keyword list, so a newly
        registered tool is routable through this endpoint with no code
        change here.

        Zero tool-execution surface: this endpoint reads the registry and
        makes one classification call, nothing more -- it cannot approve,
        execute, or bypass anything, and no Permission Engine evaluation
        happens here (that only ever happens once a task is actually
        submitted to /tasks and reaches a real tool step).

        Rate-limited, but with its OWN bucket (enforce_route_intent_rate_
        limit / app.rate_limiter.route_intent_limiter), NOT task_
        submission_limiter -- confirmed live during verification that
        sharing the task-submission bucket halved real per-message
        capacity (every message costs a routing call AND a downstream
        call from the same 10-request/60s pool). Not exempt from limiting
        either: this still costs one real FAST-tier LLM call per message
        in public mode, which is exactly what a limiter exists to bound
        -- it just gets its own, larger ceiling (default 30/60s, see
        ROUTE_INTENT_RATE_LIMIT_MAX_REQUESTS) appropriate to a cheap
        classification call rather than a full planning/generation one.
        """
        route = decide_route_intent(
            message=payload.message,
            has_attachment=payload.has_attachment,
            tool_registry=host.agent_runtime.tool_registry,
        )
        return {"route": route}

    @router.post("/tasks")
    def submit_task(
        payload: TaskSubmitRequest,
        dependencies=Depends(verify_loopback_and_auth),
        _rate_limit=Depends(enforce_task_submission_rate_limit),
    ):
        """Submits an agent goal to the Local Agent Host. Rate-limited
        per-IP (see app.rate_limiter) -- every submission costs a real
        LLM planning call at minimum."""
        if not payload.goal or not payload.goal.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Task goal must be a non-empty string.",
            )
        if not host.is_running:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Local Agent Host is not running (status: {host.status.value}).",
            )
        try:
            task = host.submit_task(
                goal=payload.goal,
                context=payload.context,
                task_id=payload.task_id,
            )
            from app.voice_style import apply_to_task
            return apply_to_task(task.to_dict(), payload.response_style)
        except InvalidTaskError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
        except HostNotRunningError as e:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))

    @router.get("/tasks/{task_id}/progress")
    def get_task_progress(
        task_id: str,
        dependencies=Depends(verify_loopback_and_auth),
    ):
        """Which step of an approved plan is running now (display only)."""
        from app.agent_runtime import run_progress
        return run_progress(task_id) or {}

    @router.get("/tasks/{task_id}/live")
    def get_task_live(
        task_id: str,
        dependencies=Depends(verify_loopback_and_auth),
    ):
        """What the live panel shows: the request, the current action, finished
        steps, elapsed time and sources to show (real events only; display)."""
        from app import run_control
        from app.agent_runtime import run_progress
        live = run_control.live(task_id) or {}
        status_value = None
        try:
            t = host.get_task(task_id)
            status_value = getattr(t.status, "value", str(t.status))
        except HostTaskNotFoundError:
            pass
        return {**live, "progress": run_progress(task_id) or {}, "status": status_value}

    @router.post("/tasks/{task_id}/control")
    def control_task(
        task_id: str,
        payload: Dict[str, Any],
        dependencies=Depends(verify_loopback_and_auth),
    ):
        """Pause, continue or stop a running task (the live panel's buttons).
        Can only make a run do less: stop before the next step, or wait."""
        from app import run_control
        action = (payload or {}).get("action")
        if action == "pause":
            run_control.set_paused(task_id, True)
        elif action == "continue":
            run_control.set_paused(task_id, False)
        elif action == "stop":
            run_control.request_stop(task_id)
        else:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="action is pause, continue or stop.")
        return {"task_id": task_id, "action": action}

    @router.get("/research/{task_id}/source/{n}")
    def get_research_source(
        task_id: str,
        n: int,
        dependencies=Depends(verify_loopback_and_auth),
    ):
        """A cited file, for ARK's own read-only viewer: PDFs as they are (the
        viewer jumps to the cited page), other files as a preview of the cited
        place. Only sources of that research task; checked again now."""
        from fastapi.responses import FileResponse, HTMLResponse
        from app import private_items, research, research_scope
        src = research.source_for(task_id, n)
        if not src or src.get("kind") != "file":
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such source.")
        ok, reason = research_scope.allowed_to_read(src["path"], private_items.current())
        if not ok:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                detail="That file can't be shown now (" + research_scope.REASONS.get(reason, reason) + ").")
        if src.get("ext") == ".pdf":
            return FileResponse(src["path"], media_type="application/pdf",
                                headers={"Content-Disposition": "inline", "Cache-Control": "no-store"})
        return HTMLResponse(research.preview_html(src), headers={"Cache-Control": "no-store"})

    @router.get("/tasks/{task_id}")
    def get_task(
        task_id: str,
        dependencies=Depends(verify_loopback_and_auth),
    ):
        """Retrieves a specific task status and result."""
        try:
            task = host.get_task(task_id)
            return task.to_dict()
        except HostTaskNotFoundError:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Task '{task_id}' not found.",
            )

    @router.get("/tasks")
    def list_tasks(
        limit: Optional[int] = Query(None, ge=1, le=500),
        dependencies=Depends(verify_loopback_and_auth),
    ):
        """Lists recently executed agent tasks."""
        tasks = host.list_tasks(limit=limit)
        return [t.to_dict() for t in tasks]

    @router.post("/tasks/{task_id}/resume")
    def resume_task(
        task_id: str,
        payload: TaskResumeRequest,
        dependencies=Depends(verify_loopback_and_auth),
    ):
        """Resumes execution of a task that is waiting for approval."""
        if not host.is_running:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Local Agent Host is not running (status: {host.status.value}).",
            )
        try:
            task = host.resume_task(task_id=task_id, approval_id=payload.approval_id)
            from app.voice_style import apply_to_task
            return apply_to_task(task.to_dict(), payload.response_style)
        except HostTaskNotFoundError:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Task '{task_id}' not found.",
            )
        except HostNotRunningError as e:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    @router.post("/tasks/{task_id}/cancel")
    def cancel_task(
        task_id: str,
        payload: Optional[TaskCancelRequest] = None,
        dependencies=Depends(verify_loopback_and_auth),
    ):
        """Cancels an active or waiting task."""
        try:
            reason = payload.reason if payload else ""
            task = host.cancel_task(task_id=task_id, reason=reason or "")
            return task.to_dict()
        except HostTaskNotFoundError:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Task '{task_id}' not found.",
            )
        except Exception as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    @router.post("/kill-switch")
    def kill_switch(dependencies=Depends(verify_loopback_and_auth)):
        """
        Phase 5 item 4: one visible "Stop everything" control.

        Cancels every task that is not already in a terminal state
        (host.cancel_task already cancels that task's own pending
        approval, if it has one -- see LocalAgentHost.cancel_task), then
        sweeps approval_manager for any PENDING request left over (one
        not tied 1:1 to a cancelled task, e.g. a race) and cancels those
        too, then best-effort stops any in-progress local speech. Wake-
        word listening and mic capture are frontend-only state (the
        Web Speech API / MediaRecorder), so the caller must also disable
        those client-side -- this endpoint cannot reach into the
        browser.

        Never raises on a per-item failure (a task/approval that
        resolved itself a moment earlier is not an error here) -- always
        returns a summary of what it actually stopped.
        """
        cancelled_tasks = []
        cancelled_approvals = []
        for task in host.list_tasks():
            if task.status in (
                LocalTaskStatus.PENDING,
                LocalTaskStatus.RUNNING,
                LocalTaskStatus.WAITING_FOR_APPROVAL,
            ):
                # host.cancel_task already cancels this task's own pending
                # approval as part of cancelling the task (see its own
                # docstring) -- capture that id here, before it happens,
                # so the response reflects it instead of only catching
                # approvals that are pending for some OTHER reason below.
                linked_approval_id = (
                    task.pending_approval_id if task.status == LocalTaskStatus.WAITING_FOR_APPROVAL else None
                )
                try:
                    host.cancel_task(task_id=task.task_id, reason="Kill switch activated by user.")
                    cancelled_tasks.append(task.task_id)
                    if linked_approval_id:
                        cancelled_approvals.append(linked_approval_id)
                except Exception:
                    pass

        if host.approval_manager:
            for req in host.approval_manager.list_requests(status=ApprovalStatus.PENDING):
                if req.approval_id in cancelled_approvals:
                    continue
                try:
                    host.approval_manager.cancel(req.approval_id, reason="Kill switch activated by user.")
                    cancelled_approvals.append(req.approval_id)
                except Exception:
                    pass

        speech_stopped = False
        try:
            from app.voice_web_bridge import stop_speaking
            stop_speaking()
            speech_stopped = True
        except Exception:
            pass

        host._emit_event(
            event_type=HostEventType.HOST_STATE_CHANGED,
            detail=f"Kill switch: cancelled {len(cancelled_tasks)} task(s), "
                   f"{len(cancelled_approvals)} approval(s).",
            data={"cancelled_tasks": cancelled_tasks, "cancelled_approvals": cancelled_approvals},
        )
        return {
            "success": True,
            "cancelled_tasks": cancelled_tasks,
            "cancelled_approvals": cancelled_approvals,
            "speech_stopped": speech_stopped,
        }

    @router.get("/activity-log")
    def get_activity_log(
        tool_name: Optional[str] = Query(None),
        decision: Optional[str] = Query(None),
        result_status: Optional[str] = Query(None),
        since: Optional[float] = Query(None),
        until: Optional[float] = Query(None),
        limit: Optional[int] = Query(200, ge=1, le=2000),
        dependencies=Depends(verify_loopback_and_auth),
    ):
        """
        Phase 5 item 3: what ARK did -- tool, capability, risk, the
        permission decision, whether/how a human resolved an ASK, when,
        and the result status. Never email bodies, clipboard text, or
        screen contents -- see app.activity_log.log_entry's own
        docstring for why that is structurally true, not just a promise
        here.
        """
        from app.activity_log import list_entries

        return {
            "entries": list_entries(
                tool_name=tool_name,
                decision=decision,
                result_status=result_status,
                since=since,
                until=until,
                limit=limit,
            )
        }

    @router.post("/activity-log/clear")
    def clear_activity_log(payload: dict, dependencies=Depends(verify_loopback_and_auth)):
        """Deletes every activity log entry. Requires an explicit
        confirm: true -- a half-typed or accidental request changes
        nothing."""
        if not isinstance(payload, dict) or payload.get("confirm") is not True:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Set confirm: true to clear the activity log.",
            )
        from app.activity_log import clear_log

        clear_log()
        return {"success": True}

    def _collapse_to_refusal(req, reason: str) -> Dict[str, Any]:
        """
        Consolidation-pass fix: a reference that cannot be verified must
        collapse the WHOLE approval to a refusal BEFORE any card is ever
        rendered -- never an "unreadable" but still-approvable card a
        human could click through. If the request is still pending, deny
        it for real (so a later POST /approve also fails, not just this
        GET's display, and the UI can show it as resolved rather than
        pending); if it already resolved some other way (a race), just
        reflect that -- never re-deny an already-resolved request.
        """
        if req.is_pending:
            try:
                host.approval_manager.deny(req.approval_id, reason=reason)
            except Exception:
                pass
        refreshed = req.to_dict()
        refreshed["approval_warning"] = reason
        return refreshed

    def _serialize_approval(req) -> Dict[str, Any]:
        """
        approval.to_dict() PLUS a non-hashed 'approval_warning' joined from
        the live tool registry by tool_name. The warning is the single
        source of truth on the ToolDefinition (so the card and the tool
        can't drift); it is NOT part of the hashed approval artifact --
        this attaches it only to the API response the UI renders, leaving
        approval_manager.py and calculate_action_hash untouched.
        """
        data = req.to_dict()
        warning = None
        try:
            tool = host.agent_runtime.tool_registry.get(data.get("tool_name"))
            warning = getattr(tool.definition, "approval_warning", None)
        except Exception:
            warning = None
        data["approval_warning"] = warning

        # Phase 3b: for a run_ui_sequence approval, render a per-action
        # preview from the SIGNED references themselves (describe_reference
        # decodes name/control_type/app_label out of the HMAC'd token), never
        # from any planner-supplied label. Consolidation-pass fix: a
        # reference that fails to decode (forged, tampered, or from a prior
        # process) now collapses the WHOLE approval to a refusal here --
        # it used to render as an "(unreadable reference)" line on an
        # otherwise-normal, still-approvable card; see _collapse_to_refusal.
        if data.get("tool_name") == "run_ui_sequence":
            from app.desktop_input import describe_reference
            # Phase 4: the element Name / AutomationId / app label decoded from
            # the signed token are attacker-controllable UI text. Neutralize the
            # DISPLAYED copy (collapse newlines/control chars, cap length) so an
            # element named to look like a "SYSTEM:" instruction renders as one
            # inert line on the human's card. The signed token is unchanged.
            from app.agent_runtime import _neutralize_untrusted_label as _neut
            actions = (data.get("arguments") or {}).get("actions") or []
            preview = []
            has_replace = False
            decode_failed = False
            for a in actions:
                ref_token = (a or {}).get("reference") if isinstance(a, dict) else None
                desc = describe_reference(ref_token) if isinstance(ref_token, str) and ref_token else {}
                if not desc:
                    decode_failed = True
                    break
                target = _neut(desc.get("name") or desc.get("automation_id") or "")
                act = (a or {}).get("action")
                suffix = f" (in {_neut(desc['app_label'])})" if desc.get("app_label") else ""
                if act == "setvalue":
                    has_replace = True
                    # Mark THIS entry as the overwriting one -- the caveat
                    # rides on the specific step it applies to.
                    label = (f"Replace the text of \"{target}\" with: {(a or {}).get('text', '')!r} "
                             f"— overwrites ALL existing text in this field{suffix}")
                elif act == "invoke":
                    label = f"Press \"{target}\"{suffix}"
                else:
                    label = f"{act}: \"{target}\"{suffix}"
                preview.append(label)

            if decode_failed:
                return _collapse_to_refusal(
                    req,
                    "One or more of this sequence's references could not be verified (forged, "
                    "tampered, or from a prior process) -- refused before rendering a card."
                )

            data["sequence_preview"] = preview
            # The replace-overwrites caveat is shown ONLY when a replace entry
            # is actually present; a press-only sequence keeps just the
            # always-true "performs every listed action in order" warning.
            if has_replace:
                base = data.get("approval_warning") or ""
                caveat = "A 'replace' step below overwrites ALL existing text in its field (marked)."
                data["approval_warning"] = (f"{base} {caveat}".strip()) if base else caveat

        # Slice 2: for a browser_click/browser_type approval, resolve the
        # tool's 'handle' argument to its signed reference (expand_handle,
        # the same server-side map browser_discover() populated) and
        # render the card from THAT -- never from the arguments dict
        # directly, which structurally carries no label/name/selector
        # field at all (the tool schemas only allow 'handle' and, for
        # type, 'text'). An unknown/expired handle or an unverifiable
        # reference collapses the approval to a refusal, same rule as
        # run_ui_sequence above.
        if data.get("tool_name") in ("browser_click", "browser_type"):
            from app.browser_automation import expand_handle, describe_browser_reference, UnknownHandle
            from app.agent_runtime import _neutralize_untrusted_label as _neut

            args = data.get("arguments") or {}
            handle = args.get("handle")
            desc = {}
            if isinstance(handle, str) and handle:
                try:
                    token = expand_handle(handle)
                    desc = describe_browser_reference(token)
                except UnknownHandle:
                    desc = {}

            if not desc:
                return _collapse_to_refusal(
                    req,
                    "This handle could not be resolved to a known, verifiable reference from the "
                    "live browser session -- refused before rendering a card."
                )

            target = _neut(desc.get("accessible_name") or "(unnamed element)")
            role = desc.get("role", "")
            origin = desc.get("origin", "")
            if data["tool_name"] == "browser_click":
                data["browser_action_preview"] = f'Press "{target}" (role: {role}) on {origin}'
            else:
                data["browser_action_preview"] = (
                    f'Type {args.get("text", "")!r} into "{target}" (role: {role}) on {origin}'
                )
            if desc.get("likely_submit"):
                base = data.get("approval_warning") or ""
                caveat = "This control may submit a form or take an action on the site that cannot be undone."
                data["approval_warning"] = (f"{base} {caveat}".strip()) if base else caveat

        # R3.5: the plan / rewind / drift / red-line cards, formatted once for
        # every window (display only; not part of the hashed approval).
        from app import card_view
        data["card_view"] = card_view.build(data)
        return data

    @router.get("/approvals")
    def list_approvals(
        status_filter: Optional[str] = Query(None, alias="status"),
        task_id: Optional[str] = Query(None),
        limit: Optional[int] = Query(None, ge=1, le=500),
        dependencies=Depends(verify_loopback_and_auth),
    ):
        """Lists pending or resolved approval requests."""
        if not host.approval_manager:
            return []
        reqs = host.approval_manager.list_requests(
            task_id=task_id,
            status=status_filter,
            limit=limit,
        )
        return [_serialize_approval(r) for r in reqs]

    @router.get("/approvals/{approval_id}")
    def get_approval(
        approval_id: str,
        dependencies=Depends(verify_loopback_and_auth),
    ):
        """Retrieves a single approval request by approval_id."""
        if not host.approval_manager:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Approval manager not configured on host.",
            )
        try:
            req = host.approval_manager.get_request(approval_id)
            return _serialize_approval(req)
        except ApprovalNotFoundError:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Approval request '{approval_id}' not found.",
            )

    @router.post("/approvals/{approval_id}/approve")
    def approve_request(
        approval_id: str,
        payload: Optional[ApprovalDecisionRequest] = None,
        dependencies=Depends(verify_loopback_and_auth),
    ):
        """Grants human approval for a pending consent request. Floor rules
        F4 (channel; click proof) and F8 (input lock) are checked first."""
        if not host.approval_manager:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Approval manager not configured on host.",
            )
        reason = payload.reason if payload else ""
        channel = resolve_approval_channel(
            host.approval_manager, approval_id,
            payload.channel if payload else None,
            payload.click_proof if payload else None,
        )
        try:
            return perform_approval(host, approval_id, reason or "", channel)
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(e),
            )

    @router.post("/approvals/{approval_id}/approve-selection")
    def approve_selection(
        approval_id: str,
        payload: PlanSelectionRequest,
        dependencies=Depends(verify_loopback_and_auth),
    ):
        """B1: approve only the ticked steps of a plan card. Needs a click
        (with the card's click proof when this backend has a click key);
        floor rules F4/F8 are checked as for any approval."""
        if payload.channel == "voice":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                detail="Choosing steps needs a click on the card; it can't be done by voice.")
        channel = resolve_approval_channel(host.approval_manager, approval_id, payload.channel or "click",
                                           payload.click_proof)
        return perform_selection(host, approval_id, payload.selected, payload.digest, channel)

    @router.post("/approvals/{approval_id}/another-way")
    def another_way(
        approval_id: str,
        payload: Optional[BranchRequest] = None,
        dependencies=Depends(verify_loopback_and_auth),
    ):
        """B4: show two ways for a waiting folder-organising card. Approves
        nothing; one organiser call."""
        if input_lock.active():
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=input_lock.MESSAGE)
        channel = "voice" if (payload and payload.channel == "voice") else "click"
        return perform_branch_request(host, approval_id, channel)

    @router.post("/approvals/{approval_id}/choose-branch")
    def choose_branch(
        approval_id: str,
        payload: BranchChoiceRequest,
        dependencies=Depends(verify_loopback_and_auth),
    ):
        """B4: pick one branch of a branch card. A click only (with the card's
        click proof when this backend has a click key)."""
        if payload.channel == "voice":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                detail="Picking a branch needs a click on the card; it can't be done by voice.")
        channel = resolve_approval_channel(host.approval_manager, approval_id, payload.channel or "click",
                                           payload.click_proof)
        return perform_branch_choice(host, approval_id, payload.branch, payload.digest, channel,
                                     selected=payload.selected)

    @router.post("/approvals/{approval_id}/deny")
    def deny_request(
        approval_id: str,
        payload: Optional[ApprovalDecisionRequest] = None,
        dependencies=Depends(verify_loopback_and_auth),
    ):
        """Denies human approval for a pending consent request."""
        if not host.approval_manager:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Approval manager not configured on host.",
            )
        reason = payload.reason if payload else ""
        try:
            req = host.approval_manager.deny(approval_id=approval_id, reason=reason or "")
            host._emit_event(
                event_type=HostEventType.APPROVAL_DENIED,
                detail=f"Approval '{approval_id}' denied by user: {reason or 'No reason given'}",
                task_id=req.task_id,
                data={"approval_id": approval_id, "reason": reason},
            )
            _log_approval_decision_to_activity_log(req, human_decision="denied")
            return req.to_dict()
        except ApprovalNotFoundError:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Approval request '{approval_id}' not found.",
            )
        except ApprovalStateError as e:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(e),
            )
        except Exception as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(e),
            )

    @router.get("/reminders/owner")
    def get_reminder_alert_owner(dependencies=Depends(verify_loopback_and_auth)):
        """Who announces due reminders right now (app.alert_owner). While the
        tray assistant holds the lease, the console and Electron only list
        due reminders -- no toast, no notification, no acknowledgement."""
        from app.alert_owner import ALERT_OWNER
        return ALERT_OWNER.state()

    @router.post("/reminders/owner")
    def claim_reminder_alert_owner(payload: Dict[str, Any], dependencies=Depends(verify_loopback_and_auth)):
        """The tray assistant claims/renews the alert lease (every few seconds)."""
        from app.alert_owner import ALERT_OWNER
        try:
            return ALERT_OWNER.claim(str((payload or {}).get("owner", "")))
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    @router.delete("/reminders/owner")
    def release_reminder_alert_owner(owner: str = "assistant", dependencies=Depends(verify_loopback_and_auth)):
        """Released on a clean quit so the console takes over immediately."""
        from app.alert_owner import ALERT_OWNER
        return ALERT_OWNER.release(owner)

    @router.get("/rewind/status")
    def rewind_status(dependencies=Depends(verify_loopback_and_auth)):
        """R2: is a rewind running? (New actions wait until it's done; the
        assistant says "Rewinding, one moment".)"""
        from app import rewind
        return {"active": rewind.active() is not None}

    # ── demo automation: the desktop shell ticks automations while ARK is open ──
    @router.post("/automations/tick")
    def automations_tick(dependencies=Depends(verify_loopback_and_auth)):
        """Demo automation: one look at every automation (the desktop shell calls this
        every few seconds while ARK is open). Returns the cards waiting for the user and
        the ones started now, so the shell can show a notification."""
        from app import automations
        if not host.is_running:
            return {"paused": False, "started": [], "waiting": [], "problems": []}
        return automations.tick(automations.submitter(host), automations.task_status_fn(host))

    @router.get("/automations/waiting")
    def automations_waiting(dependencies=Depends(verify_loopback_and_auth)):
        """The automation cards waiting for the user (the window shows each one once)."""
        from app import automations
        return {"waiting": automations.waiting()}

    @router.post("/notifications/take")
    def take_notifications(dependencies=Depends(verify_loopback_and_auth)):
        """S2: the tray assistant takes ARK's queued notifications (from the
        show_notification tool) and shows them. Taking empties the queue."""
        from app.notifications import take
        return {"notifications": take()}

    @router.get("/reminders/due")
    def get_due_reminders(dependencies=Depends(verify_loopback_and_auth)):
        """
        Polled by the Electron shell (native OS notification) and the web
        console (in-app toast) -- see app.reminders_store's module
        docstring for why "due" is a computed property, not a background
        scheduler. Read-only; firing a reminder is nothing more than this
        endpoint starting to include it.
        """
        from app.reminders_store import due_reminders
        return due_reminders()

    @router.post("/reminders/{reminder_id}/acknowledge")
    def acknowledge_reminder(reminder_id: str, dependencies=Depends(verify_loopback_and_auth)):
        """Marks one due reminder as acknowledged so it stops appearing in /reminders/due."""
        from app.reminders_store import acknowledge_reminder as _acknowledge_reminder

        found = _acknowledge_reminder(reminder_id)
        if not found:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Reminder '{reminder_id}' not found.",
            )
        return {"reminder_id": reminder_id, "acknowledged": True}

    @router.get("/events")
    def get_events(
        task_id: Optional[str] = Query(None),
        limit: Optional[int] = Query(None, ge=1, le=1000),
        dependencies=Depends(verify_loopback_and_auth),
    ):
        """Retrieves recorded host and execution events."""
        events = host.get_events(task_id=task_id, limit=limit)
        return [e.to_dict() for e in events]

    @router.get("/events/stream")
    def stream_events(
        task_id: Optional[str] = Query(None),
        dependencies=Depends(verify_loopback_and_auth),
    ):
        """
        Streams execution events via Server-Sent Events (SSE): yields the existing
        backlog first, then polls for and yields new events as they arrive -- a
        genuine live stream, not a one-shot dump.

        Bounded, not an unmanaged infinite loop: when task_id is given, polling
        stops once that task reaches a terminal state (COMPLETED/FAILED/STOPPED)
        or is no longer found. Regardless of task_id, event_stream_max_seconds is
        a hard ceiling so a client that never disconnects (or a stream with no
        task_id to key a terminal state off of) can't hold the generator open
        forever.
        """
        async def event_generator() -> AsyncGenerator[str, None]:
            seen_event_ids = set()

            def _format(evt) -> str:
                seen_event_ids.add(evt.event_id)
                return f"event: {evt.event_type}\ndata: {json.dumps(evt.to_dict())}\n\n"

            for evt in host.get_events(task_id=task_id):
                yield _format(evt)

            start = time.perf_counter()
            while time.perf_counter() - start < event_stream_max_seconds:
                await asyncio.sleep(event_stream_poll_seconds)

                for evt in host.get_events(task_id=task_id):
                    if evt.event_id not in seen_event_ids:
                        yield _format(evt)

                if task_id:
                    try:
                        if host.get_task(task_id).is_terminal:
                            break
                    except HostTaskNotFoundError:
                        break

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return router


# =============================================================================
# 5. Loopback HTTP Client Adapter
# =============================================================================

class HttpAgentClient(ControlPlaneClient):
    """
    HTTP Control Plane Client connecting to the Local Agent Host REST API over loopback.
    """

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8765",
        auth_token: Optional[str] = None,
        test_client: Optional[Any] = None,
    ):
        parsed = urllib.parse.urlparse(base_url)
        hostname = (parsed.hostname or "").lower()

        # Enforce loopback validation on client target
        if test_client is None and hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise SecurityViolationError(
                f"HttpAgentClient must target loopback (127.0.0.1 / localhost); target '{base_url}' is prohibited."
            )

        self.base_url = base_url.rstrip("/")
        self.auth_token = auth_token
        self._test_client = test_client

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.auth_token:
            headers["X-ARK-Agent-Token"] = self.auth_token
        return headers

    def _request(self, method: str, endpoint: str, json_data: Optional[Dict[str, Any]] = None) -> Any:
        url = f"{self.base_url}{endpoint}"
        headers = self._headers()

        if self._test_client:
            if method.upper() == "GET":
                resp = self._test_client.get(endpoint, headers=headers)
            elif method.upper() == "POST":
                resp = self._test_client.post(endpoint, json=json_data, headers=headers)
            else:
                raise ValueError(f"Unsupported method {method}")
        else:
            import requests
            try:
                resp = requests.request(method, url, json=json_data, headers=headers, timeout=30.0)
            except Exception as e:
                raise HostUnavailableError(f"Could not connect to Local Agent Host at {url}: {e}")

        if resp.status_code == 401:
            raise AuthenticationError("Authentication failed: Invalid or missing local agent token.")
        if resp.status_code == 403:
            raise SecurityViolationError("Access forbidden: Non-loopback or forbidden connection.")
        if resp.status_code == 404:
            raise TaskTransportError(f"Resource not found: {resp.text}")
        if resp.status_code == 400:
            raise MalformedRequestError(f"Bad request: {resp.text}")
        if resp.status_code == 409:
            raise TaskTransportError(f"Conflict: {resp.text}")
        if resp.status_code == 503:
            raise HostUnavailableError(f"Host unavailable: {resp.text}")
        if resp.status_code >= 400:
            raise TaskTransportError(f"HTTP Error {resp.status_code}: {resp.text}")

        return resp.json()

    def get_status(self) -> Dict[str, Any]:
        return self._request("GET", "/api/v1/agent/status")

    def submit_task(
        self,
        goal: str,
        context: Optional[Dict[str, Any]] = None,
        task_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        payload = {"goal": goal, "context": context, "task_id": task_id}
        return self._request("POST", "/api/v1/agent/tasks", json_data=payload)

    async def submit_task_async(
        self,
        goal: str,
        context: Optional[Dict[str, Any]] = None,
        task_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self.submit_task(goal=goal, context=context, task_id=task_id)

    def get_task(self, task_id: str) -> Dict[str, Any]:
        return self._request("GET", f"/api/v1/agent/tasks/{task_id}")

    def list_tasks(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        endpoint = f"/api/v1/agent/tasks?limit={limit}" if limit else "/api/v1/agent/tasks"
        return self._request("GET", endpoint)

    def get_events(
        self,
        task_id: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        params = []
        if task_id:
            params.append(f"task_id={task_id}")
        if limit:
            params.append(f"limit={limit}")
        endpoint = "/api/v1/agent/events" + (f"?{'&'.join(params)}" if params else "")
        return self._request("GET", endpoint)

    def list_approvals(
        self,
        status: Optional[str] = None,
        task_id: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        params = []
        if status:
            params.append(f"status={status}")
        if task_id:
            params.append(f"task_id={task_id}")
        if limit:
            params.append(f"limit={limit}")
        endpoint = "/api/v1/agent/approvals" + (f"?{'&'.join(params)}" if params else "")
        return self._request("GET", endpoint)

    def get_approval(self, approval_id: str) -> Dict[str, Any]:
        return self._request("GET", f"/api/v1/agent/approvals/{approval_id}")

    def approve(self, approval_id: str, reason: Optional[str] = None) -> Dict[str, Any]:
        payload = {"reason": reason}
        return self._request("POST", f"/api/v1/agent/approvals/{approval_id}/approve", json_data=payload)

    def deny(self, approval_id: str, reason: Optional[str] = None) -> Dict[str, Any]:
        payload = {"reason": reason}
        return self._request("POST", f"/api/v1/agent/approvals/{approval_id}/deny", json_data=payload)

    def resume_task(self, task_id: str, approval_id: str) -> Dict[str, Any]:
        payload = {"approval_id": approval_id}
        return self._request("POST", f"/api/v1/agent/tasks/{task_id}/resume", json_data=payload)

    async def resume_task_async(self, task_id: str, approval_id: str) -> Dict[str, Any]:
        return self.resume_task(task_id=task_id, approval_id=approval_id)

    def cancel_task(self, task_id: str, reason: Optional[str] = None) -> Dict[str, Any]:
        payload = {"reason": reason}
        return self._request("POST", f"/api/v1/agent/tasks/{task_id}/cancel", json_data=payload)
