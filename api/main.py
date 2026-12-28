"""
FastAPI application for ARK (Agentic Retrieval & Knowledge Engine).
Thin API boundary over existing orchestrator logic.
Supports both synchronous request/response and Server-Sent Events (SSE) streaming.
"""

# P1.5 startup time: must run before anything imports langchain_core, which
# would otherwise import transformers + torch at startup (see app/fast_startup.py).
import time as _startup_time

_IMPORT_STARTED = _startup_time.perf_counter()
from app.fast_startup import defer_langchain_tokenizer_import

defer_langchain_tokenizer_import()

import hmac
import os
from contextlib import asynccontextmanager
import json
import logging
from typing import Optional
from fastapi import Depends, FastAPI, Header, HTTPException, Request, UploadFile, File, Form, status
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
from app.agent_communication import create_agent_api_router, ALLOWED_LOOPBACK_ORIGINS
from app.rate_limiter import enforce_task_submission_rate_limit
from app.local_settings import (
    apply_saved_settings_to_environment,
    get_allowlists,
    get_effective_flags,
    save_settings,
)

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

@asynccontextmanager
async def _lifespan(_app: FastAPI):
    """Startup/shutdown (FastAPI lifespan; replaces the deprecated on_event hooks).
    Startup: the embedding model and cross-encoder load on a background thread
    once the server is up (app.model_warmup), so /health answers immediately."""
    from app.model_warmup import start_background_warmup
    start_background_warmup()
    try:                     # B3: remove rehearsal shadows a crash left behind (older than 24 h)
        from app import rehearsal
        rehearsal.cleanup_stale()
    except Exception as e:
        print(f"[startup] rehearsal cleanup skipped: {type(e).__name__}: {e}")
    yield


