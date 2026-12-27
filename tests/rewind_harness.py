"""
Harness for the R2 rewind property tests (tests/test_rewind_properties.py)
and the statistics run. One call = one independent world:

  a temp tree (folders d0, d1 and a few files), a fake Recycle Bin outside
  it, a fake desktop with one notepad.exe window, a mocked focus assist,
  a fresh undo journal and audit log, the real Execution Boundary +
  Permission Engine (Balanced) + file/window/device tools, and the real
  app.rewind executor.

run_world(ops, edits) applies ARK's actions (each through the boundary,
approved by a simulated click when it asks), optionally interleaves
external edits (the "user" changing things directly, never through ARK),
then plans and runs a rewind of everything since the start, and returns
what happened plus the snapshots needed to judge it.
"""

import contextlib
import hashlib
import os
import shutil
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

ACTIONS = ("create_file", "create_folder", "copy_file", "move_file", "rename_file", "recycle_file",
           "move_window", "focus")
# R3.5: the preview-accuracy property test also covers every other window
# and device tool (radios and power mode faked like focus assist)
PREVIEW_ACTIONS = ACTIONS + ("resize_window", "snap_window", "set_window_state", "restore_window_placement",
                             "focus_window", "wifi", "bluetooth", "power")
WORK_AREA = [0, 0, 1920, 1040]
FRAME = (7, 0, 7, 7)          # invisible resize borders, like Windows 10/11
EDITS = ("modify", "external_create", "external_rename", "external_delete", "external_window", "external_focus")


