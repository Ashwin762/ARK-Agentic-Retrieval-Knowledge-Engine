"""
`python -m ark` -- the one-click desktop product (P1).

Startup order:
  1. pick a free loopback port;
  2. start the backend (uvicorn api.main:app on 127.0.0.1:<port>) as a
     child process, its output going to logs/backend.log;
  3. wait for GET /health;
  4. run the startup checks (ark.doctor);
  5. run the tray assistant in this process with backend_url set to
     that port (tray + wake word + hotkey).
While running, a Supervisor restarts the backend if it dies or stops
answering /health (backoff, at most 3 restarts a minute) and says so in
the tray. Quitting from the tray returns from step 5; the launcher then
stops the supervisor and the backend.

Nothing here touches the Permission Engine, approvals or tools: the
backend is the same unmodified api.main:app, and the assistant is the
same client of its Agent API.
"""

import logging
import os
import socket
import subprocess
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Callable, List, Optional

from ark.startup_timer import TIMER
from ark.supervision import RestartPolicy, Supervisor

log = logging.getLogger("ark.launcher")

REPO_ROOT = Path(__file__).resolve().parent.parent
LOOPBACK = "127.0.0.1"
HEALTH_TIMEOUT_SECONDS = 90.0  # first start imports torch / sentence-transformers
UNHEALTHY_POLLS_BEFORE_RESTART = 3


def setup_logging(log_dir: Path = REPO_ROOT / "logs") -> Path:
    """logs/ark.log (rotating). Under pythonw there is no console, so stdout
    and stderr go to the same file rather than nowhere."""
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / "ark.log"
    handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    if not any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        root.addHandler(handler)
    root.setLevel(logging.INFO)
    if sys.stdout is None or sys.stderr is None:
        stream = open(log_dir / "ark-console.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or stream
        sys.stderr = sys.stderr or stream
    return path


def find_free_port(host: str = LOOPBACK) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


# The Electron window serves the console from this port (electron/staticServer.js).
ELECTRON_CONSOLE_ORIGINS = ("http://localhost:5180", "http://127.0.0.1:5180")


def backend_env(base: Optional[dict] = None) -> dict:
    """The backend's environment: ours, plus the Electron console's origin in
    ARK_CORS_ALLOWED_ORIGINS (the same allowance the old Electron backend supervisor
    used to add) so the window can call this backend."""
    env = dict(os.environ if base is None else base)
    origins = [o.strip() for o in env.get("ARK_CORS_ALLOWED_ORIGINS", "").split(",") if o.strip()]
    for origin in ELECTRON_CONSOLE_ORIGINS:
        if origin not in origins:
            origins.append(origin)
    env["ARK_CORS_ALLOWED_ORIGINS"] = ",".join(origins)
    return env


def backend_command(port: int, python: str = sys.executable) -> List[str]:
    # Loopback only, never 0.0.0.0.
    return [python, "-m", "uvicorn", "api.main:app", "--host", LOOPBACK, "--port", str(port), "--log-level", "warning"]


def kill_with_parent(proc) -> bool:
    """Puts the child in a Windows Job Object with KILL_ON_JOB_CLOSE, so the
    backend dies with the launcher even if the launcher is killed hard (Task
    Manager, crash) -- no orphaned server holding a port. Returns False if
    unavailable; the normal tray Quit path stops the backend anyway."""
    if sys.platform != "win32":
        return False
    try:
        import win32api
        import win32con
        import win32job

        job = win32job.CreateJobObject(None, "")
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
        handle = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, proc.pid)
        try:
            win32job.AssignProcessToJobObject(job, handle)
        finally:
            win32api.CloseHandle(handle)
        _JOBS.append(job)  # the job handle must stay open for the launcher's lifetime
        return True
    except Exception as e:
        log.warning("could not tie the backend to the launcher's lifetime: %s", e)
        return False


_JOBS: list = []