app = FastAPI(
    title="ARK Engine API",
    description="Agentic Retrieval & Knowledge Engine REST API Layer",
    version="1.0.0",
    lifespan=_lifespan,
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
#
# Phase 5 item 2: apply any saved Settings-screen flag choices to this
# process's environment BEFORE register_default_tools() runs, since tool
# registration reads each ARK_ALLOW_* flag exactly once at import/boot
# time. A flag saved via POST /api/v1/settings/flags while ARK was
# already running therefore has no effect on the current process -- only
# the NEXT boot, which calls this again -- matching the "restart
# required" contract the Settings screen shows. A real, explicitly-set
# env var always takes precedence over a saved UI choice (see
# app.local_settings.apply_saved_settings_to_environment's own
# docstring).
#
apply_saved_settings_to_environment()
# P2: Groq key from Windows Credential Manager (never a file) and the saved
# LLM provider choice, into this process only. Explicit env vars still win.
from api.settings_api import apply_saved_settings_at_startup as _apply_p2_settings

_apply_p2_settings()

_agent_tool_registry = ToolRegistry()
register_default_tools(_agent_tool_registry)

# S1 (docs/proposal_system_control.md): the click-proof key from the
# launcher (inherited pipe handle; absent when the backend runs on its own),
# and the user's permission policy (~/.ark/policy.json, HMAC-checked; a bad
# signature loads Cautious and the tray warns).
from app import click_proof as _click_proof, user_policy as _user_policy  # noqa: E402

_click_proof.load_key_from_inherited_handle()
_user_policy.load_at_startup()
# R1: bring older undo-journal entries up to date and apply the retention
# setting (skipped in the test suite, which never touches the real ~/.ark).
if os.getenv("ARK_SKIP_USER_SETTINGS", "").strip() != "1":
    try:
        from app import undo_journal as _undo_journal
        _undo_journal.migrate()
    except Exception as _e:  # never blocks startup
        print(f"[startup] undo journal migration skipped: {type(_e).__name__}")

_approval_manager = ApprovalManager()
_permission_engine = PermissionEngine(PermissionPolicy.default(), approval_manager=_approval_manager,
                                      user_policy=_user_policy.decide_for_engine)
_execution_boundary = ExecutionBoundary(_agent_tool_registry, _permission_engine, approval_manager=_approval_manager)
# R2: the rewind executor runs every inverse through this same boundary.
from app import rewind as _rewind  # noqa: E402

_rewind.configure(_execution_boundary, _approval_manager)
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

# The Settings window approves through its own router (a click in ARK's own
# window), so it needs the host; nothing else is shared.
from api import settings_api as _settings_api_module  # noqa: E402

_settings_api_module.attach_host(host)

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
# Optional (a demo page): never let a missing folder stop the backend from starting.
if os.path.isdir(_SHOWCASE_DIR):
    app.mount("/showcase", StaticFiles(directory=_SHOWCASE_DIR, html=True), name="showcase")


print(f"[startup] backend import {(_startup_time.perf_counter() - _IMPORT_STARTED):.2f} s", flush=True)


@app.get("/api/v1/status/models")
def models_status():
    """Warm-up progress of the heavy RAG models. No secrets, no paths."""
    from app.model_warmup import status as _warm_status
    return _warm_status()


@app.get("/health")
@app.get("/")
def health_check():
    """Health check endpoint."""
    return {"status": "ok", "service": "ARK Engine API", "version": "1.0.0"}


# =============================================================================
# Jarvis mode (voice UI, added 2026-11-24): two thin, additive endpoints
# bridging the React frontend's mic/TTS controls to ARK's EXISTING voice
# backend (app.audio_mode.transcribe_audio / app.voice_tts.speak -- see
# app.voice_web_bridge's own docstring). No permission/approval/execution-
# boundary change: a transcribed command is handed back as plain text and
# re-enters the SAME /api/v1/agent/tasks flow a typed message already
# uses, including its own approval gate. Nothing here can approve
# anything -- there is no call from this module into ApprovalManager or
# ExecutionBoundary at all.
# =============================================================================
@app.post("/api/v1/voice/transcribe")
async def voice_transcribe_endpoint(file: UploadFile = File(...)):
    """Transcribes a short voice clip (push-to-talk or wake-word capture)
    via the existing Groq Whisper call. Never raises on a bad/unsupported
    clip -- returns {"success": False, "error": ...} instead, same
    contract as app.audio_mode.transcribe_audio()."""
    from app.voice_web_bridge import transcribe_uploaded_audio

    raw = await file.read()
    if not raw:
        return {"success": False, "error": "Empty audio clip received."}
    result = transcribe_uploaded_audio(raw, filename_hint=file.filename or "voice_command.webm")
    return result


@app.post("/api/v1/voice/speak")
def voice_speak_endpoint(payload: dict):
    """
    Speaks `payload["text"]` aloud via the existing local SAPI TTS,
    SYNCHRONOUSLY -- the response returns only once the utterance
    finishes, which is what lets the frontend's voice orb show a real
    "Speaking" duration for a same-machine live demo. Never raises: a
    TTS engine hiccup degrades to a no-op, not a broken chat turn.
    """
    text = payload.get("text") if isinstance(payload, dict) else None
    if not isinstance(text, str) or not text.strip():
        return {"success": False, "error": "No text provided to speak."}
    try:
        from app.voice_web_bridge import speak_text
        speak_text(text)
        return {"success": True}
    except Exception as e:
        logger.warning(f"[voice] speak_text failed, degrading to no-op: {e}")
        return {"success": False, "error": str(e)}


@app.post("/api/v1/voice/stop-speaking")
def voice_stop_speaking_endpoint():
    """
    Manual barge-in: interrupts any in-progress /api/v1/voice/speak call
    (this sync handler runs in its own worker thread, concurrently with
    one already blocked in speak()). The frontend calls this right
    before starting a new push-to-talk/wake-word capture. A no-op, never
    an error, if nothing is currently speaking.
    """
    try:
        from app.voice_web_bridge import stop_speaking
        stop_speaking()
        return {"success": True}
    except Exception as e:
        logger.warning(f"[voice] stop_speaking failed, degrading to no-op: {e}")
        return {"success": False, "error": str(e)}


# =============================================================================
# Phase 4: Google Calendar + Gmail, read-only. Off by default
# (ARK_ALLOW_GOOGLE unset) -- status/connect/disconnect all report that
# plainly rather than attempting an OAuth flow nobody opted into. No
# permission/approval/execution-boundary change: these three endpoints
# only ever manage the OAuth connection itself (app.google_oauth) --
# the three real data-reading tools (calendar_today/calendar_upcoming/
# gmail_unread_summary) still go through the SAME /api/v1/agent/tasks ->
# route-intent -> approval flow every other tool does. Never logs or
# returns a token in any response below.
# =============================================================================
@app.get("/api/v1/google/status")
def google_status_endpoint():
    from app.google_config import GOOGLE_ALLOWED

    if not GOOGLE_ALLOWED:
        return {"allowed": False, "connected": False, "email": None}
    try:
        from app.google_oauth import is_connected, get_connected_email
        connected = is_connected()
        email = get_connected_email() if connected else None
        return {"allowed": True, "connected": connected, "email": email}
    except Exception as e:
        logger.warning(f"[google] status check failed: {type(e).__name__}: {e}")
        return {"allowed": True, "connected": False, "email": None}


@app.post("/api/v1/google/connect")
def google_connect_endpoint():
    from app.google_config import GOOGLE_ALLOWED

    if not GOOGLE_ALLOWED:
        return {"success": False, "error": "Google integration is off. Set ARK_ALLOW_GOOGLE=1 to enable it."}
    try:
        from app.google_oauth import connect
        return connect()
    except Exception as e:
        logger.warning(f"[google] connect failed: {type(e).__name__}: {e}")
        return {"success": False, "error": f"{type(e).__name__}: {e}"}


@app.post("/api/v1/google/disconnect")
def google_disconnect_endpoint():
    from app.google_config import GOOGLE_ALLOWED

    if not GOOGLE_ALLOWED:
        return {"success": False, "error": "Google integration is off. Set ARK_ALLOW_GOOGLE=1 to enable it."}
    try:
        from app.google_oauth import disconnect
        return disconnect()
    except Exception as e:
        logger.warning(f"[google] disconnect failed: {type(e).__name__}: {e}")
        return {"success": False, "error": f"{type(e).__name__}: {e}"}


# =============================================================================
# Phase 5 item 2: Settings screen (human-only). These three endpoints are
# the ONLY write path for ARK's opt-in capability flags
# (app.local_settings.TOGGLEABLE_FLAGS) and the only read path for both
# the flags' status and the existing allowlist config files. They are
# deliberately NOT registered as agent tools anywhere, are never imported
# by app.tool_registry / app.agent_runtime / app.execution_boundary, and
# are gated by verify_local_settings_access below -- the same loopback
# check create_agent_api_router's own (non-exported) verify_loopback_and_auth
# closure uses (ALLOWED_LOOPBACK_ORIGINS is imported from there rather than
# redefined, so the two checks can never drift), plus the same optional
# ARK_AGENT_TOKEN check. There is no header an LLM's tool call, a voice
# transcript, or an approval can set -- only a real HTTP client on this
# machine (or carrying the configured token) ever reaches these.
# See tests/test_local_settings_unreachable.py for the structural proof.
# =============================================================================
def verify_local_settings_access(
    request: Request,
    x_ark_agent_token: Optional[str] = Header(None, alias="X-ARK-Agent-Token"),
    authorization: Optional[str] = Header(None),
):
    client_host = request.client.host if request.client else "testclient"
    if client_host not in ALLOWED_LOOPBACK_ORIGINS:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: settings are loopback-only.",
        )
    expected_token = ARK_AGENT_TOKEN
    if expected_token:
        provided_token = x_ark_agent_token
        if not provided_token and authorization:
            provided_token = authorization[7:] if authorization.startswith("Bearer ") else authorization
        if not provided_token or not hmac.compare_digest(provided_token, expected_token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: invalid or missing local agent token.",
            )


