"""
R3 Preview (docs/proposal_rewind.md section 1): a plan-level dry run.

Every reversible tool has a dry run here: a pure function that computes the
exact change the tool would make -- final names including "(2)", sizes,
Recycle Bin eligibility, window rectangles, setting values -- without
changing anything. Dry runs read the real system through a World overlay,
so a whole plan can be simulated step by step: step 5 sees the folder step 1
creates and the name step 3 takes.

build_preview() turns a plan into ONE card: counts by action type, the
folders/apps/settings affected, each step's decision from the same
permission check execution uses (runs / asks / refused), steps "decided
after step N" when they depend on an earlier step's output, and a red line
on any step whose target came from untrusted content (app.taint provenance).

At execution, the Execution Boundary re-runs each approved step's dry run on
the real system and compares it with what was approved (differences()); if
anything differs, the step pauses and asks again with the difference shown.

Nothing here writes to disk, windows or settings (tests/test_preview_r3.py
checks the module structurally).
"""

import hashlib
import json
import ntpath
import os
from typing import Any, Callable, Dict, List, Optional, Tuple

# ── the overlay ─────────────────────────────────────────────────────────


def _n(p: str) -> str:
    return ntpath.normcase(ntpath.normpath(p))


class World:
    """The real system plus the changes earlier plan steps would make."""

    def __init__(self):
        self.over: Dict[str, Dict[str, Any]] = {}     # normcase -> {"path", "kind", "size"}
        self.gone: List[str] = []                     # normcase prefixes removed
        self.windows: Dict[int, Dict[str, Any]] = {}
        self.front: Optional[str] = None
        self.settings: Dict[str, str] = {}
        self.origin: Dict[str, str] = {}              # normcase overlay path -> the real file it came from
        self.launched: Dict[str, str] = {}            # window image -> app id an earlier step opens (Part 4)

    def _hidden(self, n: str) -> bool:
        return any(n == g or n.startswith(g + "\\") for g in self.gone)

    def exists(self, p: str) -> bool:
        n = _n(p)
        if n in self.over:
            return True
        if self._hidden(n):
            return False
        return os.path.exists(p)

    def isdir(self, p: str) -> bool:
        n = _n(p)
        if n in self.over:
            return self.over[n]["kind"] == "dir"
        if self._hidden(n):
            return False
        return os.path.isdir(p)

    def walk(self, p: str) -> List[Tuple[str, str, Optional[int]]]:
        """(relative path, kind, size) for p itself ("") and everything under it."""
        n = _n(p)
        out: Dict[str, Tuple[str, str, Optional[int]]] = {}
        if not self._hidden(n) and os.path.exists(p):
            if os.path.isdir(p):
                out[""] = ("", "dir", None)
                for base, dirs, files in os.walk(p):
                    for d in dirs:
                        full = os.path.join(base, d)
                        if not self._hidden(_n(full)):
                            rel = os.path.relpath(full, p)
                            out[_n(rel)] = (rel, "dir", None)
                    for f in files:
                        full = os.path.join(base, f)
                        if not self._hidden(_n(full)):
                            rel = os.path.relpath(full, p)
                            out[_n(rel)] = (rel, "file", os.path.getsize(full))
            else:
                out[""] = ("", "file", os.path.getsize(p))
        for key, e in self.over.items():
            if key == n:
                out[""] = ("", e["kind"], e["size"])
            elif key.startswith(n + "\\"):
                rel = os.path.relpath(e["path"], p)
                out[_n(rel)] = (rel, e["kind"], e["size"])
        return sorted(out.values(), key=lambda t: _n(t[0]))

    def add(self, path: str, kind: str, size: Optional[int]) -> None:
        self.over[_n(path)] = {"path": path, "kind": kind, "size": size}
        self.origin.pop(_n(path), None)

    def real(self, path: str) -> Optional[str]:
        """The file on disk whose bytes `path` holds at this point of the plan
        (None for something an earlier step creates)."""
        n = _n(path)
        if n in self.over:
            return self.origin.get(n)
        if self._hidden(n):
            return None
        return path

    def drop(self, path: str) -> None:
        n = _n(path)
        self.gone.append(n)
        for key in [k for k in self.over if k == n or k.startswith(n + "\\")]:
            del self.over[key]
        for key in [k for k in self.origin if k == n or k.startswith(n + "\\")]:
            del self.origin[key]

    def add_tree(self, root: str, items: List[Tuple[str, str, Optional[int]]], source: Optional[str] = None) -> None:
        for rel, kind, size in items:
            target = os.path.normpath(os.path.join(root, rel)) if rel else root
            real = self.real(os.path.normpath(os.path.join(source, rel)) if rel else source) if source else None
            self.add(target, kind, size)
            if real:
                self.origin[_n(target)] = real


