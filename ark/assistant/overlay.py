"""
Small always-on-top window (Tkinter) in the bottom-right corner showing the
last transcript and reply, plus the approval card when a task stops at ASK.
The card shows the same fields the web UI's card does (tool, risk, exact
arguments, warning) and its Approve/Deny buttons are the human click that
resolves the approval.

All public methods are thread-safe: they enqueue work that the Tk thread
drains every 50 ms.
"""

import json
import queue
import tkinter as tk
from typing import Any, Callable, Dict

# Colours by theme (Settings > General > Theme). Each widget names a role; the
# theme is read from the display setting whenever the overlay appears.
PALETTES = {
    "dark": {"bg": "#0F1113", "text": "#ECEAE4", "muted": "#A9ADB3", "accent": "#ECEAE4", "card": "#181B1F",
             "card_line": "#30353B", "sunken": "#22262B", "danger_text": "#F3958C", "red_bg": "#2E1B1A",
             "red_text": "#F6D5D1", "notice_bg": "#22262B", "notice_text": "#ECEAE4", "warn_bg": "#2C2516",
             "warn_text": "#EBC274", "approve_bg": "#ECEAE4", "approve_text": "#0F1113", "deny_bg": "#22262B",
             "deny_text": "#ECEAE4", "switch_bg": "#2A2F35"},
    "black": {"bg": "#000000", "text": "#ECEAE4", "muted": "#A9ADB3", "accent": "#ECEAE4", "card": "#0C0D0F",
              "card_line": "#2A2E33", "sunken": "#17191C", "danger_text": "#F3958C", "red_bg": "#221110",
              "red_text": "#F6D5D1", "notice_bg": "#17191C", "notice_text": "#ECEAE4", "warn_bg": "#1F1A0E",
              "warn_text": "#EBC274", "approve_bg": "#ECEAE4", "approve_text": "#0F1113", "deny_bg": "#17191C",
              "deny_text": "#ECEAE4", "switch_bg": "#1F2226"},
    "navy": {"bg": "#0A1128", "text": "#F0F4F8", "muted": "#9BB8D4", "accent": "#48CAE4", "card": "#001F54",
             "card_line": "#1B4F72", "sunken": "#0B1B3D", "danger_text": "#FF6B6B", "red_bg": "#4A0E0E",
             "red_text": "#FFB3B3", "notice_bg": "#1D2B4A", "notice_text": "#CFE3F5", "warn_bg": "#4A3A0B",
             "warn_text": "#FDE68A", "approve_bg": "#1E7B4A", "approve_text": "#F0F4F8", "deny_bg": "#7B1E1E",
             "deny_text": "#F0F4F8", "switch_bg": "#1B4F72"},
}
# The risk is also written out ("Risk: HIGH"), so colour is never the only signal.
RISK_COLOURS = {
    "dark": {"low": "#C9C6BF", "medium": "#EBC274", "high": "#F3958C", "critical": "#F3958C"},
    "black": {"low": "#C9C6BF", "medium": "#EBC274", "high": "#F3958C", "critical": "#F3958C"},
    "navy": {"low": "#5CB85C", "medium": "#F0AD4E", "high": "#E8743B", "critical": "#FF4D4D"},
}
DEFAULT_THEME = "dark"


def current_theme() -> str:
    """The saved theme, or Dark when it can't be read. Never raises."""
    try:
        from app.app_settings import get_display
        theme = get_display().get("theme")
        return theme if theme in PALETTES else DEFAULT_THEME
    except Exception:
        return DEFAULT_THEME


WIDTH = 380
MAX_ARGS_CHARS = 600


def format_arguments(arguments: Any) -> str:
    text = json.dumps(arguments or {}, indent=1, ensure_ascii=False)
    return text if len(text) <= MAX_ARGS_CHARS else text[:MAX_ARGS_CHARS] + " ..."


COLLAPSED_STEPS = 6
BADGE_MARK = {"runs": "runs", "asks": "asks", "refused": "REFUSED", "later": "later", "restores": "puts back"}


