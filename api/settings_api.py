"""
Settings window API (P2): everything the first-run wizard and the Settings
window read or change. Mounted by api/main.py behind the same
verify_local_settings_access dependency as /api/v1/settings/flags
(loopback-only + optional ARK_AGENT_TOKEN), and never part of the agent
control-plane router: no tool, LLM output, voice transcript or approval can
reach it (tests/test_p2_product.py checks this structurally).

Every write also requires the header `X-ARK-Settings: 1`. A web page in the
user's browser can't send a custom header cross-origin without a CORS
preflight, which the backend refuses for any origin except the ARK console.

Permission policy and risk tiers are exposed read-only (/policy).
"""

import hashlib
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Header, HTTPException, Response, status

from app import app_settings, credentials

router = APIRouter(prefix="/api/v1/settings")


def _require_settings_header(x_ark_settings: Optional[str]) -> None:
    if x_ark_settings != "1":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing X-ARK-Settings header.")


def _bad_request(e: Exception) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


def _voices() -> List[str]:
    try:
        from winrt.windows.media.speechsynthesis import SpeechSynthesizer
        return [v.display_name for v in SpeechSynthesizer.all_voices]
    except Exception:
        return []


def _google_status() -> Dict[str, Any]:
    enabled = os.getenv("ARK_ALLOW_GOOGLE", "").strip().lower() in {"1", "true", "yes"}
    try:
        from app import google_oauth
        connected = google_oauth.is_connected()
    except Exception:
        connected = False
    return {"enabled": enabled, "connected": connected}


@router.get("/app")
def get_app_settings():
    app = app_settings.load_app_settings()
    return {
        "first_run_complete": app["first_run_complete"],
        "assistant": app_settings.load_assistant_settings(),
        "voices": _voices(),
        "watched_folders": app_settings.load_watched_folders(),
        "known_apps": app_settings.load_known_apps_config(),
        "llm": {"provider": app["llm_provider"], "ollama_base_url": app["ollama_base_url"],
                "ollama_model": app["ollama_model"], "groq_key_set": credentials.has_groq_key()},
        "google": _google_status(),
        # B3: "Rehearse plans before showing them" (automatic / always / never)
        "rehearse_plans": app_settings.get_rehearse_mode(),
        # how ARK looks (theme, snow); nothing reads these to decide anything
        "display": app_settings.get_display(),
    }


@router.put("/rehearsal")
def put_rehearsal_mode(payload: Dict[str, Any],
                       x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
                       origin: Optional[str] = Header(None)):
    """B3: the Settings toggle. Only ARK's own window may change it."""
    _require_window(x_ark_settings, origin)
    try:
        mode = app_settings.set_rehearse_mode((payload or {}).get("mode"))
    except app_settings.SettingsError as e:
        raise _bad_request(e)
    return {"rehearse_plans": mode}


@router.put("/display")
def put_display(payload: Dict[str, Any],
                x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
                origin: Optional[str] = Header(None)):
    """Theme and snow. Looks only. Only ARK's own window may change them."""
    _require_window(x_ark_settings, origin)
    try:
        return {"display": app_settings.set_display(payload or {})}
    except app_settings.SettingsError as e:
        raise _bad_request(e)


@router.get("/setups")
def get_setups():
    """Demo review, Part 4: the stored setups (checked strictly), what was rejected and why."""
    return app_settings.get_setups()


@router.put("/setups")
def put_setups(payload: Dict[str, Any],
               x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
               origin: Optional[str] = Header(None)):
    """Replaces the setups. Only ARK's own window may change them."""
    _require_window(x_ark_settings, origin)
    unknown = set(payload or {}) - {"setups"}
    if unknown:
        raise _bad_request(ValueError(f"Unknown field(s): {sorted(unknown)}"))
    try:
        saved = app_settings.save_setups((payload or {}).get("setups"))
    except app_settings.SettingsError as e:
        raise _bad_request(e)
    return {"setups": saved}


@router.get("/sites")
def get_sites():
    """Demo voice: the sites "open <name>" may open."""
    return app_settings.get_sites()


