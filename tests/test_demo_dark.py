"""Demo dark: themes (Dark default, Black, Navy), snow and the snowman. Looks only:
nothing here reaches the permission engine, tools, approvals or action hashes."""
import json
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONT = os.path.join(ROOT, "frontend", "src")
WINDOW = {"X-ARK-Settings": "1", "Origin": "http://127.0.0.1:5173"}


def _src(*parts):
    return open(os.path.join(FRONT, *parts), encoding="utf-8").read()


@pytest.fixture
def settings_file(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"first_run_complete": True, "rehearse_plans": "never"}), encoding="utf-8")
    monkeypatch.setenv("ARK_SETTINGS_FILE", str(path))
    return path


# ── Part 1: colours come from tokens; text passes 4.5:1 on every theme ─────
def test_every_colour_in_the_stylesheet_is_a_token():
    css = re.sub(r"/\*.*?\*/", "", _src("index.css"), flags=re.S)
    css = re.sub(r"\.theme-swatch--\w+ \{[^}]*\}", "", css)       # the three swatches show each theme's own colour
    literals = re.findall(r"#[0-9a-fA-F]{3,8}\b|rgba?\([^)]*\)", css)
    neutral = [c for c in literals if re.sub(r"\s", "", c).startswith(("rgba(255,255,255", "rgba(0,0,0"))]
    assert literals == neutral, sorted(set(literals) - set(neutral))   # only see-through white/black washes remain
    theme = _src("theme.css")
    for name in ("dark", "black", "navy"):
        assert f'html[data-theme="{name}"]' in theme
    assert ":root,\nhtml[data-theme=\"dark\"]" in theme                  # Dark is the default


def test_dark_palette_is_the_one_asked_for_and_has_no_blue_brand():
    theme = _src("theme.css")
    dark = theme[:theme.index('\nhtml[data-theme="black"] {')]
    want = {"bg": "#0F1113", "surface": "#181B1F", "surface-2": "#22262B", "border": "#30353B",
            "text": "#ECEAE4", "text-2": "#A9ADB3", "btn-primary-bg": "#ECEAE4", "accent": "#ECEAE4"}
    for token, value in want.items():
        assert re.search(rf"\n  --{token}: {value};", dark), token
    assert re.search(r"\n  --btn-primary-text: #0F1113;", dark)            # off-white buttons, dark text


def test_text_contrast_passes_on_every_theme(capsys):
    import sys
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import check_contrast
    rows, checked = check_contrast.check()
    bad = [r for r in rows if r[2] < 4.5]
    assert checked > 900 and not bad, bad[:10]
    assert {r[0] for r in rows} == {"dark", "black", "navy"}


def test_display_settings_are_checked_and_only_the_window_can_change_them(settings_file):
    from app import app_settings
    assert app_settings.get_display() == {"theme": "dark", "snow": True}        # defaults: Dark, snow on
    assert app_settings.set_display({"theme": "navy"}) == {"theme": "navy", "snow": True}
    for bad in ({"theme": "light"}, {"snow": "yes"}, {"colour": "red"}, ["dark"]):
        with pytest.raises(app_settings.SettingsError):
            app_settings.set_display(bad)
    saved = json.loads(settings_file.read_text(encoding="utf-8"))
    assert saved["display"] == {"theme": "navy", "snow": True} and saved["rehearse_plans"] == "never"   # rest kept

    from fastapi.testclient import TestClient
    import api.main as m
    c = TestClient(m.app)
    assert c.put("/api/v1/settings/display", json={"theme": "black"}).status_code in (400, 401, 403)
    assert c.put("/api/v1/settings/display", json={"theme": "black"}, headers={"X-ARK-Settings": "1"}).status_code == 403
    r = c.put("/api/v1/settings/display", json={"theme": "black", "snow": False}, headers=WINDOW)
    assert r.status_code == 200 and r.json()["display"] == {"theme": "black", "snow": False}
    assert c.put("/api/v1/settings/display", json={"theme": "pink"}, headers=WINDOW).status_code == 400
    assert c.get("/api/v1/settings/app").json()["display"] == {"theme": "black", "snow": False}