@app.get("/api/v1/settings/flags")
def get_settings_flags_endpoint(_auth=Depends(verify_local_settings_access)):
    """Current status of every opt-in capability flag: active (this
    running process), saved (on disk for next restart), and whether a
    restart is needed to reconcile the two."""
    return {"flags": get_effective_flags()}


@app.post("/api/v1/settings/flags")
def post_settings_flags_endpoint(payload: dict, _auth=Depends(verify_local_settings_access)):
    """
    Saves new flag values. Requires an explicit confirm=true in the body
    (a half-typed or accidental request changes nothing) and never
    applies to the running process -- the response always says a restart
    is required, since apply_saved_settings_to_environment() only runs
    at boot.
    """
    if not isinstance(payload, dict) or payload.get("confirm") is not True:
        return JSONResponse(
            status_code=400,
            content={"success": False, "error": "Set confirm: true to save settings changes."},
        )
    flags = payload.get("flags")
    if not isinstance(flags, dict):
        return JSONResponse(
            status_code=400,
            content={"success": False, "error": "Missing 'flags' object in request body."},
        )
    try:
        saved = save_settings(flags)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"success": False, "error": str(e)})
    return {
        "success": True,
        "saved": saved,
        "message": "Saved. Restart ARK for these changes to take effect.",
        "restart_required": True,
    }


