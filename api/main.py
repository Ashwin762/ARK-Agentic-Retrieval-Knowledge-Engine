"""
FastAPI application for ARK (Agentic Retrieval & Knowledge Engine).
Thin API boundary over existing orchestrator logic.
Supports both synchronous request/response and Server-Sent Events (SSE) streaming.
"""

import os
import json
import logging
from typing import Optional
from fastapi import Depends, FastAPI, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from api.schemas import ChatRequest, ChatResponse
from api.ark_adapter import ARKEngineAdapter

from app.tool_registry import ToolRegistry, register_default_tools
from app.permission_engine import PermissionEngine, PermissionPolicy
from app.execution_boundary import ExecutionBoundary
from app.agent_runtime import AgentRuntime
from app.approval_manager import ApprovalManager
from app.local_agent import LocalAgentHost, HostConfig
from app.agent_communication import create_agent_api_router
from app.rate_limiter import enforce_task_submission_rate_limit

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("ark.api")

# =============================================================================
# Boot-time deployment-mode gate: fail loud, not silently insecure.
#
# ARK_AGENT_TOKEN is optional for local/dev use (the Agent Runtime's own
# router additionally enforces a strict loopback-only check regardless --
# see agent_communication.py's verify_loopback_and_auth). But a loopback
# check alone is NOT a safe substitute for a token in a real public
# deployment: behind a typical reverse-proxy topology (public internet ->
# proxy -> this process on 127.0.0.1), every request FastAPI sees
# genuinely originates from localhost as far as request.client.host is
# concerned, regardless of the real, external caller -- the loopback
# check can't tell the difference. ARK_DEPLOYMENT_MODE=public is an
# explicit operator declaration that this process is reachable by the
# public, and this repo refuses to start in that mode without a real
# token configured, rather than boot up silently insecure.
# =============================================================================
ARK_DEPLOYMENT_MODE = os.getenv("ARK_DEPLOYMENT_MODE", "").strip().lower()
ARK_AGENT_TOKEN = os.getenv("ARK_AGENT_TOKEN")

if ARK_DEPLOYMENT_MODE == "public" and not ARK_AGENT_TOKEN:
    raise RuntimeError(
        "ARK_DEPLOYMENT_MODE=public requires ARK_AGENT_TOKEN to be set -- refusing to start "
        "without it (fail loud at boot, not silently insecure). Set a real ARK_AGENT_TOKEN in "
        "your environment, or unset ARK_DEPLOYMENT_MODE if this is a local/loopback-only deployment."
    )

app = FastAPI(
    title="ARK Engine API",
    description="Agentic Retrieval & Knowledge Engine REST API Layer",
    version="1.0.0",
)

# CORS configuration. Local dev origins are always allowed (zero config
# change for existing local workflows); a deployed frontend's real origin
# (e.g. https://ark.vercel.app) is added via ARK_CORS_ALLOWED_ORIGINS --
# a comma-separated list -- rather than hardcoded, since that URL isn't
# known until the frontend is actually deployed.
_DEFAULT_ALLOWED_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]
_extra_origins = [
    origin.strip() for origin in os.getenv("ARK_CORS_ALLOWED_ORIGINS", "").split(",") if origin.strip()
]
ALLOWED_ORIGINS = _DEFAULT_ALLOWED_ORIGINS + _extra_origins

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

adapter = ARKEngineAdapter()

# =============================================================================
# Agent Runtime wiring: real ToolRegistry (with ARK's first real tool,
# see app.tool_registry.register_default_tools), real PermissionEngine
# (default policy), real ExecutionBoundary, real AgentRuntime, and a real
# LocalAgentHost -- mounted onto this same running app/port rather than a
# separate server, so the React frontend's existing API_BASE_URL reaches
# it with no extra configuration.
# =============================================================================
_agent_tool_registry = ToolRegistry()
register_default_tools(_agent_tool_registry)

_approval_manager = ApprovalManager()
_permission_engine = PermissionEngine(PermissionPolicy.default(), approval_manager=_approval_manager)
_execution_boundary = ExecutionBoundary(_agent_tool_registry, _permission_engine, approval_manager=_approval_manager)
_agent_runtime = AgentRuntime(_execution_boundary, _agent_tool_registry, approval_manager=_approval_manager)

# ARK_AGENT_TOKEN is optional for local/loopback-only use -- unset means
# the agent API is protected by create_agent_api_router's loopback check
# alone, same posture as the existing /api/v1/chat routes above (also
# unauthenticated). ARK_DEPLOYMENT_MODE=public makes it mandatory (see
# the boot-time gate above), since the loopback check alone is not a
# safe substitute for a token once this process is reachable by the
# public behind a reverse proxy.
host = LocalAgentHost(
    _agent_runtime,
    config=HostConfig(auth_token=ARK_AGENT_TOKEN),
    approval_manager=_approval_manager,
)
host.start()

app.include_router(create_agent_api_router(host))