def snapshot(root: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for base, dirs, files in os.walk(root):
        rel = os.path.relpath(base, root)
        out[rel.replace("\\", "/") + "/"] = "dir"
        for f in files:
            p = os.path.join(base, f)
            with open(p, "rb") as fh:
                data = fh.read()
            out[os.path.join(rel, f).replace("\\", "/")] = (len(data), hashlib.sha256(data).hexdigest())
    return out


class _Bin:
    def __init__(self, root: str):
        self.root = root
        os.makedirs(root)
        self.items: Dict[str, str] = {}
        self.n = 0

    def recycle(self, path):
        self.n += 1
        target = os.path.join(self.root, f"$R{self.n}{os.path.splitext(path)[1]}")
        os.rename(path, target)
        self.items[target] = os.path.dirname(path)
        return {"recycled_as": target}

    def list(self):
        return [{"bin_path": p, "deleted_from": d} for p, d in self.items.items()]

    def restore(self, bin_path, destination):
        os.rename(bin_path, destination)
        del self.items[bin_path]
        return {}

    def contents(self) -> List[bytes]:
        out = []
        for p in self.items:
            if os.path.isfile(p):
                out.append(open(p, "rb").read())
            else:
                for b, _, fs in os.walk(p):
                    out.extend(open(os.path.join(b, f), "rb").read() for f in fs)
        return out


class _Desk:
    """One fake top-level window: rect, state (normal/minimized/maximized),
    the normal-position rect Windows keeps while it isn't normal, and the
    foreground window."""

    def __init__(self):
        self.rect = [100, 100, 900, 700]
        self.state = "normal"
        self.saved_normal = list(self.rect)
        self.front = None

    def normal(self):
        return list(self.rect) if self.state == "normal" else list(self.saved_normal)

    def show(self, cmd):
        if cmd in (6, 3) and self.state == "normal":          # SW_MINIMIZE / SW_MAXIMIZE remember the normal rect
            self.saved_normal = list(self.rect)
        if cmd == 6:
            self.state, self.rect = "minimized", [-32000, -32000, -31840, -31972]
        elif cmd == 3:
            l, t, r, b = WORK_AREA
            self.state, self.rect = "maximized", [l - FRAME[0], t - FRAME[1], r + FRAME[2], b + FRAME[3]]
        elif cmd in (9, 1) and self.state != "normal":           # SW_RESTORE / SW_SHOWNORMAL
            self.state, self.rect = "normal", list(self.saved_normal)
        return 1

    def set_placement(self, p):
        cmd = p["showCmd"]
        self.saved_normal = list(p["normal"])
        if cmd == 1:
            self.state, self.rect = "normal", list(p.get("rect") or p["normal"])
        elif cmd == 9:
            self.state, self.rect = "normal", list(p["normal"])
        else:
            self.state = "normal"
            self.rect = list(p["normal"])
            self.show({2: 6, 3: 3}.get(cmd, 9))

    def placement(self):
        return {"flags": 0, "showCmd": {"normal": 1, "minimized": 2, "maximized": 3}[self.state], "min": [0, 0],
                "max": [0, 0], "normal": self.normal(), "rect": list(self.rect)}


@contextlib.contextmanager
def world():
    from app import activity_log, file_ops, system_settings as ss, user_policy, windows_control as wc
    tmp = tempfile.mkdtemp(prefix="ark-rw-prop-")
    root = os.path.join(tmp, "work")
    os.makedirs(os.path.join(root, "d0"))
    os.makedirs(os.path.join(root, "d1"))
    for i, name in enumerate(("f0.txt", "f1.txt", "d0/f2.txt", "d1/f3.bin")):
        with open(os.path.join(root, name), "wb") as f:
            f.write(f"start {i} ".encode() * (i + 1))
    fb = _Bin(os.path.join(tmp, "bin"))
    desk = _Desk()
    focus = {"mode": "off"}
    radios = {"wifi": "on", "bluetooth": "off", "power_mode": "balanced"}
    win = {"hwnd": 101, "pid": 5001, "image": r"C:\Windows\notepad.exe", "created": "c1", "class": "Notepad",
           "title": "t"}

    def set_rect(h, after, x, y, cx, cy, flags):
        l, t, r, b = desk.rect
        if flags & 0x2:
            x, y = l, t
        if flags & 0x1:
            cx, cy = r - l, b - t
        desk.rect = [x, y, x + cx, y + cy]
        if desk.state == "normal":
            desk.saved_normal = list(desk.rect)
        return 1

    def set_front(h):
        desk.front = 101
        return 1

    fake_user32 = mock.MagicMock()
    fake_user32.SetWindowPos.side_effect = set_rect
    fake_user32.IsIconic.side_effect = lambda h: desk.state == "minimized"
    fake_user32.IsZoomed.side_effect = lambda h: desk.state == "maximized"
    fake_user32.ShowWindow.side_effect = lambda h, cmd: desk.show(cmd)
    fake_user32.SetForegroundWindow.side_effect = set_front
    fake_user32.GetForegroundWindow.side_effect = lambda: desk.front or 0
    fake_user32.IsWindow.return_value = True
    fake_user32.SetThreadDpiAwarenessContext.return_value = 0   # Windows returns an int, not an object
    patches = [
        mock.patch.object(file_ops, "_recycle_with_shell", fb.recycle),
        mock.patch.object(file_ops, "bin_items", fb.list),
        mock.patch.object(file_ops, "_restore_with_shell", fb.restore),
        mock.patch.object(file_ops, "_drive_type", lambda r: file_ops.DRIVE_FIXED),
        mock.patch.object(file_ops, "bin_settings", lambda r: {"enabled": True, "max_bytes": 1 << 30}),
        mock.patch.object(wc, "user32", fake_user32),
        mock.patch.object(wc, "_top_level_windows", lambda: [dict(win)]),
        mock.patch.object(wc, "_pid_of", lambda h: 5001),
        mock.patch.object(wc, "_image_and_created", lambda pid: (win["image"], "c1")),
        mock.patch.object(wc, "_class_of", lambda h: "Notepad"),
        mock.patch.object(wc, "_rect", lambda h: list(desk.rect)),
        mock.patch.object(wc, "_state", lambda h: desk.state),
        mock.patch.object(wc, "_get_placement", lambda h: desk.placement()),
        mock.patch.object(wc, "_set_placement", lambda h, p: desk.set_placement(p)),
        mock.patch.object(wc, "_work_area", lambda h: tuple(WORK_AREA)),
        mock.patch.object(wc, "_frame_margins", lambda h: FRAME),
        mock.patch.dict(ss._READERS, {"focus_assist": lambda: focus["mode"], "wifi": lambda: radios["wifi"],
                                      "bluetooth": lambda: radios["bluetooth"], "power_mode": lambda: radios["power_mode"]}),
        mock.patch.dict(ss._WRITERS, {"focus_assist": lambda v: focus.__setitem__("mode", v),
                                      "wifi": lambda v: radios.__setitem__("wifi", v),
                                      "bluetooth": lambda v: radios.__setitem__("bluetooth", v),
                                      "power_mode": lambda v: radios.__setitem__("power_mode", v)}),
        mock.patch.object(activity_log, "LOG_PATH", os.path.join(tmp, "audit.json")),
        mock.patch.dict(os.environ, {"ARK_UNDO_JOURNAL": os.path.join(tmp, "undo.json"),
                                     "ARK_SETTINGS_FILE": os.path.join(tmp, "settings.json")}),
    ]
    before = user_policy.current()
    try:
        for p in patches:
            p.start()
        user_policy._set_current(user_policy.UserPolicy("balanced"))
        yield {"root": root, "bin": fb, "desk": desk, "focus": focus, "radios": radios, "tmp": tmp}
    finally:
        for p in reversed(patches):
            p.stop()
        user_policy._set_current(before)
        shutil.rmtree(tmp, ignore_errors=True)


def _stack():
    from app import rewind, user_policy
    from app.approval_manager import ApprovalManager
    from app.execution_boundary import ExecutionBoundary
    from app.permission_engine import PermissionEngine, PermissionPolicy
    from app.tool_registry import (ToolRegistry, build_device_control_tools, build_file_tools, build_rewind_tools,
                                   build_undo_action_tool, build_window_control_tools)
    reg = ToolRegistry()
    for t in (build_file_tools() + build_window_control_tools() + build_device_control_tools()
              + [build_undo_action_tool()] + build_rewind_tools()):
        reg.register(t)
    mgr = ApprovalManager()
    b = ExecutionBoundary(reg, PermissionEngine(PermissionPolicy.default(), approval_manager=mgr,
                                                user_policy=user_policy.decide_for_engine), approval_manager=mgr)
    rewind.configure(b, mgr)
    return b, mgr


def _do(b, mgr, tool, args, task="prop"):
    res = b.execute(tool, args, context={"task_id": task})
    if not res.success and (res.permission_decision or {}).get("decision") == "ask":
        d = b.registry.get(tool).definition
        req = mgr.create_request(task, tool, d.capability, d.risk_level.value, args, "prop")
        mgr.approve(req.approval_id, channel="click")
        res = b.execute(tool, args, context={"task_id": task, "approval_id": req.approval_id})
    return res


def _items(root: str) -> Tuple[List[str], List[str]]:
    files, dirs = [], ["."]
    for base, ds, fs in os.walk(root):
        rel = os.path.relpath(base, root)
        for d in sorted(ds):
            dirs.append(os.path.normpath(os.path.join(rel, d)))
        for f in sorted(fs):
            files.append(os.path.normpath(os.path.join(rel, f)))
    return sorted(files), sorted(dirs)


def _apply(b, mgr, w, op, n, touched: set) -> None:
    kind, a, c = op
    root = w["root"]
    files, dirs = _items(root)
    P = lambda rel: os.path.normpath(os.path.join(root, rel))  # noqa: E731
    if kind == "create_file":
        _do(b, mgr, "create_file", {"path": P(os.path.join(dirs[a % len(dirs)], f"n{n}.txt")),
                                    "text": f"ark {n} " * (c % 5 + 1)})
    elif kind == "create_folder":
        _do(b, mgr, "create_folder", {"path": P(os.path.join(dirs[a % len(dirs)], f"nd{n}"))})
    elif kind in ("copy_file", "move_file", "rename_file", "recycle_file"):
        movable = files + [d for d in dirs if d != "."]
        if not movable:
            return
        src = movable[a % len(movable)]
        touched.add(os.path.normcase(P(src)))
        if kind == "rename_file":
            _do(b, mgr, "rename_file", {"path": P(src), "new_name": f"r{n}{os.path.splitext(src)[1]}"})
        elif kind == "recycle_file":
            _do(b, mgr, "recycle_file", {"path": P(src)})
        else:
            dest = dirs[c % len(dirs)]
            if os.path.normcase(P(dest)).startswith(os.path.normcase(P(src))):
                return  # into itself
            _do(b, mgr, kind, {"source": P(src), "destination": P(dest)})
    elif kind == "move_window":
        _do(b, mgr, "move_window", {"process_image": "notepad.exe", "x": a % 800, "y": c % 600})
    elif kind == "focus":
        _do(b, mgr, "set_focus_assist", {"mode": ("priority", "alarms", "off")[a % 3]})


def _edit(w, edit, n, external: Dict[str, Any]) -> None:
    kind, a, c = edit
    root = w["root"]
    files, dirs = _items(root)
    P = lambda rel: os.path.normpath(os.path.join(root, rel))  # noqa: E731
    if kind == "modify" and files:
        p = P(files[a % len(files)])
        old = open(p, "rb").read()
        data = old + f" user {n}".encode()
        open(p, "wb").write(data)
        if old in external["blobs"]:          # the user's own newer edit supersedes their older one
            external["blobs"].remove(old)
        external["blobs"].append(data)
        if os.path.normcase(p) in external["created"]:
            external["created"][os.path.normcase(p)] = data
    elif kind == "external_create":
        p = P(os.path.join(dirs[a % len(dirs)], f"u{n}.txt"))
        data = f"user file {n}".encode()
        open(p, "wb").write(data)
        external["blobs"].append(data)
        external["created"][os.path.normcase(p)] = data
    elif kind == "external_rename" and files:
        src = P(files[a % len(files)])
        dst = os.path.join(os.path.dirname(src), f"ur{n}{os.path.splitext(src)[1]}")
        os.rename(src, dst)
        if os.path.normcase(src) in external["created"]:   # the user moved their own file: follow it
            external["created"][os.path.normcase(dst)] = external["created"].pop(os.path.normcase(src))
    elif kind == "external_delete" and files:
        p = P(files[a % len(files)])
        data = open(p, "rb").read()
        os.remove(p)                       # the user deleting their own file in the temp tree
        external["deleted"].append(data)
        external["created"].pop(os.path.normcase(p), None)
    elif kind == "external_window":
        w["desk"].rect = [a % 500, c % 400, a % 500 + 700, c % 400 + 500]
    elif kind == "external_focus":
        w["focus"]["mode"] = ("priority", "alarms", "off")[a % 3]


def run_world(ops: List[Tuple[str, int, int]], edits: Optional[List[Optional[Tuple[str, int, int]]]] = None
              ) -> Dict[str, Any]:
    from app import rewind
    with world() as w:
        b, mgr = _stack()
        start = snapshot(w["root"])
        start_rect, start_focus = list(w["desk"].rect), w["focus"]["mode"]
        t0 = time.time() - 0.001
        external = {"blobs": [], "created": {}, "deleted": []}
        touched: set = set()
        for i, op in enumerate(ops):
            _apply(b, mgr, w, op, i, touched)
            if edits and i < len(edits) and edits[i]:
                _edit(w, edits[i], i, external)
        before_rewind = snapshot(w["root"])
        plan = rewind.build_plan({"scope": "since", "since": t0})
        card = rewind.card(plan)
        result = {"results": [], "counts": {k: 0 for k in rewind.RESULTS}}
        if card["restore"] or card["skip"]:
            req = mgr.create_request(f"rewind_{plan['plan_id']}", "run_rewind", "assistant.rewind", "critical", card, "c")
            mgr.approve(req.approval_id, channel="click")
            result = rewind.run(plan["plan_id"], task_id=f"rewind_{plan['plan_id']}")
        final = snapshot(w["root"])
        final_blobs = []
        for base, _, fs in os.walk(w["root"]):
            final_blobs.extend(open(os.path.join(base, f), "rb").read() for f in fs)
        untouched_external_ok = all(
            os.path.exists(p) and open(p, "rb").read() == data
            for p, data in external["created"].items()
            if not any(p == t or p.startswith(t + os.sep) for t in touched))
        return {
            "start": start, "before_rewind": before_rewind, "final": final,
            "rect_ok": w["desk"].rect == start_rect, "focus_ok": w["focus"]["mode"] == start_focus,
            "results": result["results"], "counts": result["counts"],
            "external_blobs_kept": all(blob in final_blobs or blob in w["bin"].contents()
                                       for blob in external["blobs"] if blob not in external["deleted"]),
            "untouched_external_ok": untouched_external_ok, "plan_items": len(plan["items"]),
        }


# ═══ R3: preview accuracy -- predicted (dry run on the plan overlay) vs actual ═══
def kind_snapshot(root: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for base, dirs, files in os.walk(root):
        for d in dirs:
            out[os.path.relpath(os.path.join(base, d), root).replace("\\", "/")] = ("dir", None)
        for f in files:
            p = os.path.join(base, f)
            out[os.path.relpath(p, root).replace("\\", "/")] = ("file", os.path.getsize(p))
    return out


def _literal_step(w_overlay, root: str, op, n: int):
    """Turns a random op into a literal plan step, choosing its targets from
    the PLANNED state of the tree (the overlay), the way a planner would."""
    kind, a, c = op
    items = w_overlay.walk(root)
    files = sorted(os.path.normpath(r) for r, k, _ in items if k == "file" and r)
    dirs = ["."] + sorted(os.path.normpath(r) for r, k, _ in items if k == "dir" and r)
    P = lambda rel: os.path.normpath(os.path.join(root, rel))  # noqa: E731
    if kind == "create_file":
        return "create_file", {"path": P(os.path.join(dirs[a % len(dirs)], f"n{n % 3}.txt")), "text": f"ark {n} " * (c % 5 + 1)}
    if kind == "create_folder":
        return "create_folder", {"path": P(os.path.join(dirs[a % len(dirs)], f"nd{n % 2}"))}
    movable = files + [d for d in dirs if d != "."]
    if kind in ("copy_file", "move_file", "rename_file", "recycle_file"):
        if not movable:
            return None
        src = movable[a % len(movable)]
        if kind == "rename_file":
            return "rename_file", {"path": P(src), "new_name": f"r{n % 3}{os.path.splitext(src)[1]}"}
        if kind == "recycle_file":
            return "recycle_file", {"path": P(src)}
        dest = dirs[c % len(dirs)]
        if os.path.normcase(P(dest)).startswith(os.path.normcase(P(src))):
            return None
        return kind, {"source": P(src), "destination": P(dest)}
    if kind == "move_window":
        return "move_window", {"process_image": "notepad.exe", "x": a % 800, "y": c % 600}
    if kind == "focus":
        return "set_focus_assist", {"mode": ("priority", "alarms", "off")[a % 3]}
    if kind == "resize_window":
        return "resize_window", {"process_image": "notepad.exe", "width": 300 + a * 7, "height": 200 + c * 5}
    if kind == "snap_window":
        from app.windows_control import SNAP_POSITIONS
        return "snap_window", {"process_image": "notepad.exe", "position": SNAP_POSITIONS[a % len(SNAP_POSITIONS)]}
    if kind == "set_window_state":
        return "set_window_state", {"process_image": "notepad.exe", "state": ("minimized", "maximized", "normal")[a % 3]}
    if kind == "restore_window_placement":
        normal = [40 + a, 30 + c, 640 + a, 530 + c]
        show = (1, 2, 3, 9)[(a + c) % 4]
        rect = [normal[0] + 5, normal[1] + 5, normal[2] + 5, normal[3] + 5] if show == 1 and c % 2 else normal
        return "restore_window_placement", {"process_image": "notepad.exe", "window_id": 101, "placement": {
            "flags": 0, "showCmd": show, "min": [0, 0], "max": [0, 0], "normal": normal, "rect": rect}}
    if kind == "focus_window":
        return "focus_window", {"process_image": "notepad.exe"}
    if kind in ("wifi", "bluetooth"):
        return f"set_{kind}", {"on": bool(a % 2)}
    if kind == "power":
        return "set_power_mode", {"mode": ("best_power_efficiency", "balanced", "best_performance")[a % 3]}
    return None


def run_preview_world(ops: List[Tuple[str, int, int]]) -> Dict[str, Any]:
    """Previews a literal plan on the overlay, executes it step by step, and
    compares every step's predicted change with what actually happened."""
    from app import preview
    with world() as w:
        b, mgr = _stack()
        root = w["root"]
        overlay = preview.World()
        plan = []
        for i, op in enumerate(ops):
            step = _literal_step(overlay, root, op, i)
            if step is None:
                continue
            predicted = preview.dry_run(step[0], step[1], overlay)
            if predicted.get("kind") == "problem":
                continue                     # the card would show it refused; it isn't run
            plan.append((step[0], step[1], predicted))
        results = []
        for tool, args, predicted in plan:
            before = kind_snapshot(root)
            rect_before, focus_before = list(w["desk"].rect), w["focus"]["mode"]
            res = _do(b, mgr, tool, args)
            after = kind_snapshot(root)
            k = predicted.get("kind")
            desk = w["desk"]
            if k == "window":
                want = predicted["after"]
                # a minimized/maximized window's rect is Windows' own (the dry run predicts the state, rect None)
                ok = res.success and want["state"] == desk.state and (want["rect"] is None or want["rect"] == desk.rect)
                cause = None if ok else (f"window predicted {want['state']} {want['rect']}, got {desk.state} {desk.rect}"
                                         + ("" if res.success else f" ({res.error})"))
            elif k == "focus":
                ok = res.success and desk.front == predicted["window_id"]
                cause = None if ok else f"focus predicted window {predicted['window_id']}, front is {desk.front}"
            elif k == "setting":
                name = predicted["setting"]
                actual = w["focus"]["mode"] if name == "focus_assist" else w["radios"][name]
                ok = res.success and predicted["after"] == actual
                cause = None if ok else f"{name} predicted {predicted['after']}, got {actual}" + (
                    "" if res.success else f" ({res.error})")
            else:
                exp_add, exp_gone = preview.expected_delta(predicted, root)
                act_add, act_gone = preview.actual_delta(before, after)
                ok = res.success and exp_add == act_add and exp_gone == act_gone
                cause = None if ok else {"tool": tool, "success": res.success, "error": res.error,
                                         "expected_add": exp_add, "actual_add": act_add,
                                         "expected_gone": sorted(exp_gone), "actual_gone": sorted(act_gone)}
            results.append({"tool": tool, "kind": k, "match": ok, "cause": cause})
        return {"steps": len(plan), "results": results}
