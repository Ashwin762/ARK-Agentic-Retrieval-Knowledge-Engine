"""Branch B2 (blast radius): find Windows shortcuts (.lnk) and read their
targets with a pure-Python parser of the documented Shell Link format
([MS-SHLLINK]).

Read-only by construction:
  - no COM, no IShellLink, so nothing can "resolve" (search for, track or
    rewrite) a missing target; a shortcut is only ever read;
  - files are opened for reading, at most 64 KB each;
  - at most MAX_LINKS shortcuts per scan.

Imports and runs anywhere (pure Python); off Windows the default roots are
simply empty."""
from __future__ import annotations

import os
import struct
import time
from typing import Dict, Iterable, List, Optional, Tuple

MAX_LINKS = 2000
MAX_LNK_BYTES = 64 * 1024
HEADER_SIZE = 0x4C
LINK_CLSID = bytes.fromhex("0114020000000000c000000000000046")

# LinkFlags
HAS_ID_LIST = 0x01
HAS_LINK_INFO = 0x02
HAS_NAME = 0x04
HAS_RELATIVE_PATH = 0x08
HAS_WORKING_DIR = 0x10
HAS_ARGUMENTS = 0x20
HAS_ICON_LOCATION = 0x40
IS_UNICODE = 0x80
# LinkInfoFlags
VOLUME_ID_AND_LOCAL_BASE_PATH = 0x01
COMMON_NETWORK_RELATIVE_LINK = 0x02
ENVIRONMENT_BLOCK = 0xA0000001


class LnkError(ValueError):
    pass


def _ansi(raw: bytes) -> str:
    for codec in ("mbcs", "cp1252", "latin-1"):
        try:
            return raw.decode(codec)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("latin-1", "replace")


def _cstr(data: bytes, off: int) -> str:
    end = data.find(b"\x00", off)
    if off <= 0 or off >= len(data) or end < 0:
        return ""
    return _ansi(data[off:end])


def _wstr(data: bytes, off: int) -> str:
    if off <= 0 or off >= len(data):
        return ""
    end = off
    while end + 1 < len(data) and data[end:end + 2] != b"\x00\x00":
        end += 2
    return data[off:end].decode("utf-16-le", "replace")


def parse(data: bytes, lnk_path: Optional[str] = None) -> Dict[str, Optional[str]]:
    """{"target", "relative_path", "working_dir", "how"} from a .lnk file's
    bytes. `how` says where the target came from: "local", "network",
    "environment", "relative" or None (no target found, e.g. a shortcut to a
    shell item such as Control Panel). Raises LnkError if it isn't a .lnk."""
    if len(data) < HEADER_SIZE or struct.unpack_from("<I", data, 0)[0] != HEADER_SIZE \
            or data[4:20] != LINK_CLSID:
        raise LnkError("not a shell link")
    flags = struct.unpack_from("<I", data, 20)[0]
    pos = HEADER_SIZE
    if flags & HAS_ID_LIST:
        if pos + 2 > len(data):
            raise LnkError("truncated id list")
        pos += 2 + struct.unpack_from("<H", data, pos)[0]
    target, how = None, None
    if flags & HAS_LINK_INFO:
        if pos + 28 > len(data):
            raise LnkError("truncated link info")
        info = data[pos:]
        size, header, li_flags, _vol, base_off, net_off, suffix_off = struct.unpack_from("<7I", info, 0)
        info = info[:size]
        base_u = suffix_u = 0
        if header >= 0x24 and len(info) >= 0x24:
            base_u, suffix_u = struct.unpack_from("<2I", info, 28)
        suffix = _wstr(info, suffix_u) if suffix_u else _cstr(info, suffix_off)
        if li_flags & VOLUME_ID_AND_LOCAL_BASE_PATH:
            base = _wstr(info, base_u) if base_u else _cstr(info, base_off)
            if base:
                target, how = base + suffix, "local"
        if target is None and li_flags & COMMON_NETWORK_RELATIVE_LINK and 0 < net_off < len(info):
            net = info[net_off:]
            if len(net) >= 20:
                _size, _nflags, name_off, _dev_off, _prov = struct.unpack_from("<5I", net, 0)
                name = ""
                if name_off > 0x14 and len(net) >= 28:
                    name_u = struct.unpack_from("<I", net, 20)[0]
                    name = _wstr(net, name_u)
                if not name:
                    name = _cstr(net, name_off)
                if name:
                    target = name.rstrip("\\") + ("\\" + suffix if suffix else "")
                    how = "network"
        pos += size
    strings: Dict[str, str] = {}
    unicode = bool(flags & IS_UNICODE)
    for flag, key in ((HAS_NAME, "name"), (HAS_RELATIVE_PATH, "relative_path"), (HAS_WORKING_DIR, "working_dir"),
                      (HAS_ARGUMENTS, "arguments"), (HAS_ICON_LOCATION, "icon")):
        if not flags & flag:
            continue
        if pos + 2 > len(data):
            raise LnkError("truncated string data")
        count = struct.unpack_from("<H", data, pos)[0]
        pos += 2
        width = 2 if unicode else 1
        raw = data[pos:pos + count * width]
        strings[key] = raw.decode("utf-16-le", "replace") if unicode else _ansi(raw)
        pos += count * width
    if target is None:                       # ExtraData: EnvironmentVariableDataBlock
        while pos + 8 <= len(data):
            bsize, sig = struct.unpack_from("<2I", data, pos)
            if bsize < 8:
                break
            if sig == ENVIRONMENT_BLOCK and bsize >= 8 + 260 + 520:
                block = data[pos + 8:pos + bsize]
                wide = block[260:780].decode("utf-16-le", "replace").split("\x00", 1)[0]
                narrow = _ansi(block[:260].split(b"\x00", 1)[0])
                value = wide or narrow
                if value:
                    target, how = os.path.expandvars(value), "environment"
                break
            pos += bsize
    rel = strings.get("relative_path")
    if target is None and rel:
        base = os.path.dirname(lnk_path) if lnk_path else ""
        target, how = os.path.normpath(os.path.join(base, rel)), "relative"
    return {"target": target, "relative_path": rel, "working_dir": strings.get("working_dir"), "how": how}


