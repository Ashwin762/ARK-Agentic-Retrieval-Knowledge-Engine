"""
Real, structural proof -- not a comment's promise -- that
app/desktop_input.py (Phase 3 UI Automation input) never references any
global-input, process-creation, clipboard, screen-capture, or
content-reading primitive, AND that every Invoke()/SetValue() call site
is preceded by a re-validation call in the same function.

Same AST methodology as tests/test_launch_app_no_control_capability.py
and tests/test_desktop_awareness_no_act_capability.py: parse the real
source, collect genuine identifiers (names, attributes, imports) -- never
string/docstring text -- so the module's own docstring, which names the
forbidden primitives in prose to explain their absence, cannot cause a
false positive. Free, deterministic, no LLM/Win32/UIA call -- runs in the
fast suite on every pytest invocation.
"""

import ast
import os

DESKTOP_INPUT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "desktop_input.py"
)

# From the design report's forbidden list, enumerated explicitly.
FORBIDDEN_IDENTIFIERS = {
    # Global / synthetic input
    "keybd_event", "mouse_event", "SendInput",
    "SetForegroundWindow", "SetFocus", "SetCursorPos",
    "PostMessage", "SendMessage",
    # Process creation
    "CreateProcess", "ShellExecute", "WinExec", "subprocess", "system",
    # Clipboard
    "OpenClipboard", "GetClipboardData", "SetClipboardData", "win32clipboard",
    # Screen capture
    "BitBlt", "PrintWindow", "GetDC", "ImageGrab",
    # Content reads (ValuePattern VALUE + TextPattern) -- NOT the write path
    # (UIA_ValuePatternId / SetValue / IUIAutomationValuePattern are allowed).
    "CurrentValue", "CachedValue", "UIA_ValueValuePropertyId",
    "UIA_TextPatternId", "IUIAutomationTextPattern", "GetText",
}

# Must be present, so the test can't trivially pass against an empty/broken file.
EXPECTED_IDENTIFIERS = {
    "Invoke", "SetValue", "_revalidate_target",
    "UIA_InvokePatternId", "UIA_ValuePatternId", "UIA_IsPasswordPropertyId",
    "GetCurrentPattern", "FindFirst",
}


def _collect_identifiers(tree: ast.AST) -> set:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            ids.add(node.id)
        elif isinstance(node, ast.Attribute):
            ids.add(node.attr)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                ids.add(alias.name.split(".")[0])
                if alias.asname:
                    ids.add(alias.asname)
    return ids


def _source_and_tree():
    with open(DESKTOP_INPUT_PATH, "r", encoding="utf-8") as f:
        source = f.read()
    return source, ast.parse(source, filename=DESKTOP_INPUT_PATH)


def test_desktop_input_never_references_forbidden_primitives():
    assert os.path.exists(DESKTOP_INPUT_PATH)
    source, tree = _source_and_tree()

    # Sanity: the forbidden names DO appear as prose in the docstring, so
    # a naive substring scan would wrongly fail -- proving AST matters.
    assert any(n in source for n in FORBIDDEN_IDENTIFIERS), (
        "expected the module docstring to mention forbidden names in prose"
    )

    ids = _collect_identifiers(tree)
    forbidden_found = FORBIDDEN_IDENTIFIERS & ids
    assert not forbidden_found, f"app/desktop_input.py references forbidden identifiers: {sorted(forbidden_found)}"

    missing = EXPECTED_IDENTIFIERS - ids
    assert not missing, f"expected identifiers missing (broken/empty file?): {sorted(missing)}"


def test_every_invoke_and_setvalue_is_preceded_by_revalidation():
    """
    Structural guarantee: in each function that calls `.Invoke()` or
    `.SetValue(...)` as a method, a call to `_revalidate_target(...)`
    appears earlier in that same function. This is the AST enforcement of
    're-validate the window + element identity immediately before every
    action'.
    """
    _, tree = _source_and_tree()

    checked_any = False
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef):
            continue

        revalidate_lines = []
        action_lines = []
        for node in ast.walk(fn):
            if isinstance(node, ast.Call):
                f = node.func
                if isinstance(f, ast.Name) and f.id == "_revalidate_target":
                    revalidate_lines.append(node.lineno)
                elif isinstance(f, ast.Attribute) and f.attr in ("Invoke", "SetValue"):
                    action_lines.append((f.attr, node.lineno))

        for attr, line in action_lines:
            checked_any = True
            earlier = [rl for rl in revalidate_lines if rl < line]
            assert earlier, (
                f"{fn.name}: '.{attr}()' at line {line} is NOT preceded by a "
                f"_revalidate_target(...) call in the same function"
            )

    assert checked_any, "expected at least one Invoke/SetValue call site to verify"
