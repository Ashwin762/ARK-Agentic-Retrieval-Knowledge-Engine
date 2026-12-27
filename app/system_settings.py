"""
S2: Windows device controls (capability system.device_control, behind
ARK_ALLOW_SYSTEM_SETTINGS). Named "device control" rather than "settings" so
it can never be confused with ARK's OWN settings, which no tool may touch.

  get_device_status  LOW     Wi-Fi radio, Bluetooth radio, focus assist, power mode
                             (on/off values only: no network names, nothing
                             untrusted, so it doesn't taint the turn)
  set_wifi           MEDIUM  radio on/off (Windows.Devices.Radios)       undo: previous state
  set_bluetooth      MEDIUM  radio on/off (Windows.Devices.Radios)       undo: previous state
  set_focus_assist   LOW     off / priority / alarms (shell WNF state)   undo: previous mode
  set_power_mode     MEDIUM  best_power_efficiency / balanced / best_performance
                             (powrprof overlay scheme)                   undo: previous mode
  lock_screen        LOW     LockWorkStation                             nothing to undo

Undo refuses if the value changed since ARK set it (someone else changed it).
The Settings app is never driven; these are the APIs Windows itself uses.

Experimental (S3): focus assist (WNF) and power mode (powrprof overlay
scheme) use undocumented Windows APIs. They only run on Windows builds they
were checked on (SUPPORTED_BUILDS); anything else reports "unsupported".
Every set is read back; if the value didn't change, the tool reports a
failure and writes no undo entry.
"""

import asyncio
import ctypes
import sys
import threading
from ctypes import wintypes
from typing import Any, Dict, Optional

from app import undo_journal

CAPABILITY = "system.device_control"
EXPERIMENTAL_TOOLS = frozenset({"set_focus_assist", "set_power_mode"})
# Windows 10 1803 (17134) .. Windows 11 25H2 (26200): the builds the WNF
# focus-assist state and the power overlay scheme were checked against.
SUPPORTED_BUILDS = (17134, 26200)


def experimental_supported(build: int = None) -> bool:
    if build is None:
        try:
            build = sys.getwindowsversion().build
        except AttributeError:
            return False
    return SUPPORTED_BUILDS[0] <= int(build) <= SUPPORTED_BUILDS[1]

# ── Wi-Fi / Bluetooth radios (WinRT) ────────────────────────────────────
_RADIO_KINDS = {"wifi": 1, "bluetooth": 3}          # RadioKind.WI_FI, RadioKind.BLUETOOTH
_RADIO_STATES = {0: "unknown", 1: "on", 2: "off", 3: "disabled"}


class DeviceControlError(Exception):
    pass


def _run_async(coro_factory):
    """WinRT async calls from a sync tool handler, on a private event loop
    in its own thread (the caller may already be inside a running loop)."""
    box: Dict[str, Any] = {}

    def target():
        try:
            box["value"] = asyncio.run(coro_factory())
        except BaseException as e:  # noqa: BLE001
            box["error"] = e

    t = threading.Thread(target=target, name="ark-winrt", daemon=True)
    t.start()
    t.join(30)
    if "error" in box:
        raise box["error"]
    if "value" not in box:
        raise DeviceControlError("Windows didn't answer in time.")
    return box["value"]


def _find_radio(kind: str):
    from winrt.windows.devices.radios import Radio

    async def go():
        radios = await Radio.get_radios_async()
        return [r for r in radios if int(r.kind) == _RADIO_KINDS[kind]]
    found = _run_async(go)
    return found[0] if found else None


def radio_state(kind: str) -> str:
    try:
        radio = _find_radio(kind)
    except Exception:
        return "unknown"
    return "absent" if radio is None else _RADIO_STATES.get(int(radio.state), "unknown")


