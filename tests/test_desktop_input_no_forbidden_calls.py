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


# Both re-validation entry points: the single-action path (_revalidate_target,
# app_id/name bound) and the Phase 3b sequence path (_revalidate_reference,
# signed-reference bound). Either, appearing earlier in the same function,
# satisfies 're-validate the window + element identity immediately before the action'.
_REVALIDATION_FUNCS = {"_revalidate_target", "_revalidate_reference"}


def test_every_invoke_and_setvalue_is_preceded_by_revalidation():
    """
    Structural guarantee: in each function that calls `.Invoke()` or
    `.SetValue(...)` as a method, a call to a re-validation function
    (_revalidate_target or _revalidate_reference) appears earlier in that
    same function. This is the AST enforcement of 're-validate the window +
    element identity immediately before every action'.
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
                if isinstance(f, ast.Name) and f.id in _REVALIDATION_FUNCS:
                    revalidate_lines.append(node.lineno)
                elif isinstance(f, ast.Attribute) and f.attr in ("Invoke", "SetValue"):
                    action_lines.append((f.attr, node.lineno))

        for attr, line in action_lines:
            checked_any = True
            earlier = [rl for rl in revalidate_lines if rl < line]
            assert earlier, (
                f"{fn.name}: '.{attr}()' at line {line} is NOT preceded by a "
                f"re-validation call ({' / '.join(sorted(_REVALIDATION_FUNCS))}) "
                f"in the same function"
            )

    assert checked_any, "expected at least one Invoke/SetValue call site to verify"


def test_sequence_executor_revalidates_each_entry_in_the_same_loop_iteration():
    """
    Phase 3b AST guarantee, stronger than the module-wide check above: inside
    run_sequence's per-entry `for` loop, every `.Invoke()`/`.SetValue()` call
    sits in a branch whose SAME branch body first calls _revalidate_reference.
    So no entry can be acted on without being re-validated in that very
    iteration -- re-validation can't be hoisted out of the loop or skipped
    for some branch.
    """
    _, tree = _source_and_tree()

    run_sequence_fn = next(
        (fn for fn in ast.walk(tree)
         if isinstance(fn, ast.FunctionDef) and fn.name == "run_sequence"),
        None,
    )
    assert run_sequence_fn is not None, "run_sequence not found in desktop_input.py"

    # Find the per-entry for-loop (the one iterating over `actions`/enumerate).
    for_loops = [n for n in ast.walk(run_sequence_fn) if isinstance(n, ast.For)]
    assert for_loops, "run_sequence has no per-entry for-loop"

    def _calls_in(nodes):
        reval, action = [], []
        for stmt in nodes:
            for node in ast.walk(stmt):
                if isinstance(node, ast.Call):
                    f = node.func
                    if isinstance(f, ast.Name) and f.id == "_revalidate_reference":
                        reval.append(node.lineno)
                    elif isinstance(f, ast.Attribute) and f.attr in ("Invoke", "SetValue"):
                        action.append((f.attr, node.lineno))
        return reval, action

    checked_any = False
    for loop in for_loops:
        # For each action call anywhere in the loop body, require a
        # _revalidate_reference call earlier within the same enclosing block
        # (statement list) as that action call.
        for block_owner in ast.walk(loop):
            # Statement lists that form a single executable block.
            for attr_name in ("body", "orelse", "finalbody"):
                block = getattr(block_owner, attr_name, None)
                if not isinstance(block, list):
                    continue
                reval, action = _calls_in(block)
                for attr, line in action:
                    checked_any = True
                    earlier = [rl for rl in reval if rl <= line]
                    assert earlier, (
                        f"run_sequence: '.{attr}()' at line {line} has no "
                        f"_revalidate_reference(...) earlier in its own block"
                    )

    assert checked_any, "expected at least one Invoke/SetValue call inside run_sequence's loop"