class BackendProcess:
    def __init__(self, port: int, *, python: str = sys.executable, cwd: Path = REPO_ROOT,
                 log_path: Path = REPO_ROOT / "logs" / "backend.log", popen=subprocess.Popen,
                 tie_to_parent: Callable[[object], bool] = kill_with_parent):
        self.port = port
        self.python = python
        self.cwd = cwd
        self.log_path = log_path
        self._popen = popen
        self._tie_to_parent = tie_to_parent
        self.proc = None
        self._log_file = None

    @property
    def url(self) -> str:
        return f"http://{LOOPBACK}:{self.port}"

    @property
    def pid(self):
        return getattr(self.proc, "pid", None)

    def start(self) -> None:
        from app import click_proof
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log_file = open(self.log_path, "a", encoding="utf-8")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        env = backend_env()
        extra_kwargs: dict = {}
        close_pipe = None
        key = click_proof.key_for_backend()
        if key is not None:
            # Click-proof key for the backend: an inherited pipe handle, never
            # an environment variable, file or argument (floor rule F4).
            pipe_env, extra_kwargs, close_pipe = click_proof.inheritable_key_pipe(key)
            env.update(pipe_env)
        try:
            self.proc = self._popen(backend_command(self.port, self.python), cwd=str(self.cwd), stdout=self._log_file,
                                    stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags,
                                    env=env, **extra_kwargs)
        finally:
            if close_pipe is not None:
                close_pipe()
        self._tie_to_parent(self.proc)
        log.info("backend started (pid %s) on %s", getattr(self.proc, "pid", "?"), self.url)

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def exit_code(self):
        return None if self.proc is None else self.proc.poll()

    def stop(self, timeout: float = 10.0) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=timeout)
        if self._log_file is not None:
            self._log_file.close()
            self._log_file = None


def http_ok(url: str, timeout: float = 2.0) -> bool:
    import requests
    try:
        return requests.get(url, timeout=timeout).ok
    except requests.RequestException:
        return False


def wait_for_health(url: str, *, timeout: float = HEALTH_TIMEOUT_SECONDS, is_alive: Callable[[], bool] = lambda: True,
                    probe: Callable[[str], bool] = http_ok, sleep: Callable[[float], None] = time.sleep,
                    clock: Callable[[], float] = time.monotonic, interval: float = 0.5) -> bool:
    deadline = clock() + timeout
    while clock() < deadline:
        if probe(f"{url}/health"):
            return True
        if not is_alive():
            return False
        sleep(interval)
    return False


class BackendHealth:
    """Supervisor check for the backend: dead process, or N failed /health
    polls in a row (hung)."""

    def __init__(self, backend: BackendProcess, probe: Callable[[str], bool] = http_ok,
                 unhealthy_limit: int = UNHEALTHY_POLLS_BEFORE_RESTART):
        self.backend = backend
        self.probe = probe
        self.unhealthy_limit = unhealthy_limit
        self._misses = 0

    def __call__(self) -> Optional[str]:
        if not self.backend.alive():
            code = self.backend.exit_code()
            if isinstance(code, int) and code > 0x7FFFFFFF:
                code -= 1 << 32  # Windows reports e.g. -1 as 4294967295
            return f"process exited with code {code}"
        if self.probe(f"{self.backend.url}/health"):
            self._misses = 0
            return None
        self._misses += 1
        if self._misses >= self.unhealthy_limit:
            self._misses = 0
            return "not answering /health"
        return None


def fetch_models_status(url: str) -> Optional[dict]:
    import requests
    try:
        r = requests.get(f"{url}/api/v1/status/models", timeout=2)
        return r.json() if r.ok else None
    except (requests.RequestException, ValueError):
        return None


class RuntimeFiles:
    """~/.ark/backend.json for the Electron window (ark.runtime_files)."""

    def write_backend(self, port: int, pid) -> None:
        from ark.runtime_files import write_backend_file
        try:
            write_backend_file(port, pid)
        except OSError as e:
            log.error("could not write backend.json: %s", e)

    def remove_backend(self) -> None:
        from ark.runtime_files import remove_backend_file
        remove_backend_file()