def test_theme_is_set_before_the_first_paint_and_switches_in_one_click():
    html = open(os.path.join(ROOT, "frontend", "index.html"), encoding="utf-8").read()
    head = html[:html.index("</head>")]
    assert "localStorage.getItem('ark_theme')" in head and "setAttribute('data-theme'" in head
    assert "main.tsx" not in head                                            # the inline script runs before the app
    assert "style.backgroundColor" not in head                               # nothing that outlives a theme change
    assert _src("main.tsx").index("./theme.css") < _src("main.tsx").index("./index.css")
    button = _src("components", "ThemeButton.tsx")
    assert "onClick={() => setTheme(next)}" in button and "aria-label={`Theme: ${themeLabel(theme)}" in button
    assert "<ThemeButton />" in _src("App.tsx")
    main_js = open(os.path.join(ROOT, "electron", "main.js"), encoding="utf-8").read()
    assert "backgroundColor: shellTheme().bg" in main_js


def test_overlay_follows_the_theme_with_the_same_roles(settings_file):
    from app import app_settings
    from ark.assistant import overlay
    roles = set(overlay.PALETTES["dark"])
    assert all(set(p) == roles for p in overlay.PALETTES.values())
    assert set(overlay.RISK_COLOURS) == set(overlay.PALETTES)
    assert overlay.current_theme() == "dark"
    app_settings.set_display({"theme": "black"})
    assert overlay.current_theme() == "black"
    settings_file.write_text("not json", encoding="utf-8")
    assert overlay.current_theme() == "dark"                                  # unreadable: Dark, never an error


def test_overlay_repaints_when_the_theme_changes(settings_file):
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except Exception as e:  # no display
        pytest.skip(f"no Tk display: {e}")
    root.withdraw()
    try:
        from app import app_settings
        from ark.assistant.overlay import Overlay, PALETTES
        ov = Overlay(root, hide_after_seconds=60)
        assert ov.win.cget("bg").lower() == PALETTES["dark"]["bg"].lower()
        assert ov.approve_btn.cget("fg").lower() == PALETTES["dark"]["approve_text"].lower()
        app_settings.set_display({"theme": "navy"})
        ov._follow_theme()
        assert ov.win.cget("bg").lower() == PALETTES["navy"]["bg"].lower()
        assert ov.status.cget("fg").lower() == PALETTES["navy"]["accent"].lower()
        assert ov.deny_btn.cget("bg").lower() == PALETTES["navy"]["deny_bg"].lower()
    finally:
        root.destroy()


# ── Part 2: snow on the home screen and the intro only, behind everything ──
def _css_rule(css, selector):
    m = re.search(re.escape(selector) + r" \{([^}]*)\}", css)
    assert m, selector
    return m.group(1)


def test_snow_is_light_behind_content_and_never_catches_a_click():
    snow = _src("components", "Snow.tsx")
    assert "export const MAX_FLAKES = 60;" in snow
    assert "Math.min(MAX_FLAKES," in snow                       # never more than 60 flakes
    assert 'aria-hidden="true"' in snow
    assert "visibilitychange" in snow and "prefers-reduced-motion: reduce" in snow
    assert "enabled && visible && !reduced" in snow             # off when hidden or reduced motion
    assert "http" not in snow and "fetch(" not in snow
    css = _src("index.css")
    layer = _css_rule(css, ".snow-layer")
    assert "z-index: -1" in layer and "pointer-events: none" in layer
    # The page colour sits on <html>, so the -1 layer is between it and the content.
    assert "background-color: var(--bg)" in _css_rule(css, "\nhtml")
    assert "background-color: transparent" in _css_rule(css, "\nbody")
    keyframes = re.search(r"@keyframes ark-snow-fall \{(.*?)\}\s*\}", css, re.S).group(1)
    assert "transform" in keyframes and not re.search(r"\b(left|top|width|height|margin)\s*:", keyframes)
    assert re.search(r"@media \(prefers-reduced-motion: reduce\) \{\s*\.snow-layer \{ display: none; \}", css)


