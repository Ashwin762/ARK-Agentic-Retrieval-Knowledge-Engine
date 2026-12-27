"""
Keep the assistant's CPU work on fast cores.

Measured on this project's dev machine (i9-13900H hybrid P/E cores,
Windows 11, Balanced plan): with Windows power throttling ("EcoQoS")
allowed, a background process like the tray assistant ran faster-whisper
base.en at ~1300-1650 ms per short command; opted out, the same clip took
~650-850 ms. Throttling is applied to processes Windows considers
background/idle -- exactly the tray assistant sitting quietly through a
long spoken reply -- which is why STT spiked on the turns after one.

disable_power_throttling() opts this process out of execution-speed
throttling (SetProcessInformation / ProcessPowerThrottling). It changes no
system setting, only this process's QoS, and never raises.
"""

import ctypes
import sys

PROCESS_POWER_THROTTLING_CURRENT_VERSION = 1
PROCESS_POWER_THROTTLING_EXECUTION_SPEED = 0x1
PROCESS_INFORMATION_CLASS_POWER_THROTTLING = 4  # ProcessPowerThrottling


class _PowerThrottlingState(ctypes.Structure):
    _fields_ = [("Version", ctypes.c_ulong), ("ControlMask", ctypes.c_ulong), ("StateMask", ctypes.c_ulong)]


def disable_power_throttling(kernel32=None) -> bool:
    """Returns True if Windows accepted the opt-out."""
    if kernel32 is None:
        if sys.platform != "win32":
            return False
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.GetCurrentProcess.restype = ctypes.c_void_p
            kernel32.SetProcessInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
        except Exception:
            return False
    state = _PowerThrottlingState(
        PROCESS_POWER_THROTTLING_CURRENT_VERSION,
        PROCESS_POWER_THROTTLING_EXECUTION_SPEED,  # we control execution speed...
        0,                                          # ...and ask for it NOT to be throttled
    )
    try:
        return bool(kernel32.SetProcessInformation(
            kernel32.GetCurrentProcess(), PROCESS_INFORMATION_CLASS_POWER_THROTTLING,
            ctypes.byref(state), ctypes.sizeof(state)))
    except Exception:
        return False
