"""
Checks text contrast (WCAG 2.x, at least 4.5:1) for every ARK theme.

    python scripts/check_contrast.py            prints the failures and a summary
    python scripts/check_contrast.py --all      prints every pair

Pairs checked, per theme (frontend/src/theme.css):
  1. every rule in frontend/src/index.css that sets both a text colour and a
     background (a see-through background is laid over each neutral surface);
  2. every text colour used anywhere, on every neutral surface;
  3. the fixed pairs: buttons, active tabs, badges on their own surfaces;
  4. the assistant overlay's palettes (ark/assistant/overlay.py).
Exit code 1 if any pair is under 4.5:1.
"""

import os
import re
import sys
from typing import Dict, List, Optional, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
THEME_CSS = os.path.join(ROOT, "frontend", "src", "theme.css")
INDEX_CSS = os.path.join(ROOT, "frontend", "src", "index.css")
MIN_RATIO = 4.5
RGBA = Tuple[float, float, float, float]

# Meter fills: they colour a bar and hold no text.
SKIP_RULES = (".score-high", ".score-med", ".score-low")
# Neutral surfaces any text may sit on.
SURFACES = ["bg", "surface", "surface-2", "surface-input", "surface-sunken", "surface-deep", "surface-hover",
            "surface-modal", "surface-step", "chip-bg", "info-surface", "bubble-you", "bubble-ark"]
# What a see-through background (a badge, a tint) can sit on: page, panels and cards.
CONTAINERS = ["bg", "surface", "surface-2", "surface-input", "surface-sunken", "surface-modal", "surface-step"]
# Text colours that only appear on their own surface (checked in FIXED, not on every surface).
OWN_SURFACE_ONLY = {"btn-primary-text", "btn-approve-text", "btn-deny-text", "btn-go-text", "btn-danger-text",
                    "tab-active-text", "on-danger", "danger-text-soft",
                    "bg"}  # --bg as text: only on a hover fill (the Stop button)
FIXED = [  # (text token, background token)
    ("btn-primary-text", "btn-primary-bg"), ("btn-primary-text", "btn-primary-hover"),
    ("btn-approve-text", "btn-approve-bg"), ("btn-approve-text", "btn-approve-hover"),
    ("btn-deny-text", "btn-deny-bg"), ("btn-deny-text", "btn-deny-hover"),
    ("btn-go-text", "btn-go-bg"), ("btn-danger-text", "btn-danger-bg"),
    ("tab-active-text", "tab-active-bg"), ("on-danger", "danger-solid"), ("bg", "error-text"),
    ("danger-text-soft", "danger-surface"), ("danger-text", "danger-surface"), ("danger-text", "error-bg"),
    ("error-text", "error-bg"), ("warn-text", "warn-surface"), ("success-text", "success-surface"),
    ("text", "warn-surface"), ("text", "danger-surface"), ("text", "error-bg"),
]


def parse_colour(v: str) -> Optional[RGBA]:
    v = v.strip().lower()
    m = re.fullmatch(r"#([0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})", v)
    if m:
        h = m.group(1)
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        a = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), a)
    m = re.fullmatch(r"rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+)\s*)?\)", v)
    if m:
        return (float(m.group(1)), float(m.group(2)), float(m.group(3)), float(m.group(4) or 1))
    if v == "white":
        return (255, 255, 255, 1.0)
    if v == "black":
        return (0, 0, 0, 1.0)
    return None


def over(top: RGBA, base: RGBA) -> RGBA:
    a = top[3]
    return tuple(top[i] * a + base[i] * (1 - a) for i in range(3)) + (1.0,)


def luminance(c: RGBA) -> float:
    def ch(x):
        x = x / 255
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4
    return 0.2126 * ch(c[0]) + 0.7152 * ch(c[1]) + 0.0722 * ch(c[2])


def ratio(fg: RGBA, bg: RGBA) -> float:
    a, b = luminance(fg), luminance(bg)
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)


def load_themes() -> Dict[str, Dict[str, str]]:
    css = re.sub(r"/\*.*?\*/", "", open(THEME_CSS, encoding="utf-8").read(), flags=re.S)
    themes: Dict[str, Dict[str, str]] = {}
    for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        names = re.findall(r'data-theme="(\w+)"', sel) or (["dark"] if ":root" in sel else [])
        tokens = dict(re.findall(r"--([a-z0-9-]+)\s*:\s*([^;]+);", body))
        for n in names:
            themes.setdefault(n, {}).update(tokens)
    base = themes["dark"]
    return {n: ({**base, **t} if n != "dark" else t) for n, t in themes.items()}