class Launcher:
    def __init__(self, *, port_finder: Callable[[], int] = find_free_port,
                 backend_factory: Callable[[int], BackendProcess] = BackendProcess,
                 health_wait: Callable[..., bool] = wait_for_health,
                 run_checks: Optional[Callable[[str], list]] = None,
                 run_assistant: Optional[Callable[..., int]] = None,
                 show_error: Optional[Callable[[str, str], None]] = None,
                 policy_factory: Callable[[], RestartPolicy] = RestartPolicy,
                 supervisor_factory=Supervisor, probe: Callable[[str], bool] = http_ok,
                 files=None, models_status: Optional[Callable[[str], Optional[dict]]] = None,
                 policy_status: Optional[Callable[[str], Optional[dict]]] = None):
        self.port_finder = port_finder
        self.backend_factory = backend_factory
        self.health_wait = health_wait
        self.run_checks = run_checks or _default_checks
        self.run_assistant = run_assistant or _default_run_assistant
        self.show_error = show_error or _show_error
        self.policy_factory = policy_factory
        self.supervisor_factory = supervisor_factory
        self.probe = probe
        self.backend: Optional[BackendProcess] = None
        self.supervisor: Optional[Supervisor] = None
        self.files = files or RuntimeFiles()
        self.models_status = models_status or fetch_models_status
        self.policy_status = policy_status or fetch_policy_status
        self._finish_thread: Optional[threading.Thread] = None

    def _restart_backend(self) -> None:
        started = time.perf_counter()
        self.backend.stop(timeout=5)
        self.backend.start()
        self.files.write_backend(self.backend.port, getattr(self.backend, "pid", None))
        if not self.health_wait(self.backend.url, is_alive=self.backend.alive):
            raise RuntimeError("backend did not become healthy after restart")
        log.info("[startup] backend restart healthy in %.2f s", time.perf_counter() - started)

    def run(self) -> int:
        from ark.startup_timer import seconds_since_process_start
        boot = seconds_since_process_start()
        TIMER.reset()
        # Shift the timer so every mark is measured from process creation.
        TIMER.t0 -= boot
        TIMER.mark("launcher started (after Python boot + imports)")
        # A fresh click-proof key for this run: the overlay's Approve button
        # (this process) signs with it; the backend gets it via a pipe handle.
        from app import click_proof
        click_proof.set_key(click_proof.generate_key())
        port = self.port_finder()
        self.backend = self.backend_factory(port)
        log.info("starting ARK: backend on %s", self.backend.url)
        try:
            self.backend.start()
            TIMER.mark("backend process spawned")
            self.files.write_backend(port, getattr(self.backend, "pid", None))
            # Tray, hotkey and wake word come up NOW, in parallel with the
            # backend's import; health, checks and supervision follow in the
            # background and report through the tray.
            return self.run_assistant(backend_url=self.backend.url, checks=None, wait_for_backend=False,
                                      on_started=self._on_assistant_started)
        finally:
            self.shutdown()

    def _on_assistant_started(self, handle) -> None:
        TIMER.mark("tray + hotkey ready")
        self._finish_thread = threading.Thread(target=self.finish_startup, args=(handle,), name="ark-startup",
                                               daemon=True)
        self._finish_thread.start()

    def finish_startup(self, handle) -> bool:
        """Background half of startup. Returns True if the backend came up."""
        if not self.health_wait(self.backend.url, is_alive=self.backend.alive):
            log.error("backend did not become healthy; see logs/backend.log")
            handle.say("ARK's engine didn't start. Details are in the backend log. "
                       "Try quitting and starting ARK again.")
            return False
        TIMER.mark("backend healthy")
        self.warn_if_policy_tampered(handle)
        try:
            checks = self.run_checks(self.backend.url)
            from ark.doctor import summarize
            handle.set_checks(summarize(checks))
            problems = [f"{r.name}: {r.detail}" for r in checks if getattr(r, "status", "ok") == "fail"]
            if problems:
                handle.notify("Startup checks: " + "; ".join(problems)[:220])
        except Exception as e:
            log.error("startup checks failed: %s", e)
        TIMER.mark("startup checks done")
        self.supervisor = self.supervisor_factory(
            "backend", check=BackendHealth(self.backend, self.probe), restart=self._restart_backend,
            notify=handle.notify, policy=self.policy_factory(),
            on_give_up=lambda msg: handle.say("ARK's engine stopped and couldn't restart. "
                                               "Please quit and start ARK again."))
        self.supervisor.start()
        self.wait_for_models()
        return True

    def warn_if_policy_tampered(self, handle) -> bool:
        """If ~/.ark/policy.json failed its signature check, the backend loaded
        Cautious; say so in the tray. Returns True if a warning was shown."""
        try:
            status = self.policy_status(self.backend.url) or {}
        except Exception:
            return False
        if status.get("tampered"):
            log.warning("permission settings failed their signature check; ARK loaded the Cautious profile")
            handle.notify(str(status.get("message") or "ARK's permission settings were reset to Cautious.")[:250])
            return True
        return False

    def wait_for_models(self, timeout: float = 300.0, interval: float = 1.0) -> None:
        """Logs when the backend's background RAG model warm-up finishes."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not (self.supervisor and self.supervisor.stopped):
            status = self.models_status(self.backend.url)
            if status and status.get("ready"):
                for name, info in (status.get("models") or {}).items():
                    log.info("[startup] backend model %s: %s in %s s", name, info.get("state"), info.get("seconds"))
                TIMER.mark("RAG models ready")
                return
            time.sleep(interval)

    def shutdown(self) -> None:
        if self.supervisor is not None:
            self.supervisor.stop()
        if self.backend is not None:
            self.backend.stop()
            log.info("backend stopped")
        self.files.remove_backend()
        from app import click_proof
        click_proof.set_key(None)


def fetch_policy_status(backend_url: str) -> Optional[dict]:
    import requests
    token = os.getenv("ARK_AGENT_TOKEN")
    headers = {"X-ARK-Agent-Token": token} if token else {}
    try:
        r = requests.get(f"{backend_url}/api/v1/settings/permissions/status", headers=headers, timeout=3)
        return r.json() if r.ok else None
    except Exception:
        return None


def _default_checks(backend_url: str) -> list:
    from ark.doctor import run_checks
    return run_checks(backend_url=backend_url)


def _default_run_assistant(**kwargs) -> int:
    from ark.assistant.__main__ import run_assistant
    return run_assistant(**kwargs)


def _show_error(title: str, message: str) -> None:
    log.error("%s: %s", title, message)
    print(f"[ark] {title}: {message}", file=sys.stderr)
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(title, message)
        root.destroy()
    except Exception:
        pass


def main() -> int:
    if sys.platform != "win32":
        print("[ark] The ARK desktop app is Windows-only.", file=sys.stderr)
        return 1
    os.chdir(REPO_ROOT)  # config/, logs/ and the backend's relative paths
    setup_logging()
    from ark.runtime_files import cleanup_stale
    for path in cleanup_stale():
        log.info("removed stale runtime file %s", path)
    if not prepare_models():
        return 4
    return Launcher().run()


def prepare_models() -> bool:
    """Installed app: make sure the first-run models are downloaded and point
    ARK at them (env is inherited by the backend). Dev checkout: nothing to
    do -- models come from the normal Hugging Face cache."""
    from ark.install_layout import models_root
    root = models_root()
    if root is None:
        return True
    from ark.model_setup_ui import ensure_models
    env = ensure_models(root)
    if env is None:
        return False
    os.environ.update(env)
    return True