@router.put("/sites")
def put_sites(payload: Dict[str, Any],
              x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
              origin: Optional[str] = Header(None)):
    """Replaces the site list. Only ARK's own window may change it."""
    _require_window(x_ark_settings, origin)
    unknown = set(payload or {}) - {"sites"}
    if unknown:
        raise _bad_request(ValueError(f"Unknown field(s): {sorted(unknown)}"))
    try:
        saved = app_settings.save_sites((payload or {}).get("sites"))
    except app_settings.SettingsError as e:
        raise _bad_request(e)
    return {"sites": saved}


# ── demo automation: automations are made and changed only here (ARK's own window) ──
def _automations_payload() -> Dict[str, Any]:
    from app import automations, setups
    _, problems = automations.load()
    return {"automations": automations.status_list(), "problems": problems, "paused": automations.paused(),
            "kinds": list(automations.KINDS), "known_apps": list(setups.known_app_ids()),
            "setups": [s["name"] for s in setups.load_setups()[0]], "max_steps": automations.MAX_STEPS}


@router.get("/automations")
def get_automations():
    """The stored automations (checked strictly), in plain English, with their last result."""
    return _automations_payload()


_AUTOMATION_KEYS = ("id", "name", "enabled", "trigger", "steps")


@router.put("/automations")
def put_automations(payload: Dict[str, Any],
                    x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
                    origin: Optional[str] = Header(None)):
    """Replaces the automations (save, edit, switch on/off, remove). Only ARK's own window
    may change them; removing one only removes its saved definition, never any file."""
    from app import automations
    _require_window(x_ark_settings, origin)
    unknown = set(payload or {}) - {"automations"}
    if unknown:
        raise _bad_request(ValueError(f"Unknown field(s): {sorted(unknown)}"))
    items = (payload or {}).get("automations")
    if isinstance(items, list):        # the page sends back what it was given; keep only the definition
        items = [{k: a[k] for k in _AUTOMATION_KEYS if k in a} if isinstance(a, dict) else a for a in items]
    try:
        automations.save_all(items)
    except automations.AutomationError as e:
        raise _bad_request(e)
    return _automations_payload()


@router.put("/automations/paused")
def put_automations_paused(payload: Dict[str, Any],
                           x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
                           origin: Optional[str] = Header(None)):
    """One switch that pauses every automation (no new cards; waiting ones stay)."""
    from app import automations
    _require_window(x_ark_settings, origin)
    if set(payload or {}) != {"paused"} or not isinstance(payload["paused"], bool):
        raise _bad_request(ValueError("send exactly {\"paused\": true|false}"))
    automations.set_paused(payload["paused"])
    return _automations_payload()


@router.post("/automations/{automation_id}/run")
def run_automation_now(automation_id: str,
                       x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
                       origin: Optional[str] = Header(None)):
    """Run now: prepares the plan card (a click); the card still waits for its own approval."""
    from app import automations
    _require_window(x_ark_settings, origin)
    if _HOST is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="ARK's agent isn't running.")
    try:
        card = automations.run_now(automation_id, automations.submitter(_HOST))
    except automations.AutomationError as e:
        raise _bad_request(e)
    return {"started": card}


def _automation_from_model(text: str) -> Optional[Dict[str, Any]]:
    """Only for a request the code couldn't parse: one model call, its JSON checked as
    strictly as a saved automation. Never saves anything."""
    from app import automations
    if _HOST is None:
        return None
    runtime = _HOST.agent_runtime
    from langchain_core.messages import HumanMessage, SystemMessage
    llm = runtime._get_llm("planning")
    reply = llm.invoke([SystemMessage(content=automations.MODEL_PROMPT), HumanMessage(content=text[:500])])
    raw = runtime._extract_json(str(getattr(reply, "content", "") or ""))
    return automations.from_model_reply(raw)