def _set_radio(kind: str, on: bool) -> None:
    from winrt.windows.devices.radios import Radio, RadioAccessStatus, RadioState

    radio = _find_radio(kind)
    if radio is None:
        raise DeviceControlError(f"This PC has no {kind} radio.")

    async def go():
        access = await Radio.request_access_async()
        if access != RadioAccessStatus.ALLOWED:
            return f"access {int(access)}"
        result = await radio.set_state_async(RadioState.ON if on else RadioState.OFF)
        return int(result)
    result = _run_async(go)
    if result != 1:  # RadioAccessStatus.ALLOWED
        raise DeviceControlError(f"Windows didn't allow turning {kind} {'on' if on else 'off'} ({result}).")


# ── focus assist (Do not disturb) ───────────────────────────────────────
# WNF_SHEL_QUIETHOURS_ACTIVE_PROFILE_CHANGED: 0 off, 1 priority only, 2 alarms only.
_WNF_QUIET_HOURS = 0x0D83063EA3BF1C75
FOCUS_MODES = {"off": 0, "priority": 1, "alarms": 2}
_ntdll = ctypes.WinDLL("ntdll")


def focus_assist_mode() -> str:
    if not experimental_supported():
        return "unsupported"
    state = ctypes.c_ulonglong(_WNF_QUIET_HOURS)
    stamp = wintypes.ULONG(0)
    buf = wintypes.DWORD(0)
    size = wintypes.ULONG(4)
    status = _ntdll.NtQueryWnfStateData(ctypes.byref(state), None, None, ctypes.byref(stamp), ctypes.byref(buf),
                                        ctypes.byref(size))
    if status != 0:
        return "unknown"
    return {v: k for k, v in FOCUS_MODES.items()}.get(int(buf.value), "unknown")


def _set_focus_assist(mode: str) -> None:
    if not experimental_supported():
        raise DeviceControlError("Focus assist control isn't supported on this Windows version.")
    state = ctypes.c_ulonglong(_WNF_QUIET_HOURS)
    value = wintypes.DWORD(FOCUS_MODES[mode])
    status = _ntdll.NtUpdateWnfStateData(ctypes.byref(state), ctypes.byref(value), 4, None, None, 0, 0)
    if status != 0:
        raise DeviceControlError(f"Windows refused to change focus assist (0x{status & 0xffffffff:08x}).")


# ── power mode (Settings > System > Power > Power mode) ─────────────────
POWER_MODES = {
    "best_power_efficiency": "961cc777-2547-4f9d-8174-7d86181b8a7a",
    "balanced": "00000000-0000-0000-0000-000000000000",
    "best_performance": "ded574b5-45a0-4f42-8737-46345c09c238",
}


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, text: str) -> "GUID":
        import uuid
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)

    def text(self) -> str:
        import uuid
        return str(uuid.UUID(bytes_le=bytes(self)))


def power_mode() -> str:
    if not experimental_supported():
        return "unsupported"
    try:
        fn = ctypes.WinDLL("powrprof").PowerGetEffectiveOverlayScheme
    except (OSError, AttributeError):
        return "unknown"
    g = GUID()
    if fn(ctypes.byref(g)) != 0:
        return "unknown"
    return {v: k for k, v in POWER_MODES.items()}.get(g.text(), "unknown")


def _set_power_mode(mode: str) -> None:
    if not experimental_supported():
        raise DeviceControlError("Power mode control isn't supported on this Windows version.")
    fn = ctypes.WinDLL("powrprof").PowerSetActiveOverlayScheme
    g = GUID.parse(POWER_MODES[mode])
    status = fn(ctypes.byref(g))
    if status != 0:
        raise DeviceControlError(f"Windows refused to change the power mode ({status}).")


# ── undo ────────────────────────────────────────────────────────────────
_READERS = {"wifi": lambda: radio_state("wifi"), "bluetooth": lambda: radio_state("bluetooth"),
            "focus_assist": focus_assist_mode, "power_mode": power_mode}
_WRITERS = {"wifi": lambda v: _set_radio("wifi", v == "on"), "bluetooth": lambda v: _set_radio("bluetooth", v == "on"),
            "focus_assist": _set_focus_assist, "power_mode": _set_power_mode}
