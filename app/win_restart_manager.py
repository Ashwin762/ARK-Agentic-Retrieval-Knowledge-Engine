"""Branch B2 (blast radius): which apps have a file open, from the Windows
Restart Manager (rstrtmgr.dll), read-only.

Only four Restart Manager calls are used: RmStartSession,
RmRegisterResources, RmGetList and RmEndSession. ARK never asks Restart
Manager to shut down or restart anything, and never opens, signals or ends a
process; it only reads the list of apps that hold the files.

Imports anywhere; off Windows (or if the DLL can't be loaded) every call
raises Unavailable, which the blast radius shows as "not checked"."""
from __future__ import annotations

import os
import sys
import time
from typing import Dict, List, Optional, Sequence

BATCH = 64
ERROR_MORE_DATA = 234
CCH_RM_SESSION_KEY = 32
CCH_RM_MAX_APP_NAME = 255
CCH_RM_MAX_SVC_NAME = 63


class Unavailable(RuntimeError):
    """Restart Manager can't be asked here (not Windows, DLL missing, or an
    error from one of the calls)."""


_api = None


def _load():
    global _api
    if _api is not None:
        return _api
    if sys.platform != "win32":
        raise Unavailable("Restart Manager is only on Windows")
    try:
        import ctypes
        from ctypes import wintypes
    except Exception as e:  # pragma: no cover
        raise Unavailable(f"ctypes isn't available ({type(e).__name__})")

    class RM_UNIQUE_PROCESS(ctypes.Structure):
        _fields_ = [("dwProcessId", wintypes.DWORD), ("ProcessStartTime", wintypes.FILETIME)]

    class RM_PROCESS_INFO(ctypes.Structure):
        _fields_ = [("Process", RM_UNIQUE_PROCESS),
                    ("strAppName", wintypes.WCHAR * (CCH_RM_MAX_APP_NAME + 1)),
                    ("strServiceShortName", wintypes.WCHAR * (CCH_RM_MAX_SVC_NAME + 1)),
                    ("ApplicationType", ctypes.c_int),
                    ("AppStatus", wintypes.ULONG),
                    ("TSSessionId", wintypes.DWORD),
                    ("bRestartable", wintypes.BOOL)]

    try:
        dll = ctypes.WinDLL("rstrtmgr")
    except OSError as e:
        raise Unavailable(f"rstrtmgr.dll couldn't be loaded ({e})")
    start = dll.RmStartSession
    start.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, wintypes.LPWSTR]
    start.restype = wintypes.DWORD
    register = dll.RmRegisterResources
    register.argtypes = [wintypes.DWORD, wintypes.UINT, ctypes.POINTER(wintypes.LPCWSTR),
                         wintypes.UINT, ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p]
    register.restype = wintypes.DWORD
    get_list = dll.RmGetList
    get_list.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT),
                         ctypes.POINTER(RM_PROCESS_INFO), ctypes.POINTER(wintypes.DWORD)]
    get_list.restype = wintypes.DWORD
    end = dll.RmEndSession
    end.argtypes = [wintypes.DWORD]
    end.restype = wintypes.DWORD
    _api = {"ctypes": ctypes, "wintypes": wintypes, "info": RM_PROCESS_INFO,
            "start": start, "register": register, "get_list": get_list, "end": end}
    return _api


def available() -> bool:
    try:
        _load()
        return True
    except Unavailable:
        return False


def _holders(paths: Sequence[str]) -> List[Dict[str, object]]:
    """Apps holding ANY of `paths` (one Restart Manager session)."""
    api = _load()
    ctypes, wintypes = api["ctypes"], api["wintypes"]
    handle = wintypes.DWORD(0)
    key = ctypes.create_unicode_buffer(CCH_RM_SESSION_KEY + 1)
    rc = api["start"](ctypes.byref(handle), 0, key)
    if rc != 0:
        raise Unavailable(f"RmStartSession failed ({rc})")
    try:
        arr = (wintypes.LPCWSTR * len(paths))(*paths)
        rc = api["register"](handle, len(paths), arr, 0, None, 0, None)
        if rc != 0:
            raise Unavailable(f"RmRegisterResources failed ({rc})")
        needed, count = wintypes.UINT(0), wintypes.UINT(0)
        reasons = wintypes.DWORD(0)
        infos = None
        for _ in range(4):
            count = wintypes.UINT(needed.value)
            infos = (api["info"] * max(1, needed.value))()
            rc = api["get_list"](handle, ctypes.byref(needed), ctypes.byref(count), infos, ctypes.byref(reasons))
            if rc == 0:
                break
            if rc != ERROR_MORE_DATA:
                raise Unavailable(f"RmGetList failed ({rc})")
        else:
            raise Unavailable("RmGetList kept asking for more room")
        me = os.getpid()
        out = []
        for i in range(count.value):
            info = infos[i]
            pid = int(info.Process.dwProcessId)
            if pid == me:
                continue                      # ARK itself
            out.append({"pid": pid, "app": info.strAppName or info.strServiceShortName or f"process {pid}"})
        return out
    finally:
        api["end"](handle)


PARALLEL = 8         # Restart Manager allows 64 sessions per user; ARK uses at most this many at once
CHUNK = 8


def open_by(paths: Sequence[str], deadline: Optional[float] = None) -> Dict[str, List[str]]:
    """{path: [app name per holding process]} for the files in `paths` that
    another app has open. Asks Restart Manager about chunks of CHUNK files
    in parallel, then only the chunks with holders file by file (also in
    parallel). A session that finds a holder can take 0.2-0.8 s, so this
    pays that cost twice per open file instead of once per level of a
    bisection, and a plan with nothing open costs one short round. Raises Unavailable, or TimeoutError when the
    deadline passes."""
    from concurrent.futures import ThreadPoolExecutor
    _load()
    out: Dict[str, List[str]] = {}

    def ask(group: List[str]):
        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError("ran out of time")
        return group, _holders(group)

    def check_time():
        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError("ran out of time")

    paths = [p for p in dict.fromkeys(paths) if isinstance(p, str) and p]
    with ThreadPoolExecutor(max_workers=PARALLEL, thread_name_prefix="rm") as pool:
        for i in range(0, len(paths), BATCH):
            check_time()
            batch = paths[i:i + BATCH]
            chunks = [batch[k:k + CHUNK] for k in range(0, len(batch), CHUNK)]
            hit = [g for g, h in pool.map(ask, chunks) if h]
            singles = [[p] for g in hit for p in g] if not (len(hit) == 1 and len(hit[0]) == 1) else hit
            for (p,), holders in pool.map(ask, singles):
                if holders:
                    out[p] = sorted(str(h["app"]) for h in holders)      # one name per holding process
    return out