@router.post("/automations/draft")
def draft_automation(payload: Dict[str, Any],
                     x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
                     origin: Optional[str] = Header(None)):
    """The user's own words (typed or spoken in ARK's window) -> a draft shown back in plain
    English. Nothing is saved: the draft card saves only on a click."""
    from app import automations
    _require_window(x_ark_settings, origin)
    if set(payload or {}) - {"text"} or not isinstance((payload or {}).get("text"), str):
        raise _bad_request(ValueError("send {\"text\": \"...\"}"))
    text = payload["text"].strip()[:500]
    draft, how, problem = automations.parse_text(text), "code", None
    if draft is None and automations.worth_asking_model(text):
        try:
            draft, how = _automation_from_model(text), "model"
        except automations.AutomationError as e:
            draft, problem = None, f"I couldn't turn that into an automation: {e}."
        except Exception as e:
            draft, problem = None, f"I couldn't work that out right now ({type(e).__name__})."
    if draft is None:
        return {"draft": None, "how": how, "problem": problem or (
            "I didn't understand that as an automation. Try: \u201cwhenever a PDF lands in Downloads, move it to "
            "Documents/PDFs\u201d or \u201cevery day at 6 pm tidy my demo folder\u201d.")}
    return {"draft": draft, "how": how, "summary": automations.describe(draft),
            "trigger_text": automations.describe_trigger(draft["trigger"]),
            "steps_text": [automations.describe_step(s) for s in draft["steps"]]}


