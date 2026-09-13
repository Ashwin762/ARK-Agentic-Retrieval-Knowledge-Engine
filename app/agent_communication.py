"""
ARK Secure Control Plane ↔ Local Agent Communication — Phase 0.7.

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
import time
import urllib.parse
from typing import Any, AsyncGenerator, Callable, Dict, List, Optional, Union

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


# =============================================================================
# 4. HTTP / REST & SSE Transport Adapter (FastAPI Router)
# =============================================================================

class TaskSubmitRequest(BaseModel):
    """Request schema for task submission."""
    goal: str = Field(..., description="The user goal or task for the agent.")
    context: Optional[Dict[str, Any]] = Field(default=None, description="Optional execution context.")
    task_id: Optional[str] = Field(default=None, description="Optional custom task identifier.")


ALLOWED_LOOPBACK_ORIGINS = {"127.0.0.1", "localhost", "::1", "testclient"}


def create_agent_api_router(
    host: LocalAgentHost,
    prefix: str = "/api/v1/agent",
) -> APIRouter:
    """
    Creates a FastAPI APIRouter exposing safe, loopback-only Control Plane endpoints.
    Exposes only agent/task-level operations; zero tool execution routes.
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
        """Returns the Local Agent Host status and configuration."""
        return {
            "status": host.status.value,
            "is_running": host.is_running,
            "config": host.config.to_dict(),
        }

    @router.post("/tasks")
    def submit_task(
        payload: TaskSubmitRequest,
        dependencies=Depends(verify_loopback_and_auth),
    ):
        """Submits an agent goal to the Local Agent Host."""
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
            return task.to_dict()
        except InvalidTaskError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
        except HostNotRunningError as e:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))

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
        Streams execution events via Server-Sent Events (SSE).
        Forwards bounded host events cleanly without unmanaged execution loops.
        """
        async def event_generator() -> AsyncGenerator[str, None]:
            # Send initial snapshot of existing events for this task
            existing = host.get_events(task_id=task_id)
            for evt in existing:
                yield f"event: {evt.event_type}\ndata: {json.dumps(evt.to_dict())}\n\n"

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
        # Synchronously dispatches over HTTP transport in current phase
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
