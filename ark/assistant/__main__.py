"""
The Windows tray assistant.

`python -m ark` (ark.launcher) starts the backend on a free loopback port and
then calls run_assistant(backend_url=...) in-process. `python -m ark.assistant`
(or `ark assistant`) runs the assistant alone against an already-running
backend (backend_url from config / ARK_BACKEND_URL). Either way the assistant
is a client of the backend's Agent API and shares its single Approval Manager
with the web UI.
"""

import logging
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox
from typing import Callable, List, Optional

from ark.assistant.agent_client import AgentClient
from ark.assistant.audio import Recorder
from ark.assistant.config import agent_token, ensure_config_file, load_config
from ark.assistant.controller import AssistantController
from ark.assistant.hotkey import HotkeyListener, HotkeyUnavailableError
from ark.assistant.live_config import ConfigReloader, open_window
from ark.assistant.overlay import Overlay
from ark.assistant.perf import disable_power_throttling
from ark.assistant.presence import remove_lock, write_lock
from ark.assistant.reminders import ReminderWatcher
from ark.assistant.stt import SpeechToText
from ark.assistant.tray import Tray
from ark.assistant.tts import make_tts
from ark.assistant.turn_log import TurnLogger
from ark.assistant.wake import WakeWordDetector, WakeWordListener
from ark.startup_timer import TIMER

log = logging.getLogger("ark.assistant")

# The Electron shell polls the presence lock every 2 s and then releases
# Ctrl+Alt+Space; retry long enough for that to happen.
HOTKEY_ATTEMPTS = 5
HOTKEY_RETRY_SECONDS = 1.5


def wake_status_text(detector: WakeWordDetector, enabled: bool, loading: bool = False) -> str:
    if loading:
        return "wake word loading..."
    if not detector.loaded:
        return "wake word unavailable - hotkey only"
    return f"wake word: '{detector.label}'" if enabled else "wake word off - hotkey only"


class _CombinedUI:
    def __init__(self, tray: Tray, overlay: Overlay):
        self.tray = tray
        self.overlay = overlay

    def set_state(self, state):
        self.tray.set_state(state)
        self.overlay.set_state(state)

    def show_transcript(self, text):
        self.overlay.show_transcript(text)

    def show_reply(self, text):
        self.overlay.show_reply(text)

    def show_approval(self, approval, on_approve, on_deny):
        self.overlay.show_approval(approval, on_approve, on_deny)

    def clear_approval(self):
        self.overlay.clear_approval()


class AssistantHandle:
    """What the launcher's supervisor may do to the running assistant:
    show a tray notification, speak a message between turns, update the
    checks line in the tooltip. Thread-safe; never raises."""

    def __init__(self, tray: Tray, controller: AssistantController, overlay: Overlay):
        self.tray, self.controller, self.overlay = tray, controller, overlay

    def notify(self, message: str) -> None:
        log.info("notify: %s", message)
        try:
            self.tray.notify(message)
        except Exception:
            log.exception("tray notify failed")

    def say(self, message: str) -> None:
        self.notify(message)
        threading.Thread(target=self.controller.announce, args=(message,), name="ark-say", daemon=True).start()

    def set_checks(self, summary: str) -> None:
        try:
            self.tray.set_checks_status(summary)
        except Exception:
            log.exception("tray checks update failed")


def start_hotkey(combo: str, on_press, *, attempts: int = HOTKEY_ATTEMPTS, retry_seconds: float = HOTKEY_RETRY_SECONDS,
                 listener_factory=HotkeyListener, sleep: Callable[[float], None] = time.sleep) -> HotkeyListener:
    """RegisterHotKey stays exclusive; this only waits a few seconds for the
    Electron shell to let go of the combo before failing loudly."""
    last_error = None
    for attempt in range(attempts):
        listener = listener_factory(combo, on_press)
        try:
            listener.start()
            return listener
        except HotkeyUnavailableError as e:
            last_error = e
            if attempt + 1 < attempts:
                sleep(retry_seconds)
    raise last_error or HotkeyUnavailableError(f"Could not register the hotkey {combo!r}.")


def _fail(title: str, message: str, code: int) -> int:
    log.error("%s: %s", title, message)
    print(f"[assistant] {message}", file=sys.stderr)
    try:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(title, message)
        root.destroy()
    except Exception:
        pass
    return code


