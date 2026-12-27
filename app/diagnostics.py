"""
"Export diagnostics" and "Clear all data" for the Settings window (P2).

Diagnostics (a .zip) always contain:
  doctor.json    the startup checks (ark doctor)
  versions.json  ARK / Python / Windows / key package versions
  settings.json  non-secret settings (watched folders as redacted paths)
  startup.txt    [startup] stage timings
  turns.jsonl    voice-turn metadata with the transcript and error text REMOVED
  errors.txt     ERROR lines from the logs, redacted
and never contain: transcripts, API keys or tokens, document or file
contents. Ticking "include full logs" adds the log files themselves --
still redacted (secrets, the request text ARK logs, emails, your user name
in paths) -- because logs can mention file names and what you asked.

redact() is applied to every text that goes in. Read by nothing in the
agent/tool path; only the loopback Settings API calls this.
"""

import io
import json
import os
import platform
import re
import shutil
import sys
import time
import zipfile
from pathlib import Path
from typing import Dict, List, Optional

LOGS_DIR = Path("logs")
DATA_DIRS = (Path("vector_store"), Path("data"), Path("uploads"))
MAX_TURNS = 300

_SECRET_PATTERNS = [
    re.compile(r"gsk_[A-Za-z0-9]{10,}"),                                   # Groq
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),                                  # OpenAI-style
    re.compile(r"ya29\.[A-Za-z0-9._-]{10,}"),                              # Google access token
    re.compile(r"1//[A-Za-z0-9_-]{20,}"),                                  # Google refresh token
    re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}"),  # JWT
    re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)\b(api[_-]?key|token|secret|password|passwd|authorization)(\"?\s*[:=]\s*\"?)[^\s\"',}]{4,}"),
]
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Where ARK's own logs echo what the user asked (agent goals, transcripts).
_REQUEST_TEXT = [
    re.compile(r"(?i)(goal\s*[=:]\s*)(['\"]).*?\2"),
    re.compile(r"(?i)(for goal:\s*).*$", re.MULTILINE),
    re.compile(r"(?i)(\"(?:transcript|goal|message|text|final_answer)\"\s*:\s*)\"(?:[^\"\\]|\\.)*\""),
    re.compile(r"(?i)(TRANSCRIPT:\s*).*$", re.MULTILINE),
]


def redact(text: str, extra_secrets: Optional[List[str]] = None) -> str:
    if not text:
        return text
    for secret in extra_secrets or []:
        if secret and len(secret) >= 8:
            text = text.replace(secret, "[REDACTED]")
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(lambda m: (m.group(1) + (m.group(2) if m.lastindex and m.lastindex >= 2 else " ")
                                      if m.lastindex else "") + "[REDACTED]", text)
    for pattern in _REQUEST_TEXT:
        text = pattern.sub(lambda m: m.group(1) + ('"[request text removed]"' if '"' in m.group(0)[len(m.group(1)):][:1]
                                                    else "[request text removed]"), text)
    text = _EMAIL.sub("[email]", text)
    home = str(Path.home())
    if home and len(home) > 3:
        text = text.replace(home, "%USERPROFILE%").replace(home.replace("\\", "/"), "%USERPROFILE%")
    return text


def _known_secrets() -> List[str]:
    secrets = [os.getenv("GROQ_API_KEY", ""), os.getenv("ARK_AGENT_TOKEN", ""), os.getenv("JINA_API_KEY", "")]
    try:
        from app.credentials import get_groq_key
        secrets.append(get_groq_key() or "")
    except Exception:
        pass
    return [s for s in secrets if s]


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _turns_without_transcripts(path: Path) -> str:
    lines = []
    for raw in _read(path).splitlines()[-MAX_TURNS:]:
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        entry.pop("transcript", None)
        if entry.get("error"):
            entry["error"] = str(entry["error"]).split(":")[0]  # keep the error type only
        lines.append(json.dumps(entry))
    return "\n".join(lines)


def _versions() -> Dict[str, str]:
    from importlib import metadata
    out = {"python": sys.version.split()[0], "platform": platform.platform()}
    try:
        from ark.install_layout import install_info
        out["ark"] = install_info().get("version", "dev")
    except Exception:
        out["ark"] = "dev"
    for pkg in ("fastapi", "faster-whisper", "openwakeword", "sentence-transformers", "torch", "langchain-core",
                "winrt-runtime", "pystray"):
        try:
            out[pkg] = metadata.version(pkg)
        except metadata.PackageNotFoundError:
            out[pkg] = "not installed"
    return out