def step_line(step: Dict[str, Any]) -> str:
    """One step of a card view as a plain line: "12. Move a.txt -> Docs/a.txt [asks]"."""
    n = f"{step['n']}. " if step.get("n") is not None else ""
    move = " -> ".join(x for x in (step.get("before"), step.get("after")) if x)
    note = f" ({step['note']})" if step.get("note") else ""
    red = "RED LINE  " if step.get("red_line") else ""
    return f"{red}{n}{step.get('action', '')} {move}{note} [{BADGE_MARK.get(step.get('badge'), step.get('badge', ''))}]".strip()


RESULT_COLLAPSED_LINES = 14
RESULT_EXPANDED_LINES = 60


def result_lines(result: Dict[str, Any], expanded: bool = False) -> Dict[str, Any]:
    """B3: the Result panel as overlay text (pure). Collapsed: the top-level
    folders with their file counts, plus every new, moved or renamed item;
    expanded: the whole tree (capped). Returns {"text", "hidden"}."""
    nodes = result.get("nodes") or []
    if expanded:
        shown = nodes[:RESULT_EXPANDED_LINES]
    else:
        shown = [n for n in nodes if n.get("depth", 0) == 0 or n.get("mark")][:RESULT_COLLAPSED_LINES]
    hidden = len(nodes) - len(shown)
    out = []
    for n in shown:
        indent = "  " * int(n.get("depth") or 0)
        name = n.get("name") if expanded or n.get("depth", 0) == 0 else n.get("path", "")
        if n.get("kind") == "dir":
            count = f" ({n.get('files')} file{'s' if n.get('files') != 1 else ''})" if n.get("listed", True) else ""
            line = f"{indent}[{name}]{count}"
        else:
            line = f"{indent}{name}"
        if n.get("mark_text"):
            line += f"  <{n['mark_text']}>"
        if n.get("from"):
            line += f"  (was {n['from']})"
        out.append(line)
    if result.get("recycled"):
        out.append(f"Recycle Bin: {len(result['recycled'])} item(s)"
                   + (": " + ", ".join(result["recycled"][:6]) if expanded or len(result["recycled"]) <= 3 else ""))
    head = (result.get("title") or "Result") + (f" ({result['summary']})" if result.get("summary") else "") + ":"
    body = [result.get("status", "")] + list(result.get("lines") or []) + out
    if hidden > 0 and not expanded:
        body.append(f"... {hidden} more in the tree")
    return {"text": head + "\n" + "\n".join(x for x in body if x), "hidden": max(0, hidden)}