_LABELS = {"wifi": "Wi-Fi", "bluetooth": "Bluetooth", "focus_assist": "focus assist", "power_mode": "power mode"}


_TOOLS = {"wifi": "set_wifi", "bluetooth": "set_bluetooth", "focus_assist": "set_focus_assist",
          "power_mode": "set_power_mode"}


def _inverse_arguments(what: str, value: str) -> Dict[str, Any]:
    return {"on": value == "on"} if what in ("wifi", "bluetooth") else {"mode": value}


def _check_setting(check: Dict[str, Any]) -> Optional[str]:
    what = check.get("setting")
    if what not in _READERS:
        return "I don't know that setting"
    now = _READERS[what]()
    if now != check.get("after"):
        return f"{_LABELS[what]} was changed since ({now}), so I left it"
    return None


undo_journal.register_check("setting", _check_setting)


def _change(what: str, tool: str, new_value: str) -> Dict[str, Any]:
    """Set, then read back. Success (and an undo record) only if Windows
    really reports the new value."""
    before = _READERS[what]()
    if before == "unsupported":
        raise DeviceControlError(f"{_LABELS[what].capitalize()} control isn't supported on this Windows version.")
    if before == new_value:
        return {"message": f"{_LABELS[what]} is already {new_value.replace('_', ' ')}.", "changed": False,
                "undo_id": None}
    _WRITERS[what](new_value)
    after = _READERS[what]()
    if after != new_value:
        raise DeviceControlError(f"I asked Windows to set {_LABELS[what]} to {new_value.replace('_', ' ')}, "
                                 f"but it still reads {after.replace('_', ' ')}. Nothing to undo.")
    out = {"message": f"{_LABELS[what].capitalize()} is now {after.replace('_', ' ')}.", "changed": True,
           "before": before, "after": after, "experimental": tool in EXPERIMENTAL_TOOLS}
    if before in ("on", "off") or before in FOCUS_MODES or before in POWER_MODES:
        out["_undo"] = {"summary": f"Changed {_LABELS[what]} from {before} to {after}",
                        "inverse": {"tool_name": _TOOLS[what], "arguments": _inverse_arguments(what, before)},
                        "check": {"kind": "setting", "setting": what, "after": after}}
    return out


# ── tool handlers ───────────────────────────────────────────────────────
def get_device_status(arguments: Dict[str, Any]) -> Dict[str, Any]:
    return {"wifi": radio_state("wifi"), "bluetooth": radio_state("bluetooth"),
            "focus_assist": focus_assist_mode(), "power_mode": power_mode()}


def _on_off(arguments: Dict[str, Any]) -> str:
    value = arguments.get("on")
    if not isinstance(value, bool):
        raise DeviceControlError("Say on (true) or off (false).")
    return "on" if value else "off"


def set_wifi(arguments: Dict[str, Any]) -> Dict[str, Any]:
    return _change("wifi", "set_wifi", _on_off(arguments))


def set_bluetooth(arguments: Dict[str, Any]) -> Dict[str, Any]:
    return _change("bluetooth", "set_bluetooth", _on_off(arguments))


def set_focus_assist(arguments: Dict[str, Any]) -> Dict[str, Any]:
    mode = arguments.get("mode")
    if mode not in FOCUS_MODES:
        raise DeviceControlError("mode must be off, priority or alarms.")
    return _change("focus_assist", "set_focus_assist", mode)


def set_power_mode(arguments: Dict[str, Any]) -> Dict[str, Any]:
    mode = arguments.get("mode")
    if mode not in POWER_MODES:
        raise DeviceControlError("mode must be best_power_efficiency, balanced or best_performance.")
    return _change("power_mode", "set_power_mode", mode)


def lock_screen(arguments: Dict[str, Any]) -> Dict[str, Any]:
    if not ctypes.windll.user32.LockWorkStation():
        raise DeviceControlError("Windows didn't lock the screen.")
    return {"message": "Locked the screen.", "undo_id": None}
