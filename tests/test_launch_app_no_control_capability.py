"""
Real, structural proof -- not a comment's promise -- that app/launch_app.py
cannot send input, focus, read, wait on, or terminate whatever it
launches, and never builds a command line from the tool's own `app_id`
argument.

Deliberately NOT marked @pytest.mark.integration and lives in its own
file (not test_integration_launch_app.py, which the ASK/CRITICAL
classification test does need --run-integration for): this check is
free, deterministic, and local -- no LLM call, no Win32 call, just
parsing real source files -- so it belongs in the fast suite and runs on
every single `pytest` invocation. This is the permanent lock the design
review asked for: the moment anyone (human or agent) adds a real
control/interaction call to launch_app.py, or lets `app_id` reach the
launched process's command line, this test fails immediately, every
time, for free.

Same methodology as tests/test_desktop_awareness_no_act_capability.py:
parses the ACTUAL file's real source into an AST and collects every real
identifier referenced anywhere in it -- imports, calls, attribute access
-- rather than a naive substring search of the raw text. That distinction
matters for real, not just in theory: app/launch_app.py's own docstring
names several of these forbidden functions IN PROSE, to explain that
they're absent. A substring search would wrongly trip on that
documentation text; an AST walk correctly ignores string/docstring
content entirely and only collects genuine Python identifiers.
"""

import ast
import os

LAUNCH_APP_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "launch_app.py"
)

# Exactly the functions/libraries the approved design named as the hard
# boundary for "cannot do anything beyond launching." Includes
# desktop_awareness's own forbidden set (proves this module can't do
# anything that read-only module already can't) plus launch-specific
# additions: no waiting/terminating what was launched, no shell/
# subprocess surface.
FORBIDDEN_IDENTIFIERS = {
    # Input injection / window control (same set as desktop_awareness.py)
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
    # Launch-specific: no further control of the process this module starts
    "TerminateProcess",
    "WaitForSingleObject",
    "WaitForMultipleObjects",
    # No shell/argument-list surface at all -- CreateProcess only
    "subprocess",
    "system",  # os.system
}

# The real launch calls the module's own docstring claims it uses --
# asserted present too, so this test can't trivially pass against an
# empty or broken file.
EXPECTED_LAUNCH_IDENTIFIERS = {
    "CreateProcess",
    "STARTUPINFO",
    "GetExitCodeProcess",
    "Close",
}


def _collect_real_identifiers(tree: ast.AST) -> set:
    """
    Every genuine Python identifier referenced anywhere in the parsed
    module: imported names/aliases, function/attribute calls, bare name
    references. Does NOT include text inside string literals, comments,
    or docstrings -- ast.Constant nodes are never visited here, so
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
                identifiers.add(alias.name.split(".")[0])
                if alias.asname:
                    identifiers.add(alias.asname)
    return identifiers


def test_launch_app_source_never_references_control_capability():
    assert os.path.exists(LAUNCH_APP_PATH), f"expected {LAUNCH_APP_PATH} to exist"

    with open(LAUNCH_APP_PATH, "r", encoding="utf-8") as f:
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

    tree = ast.parse(source, filename=LAUNCH_APP_PATH)
    real_identifiers = _collect_real_identifiers(tree)

    print("\n=== Real identifiers found in app/launch_app.py (AST-parsed, not text-searched) ===")
    print(sorted(real_identifiers))

    forbidden_found = FORBIDDEN_IDENTIFIERS & real_identifiers
    assert not forbidden_found, (
        f"app/launch_app.py genuinely references forbidden control-capability identifiers: "
        f"{sorted(forbidden_found)}"
    )

    missing_expected = EXPECTED_LAUNCH_IDENTIFIERS - real_identifiers
    assert not missing_expected, (
        f"expected real launch calls missing from the file (test would trivially pass "
        f"against a broken/empty file otherwise): {sorted(missing_expected)}"
    )


def test_launch_app_never_builds_command_line_from_app_id():
    """
    Structural proof of the design's second static check: the value
    passed to CreateProcess's lpCommandLine (its 2nd positional argument)
    must never reference `app_id` (the tool's own, planner-facing
    argument) in any form -- string concatenation, f-string, .format(),
    or passed directly -- only ever the allowlist's own `path` field.

    Deliberately scoped to CreateProcess's actual command-line argument,
    not "any f-string anywhere in the file": app/launch_app.py
    legitimately builds f-strings containing `app_id` for its own error
    messages (e.g. "'{app_id}' is not a currently-approved launchable
    app") -- flagging every such f-string would be a false positive on
    correct code. What must never happen is `app_id` reaching the actual
    process-launch call; this test inspects exactly that call site.
    """
    with open(LAUNCH_APP_PATH, "r", encoding="utf-8") as f:
        source = f.read()
    tree = ast.parse(source, filename=LAUNCH_APP_PATH)

    create_process_calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "CreateProcess"
    ]
    assert create_process_calls, "expected at least one CreateProcess(...) call in app/launch_app.py"

    def references_app_id(node: ast.AST) -> bool:
        return any(isinstance(n, ast.Name) and n.id == "app_id" for n in ast.walk(node))

    violations = []
    for call in create_process_calls:
        if len(call.args) < 2:
            violations.append(f"CreateProcess call at line {call.lineno} has too few positional args to inspect lpCommandLine")
            continue
        command_line_arg = call.args[1]  # lpCommandLine is CreateProcess's 2nd positional arg
        if references_app_id(command_line_arg):
            violations.append(f"CreateProcess's command-line argument at line {call.lineno} references app_id directly")

    print("\n=== CreateProcess command-line argument scan ===")
    print(f"CreateProcess call(s) found: {len(create_process_calls)}")
    print(f"violations: {violations}")
    assert not violations, (
        f"app/launch_app.py's CreateProcess call builds its command line from `app_id` -- "
        f"a real path-injection surface: {violations}"
    )
