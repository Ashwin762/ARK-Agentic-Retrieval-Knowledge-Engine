"""Starts ARK for the review demo and prints a green/red preflight.

    python scripts/demo_start.py              # backend + window, then preflight; Ctrl+C stops both
    python scripts/demo_start.py --check      # preflight only (starts nothing)
    python scripts/demo_start.py --no-window  # backend only
    python scripts/demo_start.py --intro      # show ARK's intro when the window opens

Flags: the demo needs file moves (organise), window layout and volume /
brightness (setups), and Research with ARK reads documents on the laptop
(read-only, one approval per task). demo_start turns on exactly those ARK_ALLOW_* flags, in
the environment of the processes it starts and nowhere else. It never
writes .env, the user's settings or any default, and it removes every other
ARK_ALLOW_* from the children's environment.

State: the demo's undo journal, activity log and settings live in
C:\\ARK-shots\\demo-state (fresh at every start), so a demo never mixes with
the real history. Pass --real-state to use the normal files instead.

Preflight: API up, model key present (never printed), internet, microphone,
demo folder ready (scripts/demo_reset.py), free ports.
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

import demo_reset  # noqa: E402

# Research with ARK needs the full-disk read opt-in (read-only; every research task and every
# full-disk read still needs its own approval click). Only in the demo's own processes.
DEMO_FLAGS = ("ARK_ALLOW_FILE_OPS", "ARK_ALLOW_WINDOW_CONTROL", "ARK_ALLOW_SYSTEM_SETTINGS",
              "ARK_ALLOW_FULL_DISK_ACCESS")
BACKEND_PORT = 8765
WINDOW_PORT = 5180                     # electron/staticServer.js
STATE_DIR = r"C:\ARK-shots\demo-state"
STATE_FILES = {"ARK_UNDO_JOURNAL": "undo_journal.json", "ARK_ACTIVITY_LOG_PATH": "activity_log.json",
               "ARK_SETTINGS_FILE": "settings.json", "ARK_BACKEND_FILE": "backend.json"}
MODEL_HOST = ("api.groq.com", 443)


@dataclass
class Check:
    name: str
    ok: Optional[bool]          # None: not checked (shown grey, not counted)
    detail: str


# ── environment ──────────────────────────────────────────────────────────
def demo_env(base: Optional[Dict[str, str]] = None, *, state_dir: Optional[str] = STATE_DIR) -> Dict[str, str]:
    """The children's environment: the base, minus every ARK_ALLOW_*, plus the demo's flags."""
    env = {k: v for k, v in dict(os.environ if base is None else base).items() if not k.startswith("ARK_ALLOW_")}
    for flag in DEMO_FLAGS:
        env[flag] = "1"
    # The demo never shows the knowledge graph (an optional query-expansion aid, not part of
    # the evidence check); skipping it saves two model calls per uploaded document.
    env.setdefault("ARK_SKIP_KNOWLEDGE_GRAPH", "1")
    if state_dir:
        for var, name in STATE_FILES.items():
            env[var] = os.path.join(state_dir, name)
    else:
        env.pop("ARK_BACKEND_FILE", None)
    from ark.launcher import backend_env
    env = backend_env(env)               # the window's origin in ARK_CORS_ALLOWED_ORIGINS
    env.pop("ELECTRON_RUN_AS_NODE", None)
    return env


def fresh_state(state_dir: str = STATE_DIR) -> None:
    """A fresh undo journal and activity log for each demo (only those names, only in
    the state folder). The demo's settings are kept -- the setups made in Settings
    live there -- and start with the first-run wizard done."""
    os.makedirs(state_dir, exist_ok=True)
    for var, name in STATE_FILES.items():
        p = os.path.join(state_dir, name)
        if var != "ARK_SETTINGS_FILE" and os.path.isfile(p):
            os.unlink(p)
    settings = os.path.join(state_dir, STATE_FILES["ARK_SETTINGS_FILE"])
    if not os.path.isfile(settings):
        Path(settings).write_text(json.dumps({"first_run_complete": True}, indent=2), encoding="utf-8")


# ── probes (tests pass fakes) ────────────────────────────────────────────
def port_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def reachable(host_port=MODEL_HOST, timeout: float = 3.0) -> bool:
    """A TCP handshake only: no request, no model call, nothing billed."""
    try:
        with socket.create_connection(host_port, timeout=timeout):
            return True
    except OSError:
        return False


def api_up(url: str, timeout: float = 3.0) -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(url + "/health", timeout=timeout) as r:
            return 200 <= r.status < 300
    except Exception:
        return False


def model_key_present(env: Callable[[str], Optional[str]] = None) -> bool:
    from ark.doctor import _env_setting
    value = (env or _env_setting)("GROQ_API_KEY")
    return bool(value and value.strip())     # only presence; the value goes nowhere


def microphone() -> Optional[str]:
    from ark.doctor import _probe_mic
    try:
        name = _probe_mic()
        return name.encode("ascii", "ignore").decode().strip() if name else None
    except Exception:
        return None


# ── preflight ────────────────────────────────────────────────────────────
def preflight(*, url: Optional[str], ports: Dict[str, bool], probes: Optional[Dict[str, Callable]] = None) -> List[Check]:
    p = {"api": api_up, "key": model_key_present, "internet": reachable, "mic": microphone,
         "demo": demo_reset.readiness, **(probes or {})}
    out: List[Check] = []
    if url is None:
        out.append(Check("API up", None, "not started (--check)"))
    else:
        up = p["api"](url)
        out.append(Check("API up", up, url if up else f"no answer at {url}/health"))
    has_key = p["key"]()
    out.append(Check("Model key", has_key, "present" if has_key else "missing: add GROQ_API_KEY to .env"))
    net = p["internet"]()
    out.append(Check("Internet", net, "model service reachable" if net else
                     "can't reach the model service; questions and plans will say so"))
    mic = p["mic"]()
    out.append(Check("Microphone", bool(mic), mic or "no microphone found (Settings > Privacy > Microphone)"))
    demo = p["demo"]()
    out.append(Check("Demo folder", demo["ready"], demo_reset.DEMO_ROOT if demo["ready"]
                     else "; ".join(demo["problems"])[:160] + " -- run scripts/demo_reset.py"))
    busy = [name for name, free in ports.items() if not free]
    out.append(Check("Free ports", not busy, ", ".join(ports) + " free at start" if not busy else f"in use: {', '.join(busy)}"))
    return out


def _colour_on() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.name == "nt":
        os.system("")                     # turns on ANSI colours in the Windows console
    return sys.stdout.isatty()


def report(checks: List[Check], colour: Optional[bool] = None) -> str:
    colour = _colour_on() if colour is None else colour
    green, red, reset = ("\033[32m", "\033[31m", "\033[0m") if colour else ("", "", "")
    lines = ["", "ARK demo preflight"]
    for c in checks:
        mark = "[ -- ]" if c.ok is None else f"{green}[ OK ]{reset}" if c.ok else f"{red}[FAIL]{reset}"
        lines.append(f"  {mark} {c.name:<12} {c.detail}")
    bad = [c for c in checks if c.ok is False]
    lines.append(f"  {green}All green.{reset}" if not bad else f"  {red}{len(bad)} red: fix before the demo.{reset}")
    return "\n".join(lines)


# ── starting ─────────────────────────────────────────────────────────────
def start_backend(env: Dict[str, str], port: int = BACKEND_PORT) -> subprocess.Popen:
    log_dir = REPO / "logs"
    log_dir.mkdir(exist_ok=True)
    log = open(log_dir / "demo-backend.log", "a", encoding="utf-8")
    cmd = [sys.executable, "-m", "uvicorn", "api.main:app", "--host", "127.0.0.1", "--port", str(port),
           "--log-level", "warning"]
    return subprocess.Popen(cmd, cwd=str(REPO), env=env, stdout=log, stderr=subprocess.STDOUT)


def write_backend_file(env: Dict[str, str], port: int, pid: int) -> None:
    path = env.get("ARK_BACKEND_FILE")
    if path:
        Path(path).write_text(json.dumps({"port": port, "pid": pid, "started_at": time.time()}), encoding="utf-8")


def wait_up(url: str, seconds: float = 90.0, proc: Optional[subprocess.Popen] = None) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if proc is not None and proc.poll() is not None:
            return False
        if api_up(url, timeout=1.5):
            return True
        time.sleep(0.5)
    return False


def start_window(env: Dict[str, str]) -> subprocess.Popen:
    return subprocess.Popen(["node", str(REPO / "electron" / "run.js")], cwd=str(REPO), env=env)


def stop(proc: Optional[subprocess.Popen]) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Start ARK for the review demo.")
    ap.add_argument("--check", action="store_true", help="preflight only; start nothing")
    ap.add_argument("--no-window", action="store_true", help="start the backend only")
    ap.add_argument("--real-state", action="store_true", help="use the normal journal, log and settings")
    ap.add_argument("--intro", action="store_true", help="show ARK's intro when the window opens")
    ap.add_argument("--name", default="", help="the name the intro (and the demo harness) types in, e.g. --name Asha")
    args = ap.parse_args(argv)

    ports = {str(BACKEND_PORT): port_free(BACKEND_PORT), str(WINDOW_PORT): port_free(WINDOW_PORT)}
    if args.check:
        checks = preflight(url=None, ports=ports)
        print(report(checks))
        return 0 if all(c.ok is not False for c in checks) else 1
    if not all(ports.values()):
        print(report(preflight(url=None, ports=ports)))
        print("Another ARK (or something else) is using the demo ports; close it and try again.")
        return 1

    state = None if args.real_state else STATE_DIR
    if state:
        fresh_state(state)
    env = demo_env(state_dir=state)
    url = f"http://127.0.0.1:{BACKEND_PORT}"
    backend = window = None
    try:
        print("Starting the ARK backend (first start can take a minute)...")
        backend = start_backend(env)
        write_backend_file(env, BACKEND_PORT, backend.pid)
        wait_up(url, proc=backend)
        if not args.no_window:
            wenv = {**env, "ARK_FORCE_INTRO": "1"} if args.intro else dict(env)
            if args.name.strip():
                wenv["ARK_DEMO_NAME"] = args.name.strip()[:40]
            window = start_window(wenv)
        checks = preflight(url=url, ports={str(BACKEND_PORT): True, str(WINDOW_PORT): True})
        print(report(checks))
        print("Ctrl+C stops the demo." if backend.poll() is None else "The backend stopped; see logs/demo-backend.log.")
        while backend.poll() is None and (window is None or window.poll() is None):
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        stop(window)
        stop(backend)
        path = env.get("ARK_BACKEND_FILE")
        if path and os.path.isfile(path):
            os.unlink(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
