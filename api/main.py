"""
FastAPI application for ARK (Agentic Retrieval & Knowledge Engine).
Thin API boundary over existing orchestrator logic.
Supports both synchronous request/response and Server-Sent Events (SSE) streaming.
"""

import os
import json
import logging
from typing import Optional
from fastapi import FastAPI, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse

from api.schemas import ChatRequest, ChatResponse
from api.ark_adapter import ARKEngineAdapter

from app.tool_registry import ToolRegistry, register_default_tools
from app.permission_engine import PermissionEngine, PermissionPolicy
from app.execution_boundary import ExecutionBoundary
from app.agent_runtime import AgentRuntime
from app.approval_manager import ApprovalManager
from app.local_agent import LocalAgentHost, HostConfig
from app.agent_communication import create_agent_api_router

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("ark.api")

app = FastAPI(
    title="ARK Engine API",
    description="Agentic Retrieval & Knowledge Engine REST API Layer",
    version="1.0.0",
)

# CORS configuration for local React development
ALLOWED_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]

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

# ARK_AGENT_TOKEN is optional -- unset means the agent API is protected by
# create_agent_api_router's loopback check alone, same posture as the
# existing /api/v1/chat routes above (also unauthenticated).
host = LocalAgentHost(
    _agent_runtime,
    config=HostConfig(auth_token=os.getenv("ARK_AGENT_TOKEN")),
    approval_manager=_approval_manager,
)
host.start()

app.include_router(create_agent_api_router(host))


@app.get("/health")
@app.get("/")
def health_check():
    """Health check endpoint."""
    return {"status": "ok", "service": "ARK Engine API", "version": "1.0.0"}


@app.post("/api/v1/chat", response_model=ChatResponse)
def chat_endpoint(request: ChatRequest):
    """
    Synchronous unified chat endpoint. Receives user message and conversation history,
    delegates to existing ARK orchestrator, and returns structured answer.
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
def chat_stream_endpoint(request: ChatRequest):
    """
    Streaming chat endpoint using Server-Sent Events (SSE).
    Emits real-time execution progress events from the ARK orchestrator on_progress callback,
    followed by the complete final response.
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
):
    """
    Multipart endpoint for requests with attached files (PDF, image, data, audio).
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