class PreviewError(Exception):
    pass


MAX_STAMPED_FILES = 200

# Cloud placeholders (OneDrive and other sync clients' "online-only" files):
# opening one for reading downloads it, so the preview never does.
FILE_ATTRIBUTE_OFFLINE = 0x1000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
PLACEHOLDER_ATTRS = FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_RECALL_ON_OPEN | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
ONLINE_ONLY_NOTE = "previewed only (online-only file)"


def online_only(st: os.stat_result) -> bool:
    """True for a cloud placeholder (from its attributes; nothing is opened)."""
    return bool(getattr(st, "st_file_attributes", 0) & PLACEHOLDER_ATTRS)


def _stamps(w: World, path: str, items, online: Optional[List[str]] = None) -> Dict[str, List[Any]]:
    """Undo-style fingerprints (size, mtime_ns, sha256 of the first 64 KB;
    app.file_ops.fingerprint) of the real files a step would act on, so the
    boundary's drift check also catches a same-size edit.

    A cloud placeholder is never opened for reading: its stamp is metadata
    only ([size, mtime_ns, None]) and its name goes into `online`."""
    from app import file_ops
    out: Dict[str, List[Any]] = {}
    for rel, kind, _ in [i for i in items if i[1] == "file"][:MAX_STAMPED_FILES]:
        real = w.real(os.path.normpath(os.path.join(path, rel)) if rel else path)
        if not real:
            continue
        try:
            st = os.stat(real)
            if online_only(st):
                out[rel] = [st.st_size, st.st_mtime_ns, None]
                if online is not None:
                    online.append(rel)
                continue
            fp = file_ops.fingerprint(real)
        except OSError:
            continue
        if fp.get("kind") == "file":
            out[rel] = [fp["size"], fp["mtime_ns"], fp["head_sha256"]]
    return out


def _with_online(change: Dict[str, Any], online: List[str]) -> Dict[str, Any]:
    if online:                    # only when there are any: other cards' digests don't change
        change["online_only"] = online[:50]
    return change


def _unique(w: World, path: str) -> str:
    """file_ops.unique_path, against the overlay."""
    if not w.exists(path):
        return path
    folder, name = os.path.split(path)
    stem, ext = os.path.splitext(name)
    if w.isdir(path):
        stem, ext = name, ""
    k = 2
    while True:
        candidate = os.path.join(folder, f"{stem} ({k}){ext}")
        if not w.exists(candidate):
            return candidate
        k += 1


def _resolve(value: Any, name: str = "path") -> str:
    from app import file_ops
    try:
        return file_ops.resolve(value, name)
    except file_ops.FileOpError as e:
        raise PreviewError(str(e))


# ── file dry runs ───────────────────────────────────────────────────────
def _recycle_ok(w: World, path: str, items) -> Tuple[bool, str]:
    from app import file_ops
    name = os.path.basename(path.rstrip("\\/")) or path
    if path.startswith("\\\\"):
        return False, f"{name} is on a network drive"
    root = os.path.splitdrive(path)[0] + "\\"
    if file_ops._drive_type(root) != file_ops.DRIVE_FIXED:
        return False, f"{name} isn't on a fixed local drive"
    settings = file_ops.bin_settings(root)
    if not settings["enabled"]:
        return False, settings["why"]
    size = sum(s or 0 for _, k, s in items if k == "file")
    if size > settings["max_bytes"]:
        return False, f"{name} is bigger than the Recycle Bin allows"
    return True, ""


def dr_create_file(a: Dict[str, Any], w: World) -> Dict[str, Any]:
    target = _unique(w, _resolve(a.get("path")))
    if not w.isdir(os.path.dirname(target)):
        raise PreviewError(f"The folder {os.path.dirname(target)} doesn't exist.")
    size = len((a.get("text") or "").encode("utf-8"))
    w.add(target, "file", size)
    return {"kind": "file_create", "path": target, "size": size}


def dr_create_folder(a: Dict[str, Any], w: World) -> Dict[str, Any]:
    target = _unique(w, _resolve(a.get("path")))
    if not w.isdir(os.path.dirname(target)):
        raise PreviewError(f"The folder {os.path.dirname(target)} doesn't exist.")
    w.add(target, "dir", None)
    return {"kind": "dir_create", "path": target}


def _case_only(w: World, source: str, target: str) -> bool:
    """file_ops.is_case_only_rename, against the overlay: the same item
    (same key) with only the case of its name changed."""
    s, t = ntpath.normpath(source), ntpath.normpath(target)
    cur = w.over.get(_n(s), {}).get("path") or s           # the name as earlier steps left it
    return _n(s) == _n(t) and ntpath.normpath(cur) != t and w.exists(s)