def format_card_view(view: Dict[str, Any], expanded: bool = False) -> Dict[str, Any]:
    """The overlay's text for an app.card_view view (pure; no Tk). Never
    contains raw JSON: every line is built from the view's fields."""
    counts = ", ".join(f"{c['n']} {c['label']}" for c in view.get("counts") or [])
    affected = "; ".join(f"{g['label']}: {', '.join(g['items'][:4])}" + (" ..." if len(g["items"]) > 4 else "")
                         for g in view.get("affected") or [])
    steps = view.get("steps") or []
    shown = steps if expanded else steps[:COLLAPSED_STEPS]
    lines = [step_line(st) for st in shown]
    more = len(steps) - len(shown)
    sections = []
    if view.get("changes"):
        sections.append("What changed since you approved:\n" + "\n".join(f"- {c}" for c in view["changes"]))
    if view.get("left_alone"):
        sections.append("Left alone (changed since):\n" + "\n".join(f"- {c}" for c in view["left_alone"][:8]))
    if view.get("cannot_undo"):
        sections.append("Can't be undone:\n" + "\n".join(f"- {c}" for c in view["cannot_undo"][:8]))
    blast = view.get("blast") or {}
    if blast.get("lines") or blast.get("not_checked") or blast.get("clean"):
        # B2: what else the plan touches; "not checked" is shown as such, never as clean
        head = blast.get("title") or "What else this touches"
        if blast.get("size"):
            head += f" ({blast['size']})"
        body = ([blast["click_only_reason"]] if blast.get("click_only_reason") else []) \
            + [x if x.endswith(":") else f"- {x}" for x in (blast.get("lines") or [])[:10]] \
            + [f"- {x}" for x in (blast.get("not_checked") or [])[:6]] \
            + ([blast["clean"]] if blast.get("clean") else []) \
            + ([blast["note"]] if blast.get("note") else [])
        sections.append(head + ":\n" + "\n".join(body))
    if view.get("notes"):
        sections.append("\n".join(view["notes"]))
    if view.get("needs_click"):
        sections.insert(0, view["needs_click"])
    result = view.get("result") or {}
    res = result_lines(result, expanded) if result else {"text": "", "hidden": 0}
    banner = ""
    if result.get("banner"):
        banner = "\n".join([result["banner"]] + [f"- {x}" for x in (result.get("mismatches") or [])[:6]])
    toggle = (f"Show all {len(steps)} steps" if more > 0 else ("Show fewer" if expanded and len(steps) > COLLAPSED_STEPS else ""))
    if not toggle and res["hidden"]:
        toggle = "Show the whole result tree"
    elif not toggle and expanded and result.get("nodes"):
        toggle = "Show less"
    return {
        "title": view.get("title", ""),
        "subtitle": " | ".join(x for x in (view.get("subtitle"), counts) if x),
        "affected": affected,
        "red_lines": "\n".join(view.get("red_lines") or []),
        "steps": "\n".join(lines),
        "toggle": toggle,
        "sections": "\n\n".join(sections),
        "banner": banner,
        "result": res["text"],
        "approve": view.get("approve_label") or "Approve",
        "cancel": view.get("cancel_label") or "Cancel",
    }


def tickable(view: Dict[str, Any]) -> bool:
    """B1: a plan card whose steps can be ticked and unticked."""
    return view.get("kind") == "plan" and bool(view.get("selectable"))


def selection_state(view: Dict[str, Any], ticked: set) -> Dict[str, Any]:
    """What the overlay's Approve does for the current ticks (pure; no Tk):
    the button text and the selection to send (None = the whole card)."""
    all_n = [s["n"] for s in view.get("steps") or [] if s.get("selectable") and s.get("n") is not None]
    on = [n for n in all_n if n in ticked]
    if not tickable(view) or len(on) == len(all_n):
        return {"approve": view.get("approve_label") or "Approve", "selection": None, "count": len(on)}
    return {"approve": f"Approve {len(on)} of {len(all_n)}", "count": len(on),
            "selection": {"selected": on, "digest": view.get("digest") or ""}}


def branch_column(view: Dict[str, Any], idx: int) -> Dict[str, Any]:
    """B4: the overlay shows one way of a branch card at a time (pure; no Tk).
    The column is that way's own plan view; the card's differences, the way's
    resulting folders and the switch label are added to it."""
    cols = [c for c in view.get("columns") or [] if isinstance(c, dict)]
    if not cols:
        return {}
    idx = idx % len(cols)
    col = dict(cols[idx])
    other = cols[(idx + 1) % len(cols)]["label"] if len(cols) > 1 else ""
    tree = "Afterwards:\n" + "\n".join(f"- {n['folder']}: {n['count']} file{'s' if n['count'] != 1 else ''}"
                                       for n in col.get("tree") or [])
    diffs = view.get("differences") or []
    col["title"] = f"{view.get('title', '')} - way {col.get('label')} of {len(cols)}"
    col["subtitle"] = col.get("summary") or view.get("subtitle", "")
    col["notes"] = ([tree] if col.get("tree") else []) \
        + (["How they differ:\n" + "\n".join(f"- {d}" for d in diffs)] if diffs else []) \
        + [n for n in col.get("notes") or [] if n] + list(view.get("notes") or [])
    result = col.get("result") or {}
    if result:
        # the folded "Afterwards" list stands in for the full rehearsal tree (the overlay stays on screen)
        col["notes"].append(result.get("banner") or result.get("status") or "")
        col["result"] = None
    col["needs_click"] = view.get("needs_click") or col.get("needs_click") or ""
    col["approve_label"] = col.get("choose_label") or f"Choose {col.get('label')}"
    col["switch"] = f"Show way {other}" if other else ""
    col["another_way"] = False
    return col