@router.put("/app")
def put_app_settings(payload: Dict[str, Any], x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings")):
    _require_settings_header(x_ark_settings)
    allowed = {"assistant", "watched_folders", "known_apps", "llm", "first_run_complete"}
    unknown = set(payload or {}) - allowed
    if unknown:
        raise _bad_request(ValueError(f"Unknown settings section(s): {sorted(unknown)}"))
    try:
        if "assistant" in payload:
            app_settings.save_assistant_settings(payload["assistant"] or {})
        if "watched_folders" in payload:
            app_settings.save_watched_folders(payload["watched_folders"])
        if "known_apps" in payload:
            app_settings.save_known_apps(payload["known_apps"])
        if "llm" in payload:
            llm = payload["llm"] or {}
            if "groq_key" in llm:  # keys only via /llm-key; never accepted in the settings body
                raise ValueError("Send the Groq key to /api/v1/settings/llm-key.")
            mapping = {"provider": "llm_provider", "ollama_base_url": "ollama_base_url", "ollama_model": "ollama_model"}
            app_settings.save_app_settings({mapping[k]: v for k, v in llm.items() if k in mapping})
        if "first_run_complete" in payload:
            app_settings.save_app_settings({"first_run_complete": bool(payload["first_run_complete"])})
    except ValueError as e:
        raise _bad_request(e)
    return get_app_settings()


@router.post("/llm-key")
def set_llm_key(payload: Dict[str, Any], x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings")):
    """Stores the Groq key in Windows Credential Manager. The response never
    echoes it back."""
    _require_settings_header(x_ark_settings)
    try:
        credentials.set_groq_key(str((payload or {}).get("key", "")))
    except credentials.CredentialError as e:
        raise _bad_request(e)
    return {"groq_key_set": True}


@router.delete("/llm-key")
def delete_llm_key(x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings")):
    _require_settings_header(x_ark_settings)
    credentials.delete_groq_key()
    return {"groq_key_set": credentials.has_groq_key()}


@router.get("/policy")
def get_policy():
    """Read-only: tools, their risk tiers and the default policy decision."""
    return {"editable": False, "tools": app_settings.policy_view()}


@router.get("/wake-events")
def get_wake_events(since: float = 0.0, limit: int = 20):
    """Recent wake-word detections (timestamp + score only) for the wizard's
    wake-word test. Read from logs/assistant.jsonl; no audio exists anywhere."""
    from ark.assistant.config import AssistantConfig
    path = Path(AssistantConfig().log_path)
    events = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-2000:]
    except OSError:
        lines = []
    for raw in lines:
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if entry.get("event") != "wake":
            continue
        try:
            ts = time.mktime(time.strptime(entry["timestamp"][:19], "%Y-%m-%dT%H:%M:%S"))
        except (KeyError, ValueError):
            continue
        if ts >= since:
            events.append({"time": ts, "score": entry.get("score")})
    return {"events": events[-max(1, min(limit, 100)):]}


@router.post("/diagnostics")
def export_diagnostics(payload: Optional[Dict[str, Any]] = None,
                       x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings")):
    _require_settings_header(x_ark_settings)
    from app.diagnostics import build_diagnostics_zip
    include_logs = bool((payload or {}).get("include_logs", False))
    settings = get_app_settings()
    settings.pop("voices", None)
    data = build_diagnostics_zip(include_logs=include_logs, settings=settings)
    name = time.strftime("ark-diagnostics-%Y%m%d-%H%M%S.zip")
    return Response(content=data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post("/clear-data")
def clear_data(payload: Dict[str, Any], x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings")):
    _require_settings_header(x_ark_settings)
    if (payload or {}).get("confirm") != "CLEAR":
        raise _bad_request(ValueError('Send {"confirm": "CLEAR"} to delete all ARK data.'))
    from app.diagnostics import clear_all_data
    return {"cleared": clear_all_data(), "restart_required": True}


def apply_saved_settings_at_startup() -> None:
    """Backend startup: Groq key from Credential Manager into this process
    (unless already set), and the saved provider choice (unless an explicit
    ARK_MODEL_PROVIDER was given). The test suite sets ARK_SKIP_USER_SETTINGS
    so it never reads the developer's real Credential Manager or settings."""
    if os.getenv("ARK_SKIP_USER_SETTINGS", "").strip() == "1":
        return
    credentials.load_into_env()
    if not os.getenv("ARK_MODEL_PROVIDER"):
        app_settings.apply_app_settings_to_env()


# ═══ S1: Permissions page, grants, approvals from the window ═══════════
# (docs/proposal_system_control.md sections 2.5 and 3.2)
#
# Every write here needs, on top of the router's loopback + token check:
#   * X-ARK-Settings: 1 (forces a CORS preflight), and
#   * an Origin header naming the ARK console (the Electron window or the
#     dev web UI). Browsers set Origin themselves and pages can't forge it;
#     ARK's Python code (assistant, voice, tools) never sends one.
# Policy writes also need a one-time confirm token issued when the window's
# confirmation dialog opens (60 s, single use, bound to the exact change),
# and loosening changes, grants and approvals are refused while ARK is
# acting on the screen (floor rule F8).

_HOST = None
CONFIRM_TTL_SECONDS = 60.0
_confirm_tokens: Dict[str, Dict[str, Any]] = {}
_confirm_lock = threading.Lock()


def attach_host(host) -> None:
    """api/main.py hands over the agent host so the window's approve endpoint
    can resolve approvals. Nothing else in this module touches the host."""
    global _HOST
    _HOST = host
    start_research_index_if_allowed()


def _allowed_origins() -> List[str]:
    """The backend's CORS origins. Read from api.main only if it's already
    loaded -- importing it here would start a second agent host and re-attach
    it to this router (R1 bug fix) -- else computed the same way main does."""
    import sys
    main = sys.modules.get("api.main")
    if main is not None and hasattr(main, "ALLOWED_ORIGINS"):
        return list(main.ALLOWED_ORIGINS)
    extra = [o.strip() for o in os.getenv("ARK_CORS_ALLOWED_ORIGINS", "").split(",") if o.strip()]
    return ["http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:3000", "http://127.0.0.1:3000"] + extra


def _require_window(x_ark_settings: Optional[str], origin: Optional[str]) -> None:
    _require_settings_header(x_ark_settings)
    if not origin or origin not in _allowed_origins():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Only ARK's own settings window can do this.")


def _require_no_input_lock() -> None:
    from app import input_lock
    if input_lock.active():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=input_lock.MESSAGE)


def _default_decisions() -> Dict[str, str]:
    from app.permission_engine import PermissionPolicy
    p = PermissionPolicy.default()
    out = {c: "ask" for c in p.approval_required_capabilities}
    out.update({c: "allow" for c in p.allowed_capabilities})
    out.update({c: "deny" for c in p.denied_capabilities})
    return out


def _permissions_view() -> Dict[str, Any]:
    from app import grants, policy_floor, user_policy
    policy = user_policy.current()
    defaults = _default_decisions()
    tools_by_cap: Dict[str, List[Dict[str, str]]] = {}
    try:
        from app.system_settings import EXPERIMENTAL_TOOLS
    except Exception:
        EXPERIMENTAL_TOOLS = frozenset({"set_focus_assist", "set_power_mode"})
    try:
        for row in app_settings.policy_view():
            tools_by_cap.setdefault(row["capability"], []).append(
                {"tool": row["tool"], "risk": row["risk"], "experimental": row["tool"] in EXPERIMENTAL_TOOLS})
    except Exception:
        pass
    rows = []
    for cap, info in user_policy.CATALOGUE.items():
        lock = "F2" if policy_floor.is_always_denied(cap) else "F1" if policy_floor.requires_click(cap) else None
        rows.append({
            **info,
            "default": defaults.get(cap, "ask"),
            "preset": user_policy.PRESETS[policy.profile].get(cap),
            "user": policy.user_entries.get(cap),
            "effective": policy.entries.get(cap),
            "locked": lock,
            "lock_reason": policy_floor.RULES[lock] if lock else None,
            "tools": sorted(tools_by_cap.get(cap, []), key=lambda t: t["tool"]),
        })
    return {
        "profile": policy.profile,
        "profiles": [{"id": p, "label": user_policy.PROFILE_LABELS[p]} for p in user_policy.PROFILES],
        "capabilities": rows,
        "status": policy.status,
        "rejected": policy.rejected,
        "updated_at": policy.updated_at,
        "floor": [{"rule": k, "text": v} for k, v in policy_floor.RULES.items()],
        "grants": [g.to_dict() for g in grants.store().active()],
        "grant_minutes": list(grants.DURATIONS_MINUTES) + [grants.UNTIL_QUIT],
    }


@router.get("/permissions")
def get_permissions():
    return _permissions_view()


@router.get("/permissions/status")
def get_permissions_status():
    """For the tray: was the policy file changed outside Settings?"""
    from app import user_policy
    return user_policy.status()


def _proposed(payload: Dict[str, Any]):
    from app import user_policy
    profile = (payload or {}).get("profile")
    capabilities = (payload or {}).get("capabilities") or {}
    profile_ok, accepted, problems = user_policy.validate_policy(profile, capabilities)
    if problems:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={"problems": problems})
    return user_policy.UserPolicy(profile_ok, accepted)


def _body_hash(policy) -> str:
    return hashlib.sha256(json.dumps(policy.body(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@router.post("/permissions/confirm")
def confirm_permissions(payload: Dict[str, Any],
                        x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
                        origin: Optional[str] = Header(None)):
    """Step 1 of a policy change: the window's confirmation dialog asks for
    a summary and a one-time token bound to exactly this change."""
    _require_window(x_ark_settings, origin)
    from app import user_policy
    new = _proposed(payload)
    changes, loosening = user_policy.diff(user_policy.current(), new)
    token = secrets.token_urlsafe(24)
    now = time.monotonic()
    with _confirm_lock:
        for t in [t for t, v in _confirm_tokens.items() if v["expires"] <= now]:
            del _confirm_tokens[t]
        _confirm_tokens[token] = {"hash": _body_hash(new), "expires": now + CONFIRM_TTL_SECONDS,
                                  "loosening": loosening}
    return {"confirm_token": token, "changes": changes, "loosening": loosening,
            "expires_in": int(CONFIRM_TTL_SECONDS)}


@router.put("/permissions")
def put_permissions(payload: Dict[str, Any],
                    x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
                    origin: Optional[str] = Header(None)):
    """Step 2: save, with the token from step 1."""
    _require_window(x_ark_settings, origin)
    from app import user_policy
    from app.activity_log import log_policy_event
    token = (payload or {}).get("confirm_token")
    new = _proposed(payload)
    with _confirm_lock:
        entry = _confirm_tokens.pop(token, None) if isinstance(token, str) else None
    if entry is None or entry["expires"] <= time.monotonic():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Confirm the change in the Settings window first (the confirmation expired or was already used).")
    if entry["hash"] != _body_hash(new):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="The change doesn't match what was confirmed.")
    changes, loosening = user_policy.diff(user_policy.current(), new)
    if loosening:
        _require_no_input_lock()
    try:
        saved = user_policy.save_user_policy(new.profile, new.user_entries)
    except user_policy.PolicyValidationError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={"problems": e.problems})
    try:
        log_policy_event(event="policy_changed", profile=saved.profile,
                         capabilities=[c["capability"] for c in changes], approval_channel="click")
    except Exception:
        pass
    return _permissions_view()


@router.post("/permissions/grants")
def create_grant(payload: Dict[str, Any],
                 x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
                 origin: Optional[str] = Header(None)):
    _require_window(x_ark_settings, origin)
    _require_no_input_lock()
    from app import grants, user_policy
    from app.activity_log import log_policy_event
    payload = payload or {}
    cap = payload.get("capability")
    if cap not in user_policy.CATALOGUE or not user_policy.CATALOGUE[cap]["scope_kind"]:
        raise _bad_request(ValueError("That permission can't be granted for a limited time."))
    kind = user_policy.CATALOGUE[cap]["scope_kind"]
    problems: List[str] = []
    values = user_policy._validate_scope_values(kind, payload.get("values"), problems, cap)
    if problems:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={"problems": problems})
    try:
        grant = grants.store().create(cap, kind, values, int(payload.get("minutes", -1)))
    except (grants.GrantError, TypeError, ValueError) as e:
        raise _bad_request(e)
    try:
        log_policy_event(event="grant_created", profile=user_policy.current().profile,
                         capabilities=[cap], approval_channel="click")
    except Exception:
        pass
    return grant.to_dict()


@router.delete("/permissions/grants/{grant_id}")
def revoke_grant(grant_id: str, x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings")):
    _require_settings_header(x_ark_settings)
    from app import grants, user_policy
    from app.activity_log import log_policy_event
    if not grants.store().revoke(grant_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such temporary permission.")
    try:
        log_policy_event(event="grant_revoked", profile=user_policy.current().profile, capabilities=[],
                         approval_channel="click")
    except Exception:
        pass
    return {"revoked": grant_id}


@router.post("/approvals/{approval_id}/approve")
def approve_from_window(approval_id: str, payload: Optional[Dict[str, Any]] = None,
                        x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
                        origin: Optional[str] = Header(None)):
    """A click on Approve in ARK's own window (the "Waiting for your approval"
    panel). Recorded as channel "click"."""
    _require_window(x_ark_settings, origin)
    _require_no_input_lock()
    if _HOST is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="ARK isn't ready yet.")
    from app.agent_communication import perform_approval
    reason = str((payload or {}).get("reason") or "approved in the ARK window")[:200]
    return perform_approval(_HOST, approval_id, reason, "click")


@router.post("/approvals/{approval_id}/approve-selection")
def approve_selection_from_window(approval_id: str, payload: Dict[str, Any],
                                  x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
                                  origin: Optional[str] = Header(None)):
    """B1: a click on "Approve k of N" in ARK's own window, with some plan
    steps unticked. Recorded as channel "click"."""
    _require_window(x_ark_settings, origin)
    _require_no_input_lock()
    if _HOST is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="ARK isn't ready yet.")
    from app.agent_communication import perform_selection
    body = payload or {}
    selected, digest = body.get("selected"), body.get("digest")
    if not isinstance(selected, list) or not isinstance(digest, str):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="selected (a list) and digest are needed.")
    return perform_selection(_HOST, approval_id, selected, digest, "click")


@router.post("/approvals/{approval_id}/another-way")
def another_way_from_window(approval_id: str,
                            x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
                            origin: Optional[str] = Header(None)):
    """B4: a click on "Show me another way" (or "show it") in ARK's own window."""
    _require_window(x_ark_settings, origin)
    _require_no_input_lock()
    if _HOST is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="ARK isn't ready yet.")
    from app.agent_communication import perform_branch_request
    return perform_branch_request(_HOST, approval_id, "click")


@router.post("/approvals/{approval_id}/choose-branch")
def choose_branch_from_window(approval_id: str, payload: Dict[str, Any],
                              x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
                              origin: Optional[str] = Header(None)):
    """B4: a click on "Choose" under one branch in ARK's own window."""
    _require_window(x_ark_settings, origin)
    _require_no_input_lock()
    if _HOST is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="ARK isn't ready yet.")
    from app.agent_communication import perform_branch_choice
    body = payload or {}
    label, digest, selected = body.get("branch"), body.get("digest"), body.get("selected")
    if selected is not None and not isinstance(selected, list):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="selected must be a list.")
    return perform_branch_choice(_HOST, approval_id, label, digest, "click", selected=selected)


