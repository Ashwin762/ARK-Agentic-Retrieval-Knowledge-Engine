"""
Windows-only system volume/brightness control -- Phase 2 "daily skills"
(see docs/SIRI_ROADMAP.md). Real OS APIs only, no shell execution (no
cmd.exe/powershell.exe subprocess): volume uses the Core Audio
IAudioEndpointVolume COM interface via `comtypes` (already a pinned
project dependency, requirements.txt), the same interface the popular
pycaw library wraps -- no new dependency added. Brightness uses WMI's
WmiMonitorBrightness/WmiMonitorBrightnessMethods classes via
win32com.client (part of the already-pinned pywin32).

Both getters/setters go through one module-level factory function each
(_volume_endpoint() / _brightness_methods()) specifically so tests can
monkeypatch them with a fake object -- no real audio/display hardware
is touched in the test suite.

Values are always clamped to [0, 100] and validated as real numbers
BEFORE any Windows API call -- an out-of-range or non-numeric request
is an ordinary ValueError, not a hard denial (that's the Permission
Engine/pre_permission_check's job elsewhere, not this module's).
"""

def _clamp_percent(value) -> int:
    try:
        num = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"volume/brightness value must be a number, got {value!r}.")
    if num != num:  # NaN
        raise ValueError("volume/brightness value must be a real number, not NaN.")
    return max(0, min(100, round(num)))


# ── Volume (Core Audio IAudioEndpointVolume via comtypes) ──────────────