def branch_choice(col: Dict[str, Any], ticked: set) -> Dict[str, Any]:
    """B4: what the overlay's Choose does for the shown way and its ticks."""
    state = selection_state(col, ticked)
    label = col.get("choose_label") or f"Choose {col.get('label')}"
    sel = state["selection"]
    return {"approve": f"{label} ({state['count']} of {len(requires_of(col))})" if sel else label,
            "count": state["count"],
            "choice": {"branch": col.get("label"), "digest": col.get("digest") or "",
                       "selected": sel["selected"] if sel else []}}


def requires_of(view: Dict[str, Any]) -> Dict[int, list]:
    return {s["n"]: list(s.get("requires") or []) for s in view.get("steps") or []
            if s.get("selectable") and s.get("n") is not None}


class Overlay:
    def __init__(self, root: tk.Tk, hide_after_seconds: float = 10.0):
        self.root = root
        self.hide_after_ms = int(hide_after_seconds * 1000)
        self._queue: "queue.Queue[Callable[[], None]]" = queue.Queue()
        self._hide_job = None
        self._approval_visible = False

        # Built with a probe palette (one unique colour per role) so each widget's roles can be
        # recorded, then painted with the real one before anything is drawn.
        probe = {role: "#0000%02x" % i for i, role in enumerate(PALETTES[DEFAULT_THEME])}
        P = probe
        self.theme = current_theme()
        self.P = PALETTES[self.theme]
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.configure(bg=P["bg"], highlightbackground=P["accent"], highlightthickness=1)

        self.status = tk.Label(self.win, text="ARK", bg=P["bg"], fg=P["accent"], font=("Segoe UI", 9, "bold"), anchor="w")
        self.status.pack(fill="x", padx=10, pady=(8, 2))
        self.transcript = tk.Label(self.win, text="", bg=P["bg"], fg=P["muted"], font=("Segoe UI", 9), anchor="w",
                                   justify="left", wraplength=WIDTH - 20)
        self.transcript.pack(fill="x", padx=10)
        self.reply = tk.Label(self.win, text="", bg=P["bg"], fg=P["text"], font=("Segoe UI", 10), anchor="w",
                              justify="left", wraplength=WIDTH - 20)
        self.reply.pack(fill="x", padx=10, pady=(2, 8))

        self.card = tk.Frame(self.win, bg=P["card"], highlightbackground=P["card_line"], highlightthickness=1)
        self.card_title = tk.Label(self.card, text="", bg=P["card"], fg=P["text"], font=("Segoe UI", 10, "bold"),
                                   anchor="w", justify="left", wraplength=WIDTH - 40)
        self.card_title.pack(fill="x", padx=8, pady=(6, 0))
        self.card_risk = tk.Label(self.card, text="", bg=P["card"], font=("Segoe UI", 9, "bold"), anchor="w")
        self.card_risk.pack(fill="x", padx=8)
        self.card_warning = tk.Label(self.card, text="", bg=P["card"], fg=P["danger_text"], font=("Segoe UI", 9),
                                     anchor="w", justify="left", wraplength=WIDTH - 40)
        self.card_warning.pack(fill="x", padx=8)
        self.card_args = tk.Label(self.card, text="", bg=P["sunken"], fg=P["text"], font=("Consolas", 8), anchor="w",
                                  justify="left", wraplength=WIDTH - 40)
        self.card_args.pack(fill="x", padx=8, pady=4)
        # R3.5 structured cards (plan / rewind / drift / red line): built from app.card_view
        self.view_frame = tk.Frame(self.card, bg=P["card"])
        self.view_sub = tk.Label(self.view_frame, text="", bg=P["card"], fg=P["muted"], font=("Segoe UI", 8),
                                 anchor="w", justify="left", wraplength=WIDTH - 40)
        self.view_sub.pack(fill="x")
        self.view_affected = tk.Label(self.view_frame, text="", bg=P["card"], fg=P["muted"], font=("Segoe UI", 8),
                                      anchor="w", justify="left", wraplength=WIDTH - 40)
        self.view_affected.pack(fill="x")
        self.view_red = tk.Label(self.view_frame, text="", bg=P["red_bg"], fg=P["red_text"], font=("Segoe UI", 9, "bold"),
                                 anchor="w", justify="left", wraplength=WIDTH - 44)
        self.view_steps = tk.Label(self.view_frame, text="", bg=P["sunken"], fg=P["text"], font=("Segoe UI", 8), anchor="w",
                                   justify="left", wraplength=WIDTH - 40)
        self.view_steps.pack(fill="x", pady=(4, 0))
        # B1: tickable plan cards show checkboxes instead of the plain step list
        self.view_checks = tk.Frame(self.view_frame, bg=P["sunken"])
        self.view_notice = tk.Label(self.view_frame, text="", bg=P["notice_bg"], fg=P["notice_text"], font=("Segoe UI", 8),
                                    anchor="w", justify="left", wraplength=WIDTH - 44)
        self._ticked: set = set()
        self._on_approve = None
        self.view_toggle = tk.Button(self.view_frame, text="", bg=P["card"], fg=P["accent"], relief="flat",
                                     font=("Segoe UI", 8, "underline"), cursor="hand2", anchor="w")
        self.view_sections = tk.Label(self.view_frame, text="", bg=P["card"], fg=P["text"], font=("Segoe UI", 8),
                                      anchor="w", justify="left", wraplength=WIDTH - 40)
        self.view_sections.pack(fill="x", pady=(4, 0))
        # B3: the rehearsal's mismatch banner (yellow) and its Result tree
        self.view_banner = tk.Label(self.view_frame, text="", bg=P["warn_bg"], fg=P["warn_text"], font=("Segoe UI", 9, "bold"),
                                    anchor="w", justify="left", wraplength=WIDTH - 44)
        self.view_result = tk.Label(self.view_frame, text="", bg=P["sunken"], fg=P["text"], font=("Consolas", 8), anchor="w",
                                    justify="left", wraplength=WIDTH - 40)
        self._view = None
        self._view_expanded = False
        buttons = tk.Frame(self.card, bg=P["card"])
        buttons.pack(fill="x", padx=8, pady=(0, 8))
        self.approve_btn = tk.Button(buttons, text="Approve", bg=P["approve_bg"], fg=P["approve_text"], relief="flat", width=10)
        self.approve_btn.pack(side="left")
        self.deny_btn = tk.Button(buttons, text="Deny", bg=P["deny_bg"], fg=P["deny_text"], relief="flat", width=10)
        self.deny_btn.pack(side="right")
        # B4: the switch between the two ways of a branch card, and "Show me another way"
        self.switch_btn = tk.Button(buttons, text="", bg=P["switch_bg"], fg=P["text"], relief="flat",
                                    command=lambda: self._switch_branch())
        self.another_btn = tk.Button(buttons, text="Show me another way", bg=P["card"], fg=P["accent"], relief="flat",
                                     font=("Segoe UI", 8, "underline"), cursor="hand2",
                                     command=lambda: self._another_way())
        self._branches = None
        self._branch_idx = 0

        self._roles = self._collect_roles(probe)
        self._paint()
        self.win.withdraw()
        self.root.after(50, self._drain)

    # ── theme ───────────────────────────────────────────────────────────
    _COLOUR_OPTIONS = ("bg", "fg", "highlightbackground", "activebackground", "activeforeground", "selectcolor")

    def _collect_roles(self, probe: Dict[str, str]):
        by_colour = {v: k for k, v in probe.items()}
        roles, todo = [], [self.win]
        while todo:
            w = todo.pop()
            todo.extend(w.winfo_children())
            for opt in self._COLOUR_OPTIONS:
                try:
                    value = str(w.cget(opt)).lower()
                except tk.TclError:
                    continue
                if value in by_colour:
                    roles.append((w, opt, by_colour[value]))
        return roles

    def _paint(self) -> None:
        for w, opt, role in self._roles:
            try:
                w.config(**{opt: self.P[role]})
            except tk.TclError:
                pass

    def _follow_theme(self) -> None:
        theme = current_theme()
        if theme != self.theme:
            self.theme, self.P = theme, PALETTES[theme]
            self._paint()

    def _risk_colour(self, risk: str) -> str:
        return RISK_COLOURS[self.theme].get(risk, self.P["text"])

    # ── Thread-safe API ─────────────────────────────────────────────────
    def post(self, fn: Callable[[], None]) -> None:
        self._queue.put(fn)

    def set_state(self, state: str) -> None:
        self.post(lambda: self._set_state(state))

    def show_transcript(self, text: str) -> None:
        self.post(lambda: self._set_text(self.transcript, f"You: {text}"))

    def show_reply(self, text: str) -> None:
        self.post(lambda: self._set_text(self.reply, f"ARK: {text}"))

    def show_approval(self, approval: Dict[str, Any], on_approve: Callable[[], None], on_deny: Callable[[], None]) -> None:
        self.post(lambda: self._show_approval(approval, on_approve, on_deny))

    def clear_approval(self) -> None:
        self.post(self._clear_approval)

    # ── Tk-thread internals ─────────────────────────────────────────────
    def _drain(self) -> None:
        while True:
            try:
                fn = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception as e:
                print(f"[assistant] overlay update failed: {type(e).__name__}: {e}")
        self.root.after(50, self._drain)

    def _set_state(self, state: str) -> None:
        self.status.config(text=f"ARK - {state}")
        if state == "listening":
            self.transcript.config(text="")
            self.reply.config(text="")
        self._reveal()

    def _set_text(self, label: tk.Label, text: str) -> None:
        label.config(text=text)
        self._reveal()

    def _render_view(self) -> None:
        text = format_card_view(self._view, self._view_expanded)
        self.card_title.config(text=text["title"])
        self.view_sub.config(text=text["subtitle"])
        self.view_affected.config(text=text["affected"])
        if text["red_lines"]:
            self.view_red.config(text=text["red_lines"])
            self.view_red.pack(fill="x", pady=(4, 0), before=self.view_steps)
        else:
            self.view_red.pack_forget()
        self.view_steps.config(text=text["steps"])
        anchor = self.view_steps
        if tickable(self._view):
            self.view_steps.pack_forget()
            self._render_checks()
            self.view_checks.pack(fill="x", pady=(4, 0), before=self.view_sections)
            anchor = self.view_checks
        else:
            self.view_checks.pack_forget()
            self.view_steps.pack(fill="x", pady=(4, 0), before=self.view_sections)
        if text["toggle"]:
            self.view_toggle.config(text=text["toggle"], command=self._toggle_steps)
            self.view_toggle.pack(fill="x", after=anchor)
        else:
            self.view_toggle.pack_forget()
        if self.view_notice.cget("text") and tickable(self._view):
            self.view_notice.pack(fill="x", pady=(4, 0), before=self.view_sections)
        else:
            self.view_notice.pack_forget()
        self.view_sections.config(text=text["sections"])
        if text.get("banner"):
            self.view_banner.config(text=text["banner"])
            self.view_banner.pack(fill="x", pady=(4, 0), before=self.view_red if text["red_lines"] else
                                  (self.view_checks if tickable(self._view) else self.view_steps))
        else:
            self.view_banner.pack_forget()
        if text.get("result"):
            self.view_result.config(text=text["result"])
            self.view_result.pack(fill="x", pady=(4, 0), after=self.view_sections)
        else:
            self.view_result.pack_forget()
        if self._branches is not None:
            text["approve"] = branch_choice(self._view, self._ticked)["approve"]
        elif tickable(self._view):
            text["approve"] = selection_state(self._view, self._ticked)["approve"]
        if self._branches is not None and self._view.get("switch"):
            self.switch_btn.config(text=self._view["switch"])
            self.switch_btn.pack(side="left", padx=(6, 0))
        else:
            self.switch_btn.pack_forget()
        if self._branches is None and self._view.get("another_way"):
            self.another_btn.pack(side="left", padx=(6, 0))
        else:
            self.another_btn.pack_forget()
        self.approve_btn.config(text=text["approve"], width=max(10, len(text["approve"]) + 2))
        self.deny_btn.config(text=text["cancel"], width=max(10, len(text["cancel"]) + 2))
        self._reveal()

    def _render_checks(self) -> None:
        for child in self.view_checks.winfo_children():
            child.destroy()
        view = self._view
        for g in view.get("rule_groups") or []:
            on = sum(1 for n in g["steps"] if n in self._ticked)
            var = tk.IntVar(value=1 if on == len(g["steps"]) else 0)
            tk.Checkbutton(self.view_checks, text=f"Rule {g['text']}", variable=var, bg=self.P["sunken"], fg=self.P["accent"],
                           selectcolor=self.P["card"], activebackground=self.P["sunken"], font=("Segoe UI", 8, "bold"),
                           anchor="w", justify="left", wraplength=WIDTH - 60,
                           command=lambda g=g, v=var: self._tick_many(g["steps"], bool(v.get()))).pack(fill="x")
        steps = view.get("steps") or []
        shown = steps if self._view_expanded else steps[:COLLAPSED_STEPS]
        for st in shown:
            n = st.get("n")
            var = tk.IntVar(value=1 if n in self._ticked else 0)
            label = step_line(st) if (n in self._ticked or not st.get("selectable")) else \
                step_line({**st, "badge": "won't run"})
            cb = tk.Checkbutton(self.view_checks, text=label, variable=var, bg=self.P["sunken"],
                                fg=self.P["text"] if n in self._ticked else self.P["muted"], selectcolor=self.P["card"],
                                activebackground=self.P["sunken"], activeforeground=self.P["text"], font=("Segoe UI", 8), anchor="w", justify="left",
                                wraplength=WIDTH - 60, command=lambda n=n, v=var: self._tick(n, bool(v.get())))
            if not st.get("selectable"):
                cb.config(state="disabled")
            cb.pack(fill="x")

    def _tick(self, n: int, on: bool) -> None:
        from app import plan_deps
        self._ticked, changed = plan_deps.toggle(self._ticked, n, on, requires_of(self._view))
        msg = plan_deps.tick_message(changed, n) if on else plan_deps.untick_message(changed, n, [])
        self.view_notice.config(text=msg)
        self._render_view()

    def _tick_many(self, members, on: bool) -> None:
        from app import plan_deps
        req, others = requires_of(self._view), []
        for n in members:
            self._ticked, changed = plan_deps.toggle(self._ticked, n, on, req)
            others += [x for x in changed if x not in members]
        extra = sorted(set(others))
        msg = (plan_deps.tick_message(extra, members[0]) if on else plan_deps.untick_message(extra, members[0], [])) \
            if extra else ""
        self.view_notice.config(text=msg)
        self._render_view()

    def _switch_branch(self) -> None:
        """B4: show the other way (the ticks start fresh for it)."""
        if self._branches is None:
            return
        self._branch_idx = (self._branch_idx + 1) % max(1, len(self._branches.get("columns") or []))
        self._view = branch_column(self._branches, self._branch_idx)
        self._ticked = {s["n"] for s in self._view.get("steps") or [] if s.get("selectable") and s.get("n") is not None}
        self.view_notice.config(text="")
        self._render_view()

    def _another_way(self) -> None:
        """B4: "Show me another way" -- approves nothing; the controller asks
        the backend and shows the new card."""
        callback = self._on_approve
        self._clear_approval()
        callback({"another_way": True})

    def _approve_view(self) -> None:
        if self._branches is not None:
            state = branch_choice(self._view, self._ticked)
            if state["count"] == 0:
                self.view_notice.config(text="Tick at least one step, or press Cancel.")
                self._render_view()
                return
            callback = self._on_approve
            self._clear_approval()
            callback(state["choice"])
            return
        if not (self._view and tickable(self._view)):
            callback = self._on_approve
            self._clear_approval()
            callback()
            return
        state = selection_state(self._view, self._ticked)
        if state["count"] == 0:
            self.view_notice.config(text="Tick at least one step, or press Cancel.")
            self._render_view()
            return
        callback = self._on_approve
        self._clear_approval()
        if state["selection"] is not None:
            callback(state["selection"])
        else:
            callback()

    def _toggle_steps(self) -> None:
        self._view_expanded = not self._view_expanded
        self._render_view()

    def _show_approval(self, approval, on_approve, on_deny) -> None:
        self._follow_theme()
        view = approval.get("card_view")
        if isinstance(view, dict):
            # B2 fixes: the highest real step risk, not the click-only tool's rating
            risk = str(view.get("risk") or approval.get("risk_level") or "unknown").lower()
            self._branches, self._branch_idx = (view, 0) if view.get("kind") == "branches" else (None, 0)
            if self._branches is not None:
                view = branch_column(view, 0)
            self._view, self._view_expanded = view, False
            self.card_args.pack_forget()
            self.card_warning.pack_forget()
            self.card_risk.config(text=f"Risk: {risk.upper()}" + ("  -  click only" if view.get("click_only") else ""),
                                  fg=self._risk_colour(risk))
            self.view_frame.pack(fill="x", padx=8, pady=(2, 4), before=self.approve_btn.master)
            self._ticked = {s["n"] for s in view.get("steps") or [] if s.get("selectable") and s.get("n") is not None}
            self.view_notice.config(text="")
            self._on_approve = on_approve
            self.approve_btn.config(command=self._approve_view)
            self.deny_btn.config(command=lambda: (self._clear_approval(), on_deny()))
            self.card.pack(fill="x", padx=10, pady=(0, 10))
            self._approval_visible = True
            self._render_view()
            return
        self._view = None
        self._branches = None
        self.switch_btn.pack_forget()
        self.another_btn.pack_forget()
        self.view_frame.pack_forget()
        self.card_warning.pack(fill="x", padx=8, before=self.approve_btn.master)
        self.card_args.pack(fill="x", padx=8, pady=4, before=self.approve_btn.master)
        self.approve_btn.config(text="Approve", width=10)
        self.deny_btn.config(text="Deny", width=10)
        risk = str(approval.get("risk_level") or "unknown").lower()
        preview = approval.get("browser_action_preview") or "\n".join(approval.get("sequence_preview") or [])
        self.card_title.config(text=f"ARK wants to use: {approval.get('tool_name', '?')}" + (f"\n{preview}" if preview else ""))
        self.card_risk.config(text=f"Risk: {risk.upper()}", fg=self._risk_colour(risk))
        self.card_warning.config(text=approval.get("approval_warning") or "")
        self.card_args.config(text=format_arguments(approval.get("arguments")))
        self.approve_btn.config(command=lambda: (self._clear_approval(), on_approve()))
        self.deny_btn.config(command=lambda: (self._clear_approval(), on_deny()))
        self.card.pack(fill="x", padx=10, pady=(0, 10))
        self._approval_visible = True
        self._reveal()

    def _clear_approval(self) -> None:
        self._branches = None
        self.card.pack_forget()
        self._approval_visible = False
        self._schedule_hide()

    def _reveal(self) -> None:
        self._follow_theme()
        self.win.deiconify()
        self.win.update_idletasks()
        height = self.win.winfo_reqheight()
        x = self.win.winfo_screenwidth() - WIDTH - 16
        y = self.win.winfo_screenheight() - height - 56
        self.win.geometry(f"{WIDTH}x{height}+{x}+{y}")
        self._schedule_hide()

    def _schedule_hide(self) -> None:
        if self._hide_job is not None:
            self.root.after_cancel(self._hide_job)
        self._hide_job = self.root.after(self.hide_after_ms, self._maybe_hide)

    def _maybe_hide(self) -> None:
        self._hide_job = None
        if not self._approval_visible:
            self.win.withdraw()