@router.get("/activity/integrity")
def activity_integrity():
    from app.activity_log import verify_chain
    return verify_chain()


# ═══ R1: Ledger ("Activity" page) ══════════════════════════════════════
# Reads are loopback-only (the router's guard); anything that changes state
# also needs the X-ARK-Settings header and the window's Origin. Paths and
# values come from the protected local undo journal; the audit log itself
# holds none.

def _as_time(value: Optional[str]) -> Optional[float]:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        raise _bad_request(ValueError("since/until must be unix timestamps."))


@router.get("/ledger")
def get_ledger(since: Optional[str] = None, until: Optional[str] = None, task_id: Optional[str] = None,
               origin: Optional[str] = None, limit: int = 200):
    from app import ledger
    if origin is not None and origin not in ledger.ORIGINS and not str(origin).startswith("routine:"):
        raise _bad_request(ValueError("Unknown origin."))
    return {"rows": ledger.timeline(_as_time(since), _as_time(until), task_id or None, origin or None, limit),
            **ledger.status()}


@router.put("/ledger/retention")
def put_ledger_retention(payload: Dict[str, Any],
                         x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
                         origin: Optional[str] = Header(None)):
    _require_window(x_ark_settings, origin)
    from app import ledger, undo_journal
    try:
        app_settings.set_undo_retention_days((payload or {}).get("days"))
    except app_settings.SettingsError as e:
        raise _bad_request(e)
    undo_journal.migrate()
    return ledger.status()


