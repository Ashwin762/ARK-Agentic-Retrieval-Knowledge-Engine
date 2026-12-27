"""
Structural proof that ApprovalCard.tsx's new "Read it to me" voice path
(handleReadAloud, wired to the read-aloud-btn button) can NEVER reach
onApprove/onDeny or the approve/deny HTTP endpoints -- it only ever calls
speakText(), which itself (see app/voice_web_bridge.py) only plays local
TTS and never touches approval_manager.py/execution_boundary.py.

Methodology: find handleReadAloud's own function body by brace-matching
on the real source text (not a regex guess at the whole file), and assert
that body -- and only that body -- contains none of the approve/deny
identifiers. This is the same "read the real source, don't just trust a
docstring" spirit as the Python AST checks elsewhere (tests/
test_voice_no_network_in_wake_stage.py, tests/
test_launch_app_no_control_capability.py), adapted for TSX since no JS
AST tool is available here.
"""

import os
import re

APPROVAL_CARD_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "frontend", "src", "components", "ApprovalCard.tsx",
)

FORBIDDEN_IN_READ_ALOUD = [
    "onApprove", "onDeny", "handleApprove", "handleDeny",
    "/approve", "/deny", "approve(", "deny(",
]


def _read_source() -> str:
    with open(APPROVAL_CARD_PATH, "r", encoding="utf-8") as f:
        return f.read()


def _extract_function_body(source: str, func_name: str) -> str:
    """Finds `const {func_name} = ... => {` (or `function {func_name}(`)
    and returns everything up to its matching closing brace, by counting
    braces -- robust to nested blocks (if/try/finally) inside the
    function, unlike a naive non-greedy regex."""
    start_match = re.search(rf"const\s+{func_name}\s*=.*?=>\s*{{", source)
    assert start_match, f"could not find function '{func_name}' in {APPROVAL_CARD_PATH}"

    depth = 1
    i = start_match.end()
    body_start = i
    while depth > 0:
        if source[i] == "{":
            depth += 1
        elif source[i] == "}":
            depth -= 1
        i += 1
    return source[body_start:i - 1]


def test_approval_card_has_a_read_aloud_handler():
    source = _read_source()
    assert "read-aloud-btn" in source
    assert "handleReadAloud" in source


def test_read_aloud_handler_calls_speak_text():
    """Positive control: proves the extracted body is the real,
    non-empty function -- not an artifact of a bad brace match."""
    body = _extract_function_body(_read_source(), "handleReadAloud")
    assert "speakText" in body


def test_read_aloud_handler_never_references_approve_or_deny():
    body = _extract_function_body(_read_source(), "handleReadAloud")
    found = [name for name in FORBIDDEN_IN_READ_ALOUD if name in body]
    assert not found, f"handleReadAloud references approve/deny machinery: {found}"


def test_read_aloud_button_onclick_is_wired_only_to_its_own_handler():
    source = _read_source()
    button_match = re.search(r'className="read-aloud-btn"[\s\S]{0,300}', source)
    assert button_match, "read-aloud-btn element not found"
    button_markup = button_match.group(0)
    assert "onClick={handleReadAloud}" in button_markup
    assert "onApprove" not in button_markup
    assert "onDeny" not in button_markup