def test_snow_shows_only_on_home_and_the_intro_and_stops_for_a_task():
    app = _src("App.tsx")
    m = re.search(r"const snowActive = ([^;]*);", app)
    assert m
    cond = m.group(1)
    for part in ("snowAllowed", "(showHome || messages.length === 0)", "!taskRunning", "!showSettings",
                 "!showActivityLog", "!wizard", "!showIntro"):
        assert part in cond, part
    assert "const taskRunning = isLoading ||" in app and "!m.agentTask.isTerminal" in app
    assert "<Snow active={snowActive} />" in app
    assert app.count("<Snow ") == 1                             # one layer in the app window
    intro = _src("components", "IntroSequence.tsx")
    assert "<Snow active={snowAllowed} contained />" in intro
    assert "http" not in intro and "fetch(" not in intro


def test_snow_setting_defaults_on_and_is_saved(settings_file):
    from app import app_settings
    assert app_settings.get_display()["snow"] is True
    app_settings.set_display({"snow": False})
    assert app_settings.get_display() == {"theme": "dark", "snow": False}
    display = _src("display.ts")
    assert "!== 'off'" in display                               # nothing stored means On
    look = _src("components", "settings", "AppSettingsWindow.tsx")
    assert "Snow" in look and "setSnow(true)" in look and "setSnow(false)" in look


# ── Part 3: the snowman melts and rewinds; labelled, keyboard, no sound ────
def test_snowman_is_a_labelled_button_that_melts_and_rewinds():
    sm = _src("components", "Snowman.tsx")
    assert '<button\n      type="button"' in sm                 # Enter and Space work, it takes focus
    for label in ("Snowman. Press to melt it.", "Melted snowman. Press to rewind it."):
        assert label in sm
    assert 'aria-live="polite"' in sm and 'aria-hidden="true"' in sm
    assert "<image" not in sm and "href=" not in sm            # drawn here, no outside artwork
    for banned in ("Audio", "play(", "http", "fetch("):
        assert banned not in sm, banned
    app = _src("App.tsx")
    assert "{snowActive && showHome && <Snowman />}" in app     # only with the snow, only on home


def test_snowman_rewind_is_the_melt_played_backwards_and_stays_out_of_the_way():
    css = _src("index.css")
    found = re.findall(r"\.sm-(\w+) +\{ --melt-delay: (\d+)ms;\s+--rewind-delay: (\d+)ms;", css)
    parts = {n: (int(m), int(r)) for n, m, r in found}
    assert set(parts) == {"hat", "head", "scarf", "arms", "middle", "puddle", "bottom"}
    total = max(m for m, _ in parts.values()) + 700
    for name, (melt, rewind) in parts.items():
        assert melt + 700 + rewind == total, name               # same timeline, reversed
    m = re.search(r"export const MELT_MS = (\d+);", _src("components", "Snowman.tsx"))
    assert int(m.group(1)) == total
    rule = _css_rule(css, ".snowman")
    assert "position: fixed; left: 20px; bottom: 20px;" in rule and "width: 56px" in rule
    # 20 + 56 px stays left of the 1000 px column whenever the snowman is shown
    assert "@media (max-width: 1159px) { .snowman { display: none; } }" in css
    assert "@media (prefers-reduced-motion: reduce) { .snowman { display: none; } }" in css
    assert ".snowman:focus-visible { outline: 2px solid var(--accent)" in css
    snowman_css = css[css.index("Demo dark: snowman"):]
    for colour in re.findall(r"var\(--(snowman-[\w-]+)\)", snowman_css):
        assert f"--{colour}:" in _src("theme.css"), colour
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", snowman_css)   # neutral tokens only