def quit_assistant(*, reminders=None, wake=None, hotkey=None, tray=None, lock_file=None,
                   remove_backend_file: bool = False, after: Optional[Callable[[], None]] = None) -> None:
    """Tray Quit: stop every thread we started, then delete our runtime
    files (the presence lock always; ~/.ark/backend.json when we own it).
    Each step runs even if an earlier one fails."""
    for part in (reminders, wake, hotkey):
        if part is not None:
            try:
                part.stop()
            except Exception:
                log.exception("stopping %s failed", type(part).__name__)
    remove_lock(lock_file)
    if remove_backend_file:
        from ark.runtime_files import remove_backend_file as _remove_backend
        _remove_backend()
    if tray is not None:
        try:
            tray.stop()
        except Exception:
            log.exception("stopping the tray failed")
    if after is not None:
        after()


def run_assistant(*, backend_url: Optional[str] = None, checks: Optional[List] = None,
                  on_started: Optional[Callable[[AssistantHandle], None]] = None,
                  wait_for_backend: bool = True) -> int:
    if sys.platform != "win32":
        print("[assistant] The tray assistant is Windows-only.", file=sys.stderr)
        return 1

    # Measured: Windows power throttling (EcoQoS) roughly doubled STT time
    # for this background tray process -- see ark/assistant/perf.py.
    throttling_off = disable_power_throttling()

    config_path = ensure_config_file()
    try:
        cfg = load_config(config_path)
    except ValueError as e:
        return _fail("ARK assistant", str(e), 2)
    if backend_url:
        cfg.backend_url = backend_url

    client = AgentClient(cfg.backend_url, token=agent_token())
    if wait_for_backend and not client.health():
        return _fail("ARK assistant", f"The ARK backend isn't reachable at {cfg.backend_url}. "
                     f"Start ARK with 'ark' (it starts the backend for you), or run "
                     f"venv\\Scripts\\python.exe -m uvicorn api.main:app --port 8000 first.", 2)

    root = tk.Tk()
    root.withdraw()
    overlay = Overlay(root, hide_after_seconds=cfg.overlay_hide_seconds)
    TIMER.mark("overlay created")
    stt = SpeechToText(cfg.stt_provider, cfg.stt_model, cfg.stt_compute_type, cfg.stt_device)
    tts = make_tts(cfg)
    TIMER.mark(f"tts ready ({tts.engine})")

    # P2.5: the tray and hotkey come up first; speech-to-text warm-up and the
    # wake-word model load right after, in the background (load_voice_models
    # below). A hotkey press before warm-up finishes still works -- the first
    # transcription just loads the model itself.
    detector = WakeWordDetector(cfg.wakeword_model, cfg.wake_threshold)
    voice_loading = {"wake": True}

    refs = {}

    def refresh_wake_status():
        tray.set_wake_status(wake_status_text(detector, wake.enabled, loading=voice_loading["wake"]))

    def toggle_pause():
        c = refs["controller"]
        c.paused = not c.paused
        tray.set_state("idle")
        tray.notify("Listening paused." if c.paused else "Listening resumed.")

    def toggle_wake():
        wake.set_enabled(not wake.enabled)
        refresh_wake_status()
        tray.notify(f"Wake word on - say '{detector.label}'." if wake.enabled else
                    f"Wake word off - hold {cfg.hotkey} to talk.")

    def run_checks_now():
        def work():
            from ark.doctor import format_report, run_checks, summarize
            results = run_checks(backend_url=cfg.backend_url, cfg=cfg)
            handle.set_checks(summarize(results))
            log.info("checks:\n%s", format_report(results))
            problems = [f"{r.name}: {r.detail}" for r in results if r.status != "ok"]
            tray.notify("All checks OK." if not problems else "; ".join(problems)[:250])
        threading.Thread(target=work, name="ark-checks", daemon=True).start()

    def quit_app():
        log.info("quit requested from tray")
        shared_stop.set()
        reloader.stop()
        quit_assistant(reminders=reminders, wake=wake, hotkey=refs.get("hotkey"), tray=tray, lock_file=lock_file,
                       remove_backend_file=not wait_for_backend, after=lambda: root.after(0, root.destroy))

    tray = Tray(config_path=str(config_path), is_paused=lambda: refs["controller"].paused,
                on_toggle_pause=toggle_pause, on_quit=quit_app, wake_available=lambda: detector.loaded,
                is_wake_on=lambda: wake.enabled, on_toggle_wake=toggle_wake, on_run_checks=run_checks_now,
                on_open_settings=lambda: open_window("settings"))
    turn_logger = TurnLogger(cfg.log_path)
    controller = AssistantController(
        client=client, recorder=Recorder(cfg.max_record_seconds), stt=stt, tts=tts,
        ui=_CombinedUI(tray, overlay), turn_logger=turn_logger, debug=cfg.debug,
    )
    refs["controller"] = controller
    handle = AssistantHandle(tray, controller, overlay)

    def wake_problem(message: str, gave_up: bool):
        handle.say(message) if gave_up else handle.notify(message)
        refresh_wake_status()

    wake = WakeWordListener(detector, controller, turn_logger, max_record_seconds=cfg.wake_max_record_seconds,
                            silence_seconds=cfg.wake_silence_seconds, on_problem=wake_problem)
    refresh_wake_status()  # "wake word loading..." until load_voice_models finishes

    # Tell the Electron shell we're here BEFORE taking the hotkey.
    lock_file = write_lock(cfg.hotkey)
    try:
        refs["hotkey"] = start_hotkey(cfg.hotkey, controller.on_hotkey)
        TIMER.mark("hotkey registered")
    except (HotkeyUnavailableError, ValueError) as e:
        remove_lock(lock_file)
        root.destroy()
        return _fail("ARK assistant - hotkey unavailable", str(e), 3)

    reminders = ReminderWatcher(client, controller, notify=tray.notify)

    def apply_settings(old, new, fields):
        """Settings window changes, applied live (ark/assistant/live_config.py)."""
        if "wake_word_enabled" in fields:
            wake.set_enabled(new.wake_word_enabled)
            refresh_wake_status()
        if fields & {"tts_engine", "tts_voice", "tts_rate", "piper_voice"}:
            controller.tts = make_tts(new)
        if "hotkey" in fields:
            try:
                new_listener = start_hotkey(new.hotkey, controller.on_hotkey, attempts=1)
            except (HotkeyUnavailableError, ValueError) as e:
                new.hotkey = old.hotkey  # keep the working one
                tray.notify(f"Couldn't switch the hotkey: {e}"[:250])
            else:
                if refs.get("hotkey"):
                    refs["hotkey"].stop()
                refs["hotkey"] = new_listener
                write_lock(new.hotkey)
                tray.notify(f"Hotkey is now {new.hotkey}.")
        log.info("settings applied live: %s", sorted(fields))

    reloader = ConfigReloader(config_path, cfg, apply_settings)

    def watch_shared_approvals():
        # The ARK window shares the approval queue (P1.5): notice clicks there.
        while not shared_stop.wait(2.0):
            try:
                controller.check_pending_resolved()
            except Exception:
                log.exception("shared approval check failed")

    shared_stop = threading.Event()

    tray.start()
    wake.start()
    reminders.start()
    threading.Thread(target=watch_shared_approvals, name="ark-shared-approvals", daemon=True).start()
    reloader.start()
    TIMER.mark("tray shown")

    def load_voice_models():
        if cfg.stt_provider == "local":
            try:
                stt.warm_up()
                TIMER.mark("stt loaded + warm (background)")
            except Exception as e:
                log.error("STT warm-up failed: %s: %s", type(e).__name__, e)
        loaded = detector.load()
        voice_loading["wake"] = False
        if loaded:
            wake.set_enabled(cfg.wake_word_enabled)
            TIMER.mark("wake word ready (background)")
            if wake.enabled:
                tray.notify(f"Wake word ready - say '{detector.label}'.")
        else:
            log.warning("wake word unavailable: %s", detector.error)
            tray.notify("Wake word unavailable - use the hotkey.")
        refresh_wake_status()

    threading.Thread(target=load_voice_models, name="ark-voice-models", daemon=True).start()
    if checks is not None:
        from ark.doctor import summarize
        handle.set_checks(summarize(checks))
        problems = [r for r in checks if r.status == "fail"]
        if problems:
            tray.notify("Startup checks: " + "; ".join(f"{r.name}: {r.detail}" for r in problems)[:220])
    if on_started is not None:
        on_started(handle)

    wake_hint = ""  # the wake word announces itself when its model has loaded
    print(f"[assistant] Ready. Hold {cfg.hotkey} to talk. STT: {cfg.stt_provider} ({cfg.stt_model}); "
          f"TTS: {tts.engine}; wake word loading in the background; "
          f"power throttling: {'off' if throttling_off else 'unchanged'}; backend: {cfg.backend_url}; "
          f"settings: {config_path}")
    log.info("assistant ready (backend %s, hotkey %s)", cfg.backend_url, cfg.hotkey)
    tray.notify(f"Ready - hold {cfg.hotkey} to talk{wake_hint}.")
    try:
        root.mainloop()
    except KeyboardInterrupt:
        quit_app()
    finally:
        remove_lock(lock_file)
    return 0


def main() -> int:
    return run_assistant()


if __name__ == "__main__":
    sys.exit(main())