def resolve(value: str, tokens: Dict[str, str]) -> Optional[RGBA]:
    value = value.strip()
    m = re.fullmatch(r"var\(--([a-z0-9-]+)(?:\s*,[^)]*)?\)", value)
    if m:
        return parse_colour(tokens[m.group(1)]) if m.group(1) in tokens else None
    return parse_colour(value)


def rule_pairs() -> List[Tuple[str, str, str]]:
    """(selector, colour value, background value) for rules that set both."""
    css = re.sub(r"/\*.*?\*/", "", open(INDEX_CSS, encoding="utf-8").read(), flags=re.S)
    out = []
    for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        decls = dict((k.strip().lower(), v.strip()) for k, v in
                     (d.split(":", 1) for d in body.split(";") if ":" in d))
        fg = decls.get("color")
        bg = decls.get("background-color") or decls.get("background")
        if " ".join(sel.split()) in SKIP_RULES:
            continue
        if fg and bg and "gradient" not in bg and "opacity" not in decls:
            bg = bg.split()[0] if bg.startswith("var(") or bg.startswith("#") else bg
            out.append((" ".join(sel.split())[-48:], fg, bg))
    return out


def text_tokens_used() -> List[str]:
    css = open(INDEX_CSS, encoding="utf-8").read()
    return sorted(set(re.findall(r"(?<![a-z-])color\s*:\s*var\(--([a-z0-9-]+)", css)))


def overlay_pairs():
    sys.path.insert(0, ROOT)
    from ark.assistant.overlay import PALETTES, RISK_COLOURS
    for theme, p in PALETTES.items():
        for fg in ("text", "muted", "accent", "danger_text"):
            for bg in ("bg", "card", "sunken"):
                yield theme, f"overlay {fg} on {bg}", p[fg], p[bg]
        for fg, bg in (("red_text", "red_bg"), ("notice_text", "notice_bg"), ("warn_text", "warn_bg"),
                       ("approve_text", "approve_bg"), ("deny_text", "deny_bg"), ("text", "switch_bg")):
            yield theme, f"overlay {fg} on {bg}", p[fg], p[bg]
        for risk, c in RISK_COLOURS[theme].items():
            yield theme, f"overlay risk {risk} on card", c, p["card"]


def check() -> Tuple[List[tuple], int]:
    themes = load_themes()
    rows, checked = [], 0

    def add(theme, what, fg: Optional[RGBA], bg: Optional[RGBA], bases: List[RGBA]):
        nonlocal checked
        if fg is None or bg is None:
            return
        worst = None
        for base in bases:
            b = over(bg, base) if bg[3] < 1 else bg
            f = over(fg, b) if fg[3] < 1 else fg
            r = ratio(f, b)
            worst = r if worst is None else min(worst, r)
        checked += 1
        rows.append((theme, what, round(worst, 2)))

    for name, tokens in themes.items():
        surfaces = [parse_colour(tokens[s]) for s in CONTAINERS if s in tokens]
        for sel, fg, bg in rule_pairs():
            add(name, f"rule {sel}", resolve(fg, tokens), resolve(bg, tokens), surfaces)
        for t in text_tokens_used():
            if t in OWN_SURFACE_ONLY or t not in tokens:
                continue
            for s in SURFACES:
                add(name, f"--{t} on --{s}", parse_colour(tokens[t]), parse_colour(tokens[s]), [parse_colour(tokens["bg"])])
        for fg, bg in FIXED:
            add(name, f"--{fg} on --{bg}", parse_colour(tokens[fg]), parse_colour(tokens[bg]), surfaces)
    for theme, what, fg, bg in overlay_pairs():
        add(theme, what, parse_colour(fg), parse_colour(bg), [parse_colour(bg)])
    return rows, checked


def main(argv=None) -> int:
    show_all = "--all" in (argv or sys.argv[1:])
    rows, checked = check()
    bad = [r for r in rows if r[2] < MIN_RATIO]
    for theme, what, r in (rows if show_all else bad):
        print(f"{'FAIL' if r < MIN_RATIO else 'ok  '}  {theme:6} {r:5.2f}:1  {what}")
    by_theme: Dict[str, List[float]] = {}
    for theme, _, r in rows:
        by_theme.setdefault(theme, []).append(r)
    for theme, rs in sorted(by_theme.items()):
        print(f"{theme}: {len(rs)} pairs, lowest {min(rs):.2f}:1, {sum(1 for r in rs if r < MIN_RATIO)} under {MIN_RATIO}:1")
    print(f"{checked} pairs checked, {len(bad)} under {MIN_RATIO}:1")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