# =============================================================================
# Static showcase page: frontend/public/showcase/ mounted at /showcase.
# Purely additive -- no existing route, CORS behavior, or rate limiting is
# touched:
#   - No path collision: every existing route is either "/", "/health", or
#     under "/api/v1/..." (this file's own three routes, plus whatever
#     create_agent_api_router(host) registers, all "/api/v1/agent/...").
#     "/showcase" overlaps none of them, and FastAPI/Starlette would refuse
#     to start on a genuine route conflict rather than silently shadow one
#     -- there isn't one here regardless.
#   - CORS: app.add_middleware(CORSMiddleware, ...) above wraps the whole
#     ASGI app, mounted sub-apps included -- a request to /showcase passes
#     through the same middleware stack as every other route. Moot in
#     practice anyway: this page is meant to be opened directly in a
#     browser (same-origin), not fetched cross-origin by the React app.
#   - Rate limiting: enforce_task_submission_rate_limit is wired via
#     Depends(...) on specific route handlers only (the three /api/v1/chat*
#     routes below, and /api/v1/agent/tasks in agent_communication.py).
#     StaticFiles is a raw ASGI app with no FastAPI dependency injection at
#     all -- there is no mechanism for that Depends(...) to reach it, so it
#     structurally cannot be rate-limited by the same logic, by omission
#     rather than an explicit exemption.
#
# directory= is computed from this file's own real location, not a bare
# relative "frontend/public/showcase" string -- works regardless of the
# cwd uvicorn happens to be launched from, same principle as app.path_
# safety.REPO_ROOT's own computation. check_dir defaults to True (verified
# against this project's actual installed Starlette version): StaticFiles
# itself raises at startup if the directory doesn't exist, fail-loud
# rather than a silent 404 surprise at first request. html=True (verified
# against the real installed Starlette API, not assumed) is what makes
# /showcase itself resolve to index.html, not just /showcase/index.html.
# =============================================================================
_SHOWCASE_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend", "public", "showcase"
)
app.mount("/showcase", StaticFiles(directory=_SHOWCASE_DIR, html=True), name="showcase")


@app.get("/health")
@app.get("/")
def health_check():
    """Health check endpoint."""
    return {"status": "ok", "service": "ARK Engine API", "version": "1.0.0"}


@app.post("/api/v1/chat", response_model=ChatResponse)
def chat_endpoint(request: ChatRequest, _rate_limit=Depends(enforce_task_submission_rate_limit)):
    """
    Synchronous unified chat endpoint. Receives user message and conversation history,
    delegates to existing ARK orchestrator, and returns structured answer.
    Rate-limited per-IP (see app.rate_limiter) -- every call costs real LLM tokens.
    """
    try:
        history_dicts = [
            {"role": msg.role, "content": msg.content, "category": msg.category}
            for msg in (request.conversation_history or [])
        ]
        result = adapter.chat(
            message=request.message,
            conversation_history=history_dicts,
            uploaded_file_path=None,
        )
        return ChatResponse(**result)
    except Exception as e:
        logger.exception(f"Error executing chat request: {e}")
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "message": "ARK execution failed.",
                "category": None,
                "confidence": None,
                "metadata": {},
                "trace": [],
                "error": str(e),
            },
        )


@app.post("/api/v1/chat/stream")
def chat_stream_endpoint(request: ChatRequest, _rate_limit=Depends(enforce_task_submission_rate_limit)):
    """
    Streaming chat endpoint using Server-Sent Events (SSE).
    Emits real-time execution progress events from the ARK orchestrator on_progress callback,
    followed by the complete final response.
    Rate-limited per-IP (see app.rate_limiter) -- every call costs real LLM tokens.
    """
    try:
        history_dicts = [
            {"role": msg.role, "content": msg.content, "category": msg.category}
            for msg in (request.conversation_history or [])
        ]
        stream_generator = adapter.chat_stream(
            message=request.message,
            conversation_history=history_dicts,
            uploaded_file_path=None,
        )
        return StreamingResponse(
            stream_generator,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )
    except Exception as e:
        logger.exception(f"Error initializing chat stream: {e}")
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "message": "ARK streaming execution failed.",
                "category": None,
                "confidence": None,
                "metadata": {},
                "trace": [],
                "error": str(e),
            },
        )


@app.post("/api/v1/chat/upload", response_model=ChatResponse)
async def chat_with_upload_endpoint(
    message: str = Form(...),
    conversation_history: Optional[str] = Form(None),
    file: UploadFile = File(...),
    _rate_limit=Depends(enforce_task_submission_rate_limit),
):
    """
    Multipart endpoint for requests with attached files (PDF, image, data, audio).
    Rate-limited per-IP (see app.rate_limiter) -- every call costs real LLM tokens.
    """
    temp_file_path = None
    try:
        os.makedirs("uploads", exist_ok=True)
        temp_file_path = os.path.join("uploads", file.filename)
        with open(temp_file_path, "wb") as f:
            content = await file.read()
            f.write(content)

        history_dicts = []
        if conversation_history:
            try:
                parsed_history = json.loads(conversation_history)
                if isinstance(parsed_history, list):
                    history_dicts = parsed_history
            except Exception as parse_err:
                logger.warning(f"Could not parse conversation history JSON: {parse_err}")

        result = adapter.chat(
            message=message,
            conversation_history=history_dicts,
            uploaded_file_path=temp_file_path,
        )
        return ChatResponse(**result)
    except Exception as e:
        logger.exception(f"Error executing chat with upload: {e}")
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "message": "ARK file execution failed.",
                "category": None,
                "confidence": None,
                "metadata": {},
                "trace": [],
                "error": str(e),
            },
        )
