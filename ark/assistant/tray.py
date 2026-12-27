"""
System tray icon (pystray): colour shows the state (idle / listening /
thinking / speaking); menu is Wake word on/off, Pause listening, Settings,
Quit. The tooltip also says whether the wake word is active or why the
assistant fell back to the hotkey.
"""

import os
from typing import Callable, Optional

from PIL import Image, ImageDraw

STATE_COLOURS = {
    "idle": (120, 130, 140),
    "listening": (220, 50, 50),
    "thinking": (240, 170, 30),
    "speaking": (40, 180, 90),
}


def make_icon_image(state: str, size: int = 64) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((4, 4, size - 4, size - 4), fill=STATE_COLOURS.get(state, STATE_COLOURS["idle"]))
    draw.ellipse((size // 3, size // 3, size - size // 3, size - size // 3), fill=(255, 255, 255, 230))
    return img


class Tray:
    def __init__(self, *, config_path: str, is_paused: Callable[[], bool], on_toggle_pause: Callable[[], None],
                 on_quit: Callable[[], None], wake_available=False,
                 is_wake_on: Optional[Callable[[], bool]] = None,
                 on_toggle_wake: Optional[Callable[[], None]] = None, wake_status: str = "",
                 on_run_checks: Optional[Callable[[], None]] = None,
                 on_open_settings: Optional[Callable[[], bool]] = None):
        import pystray

        self._images = {state: make_icon_image(state) for state in STATE_COLOURS}
        self._config_path = config_path
        self._on_open_settings = on_open_settings
        self._state = "idle"
        self.wake_status = wake_status
        self.checks_status = ""
        menu = pystray.Menu(
            pystray.MenuItem("Wake word", lambda icon, item: on_toggle_wake and on_toggle_wake(),
                             checked=lambda item: bool(is_wake_on and is_wake_on()),
                             # bool, or a callable while the wake model loads in the background (P2.5)
                             enabled=lambda item: bool(wake_available() if callable(wake_available) else wake_available)),
            pystray.MenuItem("Pause listening", lambda icon, item: on_toggle_pause(), checked=lambda item: is_paused()),
            pystray.MenuItem("Settings", lambda icon, item: self._open_settings()),
            pystray.MenuItem("Run checks", lambda icon, item: on_run_checks and on_run_checks(),
                             visible=on_run_checks is not None),
            pystray.MenuItem("Quit", lambda icon, item: on_quit()),
        )
        self.icon = pystray.Icon("ark-assistant", self._images["idle"], self.tooltip("idle"), menu)

    def tooltip(self, state: str) -> str:
        # Windows caps tray tooltips at 127 characters.
        parts = [f"ARK - {state}"] + [p for p in (self.wake_status, self.checks_status) if p]
        return " | ".join(parts)[:127]

    def set_checks_status(self, status: str) -> None:
        self.checks_status = status
        self.icon.title = self.tooltip(self._state)

    def set_wake_status(self, status: str) -> None:
        self.wake_status = status
        self.icon.title = self.tooltip(self._state)

    def _open_settings(self) -> None:
        # P2: the Settings window; the raw config file only if no window is installed.
        if self._on_open_settings is not None and self._on_open_settings():
            return
        os.startfile(self._config_path)

    def start(self) -> None:
        self.icon.run_detached()

    def set_state(self, state: str) -> None:
        self._state = state
        self.icon.icon = self._images.get(state, self._images["idle"])
        self.icon.title = self.tooltip(state)

    def notify(self, message: str) -> None:
        try:
            self.icon.notify(message, "ARK assistant")
        except Exception:
            pass

    def stop(self) -> None:
        self.icon.stop()
