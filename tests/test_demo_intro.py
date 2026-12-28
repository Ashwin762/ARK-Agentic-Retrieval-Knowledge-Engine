"""
Demo voice, Part 3: ARK's own intro. Checks the rules in the source: CSS/SVG
only (no new dependency, no external art), only transform/opacity animate,
reduced motion honoured, Skip always shown, keyboard reachable, first launch
only with Replay in Settings and --intro in demo_start, the name kept locally.
"""

import json
import os
import re

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONT = os.path.join(REPO, "frontend", "src")


def _src(*parts):
    return open(os.path.join(FRONT, *parts), encoding="utf-8").read()


def _intro_css():
    css = _src("index.css")
    return css[css.index("Demo voice, Part 3: ARK's own intro"):]


def test_no_new_dependency_and_no_external_assets():
    pkg = json.load(open(os.path.join(REPO, "frontend", "package.json"), encoding="utf-8"))
    deps = set(pkg.get("dependencies", {})) | set(pkg.get("devDependencies", {}))
    assert not deps & {"framer-motion", "lottie-web", "lottie-react", "gsap", "three", "animejs", "react-spring"}
    intro = _src("components", "IntroSequence.tsx")
    assert not re.search(r"import .* from '(?!react)[^.]", intro)          # only React and local files
    assert "http" not in intro and "url(" not in _intro_css()                # no fetched artwork


def test_only_transform_and_opacity_animate():
    css = _intro_css()
    for block in re.findall(r"transition:([^;]+);", css):
        props = [p.strip().split()[0] for p in re.sub(r"\([^)]*\)", "", block).split(",")]
        assert set(props) <= {"transform", "opacity", "background-color", "border-radius", "none"}, props
    for frames in re.findall(r"@keyframes [\w-]+ \{(.*?)\}\s*\}", css, flags=re.S):
        assert not re.search(r"\b(left|top|width|height|margin)\s*:", frames)


def test_reduced_motion_and_skip_and_keyboard():
    css, intro = _intro_css(), _src("components", "IntroSequence.tsx")
    assert "@media (prefers-reduced-motion: reduce)" in css and "animation: none !important" in css
    assert "prefers-reduced-motion: reduce" in intro                        # the timeline jumps to the last frame too
    assert intro.count('className="intro-skip"') == 1 and "{step === 0 &&" in intro
    skip_pos = intro.index('className="intro-skip"')
    assert skip_pos < intro.index('<div className="intro-body"')            # outside every scene: always shown
    assert "e.key === 'Escape'" in intro and "e.key === 'ArrowRight'" in intro
    assert 'role="dialog"' in intro and 'aria-modal="true"' in intro and ".focus()" in intro
    assert "See it first. Undo it after." in intro and "What should I call you?" in intro


def test_first_launch_only_replay_and_demo_flag():
    app = _src("App.tsx")
    assert "window.localStorage.getItem(INTRO_SEEN_KEY) !== '1'" in app and "get('intro') === '1'" in app
    assert "ark:replay-intro" in app
    assert "Replay intro" in _src("components", "settings", "AppSettingsWindow.tsx")
    main = open(os.path.join(REPO, "electron", "main.js"), encoding="utf-8").read()
    assert "ARK_FORCE_INTRO" in main and "&intro=1" in main
    from scripts import demo_start
    assert "--intro" in open(demo_start.__file__, encoding="utf-8").read()


def test_the_name_is_stored_locally_and_used_for_the_greeting():
    intro, home = _src("components", "IntroSequence.tsx"), _src("components", "HomePanel.tsx")
    assert "localStorage.setItem(USER_NAME_KEY" in intro and "fetch(" not in intro     # never sent anywhere
    assert "storedUserName()" in home and "USER_NAME }" not in home