def _case_rename(w: World, source: str, target: str, items) -> None:
    """A rename in place that only changes case: same item, new spelling."""
    reals = {rel: w.real(os.path.normpath(os.path.join(source, rel)) if rel else source) for rel, _, _ in items}
    w.drop(source)
    w.add_tree(target, items)
    for rel, real in reals.items():
        if real:
            w.origin[_n(os.path.normpath(os.path.join(target, rel)) if rel else target)] = real


def _asked(w: World, source: str, destination: str, raw: Any) -> str:
    """file_ops.move_file keeps the case asked for in a case-only rename
    (the resolved path has the case on disk)."""
    asked = os.path.abspath(str(raw).strip().strip('"'))
    if _case_only(w, source, asked):
        return os.path.join(os.path.dirname(destination), os.path.basename(asked.rstrip("\\/")))
    return destination


def _dest(w: World, source: str, destination: str) -> str:
    if _case_only(w, source, destination):
        return destination
    return os.path.join(destination, os.path.basename(source.rstrip("\\/"))) if w.isdir(destination) else destination


def dr_copy_file(a: Dict[str, Any], w: World) -> Dict[str, Any]:
    source = _resolve(a.get("source"), "source")
    if not w.exists(source):
        raise PreviewError(f"There's no {source}.")
    target = _unique(w, _dest(w, source, _resolve(a.get("destination"), "destination")))
    _resolve(target, "destination")
    items = w.walk(source)
    online: List[str] = []
    stamps = _stamps(w, source, items, online)
    w.add_tree(target, items)
    return _with_online({"kind": "copy", "source": source, "path": target, "items": items, "stamps": stamps}, online)


def dr_move_file(a: Dict[str, Any], w: World) -> Dict[str, Any]:
    source = _resolve(a.get("source"), "source")
    if not w.exists(source):
        raise PreviewError(f"There's no {source}.")
    wanted = _dest(w, source, _asked(w, source, _resolve(a.get("destination"), "destination"), a.get("destination")))
    case_only = _case_only(w, source, wanted)
    if a.get("if_exists", "rename") == "fail":
        if w.exists(wanted) and not case_only:
            raise PreviewError(f"Something is already at {wanted}.")
        target = wanted
    else:
        target = wanted if case_only else _unique(w, wanted)
    _resolve(target, "destination")
    if not w.isdir(os.path.dirname(target)):
        raise PreviewError(f"The folder {os.path.dirname(target)} doesn't exist.")
    items = w.walk(source)
    cross = os.path.splitdrive(source)[0].lower() != os.path.splitdrive(target)[0].lower()
    kept = False
    if cross:
        ok, _ = _recycle_ok(w, source, items)
        kept = not ok
    online: List[str] = []
    stamps = _stamps(w, source, items, online)
    if case_only:
        _case_rename(w, source, target, items)
    else:
        w.add_tree(target, items, source=source)
        if not kept:
            w.drop(source)
    return _with_online({"kind": "move", "source": source, "path": target, "items": items, "cross_volume": cross,
                         "source_kept": kept, "stamps": stamps}, online)


def dr_rename_file(a: Dict[str, Any], w: World) -> Dict[str, Any]:
    import re
    path = _resolve(a.get("path"))
    if not w.exists(path):
        raise PreviewError(f"There's no {path}.")
    new_name = a.get("new_name")
    if not isinstance(new_name, str) or re.search(r"[\\/:*?\"<>|]", new_name) or new_name.strip() in ("", ".", ".."):
        raise PreviewError("new_name must be a plain file name.")
    wanted = os.path.join(os.path.dirname(path), new_name.strip())
    case_only = _case_only(w, path, wanted)
    target = wanted if case_only else _unique(w, wanted)
    items = w.walk(path)
    online: List[str] = []
    stamps = _stamps(w, path, items, online)
    if case_only:
        _case_rename(w, path, target, items)
    else:
        w.add_tree(target, items, source=path)
        w.drop(path)
    return _with_online({"kind": "move", "source": path, "path": target, "items": items, "cross_volume": False,
                         "source_kept": False, "stamps": stamps}, online)


def dr_recycle_file(a: Dict[str, Any], w: World) -> Dict[str, Any]:
    path = _resolve(a.get("path"))
    if not w.exists(path):
        raise PreviewError(f"There's no {os.path.basename(path)} to recycle.")
    items = w.walk(path)
    ok, reason = _recycle_ok(w, path, items)
    online: List[str] = []
    stamps = _stamps(w, path, items, online)
    if ok:
        w.drop(path)
    return _with_online({"kind": "recycle", "path": path, "items": items, "eligible": ok, "reason": reason or None,
                         "stamps": stamps}, online)