def build_diagnostics_zip(include_logs: bool = False, checks=None, settings: Optional[dict] = None) -> bytes:
    secrets = _known_secrets()

    def clean(text: str) -> str:
        return redact(text, secrets)

    if checks is None:
        try:
            from ark.doctor import run_checks
            checks = [vars(r) for r in run_checks()]
        except Exception as e:
            checks = [{"name": "doctor", "status": "fail", "detail": f"could not run: {type(e).__name__}"}]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("README.txt", "ARK diagnostics. Contains no transcripts, no keys and no document contents"
                   + (". Full logs included at the user's request (redacted)." if include_logs else "."))
        z.writestr("doctor.json", clean(json.dumps(checks, indent=1)))
        z.writestr("versions.json", json.dumps(_versions(), indent=1))
        z.writestr("settings.json", clean(json.dumps(settings or {}, indent=1)))
        ark_log, backend_log = _read(LOGS_DIR / "ark.log"), _read(LOGS_DIR / "backend.log")
        z.writestr("startup.txt", clean("\n".join(l for l in ark_log.splitlines() if "[startup]" in l)))
        z.writestr("errors.txt", clean("\n".join(l for l in (ark_log + "\n" + backend_log).splitlines()
                                                 if "ERROR" in l or "Traceback" in l)[-200_000:]))
        z.writestr("turns.jsonl", clean(_turns_without_transcripts(LOGS_DIR / "assistant.jsonl")))
        if include_logs:
            z.writestr("logs/ark.log", clean(ark_log))
            z.writestr("logs/backend.log", clean(backend_log))
    return buf.getvalue()


def clear_all_data(keep_runtime_files: bool = True) -> List[str]:
    """Deletes the user's ARK data: settings, assistant settings, indexes,
    notes, reminders, activity log, uploads, logs, watched-folder and
    known-app lists (reset), opt-in flags, and saved credentials (Groq key,
    Google token). App files and downloaded models stay. Returns what was
    cleared. The running ARK's own runtime files (lock, backend.json) are
    kept so it can shut down cleanly; restart ARK afterwards."""
    cleared = []
    ark_dir = Path.home() / ".ark"
    keep = {"assistant.lock", "backend.json"} if keep_runtime_files else set()
    if ark_dir.exists():
        for item in ark_dir.iterdir():
            if item.name in keep:
                continue
            shutil.rmtree(item, ignore_errors=True) if item.is_dir() else item.unlink(missing_ok=True)
            cleared.append(f"~/.ark/{item.name}")
    for d in DATA_DIRS:
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
            cleared.append(str(d))
    if LOGS_DIR.exists():
        for f in LOGS_DIR.iterdir():
            try:
                f.unlink()
            except OSError:
                try:  # open by the running launcher: empty it instead
                    with open(f, "w", encoding="utf-8"):
                        pass
                except OSError:
                    continue
            cleared.append(f"logs/{f.name}")
    for path, empty in ((Path("config/watched_dirs.json"), {"watched_directories": [], "watched_audio_directories": []}),
                        (Path("config/local_settings.json"), None)):
        if path.exists():
            if empty is None:
                path.unlink()
            else:
                path.write_text(json.dumps(empty, indent=2), encoding="utf-8")
            cleared.append(str(path))
    try:
        from app.credentials import delete_groq_key
        delete_groq_key()
        cleared.append("Groq key (Credential Manager)")
    except Exception:
        pass
    try:
        # ~/.ark/policy.json went with ~/.ark above; drop its signing key and
        # any temporary permissions too (next start: Balanced defaults).
        from app import grants, user_policy
        user_policy.delete_key()
        grants.store().revoke_all()
        user_policy._set_current(user_policy.UserPolicy(user_policy.DEFAULT_PROFILE))
        cleared.append("Permission settings and their signing key (Credential Manager)")
    except Exception:
        pass
    try:
        from app import google_oauth
        if google_oauth.is_connected():
            google_oauth.disconnect()
            cleared.append("Google connection (Credential Manager)")
    except Exception:
        pass
    return cleared