def _volume_endpoint():
    """
    Returns a live IAudioEndpointVolume COM interface for the default
    audio playback device. Factored into its own function purely so
    tests can monkeypatch app.system_skills._volume_endpoint to a fake
    object exposing GetMasterVolumeLevelScalar/SetMasterVolumeLevelScalar/
    GetMute/SetMute -- the four real methods this module calls.
    """
    import comtypes
    from comtypes import GUID, COMMETHOD, HRESULT, CoCreateInstance, CLSCTX_INPROC_SERVER, IUnknown
    from ctypes import c_float, c_bool, c_uint, c_void_p, POINTER, cast

    CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
    IID_IMMDeviceEnumerator = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
    IID_IMMDevice = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
    IID_IAudioEndpointVolume = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")

    eRender, eMultimedia = 0, 1
    CLSCTX_ALL = CLSCTX_INPROC_SERVER

    class IMMDevice(IUnknown):
        _iid_ = IID_IMMDevice
        _methods_ = [
            COMMETHOD([], HRESULT, "Activate",
                      (["in"], POINTER(GUID), "iid"),
                      (["in"], c_uint, "dwClsCtx"),
                      (["in"], c_void_p, "pActivationParams"),
                      (["out"], POINTER(c_void_p), "ppInterface")),
            COMMETHOD([], HRESULT, "OpenPropertyStore",
                      (["in"], c_uint, "stgmAccess"),
                      (["out"], POINTER(c_void_p), "ppProperties")),
            COMMETHOD([], HRESULT, "GetId",
                      (["out"], POINTER(c_void_p), "ppstrId")),
            COMMETHOD([], HRESULT, "GetState",
                      (["out"], POINTER(c_uint), "pdwState")),
        ]

    class IMMDeviceEnumerator(IUnknown):
        _iid_ = IID_IMMDeviceEnumerator
        _methods_ = [
            COMMETHOD([], HRESULT, "EnumAudioEndpoints",
                      (["in"], c_uint, "dataFlow"),
                      (["in"], c_uint, "dwStateMask"),
                      (["out"], POINTER(c_void_p), "ppDevices")),
            COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint",
                      (["in"], c_uint, "dataFlow"),
                      (["in"], c_uint, "role"),
                      (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint")),
        ]

    class IAudioEndpointVolume(IUnknown):
        _iid_ = IID_IAudioEndpointVolume
        _methods_ = [
            COMMETHOD([], HRESULT, "RegisterControlChangeNotify", (["in"], c_void_p, "pNotify")),
            COMMETHOD([], HRESULT, "UnregisterControlChangeNotify", (["in"], c_void_p, "pNotify")),
            COMMETHOD([], HRESULT, "GetChannelCount", (["out"], POINTER(c_uint), "pnChannelCount")),
            COMMETHOD([], HRESULT, "SetMasterVolumeLevel",
                      (["in"], c_float, "fLevelDB"), (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "SetMasterVolumeLevelScalar",
                      (["in"], c_float, "fLevel"), (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevel", (["out"], POINTER(c_float), "pfLevelDB")),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar", (["out"], POINTER(c_float), "pfLevel")),
            COMMETHOD([], HRESULT, "SetChannelVolumeLevel",
                      (["in"], c_uint, "nChannel"), (["in"], c_float, "fLevelDB"), (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "SetChannelVolumeLevelScalar",
                      (["in"], c_uint, "nChannel"), (["in"], c_float, "fLevel"), (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "GetChannelVolumeLevel",
                      (["in"], c_uint, "nChannel"), (["out"], POINTER(c_float), "pfLevelDB")),
            COMMETHOD([], HRESULT, "GetChannelVolumeLevelScalar",
                      (["in"], c_uint, "nChannel"), (["out"], POINTER(c_float), "pfLevel")),
            COMMETHOD([], HRESULT, "SetMute",
                      (["in"], c_bool, "bMute"), (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "GetMute", (["out"], POINTER(c_bool), "pbMute")),
        ]

    comtypes.CoInitialize()
    enumerator = CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, CLSCTX_ALL)
    device = enumerator.GetDefaultAudioEndpoint(eRender, eMultimedia)
    # 'in' params only -- the 'out' ppInterface is auto-returned by comtypes
    # as a raw c_void_p-shaped value, which we then cast to the real
    # interface pointer type ourselves.
    raw_interface = device.Activate(IID_IAudioEndpointVolume, CLSCTX_ALL, None)
    return cast(raw_interface, POINTER(IAudioEndpointVolume))


def get_volume() -> int:
    """Returns the current system master volume, 0-100."""
    endpoint = _volume_endpoint()
    return round(endpoint.GetMasterVolumeLevelScalar() * 100)


def set_volume(percent) -> dict:
    """Sets the system master volume to `percent` (clamped 0-100). Returns {"volume": <new value>}."""
    clamped = _clamp_percent(percent)
    endpoint = _volume_endpoint()
    endpoint.SetMasterVolumeLevelScalar(clamped / 100.0, None)
    return {"volume": clamped}


def set_mute(muted: bool) -> dict:
    """Mutes or unmutes the system master volume."""
    endpoint = _volume_endpoint()
    endpoint.SetMute(bool(muted), None)
    return {"muted": bool(muted)}


def get_mute() -> bool:
    """Returns whether the system master volume is currently muted."""
    endpoint = _volume_endpoint()
    return bool(endpoint.GetMute())


# ── Brightness (WMI WmiMonitorBrightness(Methods) via win32com.client) ─

def _brightness_methods():
    """
    Returns (instance, wmi_connection) for the primary display's
    WmiMonitorBrightnessMethods. Two values, not one: setting
    brightness real-world requires calling ExecMethod_ on the instance
    with a Params object spawned from the CLASS's method signature
    (wmi_connection.Get(...).Methods_(...).InParameters.SpawnInstance_())
    -- win32com's plain dynamic-dispatch call (instance.WmiSetBrightness(...))
    was tried first and, confirmed live on real hardware, fails with a
    WBEM_E_INVALID_PARAMETER COM error regardless of argument order; the
    ExecMethod_ path below is the one verified to actually work.
    Factored into its own function purely so tests can monkeypatch
    app.system_skills._brightness_methods to a fake (instance, wmi) pair.
    """
    import win32com.client

    wmi = win32com.client.GetObject(r"winmgmts:\\.\root\WMI")
    results = wmi.ExecQuery("SELECT * FROM WmiMonitorBrightnessMethods")
    for item in results:
        return item, wmi
    raise RuntimeError(
        "No WmiMonitorBrightnessMethods instance found -- this display/driver does not "
        "support software brightness control (common for external monitors over DDC/CI "
        "rather than a laptop panel)."
    )


def _brightness_sensor():
    """Same WMI namespace, WmiMonitorBrightness class -- exposes CurrentBrightness for reads."""
    import win32com.client

    wmi = win32com.client.GetObject(r"winmgmts:\\.\root\WMI")
    results = wmi.ExecQuery("SELECT * FROM WmiMonitorBrightness")
    for item in results:
        return item
    raise RuntimeError("No WmiMonitorBrightness instance found -- this display/driver does not report brightness.")


def get_brightness() -> int:
    """Returns the current primary-display brightness, 0-100."""
    sensor = _brightness_sensor()
    return int(sensor.CurrentBrightness)


def set_brightness(percent) -> dict:
    """Sets the primary-display brightness to `percent` (clamped 0-100). Returns {"brightness": <new value>}."""
    clamped = _clamp_percent(percent)
    instance, wmi = _brightness_methods()
    cls = wmi.Get("WmiMonitorBrightnessMethods")
    params = cls.Methods_("WmiSetBrightness").InParameters.SpawnInstance_()
    # Real parameter names confirmed against the live method's own
    # InParameters metadata -- Brightness (0-100) and Timeout (seconds).
    params.Properties_("Brightness").Value = clamped
    params.Properties_("Timeout").Value = 1
    instance.ExecMethod_("WmiSetBrightness", params)
    return {"brightness": clamped}


# ── Media keys (M13) ───────────────────────────────────────────────────
# One fixed virtual media key per action, sent with keybd_event -- the same
# key a keyboard's play/pause button sends, so whatever player currently
# owns media focus reacts. Closed set: the action name maps to exactly one
# of these three VK codes; no other key can be sent from here.
MEDIA_KEYS = {
    "play_pause": 0xB3,  # VK_MEDIA_PLAY_PAUSE
    "next": 0xB0,        # VK_MEDIA_NEXT_TRACK
    "prev": 0xB1,        # VK_MEDIA_PREV_TRACK
}
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002


def _user32():
    import ctypes
    return ctypes.windll.user32


def send_media_key(action: str) -> dict:
    """Presses and releases one media key. Returns {"media_key": action}."""
    vk = MEDIA_KEYS.get(action)
    if vk is None:
        raise ValueError(f"Unknown media action {action!r}; expected one of {sorted(MEDIA_KEYS)}.")
    user32 = _user32()
    user32.keybd_event(vk, 0, _KEYEVENTF_EXTENDEDKEY, 0)
    user32.keybd_event(vk, 0, _KEYEVENTF_EXTENDEDKEY | _KEYEVENTF_KEYUP, 0)
    return {"media_key": action}


# ── Clock (M13) ────────────────────────────────────────────────────────
def _now():
    from datetime import datetime
    return datetime.now().astimezone()


def _hour_minute(dt) -> str:
    hour = dt.hour % 12 or 12
    return f"{hour}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'}"


def current_time() -> dict:
    """Local wall-clock time. Pure read, no I/O beyond the system clock."""
    dt = _now()
    return {"iso": dt.isoformat(timespec="seconds"), "time": _hour_minute(dt),
            "timezone": dt.tzname() or "", "message": f"It's {_hour_minute(dt)}."}


def current_date() -> dict:
    dt = _now()
    spoken = f"{dt.strftime('%A')}, {dt.strftime('%B')} {dt.day}, {dt.year}"
    return {"iso": dt.date().isoformat(), "date": spoken, "message": f"Today is {spoken}."}


# ── undo for volume and brightness (demo review, Part 4) ─────────────────
# The tools return "_undo" (the inverse call + what must still hold); the
# Execution Boundary records it. Rewind refuses if the level was changed since.
_LEVEL_READERS = {"volume": lambda: get_volume(), "brightness": lambda: get_brightness()}
_LEVEL_TOOLS = {"volume": "set_system_volume", "brightness": "set_screen_brightness"}


def level_undo(what: str, before, after) -> dict:
    """The "_undo" block for a volume / brightness change, or {} when nothing changed
    or the old level couldn't be read."""
    if not isinstance(before, int) or before == after:
        return {}
    return {"_undo": {"summary": f"Changed {what} from {before}% to {after}%",
                      "inverse": {"tool_name": _LEVEL_TOOLS[what], "arguments": {"percent": before}},
                      "check": {"kind": "level", "what": what, "after": after}}}


def read_level(what: str):
    try:
        return int(_LEVEL_READERS[what]())
    except Exception:
        return None


def _check_level(check: dict):
    what = check.get("what")
    if what not in _LEVEL_READERS:
        return "I don't know that setting"
    now = read_level(what)
    if now is None:
        return f"I can't read the {what} now, so I left it"
    if abs(now - int(check.get("after") or 0)) > 1:
        return f"The {what} was changed since ({now}%), so I left it"
    return None


try:
    from app import undo_journal as _uj
    _uj.register_check("level", _check_level)
except Exception:  # pragma: no cover - the journal is always importable in the app
    pass