def dr_restore_from_recycle_bin(a: Dict[str, Any], w: World) -> Dict[str, Any]:
    original = _resolve(a.get("original_path"), "original_path")
    target = _unique(w, original)
    bin_item = a.get("bin_item")
    size = os.path.getsize(bin_item) if isinstance(bin_item, str) and os.path.isfile(bin_item) else None
    w.add(target, "file" if size is not None else "dir", size)
    return {"kind": "restore", "path": target}


# ── window dry runs ─────────────────────────────────────────────────────
def _window(a: Dict[str, Any], w: World):
    from app import windows_control as wc
    try:
        with wc._physical_pixels():
            target = wc.resolve_target(a.get("process_image"), a.get("window_id"))
            hwnd = target["hwnd"]
            state = w.windows.get(hwnd) or {"rect": wc._rect(hwnd), "state": wc._state(hwnd),
                                            "normal": wc._get_placement(hwnd)["normal"]}
    except wc.WindowControlError as e:
        raise PreviewError(str(e))
    return wc, hwnd, os.path.basename(target["image"]).lower(), dict(state)


def _place(w: World, hwnd: int, image: str, before: Dict[str, Any], rect, state) -> Dict[str, Any]:
    after = {"rect": list(rect) if rect else None, "state": state, "normal": before.get("normal")}
    if state == "normal" and rect:
        after["normal"] = list(rect)
    w.windows[hwnd] = after
    return {"kind": "window", "program": image, "window_id": hwnd,
            "before": {"rect": before["rect"], "state": before["state"]},
            "after": {"rect": after["rect"], "state": state}}


def _normal_size(before):
    l, t, r, b = before["rect"] if before["state"] == "normal" else before["normal"]
    return r - l, b - t


def dr_move_window(a, w):
    wc, hwnd, image, before = _window(a, w)
    width, height = _normal_size(before)
    x, y = int(a["x"]), int(a["y"])
    return _place(w, hwnd, image, before, [x, y, x + width, y + height], "normal")


def dr_resize_window(a, w):
    wc, hwnd, image, before = _window(a, w)
    l, t, _, _ = before["rect"] if before["state"] == "normal" else before["normal"]
    return _place(w, hwnd, image, before, [l, t, l + int(a["width"]), t + int(a["height"])], "normal")