@router.post("/ledger/{undo_id}/undo")
def undo_from_ledger(undo_id: str, x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
                     origin: Optional[str] = Header(None)):
    """The Undo button on one ledger row: starts the normal undo_action flow
    for that action (a task with origin "window"). undo_action only looks
    up the inverse; the inverse then runs through the Execution Boundary
    with its full permission check, and asks for approval (click) when it
    needs one."""
    _require_window(x_ark_settings, origin)
    import re as _re
    if not _re.fullmatch(r"undo_[0-9a-f]{8,32}", undo_id or ""):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such action.")
    from app import undo_journal
    if undo_journal.get(undo_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="That action is too old to undo.")
    if _HOST is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="ARK isn't ready yet.")
    task = _HOST.submit_task(f"undo {undo_id}", context={"origin": "window"})
    return task.to_dict() if hasattr(task, "to_dict") else {"task_id": getattr(task, "task_id", None)}


@router.post("/rewind")
def start_rewind(payload: Dict[str, Any], x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
                 origin: Optional[str] = Header(None)):
    """R2: "Rewind to here" / "Undo this request" / "Redo this rewind" in the
    Activity page. Starts the same flow as the voice phrases: a plan built in
    code, then a run_rewind card that only a click confirms."""
    _require_window(x_ark_settings, origin)
    import re as _re
    if _HOST is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="ARK isn't ready yet.")
    p = payload or {}
    scope = p.get("scope")
    context: Dict[str, Any] = {"origin": "window"}
    if scope == "since" and isinstance(p.get("since"), (int, float)) and not isinstance(p.get("since"), bool):
        goal = f"undo everything since @{int(p['since'])}"
    elif scope == "request" and _re.fullmatch(r"task_[0-9a-z_]{1,60}", str(p.get("task_id") or "")):
        goal = f"undo what you did in request {p['task_id']}"
    elif scope == "conversation" and isinstance(p.get("conversation_id"), str) and p["conversation_id"].strip():
        goal = "undo everything in this conversation"
        context["conversation_id"] = p["conversation_id"].strip()[:80]
    elif scope == "redo" and _re.fullmatch(r"rwd_[0-9a-f]{6,32}", str(p.get("rewind_id") or "")):
        goal = f"redo the rewind {p['rewind_id']}"
    else:
        raise _bad_request(ValueError("Say what to rewind: since a time, a request, a conversation, or redo a rewind."))
    task = _HOST.submit_task(goal, context=context)
    return task.to_dict() if hasattr(task, "to_dict") else {"task_id": getattr(task, "task_id", None)}