@app.get("/api/v1/settings/allowlists")
def get_settings_allowlists_endpoint(_auth=Depends(verify_local_settings_access)):
    """Read-only snapshot of the existing allowlist config files, for
    display on the Settings screen."""
    return {"allowlists": get_allowlists()}


# P2 Settings window + first-run wizard (api/settings_api.py): same
# loopback + token guard as the flags endpoints above.
from api.settings_api import router as _settings_router  # noqa: E402

app.include_router(_settings_router, dependencies=[Depends(verify_local_settings_access)])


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
        if request.response_style == "voice":
            from app.voice_style import make_spoken
            result = {**result, "spoken_message": make_spoken(result.get("message"))}
        return ChatResponse(**result)
    except Exception as e:
        logger.exception(f"Error executing chat request: {e}")
        from app import model_errors
        friendly = model_errors.friendly(e)
        if friendly:
            return JSONResponse(
                status_code=503,
                content={"success": False, "message": friendly, "category": None, "confidence": None,
                         "metadata": {}, "trace": [], "error": friendly,
                         "error_kind": model_errors.classify(e)},
            )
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


@app.post("/api/v1/chat/upload/stream")
async def chat_upload_stream_endpoint(
    message: str = Form(...),
    conversation_history: Optional[str] = Form(None),
    file: UploadFile = File(...),
    _rate_limit=Depends(enforce_task_submission_rate_limit),
):
    """Demo review: the attached-file request as Server-Sent Events, so the window
    shows the real stages (reading the document, retrieval, answer, verification)
    instead of a silent wait. Same pipeline and events as /api/v1/chat/stream."""
    os.makedirs("uploads", exist_ok=True)
    name = os.path.basename(file.filename or "upload") or "upload"
    temp_file_path = os.path.join("uploads", name)
    with open(temp_file_path, "wb") as f:
        f.write(await file.read())
    history_dicts = []
    if conversation_history:
        try:
            parsed = json.loads(conversation_history)
            history_dicts = parsed if isinstance(parsed, list) else []
        except Exception:
            history_dicts = []
    return StreamingResponse(
        adapter.chat_stream(message=message, conversation_history=history_dicts, uploaded_file_path=temp_file_path),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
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