def dr_snap_window(a, w):
    planned = _planned_window(a, w)
    if planned is not None:
        return planned
    wc, hwnd, image, before = _window(a, w)
    position = a.get("position")
    if position == "maximize":
        return _place(w, hwnd, image, before, None, "maximized")
    with wc._physical_pixels():
        L, T, R, B = wc._work_area(hwnd)
        ml, mt, mr, mb = wc._frame_margins(hwnd)
    W, H = R - L, B - T
    boxes = {"left": (L, T, W // 2, H), "right": (L + W // 2, T, W - W // 2, H),
             "top_left": (L, T, W // 2, H // 2), "top_right": (L + W // 2, T, W - W // 2, H // 2),
             "bottom_left": (L, T + H // 2, W // 2, H - H // 2),
             "bottom_right": (L + W // 2, T + H // 2, W - W // 2, H - H // 2),
             "center": (L + W // 6, T + H // 6, W * 2 // 3, H * 2 // 3)}
    if position not in boxes:
        raise PreviewError("Unknown snap position.")
    x, y, cx, cy = boxes[position]
    return _place(w, hwnd, image, before, [x - ml, y - mt, x - ml + cx + ml + mr, y - mt + cy + mt + mb], "normal")


def dr_set_window_state(a, w):
    planned = _planned_window(a, w)
    if planned is not None:
        return planned
    wc, hwnd, image, before = _window(a, w)
    state = a.get("state")
    rect = before["normal"] if state == "normal" else None
    return _place(w, hwnd, image, before, rect, state)


def dr_restore_window_placement(a, w):
    wc, hwnd, image, before = _window(a, w)
    p = a.get("placement") or {}
    show = p.get("showCmd")
    state = {1: "normal", 2: "minimized", 3: "maximized", 9: "normal"}.get(show, "normal")
    normal = list(p.get("normal") or before.get("normal") or [])
    # windows_control._set_placement: SetWindowPlacement puts a normal window at
    # rcNormalPosition, then (showCmd 1 only) SetWindowPos to the saved rect;
    # a minimized/maximized window's rect is Windows' own.
    rect = (p.get("rect") or normal) if show == 1 else (normal if state == "normal" else None)
    change = _place(w, hwnd, image, before, rect, state)
    w.windows[hwnd]["normal"] = list(rect) if state == "normal" and rect else normal
    return change


def dr_focus_window(a, w):
    wc, hwnd, image, before = _window(a, w)
    w.front = image
    restores = before["state"] == "minimized"      # bringing a minimized window forward restores it
    if restores:
        w.windows[hwnd] = {"rect": list(before["normal"]), "state": "normal", "normal": list(before["normal"])}
    return {"kind": "focus", "program": image, "window_id": hwnd, "restores": restores}


def dr_close_window(a, w):
    wc, hwnd, image, before = _window(a, w)
    return {"kind": "close", "program": image, "window_id": hwnd, "irreversible": True}


# ── device dry runs ─────────────────────────────────────────────────────
def _setting(name: str, new: str, w: World) -> Dict[str, Any]:
    from app import system_settings as ss
    before = w.settings.get(name) or ss._READERS[name]()
    if before == "unsupported":
        raise PreviewError(f"{name.replace('_', ' ')} control isn't supported on this Windows version.")
    w.settings[name] = new
    return {"kind": "setting", "setting": name, "before": before, "after": new, "changed": before != new}


def dr_set_wifi(a, w):
    return _setting("wifi", "on" if a.get("on") else "off", w)


def dr_set_bluetooth(a, w):
    return _setting("bluetooth", "on" if a.get("on") else "off", w)


def dr_set_focus_assist(a, w):
    return _setting("focus_assist", a.get("mode"), w)


def dr_set_power_mode(a, w):
    return _setting("power_mode", a.get("mode"), w)


# ── demo review, Part 4: setups (open apps, lay out their windows, levels) ──
WINDOW_IMAGES = {"calc": "calculatorapp.exe"}      # apps whose window belongs to another program


def window_image(app: Dict[str, Any]) -> str:
    """The program whose window a known app opens (what snap_window targets)."""
    return WINDOW_IMAGES.get(app.get("id"), os.path.basename(str(app.get("path") or "")).lower())


def dr_launch_known_application(a, w):
    from app.known_apps_config import get_known_app
    app = get_known_app(str(a.get("app_id") or ""))
    if app is None:
        raise PreviewError("That app isn't in the known-app list.")
    image = window_image(app)
    w.launched[image] = app["id"]
    return {"kind": "launch", "app": app["id"], "label": app.get("label") or app["id"], "program": image,
            "irreversible": True, "irreversible_text": f"opens {app.get('label') or app['id']}; "
                                                       "rewind won't close it"}


def _planned_window(a, w):
    """A layout step for a window an earlier step of this plan opens: it doesn't
    exist yet, so the card says where it goes (the drift check then compares
    only the program and the place, see differences())."""
    image = str(a.get("process_image") or "").lower()
    if image not in w.launched:
        return None
    return {"kind": "window_planned", "program": image, "position": a.get("position"),
            "state": a.get("state"), "opened_by": w.launched[image]}


def _level(what: str, a, w):
    from app import system_skills
    new = max(0, min(100, int(round(float(a.get("percent"))))))
    before = w.settings.get(what)
    if before is None:
        before = system_skills.read_level(what)
    if before is None:
        raise PreviewError(f"I can't read the {what} on this computer.")
    w.settings[what] = new
    return {"kind": "setting", "setting": what, "before": f"{int(before)}%", "after": f"{new}%",
            "changed": int(before) != new}


def dr_set_system_volume(a, w):
    return _level("volume", a, w)


def dr_set_screen_brightness(a, w):
    return _level("brightness", a, w)


def dr_open_link(a, w):
    """Demo voice, Part 2: what a fixed-template link opens (no network here;
    the YouTube/Netflix lookup happens when the step runs)."""
    site, kind, q = a.get("site"), a.get("kind"), str(a.get("query") or "")
    if site == "spotify":
        what = "Spotify" if kind == "app" else f"Spotify search: {q}"
    elif site in ("youtube", "netflix") and kind == "find":
        what = f"{site.title()}: {q}"
    elif site == "saved":
        what = str(a.get("name") or "")
    else:
        raise PreviewError("That isn't a link ARK knows how to build.")
    return {"kind": "open_link", "site": site, "what": what, "irreversible": True,
            "irreversible_text": f"opens {what}; rewind won't close it"}


def dr_compose_email(a, w):
    from app.quick_commands import QuickCommandError, valid_address
    try:
        to = valid_address(a.get("to"))
    except QuickCommandError as e:
        raise PreviewError(str(e))
    return {"kind": "email_draft", "to": to, "subject": str(a.get("subject") or ""),
            "spoken_address": bool(a.get("spoken_address")), "irreversible": True,
            "irreversible_text": "opens a Gmail draft; you press Send, ARK never does"}


def dr_media_control(a, w):
    return {"kind": "media", "action": a.get("action"), "app": a.get("app") or ""}


DRY_RUNS: Dict[str, Callable[[Dict[str, Any], World], Dict[str, Any]]] = {
    "create_file": dr_create_file, "create_folder": dr_create_folder, "copy_file": dr_copy_file,
    "move_file": dr_move_file, "rename_file": dr_rename_file, "recycle_file": dr_recycle_file,
    "restore_from_recycle_bin": dr_restore_from_recycle_bin,
    "move_window": dr_move_window, "resize_window": dr_resize_window, "snap_window": dr_snap_window,
    "set_window_state": dr_set_window_state, "restore_window_placement": dr_restore_window_placement,
    "focus_window": dr_focus_window, "close_window": dr_close_window,
    "set_wifi": dr_set_wifi, "set_bluetooth": dr_set_bluetooth, "set_focus_assist": dr_set_focus_assist,
    "set_power_mode": dr_set_power_mode,
    "launch_known_application": dr_launch_known_application,
    "set_system_volume": dr_set_system_volume, "set_screen_brightness": dr_set_screen_brightness,
    "open_link": dr_open_link, "compose_email": dr_compose_email, "media_control": dr_media_control,
}
DISCOVERY_TOOLS = frozenset({"list_window_controls"})   # later steps are planned from its output


def dry_run(tool_name: str, arguments: Dict[str, Any], world: Optional[World] = None) -> Dict[str, Any]:
    """One step's change on the real system (or the overlay). Problems come
    back as {"problem": ...}, never as an exception."""
    fn = DRY_RUNS.get(tool_name)
    if fn is None:
        return {"kind": "unpreviewable"}
    try:
        return fn(dict(arguments or {}), world if world is not None else World())
    except PreviewError as e:
        return {"kind": "problem", "problem": str(e)}
    except Exception as e:  # a dry run must never break the caller
        return {"kind": "problem", "problem": f"couldn't preview ({type(e).__name__})"}


# ── comparing (the boundary's drift check) ──────────────────────────────
def _canon(change: Dict[str, Any]) -> Any:
    def fix(v):
        if isinstance(v, str) and (":\\" in v or v.startswith("\\\\")):
            return _n(v)
        if isinstance(v, (list, tuple)):
            return [fix(x) for x in v]
        if isinstance(v, dict):
            return {k: fix(x) for k, x in v.items()}
        return v
    return fix(change)


def _item_differences(approved: Dict[str, Any], now: Dict[str, Any]) -> List[str]:
    """Per file: added / gone / size changed (items are (relpath, kind, size))."""
    base = approved.get("source") or approved.get("path") or now.get("source") or now.get("path") or ""

    def table(change):
        return {str(i[0]): (i[1], i[2]) for i in (change.get("items") or []) if isinstance(i, (list, tuple)) and len(i) == 3}

    a, b = table(approved), table(now)
    out = []
    for rel in sorted(set(a) | set(b)):
        name = os.path.join(base, rel) if rel else base
        if rel not in b:
            out.append(f"{name} is gone")
        elif rel not in a:
            out.append(f"{name} is new")
        elif a[rel] != b[rel]:
            (ka, sa), (kb, sb) = a[rel], b[rel]
            out.append(f"{name}: {sa} bytes when approved, {sb} bytes now" if ka == kb
                       else f"{name}: was a {ka}, now a {kb}")
    return out[:20] or ["the files it would affect changed"]


def _stamp_differences(approved: Dict[str, Any], now: Dict[str, Any]) -> List[str]:
    """Files whose fingerprint changed although name and size didn't (a size
    change is already reported by _item_differences). Only files stamped in
    both are compared: something an earlier step created has no approved stamp."""
    sa, sb = approved.get("stamps") or {}, now.get("stamps") or {}
    base = approved.get("source") or approved.get("path") or ""
    out = []
    for rel in sorted(set(sa) & set(sb)):
        if list(sa[rel]) != list(sb[rel]) and sa[rel][0] == sb[rel][0]:
            name = os.path.join(base, rel) if rel else base
            what = "its contents changed" if sa[rel][2] != sb[rel][2] else "it was modified"
            out.append(f"{name}: {what} since you approved (same size)")
    return out


def differences(approved: Dict[str, Any], now: Dict[str, Any]) -> List[str]:
    """What's different between the approved dry run and the one just
    computed, in plain words (empty = the same)."""
    approved, now = approved or {}, now or {}
    if approved.get("kind") == "window_planned":
        # the window didn't exist at preview time: what was approved is the program
        # and the place; the real dry run must be that program's window going there
        if now.get("kind") != "window" or str(now.get("program") or "").lower() != approved.get("program"):
            return [f"the {approved.get('program')} window isn't there to place"
                    if now.get("kind") in ("problem", None) else
                    f"program: was {approved.get('program')!r}, now {now.get('program')!r}"]
        return []
    a = _canon({k: v for k, v in approved.items() if k != "stamps"})
    b = _canon({k: v for k, v in now.items() if k != "stamps"})
    out = _stamp_differences(approved, now)
    if a == b:
        return out
    for key in sorted(set(a) | set(b)):
        if a.get(key) != b.get(key):
            if key == "items":
                out.extend(_item_differences(approved, now))
            else:
                out.append(f"{key}: was {approved.get(key)!r}, now {now.get(key)!r}")
    return out


# ── the plan card ───────────────────────────────────────────────────────
_ACTION_NAMES = {"file_create": "create", "dir_create": "create folder", "copy": "copy", "move": "move/rename",
                 "recycle": "recycle", "restore": "restore", "window": "window", "focus": "focus window",
                 "close": "close window", "setting": "setting", "problem": "refused", "unpreviewable": "other",
                 "read": "read", "launch": "open app", "window_planned": "window",
                 "open_link": "open", "email_draft": "email draft", "media": "music"}


def _targets(step_args: Dict[str, Any], change: Dict[str, Any]) -> List[str]:
    out = []
    for key in ("path", "source", "destination", "original_path", "process_image", "url"):
        v = step_args.get(key)
        if isinstance(v, str) and v:
            out.append(v)
    if isinstance(change, dict) and isinstance(change.get("path"), str):
        out.append(change["path"])
    return out


def _untrusted(targets: List[str], tokens: set) -> bool:
    for t in targets:
        low = t.lower()
        base = os.path.basename(low.rstrip("\\/"))
        if low in tokens or (base and base in tokens):
            return True
    return False


def summarize(tool_name: str, args: Dict[str, Any], change: Dict[str, Any]) -> str:
    k = (change or {}).get("kind")
    if k == "file_create":
        return f"Create {change['path']} ({change['size']} bytes)"
    if k == "dir_create":
        return f"Create folder {change['path']}"
    if k == "copy":
        return f"Copy {change['source']} -> {change['path']}"
    if k == "move":
        extra = " (to another drive; original to the Recycle Bin)" if change.get("cross_volume") else ""
        return f"Move {change['source']} -> {change['path']}{extra}"
    if k == "recycle":
        size = sum(s or 0 for _, kind, s in change.get("items", []) if kind == "file")
        if change.get("eligible"):
            return f"Recycle {change['path']} ({size} bytes; Recycle Bin has room)"
        return f"Can't recycle {change['path']}: {change.get('reason')}"
    if k == "restore":
        return f"Restore {change['path']} from the Recycle Bin"
    if k == "window":
        return f"{change['program']}: {change['before']['state']} {change['before']['rect']} -> {change['after']['state']} {change['after']['rect']}"
    if k == "focus":
        return f"Bring {change['program']} to the front"
    if k == "close":
        return f"Close a {change['program']} window (can't be undone)"
    if k == "setting":
        return f"{change['setting'].replace('_', ' ')}: {change['before']} -> {change['after']}"
    if k == "problem":
        return f"{tool_name.replace('_', ' ')}: {change['problem']}"
    if k == "read":
        return f"{tool_name.replace('_', ' ')} (reads only)"
    return f"{tool_name.replace('_', ' ')} (can't preview: approved separately)"


def build_preview(steps: List[Any], registry, engine, task_id: str, context: Optional[Dict[str, Any]] = None,
                  read_only: frozenset = frozenset()) -> Dict[str, Any]:
    """The plan card for `steps` (AgentStep objects). Sets step.preview_change
    and step.preview_decision on each step."""
    from app import taint
    ctx = dict(context or {})
    ctx["task_id"] = task_id
    tracker = taint.tracker()
    tainted = tracker.is_tainted(task_id) or tracker.conversation_tainted(ctx.get("conversation_id"), ctx.get("history_refs"))
    if tainted:
        ctx["tainted"] = True
    tokens = tracker.tokens(task_id) | tracker.conversation_tokens(ctx.get("conversation_id"))
    world = World()
    rows, counts = [], {}
    affected = {"folders": set(), "apps": set(), "settings": set()}
    decided_after = None
    max_rank = 0
    for i, step in enumerate(steps, 1):
        name = step.tool_name
        try:
            tool = registry.get(name).definition
        except Exception:
            tool = None
        decision, reason = "refused", "unknown tool"
        if tool is not None:
            pre = tool.pre_permission_check
            denied, why = (pre(step.arguments or {}) if pre else (False, ""))
            if denied:
                decision, reason = "refused", why
            else:
                d = engine.evaluate(tool, step.arguments, ctx)
                decision = {"allow": "runs", "ask": "asks", "deny": "refused"}[d.decision.value]
                reason = d.reason if decision != "runs" else None
            from app import policy_floor
            rank = {"low": 1, "medium": 2, "high": 3, "critical": 4}.get(tool.risk_level.value, 3)
            if policy_floor.requires_click(tool.capability):
                rank = 4
            max_rank = max(max_rank, rank)
        if decided_after:
            # planned, but decided only once step `decided_after` has run: a
            # tentative dry run for the card's before -> after (never approved as is)
            tentative = dry_run(name, step.arguments, world) if name in DRY_RUNS else {}
            change = {"kind": "decided_later", "tentative": {k: v for k, v in tentative.items() if k != "stamps"}}
            decision, reason = "later", f"decided after step {decided_after}"
        elif name in DRY_RUNS:
            change = dry_run(name, step.arguments, world)
        elif name in read_only or (tool is not None and taint.taints(tool) and tool.risk_level.value == "low"):
            change = {"kind": "read"}      # a low-risk taint source only reads (and decides what follows)
        else:
            change = {"kind": "unpreviewable"}
        if change.get("kind") == "problem" and decision != "refused":
            decision, reason = "refused", change["problem"]
        step.preview_change = change if change.get("kind") not in ("decided_later", "unpreviewable", "read", "problem") else None
        step.preview_decision = decision
        kind = change.get("kind")
        shown = change.get("tentative") or change          # what the card counts and lists
        ck = shown.get("kind") or kind
        counts[_ACTION_NAMES.get(ck, ck)] = counts.get(_ACTION_NAMES.get(ck, ck), 0) + 1
        for t in ("path", "source"):
            if isinstance(shown.get(t), str):
                affected["folders"].add(os.path.dirname(shown[t]))
        if shown.get("program"):
            affected["apps"].add(shown["program"])
        if shown.get("setting"):
            affected["settings"].add(shown["setting"])
        planned = summarize(name, step.arguments or {}, change.get("tentative") or {}) if kind == "decided_later" else ""
        rows.append({"n": i, "tool": name, "summary": summarize(name, step.arguments or {}, change)
                     if kind != "decided_later" else f"{planned}: decided after step {decided_after}",
                     "decision": decision, "reason": reason, "decided_after": decided_after,
                     "untrusted_target": _untrusted(_targets(step.arguments or {}, change), tokens),
                     "change": {k: v for k, v in change.items() if k != "stamps"}})
        if decided_after is None and (name in DISCOVERY_TOOLS or (tool is not None and taint.taints(tool))):
            decided_after = i   # it reads untrusted content: what follows is decided once it has run
    card = {"steps": rows, "counts": counts, "affected": {k: sorted(v) for k, v in affected.items()},
            "tainted": tainted, "max_risk": {1: "low", 2: "medium", 3: "high", 4: "critical"}.get(max_rank, "medium")}
    card["digest"] = hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()[:16]
    return card


# ── the accuracy metric: predicted vs actual ────────────────────────────
def expected_delta(change: Dict[str, Any], root: str) -> Tuple[Dict[str, Any], set]:
    """(entries that should appear: rel -> (kind, size)), (entries that should disappear: rel)
    for a file change, relative to `root`, from the dry run alone."""
    add: Dict[str, Any] = {}
    gone: set = set()

    def rel(p):
        return os.path.relpath(p, root).replace("\\", "/")

    def tree(base, items, into):
        for r, kind, size in items:
            p = os.path.normpath(os.path.join(base, r)) if r else base
            into[rel(p)] = (kind, size if kind == "file" else None)

    k = change.get("kind")
    if k == "file_create":
        add[rel(change["path"])] = ("file", change["size"])
    elif k == "dir_create":
        add[rel(change["path"])] = ("dir", None)
    elif k == "copy":
        tree(change["path"], change["items"], add)
    elif k == "move":
        tree(change["path"], change["items"], add)
        if not change.get("source_kept"):
            tmp: Dict[str, Any] = {}
            tree(change["source"], change["items"], tmp)
            gone = set(tmp)
    elif k == "recycle" and change.get("eligible"):
        tmp = {}
        tree(change["path"], change["items"], tmp)
        gone = set(tmp)
    return add, gone


def actual_delta(before: Dict[str, Any], after: Dict[str, Any]) -> Tuple[Dict[str, Any], set]:
    """Same shape, from two {rel: (kind, size)} snapshots."""
    add = {k: v for k, v in after.items() if k not in before or before[k] != v}
    gone = {k for k in before if k not in after}
    return add, gone