def read(lnk_path: str) -> Dict[str, Optional[str]]:
    with open(lnk_path, "rb") as f:          # read-only
        data = f.read(MAX_LNK_BYTES + 1)
    if len(data) > MAX_LNK_BYTES:
        raise LnkError("bigger than a shortcut should be")
    return parse(data, lnk_path)


def _shell_folder(hive_name: str, value: str) -> Optional[str]:
    """A known folder's real location from the registry ("User Shell
    Folders"), which follows redirection (e.g. a Desktop moved into
    OneDrive). Read-only; None if it isn't set."""
    try:
        import winreg
    except ImportError:
        return None
    hive = winreg.HKEY_CURRENT_USER if hive_name == "HKCU" else winreg.HKEY_LOCAL_MACHINE
    try:
        with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
            raw, _ = winreg.QueryValueEx(k, value)
    except OSError:
        return None
    path = os.path.expandvars(str(raw)) if raw else ""
    return path if os.path.isabs(path) else None


def default_roots() -> List[Tuple[str, bool]]:
    """(folder, recursive) where shortcuts usually live: Desktop (user and
    public), Start Menu (user and all users), Quick Launch, Recent -- at
    their real (possibly redirected) locations, plus the usual defaults."""
    if os.name != "nt":
        return []
    env = os.environ
    home, appdata = env.get("USERPROFILE", ""), env.get("APPDATA", "")
    public, programdata = env.get("PUBLIC", ""), env.get("PROGRAMDATA", "")
    roots = [(_shell_folder("HKCU", "Desktop"), True), (os.path.join(home, "Desktop"), True),
             (_shell_folder("HKLM", "Common Desktop"), True), (os.path.join(public, "Desktop"), True),
             (_shell_folder("HKCU", "Start Menu"), True), (os.path.join(appdata, r"Microsoft\Windows\Start Menu"), True),
             (_shell_folder("HKLM", "Common Start Menu"), True),
             (os.path.join(programdata, r"Microsoft\Windows\Start Menu"), True),
             (os.path.join(appdata, r"Microsoft\Internet Explorer\Quick Launch"), True),
             (_shell_folder("HKCU", "Recent"), False), (os.path.join(appdata, r"Microsoft\Windows\Recent"), False)]
    out, seen = [], set()
    for p, r in roots:
        if p and os.path.isabs(p) and os.path.normcase(os.path.normpath(p)) not in seen:
            seen.add(os.path.normcase(os.path.normpath(p)))
            out.append((p, r))
    return out


def find_links(roots: Iterable[Tuple[str, bool]], deadline: Optional[float] = None,
               cap: int = MAX_LINKS) -> Tuple[List[str], bool]:
    """Up to `cap` .lnk paths under `roots`, in the order given (put the most
    relevant first). Returns (links, complete); complete is False when the
    cap or the deadline stopped the scan early."""
    out: List[str] = []
    seen = set()
    for root, recursive in roots:
        stack = [root]
        while stack:
            folder = stack.pop()
            key = os.path.normcase(os.path.normpath(folder))
            if key in seen:
                continue
            seen.add(key)
            try:
                entries = list(os.scandir(folder))
            except OSError:
                continue
            for e in entries:
                if deadline is not None and time.monotonic() > deadline:
                    return out, False
                try:
                    if e.is_dir(follow_symlinks=False):
                        if recursive:
                            stack.append(e.path)
                    elif e.name.lower().endswith(".lnk"):
                        out.append(e.path)
                        if len(out) >= cap:
                            return out, False
                except OSError:
                    continue
    return out, True


def scan(roots: Iterable[Tuple[str, bool]], deadline: Optional[float] = None,
         cap: int = MAX_LINKS) -> Dict[str, object]:
    """{"links": [(lnk_path, target or None)], "complete": bool, "scanned": n,
    "unreadable": n}."""
    from concurrent.futures import ThreadPoolExecutor
    paths, complete = find_links(roots, deadline, cap)
    late = [False]

    def one(p):
        if deadline is not None and time.monotonic() > deadline:
            late[0] = True
            return None
        try:
            return (p, read(p).get("target"))
        except (OSError, LnkError, struct.error):
            return (p, LnkError)
    links, unreadable = [], 0
    if paths:
        # opening a file is the slow part (antivirus looks at each one): read several at a time
        with ThreadPoolExecutor(max_workers=8, thread_name_prefix="lnk") as pool:
            for got in pool.map(one, paths):
                if got is None:
                    continue
                if got[1] is LnkError:
                    unreadable += 1
                else:
                    links.append(got)
    if late[0]:
        complete = False
    return {"links": links, "complete": complete, "scanned": len(links) + unreadable, "unreadable": unreadable}