# ═══ Laptop research: private items, the folder review, the index ═════════
# Reads are open to the window like every GET here; every write needs the
# window (X-ARK-Settings + the console's Origin). No tool or model output can
# reach these routes. Private items are applied to the index at once.

_review_lock = threading.Lock()
_review: Dict[str, Any] = {"state": "idle"}


def _host_busy() -> bool:
    host = _HOST
    if host is None:
        return False
    try:
        return any(str(getattr(t.status, "value", t.status)) in ("running", "pending") for t in host.list_tasks())
    except Exception:
        return False


def _index_service():
    from app import laptop_index
    return laptop_index.service(busy=_host_busy)


def start_research_index_if_allowed() -> bool:
    """Backend startup: carry on indexing (resumable) when the opt-in is on and
    the folder review was confirmed. Never in the test suite."""
    if os.getenv("ARK_SKIP_USER_SETTINGS", "").strip() == "1":
        return False
    try:
        return _index_service().start()
    except Exception as e:
        print(f"[research] index not started: {type(e).__name__}")
        return False


@router.get("/research")
def get_research_settings():
    from app import laptop_index, private_items
    rs = private_items.load_research_settings()
    with _review_lock:
        review = dict(_review)
    return {"full_disk": laptop_index.full_disk_enabled(), "private": rs["private"],
            "reviewed": rs["reviewed"], "reviewed_at": rs["reviewed_at"],
            "index": _index_service().status(), "review": review}


