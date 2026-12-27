"""
Startup checks (`ark doctor`, and the tray tooltip at launch):

  mic            a default input device exists
  speech model   the faster-whisper model is in the local cache
                 (or Groq STT is configured with a key)
  wake word      the wake-word model loads
  backend        GET /health answers (only when a backend URL is known)
  language model GROQ_API_KEY is set (in the environment or .env), or
                 ARK_MODEL_PROVIDER=ollama and Ollama answers

Each check returns a CheckResult with status ok / warn / fail, a short
detail and, when not ok, how to fix it. Secrets are only ever tested for
presence -- a key's value is never read into a message or log.
Every probe is injectable so the tests need no mic, model or network.
"""

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

OK, WARN, FAIL = "ok", "warn", "fail"
REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class CheckResult:
    name: str
    status: str
    detail: str
    fix: str = ""


# ── probes (real implementations; tests pass fakes) ────────────────────
def _probe_mic() -> Optional[str]:
    import sounddevice as sd
    device = sd.query_devices(kind="input")
    return device.get("name") if device else None


def _probe_whisper_cached(model: str) -> bool:
    if os.path.isdir(model):  # installed app: a local folder from the first-run download
        return os.path.exists(os.path.join(model, "model.bin"))
    from faster_whisper.utils import download_model
    try:
        download_model(model, local_files_only=True)
        return True
    except Exception:
        return False


def _probe_wake(model: str) -> Optional[str]:
    from ark.assistant.wake import WakeWordDetector
    d = WakeWordDetector(model)
    return None if d.load() else (d.error or "unknown error")


def _probe_http(url: str) -> bool:
    import requests
    try:
        return requests.get(url, timeout=3).ok
    except requests.RequestException:
        return False


def _env_setting(name: str, dotenv_path: Path = REPO_ROOT / ".env") -> Optional[str]:
    """The setting's value from the environment or .env, for presence and
    provider-name checks only. Callers never put it in a message."""
    value = os.getenv(name)
    if value:
        return value
    try:
        from dotenv import dotenv_values
        return (dotenv_values(dotenv_path) or {}).get(name) or None
    except Exception:
        return None


# ── checks ─────────────────────────────────────────────────────────────
def check_mic(probe: Callable[[], Optional[str]] = _probe_mic) -> CheckResult:
    try:
        name = probe()
    except Exception as e:
        return CheckResult("mic", FAIL, f"no microphone found ({type(e).__name__})",
                           "Plug in a microphone or enable it in Windows Settings > Privacy > Microphone.")
    if not name:
        return CheckResult("mic", FAIL, "no microphone found",
                           "Plug in a microphone or enable it in Windows Settings > Privacy > Microphone.")
    return CheckResult("mic", OK, name)


def check_speech_model(stt_provider: str, stt_model: str, cached: Callable[[str], bool] = _probe_whisper_cached,
                       env: Callable[[str], Optional[str]] = _env_setting) -> CheckResult:
    if stt_provider == "groq":
        if env("GROQ_API_KEY"):
            return CheckResult("speech model", OK, "Groq speech-to-text (key present)")
        return CheckResult("speech model", FAIL, "ARK_STT_PROVIDER=groq but no GROQ_API_KEY",
                           "Add GROQ_API_KEY to .env, or set ARK_STT_PROVIDER=local.")
    if cached(stt_model):
        return CheckResult("speech model", OK, f"faster-whisper '{stt_model}' cached")
    return CheckResult("speech model", WARN, f"faster-whisper '{stt_model}' not downloaded yet",
                       "It downloads once on first start (about 150 MB for base.en); stay online for that.")


def check_wake_word(model: str, probe: Callable[[str], Optional[str]] = _probe_wake) -> CheckResult:
    try:
        error = probe(model)
    except Exception as e:
        error = f"{type(e).__name__}: {e}"
    if error:
        return CheckResult("wake word", WARN, f"'{model}' didn't load - hotkey only",
                           "Run 'python -m app.voice_setup' once, or fix ARK_WAKEWORD_MODEL. The hotkey still works.")
    return CheckResult("wake word", OK, f"'{model}' loaded")


def check_backend(backend_url: Optional[str], probe: Callable[[str], bool] = _probe_http) -> CheckResult:
    if not backend_url:
        return CheckResult("backend", WARN, "not running (the ARK launcher starts it)",
                           "Start ARK with 'ark' (or python -m ark).")
    if probe(f"{backend_url}/health"):
        return CheckResult("backend", OK, f"healthy at {backend_url}")
    return CheckResult("backend", FAIL, f"not answering at {backend_url}", "See logs\\backend.log.")


def check_llm(env: Callable[[str], Optional[str]] = _env_setting,
              probe: Callable[[str], bool] = _probe_http) -> CheckResult:
    provider = (env("ARK_MODEL_PROVIDER") or "groq").strip().lower()
    if provider == "ollama":
        base = (env("ARK_OLLAMA_BASE_URL") or "http://localhost:11434").rstrip("/")
        if probe(f"{base}/api/tags"):
            return CheckResult("language model", OK, "local mode (Ollama running)")
        return CheckResult("language model", FAIL, "local mode, but Ollama isn't answering",
                           "Start Ollama ('ollama serve'), or set ARK_MODEL_PROVIDER=groq with a GROQ_API_KEY.")
    if env("GROQ_API_KEY"):
        return CheckResult("language model", OK, "Groq key present")
    return CheckResult("language model", FAIL, "no GROQ_API_KEY and not in local mode",
                       "Add GROQ_API_KEY to .env, or install Ollama and set ARK_MODEL_PROVIDER=ollama.")


def run_checks(backend_url: Optional[str] = None, cfg=None, probes: Optional[Dict[str, Callable]] = None) -> List[CheckResult]:
    probes = probes or {}
    if cfg is None:
        from ark.assistant.config import load_config
        try:
            cfg = load_config()
        except ValueError:
            from ark.assistant.config import AssistantConfig
            cfg = AssistantConfig()
    return [
        check_mic(probes.get("mic", _probe_mic)),
        check_speech_model(cfg.stt_provider, cfg.stt_model, probes.get("whisper", _probe_whisper_cached),
                           probes.get("env", _env_setting)),
        check_wake_word(cfg.wakeword_model, probes.get("wake", _probe_wake)),
        check_backend(backend_url, probes.get("http", _probe_http)),
        check_llm(probes.get("env", _env_setting), probes.get("http", _probe_http)),
    ]


def summarize(results: List[CheckResult]) -> str:
    """One line for the tray tooltip."""
    problems = [r for r in results if r.status != OK]
    if not problems:
        return "all checks OK"
    worst = [r.name for r in problems if r.status == FAIL] or [r.name for r in problems]
    label = "problem" if any(r.status == FAIL for r in problems) else "warning"
    return f"{label}: {', '.join(worst)} (run ark doctor)"


def format_report(results: List[CheckResult]) -> str:
    tags = {OK: "[ OK ]", WARN: "[WARN]", FAIL: "[FAIL]"}
    lines = []
    for r in results:
        lines.append(f"{tags[r.status]} {r.name:<15} {r.detail}")
        if r.fix and r.status != OK:
            lines.append(f"       {'':<15} fix: {r.fix}")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    argv = argv or []
    backend_url = None
    if "--backend" in argv:
        i = argv.index("--backend")
        backend_url = argv[i + 1] if i + 1 < len(argv) else None
    results = run_checks(backend_url=backend_url)
    print("ARK doctor\n")
    print(format_report(results))
    print(f"\n{summarize(results)}")
    return 1 if any(r.status == FAIL for r in results) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
