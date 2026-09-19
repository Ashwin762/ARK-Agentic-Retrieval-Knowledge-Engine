"""
Real, structural proof -- not a comment's promise -- that
app/desktop_awareness.py cannot click, type, focus, minimize, or close
any window, and does not pull in pywinauto or any UI Automation surface.

Deliberately NOT marked @pytest.mark.integration and lives in its own
file (not test_integration_desktop_awareness.py, which the ASK/MEDIUM
classification test does need --run-integration for): this check is
free, deterministic, and local -- no LLM call, no Win32 call, just
parsing a real source file -- so it belongs in the fast suite and runs
on every single `pytest` invocation, not just integration runs. This is
the permanent lock the design review asked for: the moment anyone (human
or agent) adds a real act-capability call to that file, this test fails
immediately, every time, for free.

Parses the ACTUAL file's real source into an AST and collects every real
identifier referenced anywhere in it -- imports, calls, attribute access
-- rather than a naive substring search of the raw text. That distinction
matters for real, not just in theory: app/desktop_awareness.py's own
docstring names several of these forbidden functions IN PROSE, to explain
that they're absent. A substring search would wrongly trip on that
documentation text; an AST walk correctly ignores string/docstring
content entirely and only collects genuine Python identifiers.
"""

import ast
import os

DESKTOP_AWARENESS_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "desktop_awareness.py"
)

# Exactly the functions/libraries named in the approved design as the
# hard boundary for "cannot act on any window."
FORBIDDEN_IDENTIFIERS = {
    "SetForegroundWindow",
    "PostMessage",
    "SendMessage",
    "keybd_event",
    "SendInput",
    "mouse_event",
    "ShowWindow",
    "DestroyWindow",
    "CloseWindow",
    "PostQuitMessage",
    "pywinauto",
    "UIAutomation",
}

# The real read-only calls the module's own docstring claims it uses --
# asserted present too, so this test can't trivially pass against an
# empty or broken file.
EXPECTED_READ_ONLY_IDENTIFIERS = {
    "EnumWindows",
    "GetWindowText",
    "IsWindowVisible",
    "GetWindowThreadProcessId",
    "OpenProcess",
    "GetModuleFileNameEx",
    "CloseHandle",
}


def _collect_real_identifiers(tree: ast.AST) -> set:
    """
    Every genuine Python identifier referenced anywhere in the parsed
    module: imported names/aliases, function/attribute calls, bare name
    references. Does NOT include text inside string literals, comments,
    or docstrings -- ast.Constant/Str nodes are never visited here, so
    documentation text mentioning a forbidden name by name (exactly what
    this file's own module docstring does, to explain its absence) can
    never produce a false positive.
    """
    identifiers = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            identifiers.add(node.id)
        elif isinstance(node, ast.Attribute):
            identifiers.add(node.attr)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                identifiers.add(alias.name.split(".")[-1])
                if alias.asname:
                    identifiers.add(alias.asname)
    return identifiers


def test_desktop_awareness_source_never_references_act_capability():
    assert os.path.exists(DESKTOP_AWARENESS_PATH), f"expected {DESKTOP_AWARENESS_PATH} to exist"

    with open(DESKTOP_AWARENESS_PATH, "r", encoding="utf-8") as f:
        source = f.read()

    # Sanity check the false-positive risk this test is designed to
    # avoid is real, not hypothetical: confirm the raw text DOES contain
    # several forbidden names (in the docstring, as prose) -- a naive
    # substring search over this exact file would incorrectly fail.
    raw_text_contains_forbidden_as_prose = any(name in source for name in FORBIDDEN_IDENTIFIERS)
    assert raw_text_contains_forbidden_as_prose, (
        "expected the module docstring to mention forbidden names in prose (to explain their "
        "absence) -- if this ever becomes false, the AST-vs-substring distinction this test "
        "exists to prove stops being demonstrated"
    )

    tree = ast.parse(source, filename=DESKTOP_AWARENESS_PATH)
    real_identifiers = _collect_real_identifiers(tree)

    print("\n=== Real identifiers found in app/desktop_awareness.py (AST-parsed, not text-searched) ===")
    print(sorted(real_identifiers))

    forbidden_found = FORBIDDEN_IDENTIFIERS & real_identifiers
    assert not forbidden_found, (
        f"app/desktop_awareness.py genuinely references forbidden act-capability "
        f"identifiers: {sorted(forbidden_found)}"
    )

    missing_expected = EXPECTED_READ_ONLY_IDENTIFIERS - real_identifiers
    assert not missing_expected, (
        f"expected real read-only Win32 calls missing from the file (test would trivially "
        f"pass against a broken/empty file otherwise): {sorted(missing_expected)}"
    )


def test_list_open_applications_tool_module_only_imports_desktop_awareness_lazily():
    """
    Confirms app/tool_registry.py's build_list_open_applications_tool()
    handler imports app.desktop_awareness lazily, inside the handler
    function, same pattern as every other tool -- so registering the
    tool (which happens at import time via register_default_tools()) can
    never itself trigger a pywin32 import on a non-Windows platform;
    only actually invoking the tool would, and that path is already
    platform-gated (Windows-only registration, see register_default_
    tools()).
    """
    tool_registry_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "tool_registry.py"
    )
    with open(tool_registry_path, "r", encoding="utf-8") as f:
        source = f.read()

    tree = ast.parse(source, filename=tool_registry_path)

    builder = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "build_list_open_applications_tool":
            builder = node
            break
    assert builder is not None, "build_list_open_applications_tool() not found in tool_registry.py"

    # No module-level (top-of-file) import of app.desktop_awareness --
    # only inside the builder's nested handler function.
    module_level_imports = {
        n.module for n in tree.body if isinstance(n, ast.ImportFrom)
    }
    assert "app.desktop_awareness" not in module_level_imports, (
        "app.desktop_awareness must not be imported at tool_registry.py module level -- "
        "that would defeat the Windows-only registration gate"
    )

    # It IS imported somewhere inside the builder function (the handler).
    imports_inside_builder = {
        n.module for n in ast.walk(builder) if isinstance(n, ast.ImportFrom)
    }
    assert "app.desktop_awareness" in imports_inside_builder, (
        "expected build_list_open_applications_tool()'s handler to import app.desktop_awareness"
    )