@router.post("/research/review")
def start_folder_review(x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
                        origin: Optional[str] = Header(None)):
    """Lists folders with document counts (names only; nothing is opened or stored)."""
    _require_window(x_ark_settings, origin)
    from app import laptop_index
    if not laptop_index.full_disk_enabled():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="Laptop research needs the full-disk opt-in (demo_start switches it on).")
    with _review_lock:
        if _review.get("state") == "scanning":
            return dict(_review)
        _review.clear()
        _review.update({"state": "scanning", "started": time.time()})

    def work():
        try:
            result = laptop_index.review_folders()
            with _review_lock:
                _review.update(result, state="ready")
        except Exception as e:
            with _review_lock:
                _review.update(state="error", error=type(e).__name__)
    threading.Thread(target=work, name="ark-folder-review", daemon=True).start()
    with _review_lock:
        return dict(_review)


@router.put("/research/private")
def put_research_private(payload: Dict[str, Any], x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
                         origin: Optional[str] = Header(None)):
    _require_window(x_ark_settings, origin)
    try:
        items = app_settings.set_research_private((payload or {}).get("items"))
    except app_settings.SettingsError as e:
        raise _bad_request(e)
    removed = _apply_private_now()
    return {"private": items, "removed_from_index": removed}


def _apply_private_now() -> int:
    from app import private_items, research_index_paths
    if not os.path.isfile(research_index_paths.db_path()):
        return 0
    return _index_service().index().remove_private(private_items.current())


@router.post("/research/review/confirm")
def confirm_folder_review(payload: Dict[str, Any], x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
                          origin: Optional[str] = Header(None)):
    """The user's confirmation after reviewing the list: saves the private items,
    marks the review done, then (and only then) content indexing may start."""
    _require_window(x_ark_settings, origin)
    try:
        items = app_settings.set_research_private((payload or {}).get("items"))
    except app_settings.SettingsError as e:
        raise _bad_request(e)
    review = app_settings.set_research_reviewed(True)
    _apply_private_now()
    started = _index_service().start()
    return {"private": items, **review, "indexing": started}


@router.post("/research/index")
def control_research_index(payload: Dict[str, Any], x_ark_settings: Optional[str] = Header(None, alias="X-ARK-Settings"),
                           origin: Optional[str] = Header(None)):
    _require_window(x_ark_settings, origin)
    action = (payload or {}).get("action")
    svc = _index_service()
    if action == "pause":
        svc.user_paused = True
    elif action == "resume":
        svc.user_paused = False
        svc.start()
    elif action == "delete":
        if (payload or {}).get("confirm") != "DELETE":
            raise _bad_request(ValueError('Send {"action": "delete", "confirm": "DELETE"}.'))
        return {"deleted": svc.delete_index()}
    else:
        raise _bad_request(ValueError("action is pause, resume or delete."))
    return svc.status()
