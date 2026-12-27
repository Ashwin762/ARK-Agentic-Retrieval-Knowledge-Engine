"""
Live settings (P2): the Settings window writes ~/.ark/assistant.json; the
running assistant notices within a couple of seconds and applies what can
change without a restart:

  wake_word_enabled              turn the wake word on/off
  tts_engine / tts_voice / tts_rate   rebuild the voice (kept warm)
  hotkey                         register the new combo; if it's taken,
                                 keep the old one and say why

Also opens the ARK window (settings / history) from the tray.
"""

import logging
import subprocess
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("ark.assistant.live_config")


def changed_fields(old, new) -> set:
    a, b = asdict(old), asdict(new)
    return {k for k in a if a[k] != b.get(k)}


class ConfigReloader:
    def __init__(self, path: Path, current, apply: Callable[[object, object, set], None],
                 load: Optional[Callable[[Path], object]] = None, interval: float = 2.0):
        self.path = Path(path)
        self.current = current
        self.apply = apply
        self.interval = interval
        if load is None:
            from ark.assistant.config import load_config as load
        self.load = load
        self._stop = threading.Event()
        self._mtime = self._stat()

    def _stat(self) -> Optional[float]:
        try:
            return self.path.stat().st_mtime
        except OSError:
            return None

    def check_once(self) -> set:
        """Re-reads the file if it changed and applies the differences.
        Returns the changed field names. Never raises."""
        mtime = self._stat()
        if mtime is None or mtime == self._mtime:
            return set()
        self._mtime = mtime
        try:
            new = self.load(self.path)
        except Exception as e:
            log.error("settings file is invalid, keeping the current settings: %s", e)
            return set()
        fields = changed_fields(self.current, new)
        if fields:
            try:
                self.apply(self.current, new, fields)
            except Exception:
                log.exception("applying new settings failed")
            self.current = new
        return fields

    def start(self) -> None:
        def run():
            while not self._stop.wait(self.interval):
                self.check_once()
        threading.Thread(target=run, name="ark-config-reload", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()


def open_window(page: str = "settings", popen=subprocess.Popen) -> bool:
    """Starts (or, via Electron's single-instance lock, focuses) the ARK
    window, opening `page`. Returns False if the window isn't installed."""
    from ark.install_layout import APP_DIR, install_root, window_exe
    exe = window_exe()
    if exe is None:
        return False
    args = [str(exe)]
    if install_root() is None:
        args.append(str(APP_DIR))  # dev: electron.exe needs the app folder
    args.append(f"--open={page}")
    try:
        popen(args, cwd=str(exe.parent), close_fds=True)
        return True
    except OSError as e:
        log.error("could not open the ARK window: %s", e)
        return False
