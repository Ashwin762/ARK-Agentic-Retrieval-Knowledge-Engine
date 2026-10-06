"""
Real, structural proof -- not a comment's promise -- that
app/browser_automation.py never references any arbitrary-JavaScript or
real-browser-profile primitive.

Same AST methodology as tests/test_desktop_input_no_forbidden_calls.py and
tests/test_launch_app_no_control_capability.py: parse the real source,
collect genuine identifiers (names, attributes, imports) -- never
string/docstring text -- so the module's own docstring, which names the
forbidden primitives in prose to explain their absence, cannot cause a
false positive. Free, deterministic, no Playwright/network call -- runs in
the fast suite on every pytest invocation.
"""

import ast
import os

BROWSER_AUTOMATION_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "browser_automation.py"
)

# Arbitrary-JavaScript family: NO carve-out, verified unnecessary (Playwright's
# aria_snapshot()/locator APIs + a CDP Accessibility session cover everything
# read-only discovery needs -- see the Phase 5 design report's verification #3).
EVALUATE_FAMILY = {
    "evaluate", "evaluate_handle", "eval_on_selector", "eval_on_selector_all",
    "add_script_tag", "add_init_script", "expose_function", "expose_binding",
}

# Real-browser-profile attachment: never referenced, so the user's actual
# browser (cookies, logins, history) is never loaded.
REAL_PROFILE_FAMILY = {
    "connect_over_cdp", "connect", "launch_persistent_context",
}

FORBIDDEN_IDENTIFIERS = EVALUATE_FAMILY | REAL_PROFILE_FAMILY

# Must be present, so the test can't trivially pass against an empty/broken file.
EXPECTED_IDENTIFIERS = {
    "aria_snapshot", "new_context", "get_by_role", "bounding_box",
    "get_attribute", "inner_text", "launch", "new_cdp_session",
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
        elif isinstance(node, ast.keyword) and node.arg:
            ids.add(node.arg)
    return ids


def _source_and_tree():
    with open(BROWSER_AUTOMATION_PATH, "r", encoding="utf-8") as f:
        source = f.read()
    return source, ast.parse(source, filename=BROWSER_AUTOMATION_PATH)


def test_browser_automation_module_exists():
    assert os.path.exists(BROWSER_AUTOMATION_PATH)


def test_evaluate_family_never_referenced():
    source, tree = _source_and_tree()
    # Sanity: the forbidden names DO appear as prose in the docstring, so a
    # naive substring scan would wrongly fail -- proving AST matters.
    assert any(n in source for n in EVALUATE_FAMILY), (
        "expected the module docstring to mention the evaluate family in prose"
    )
    ids = _collect_identifiers(tree)
    found = EVALUATE_FAMILY & ids
    assert not found, f"app/browser_automation.py references forbidden evaluate-family identifiers: {sorted(found)}"


def test_real_browser_profile_attachment_never_referenced():
    source, tree = _source_and_tree()
    assert any(n in source for n in REAL_PROFILE_FAMILY), (
        "expected the module docstring to mention the real-profile family in prose"
    )
    ids = _collect_identifiers(tree)
    found = REAL_PROFILE_FAMILY & ids
    assert not found, f"app/browser_automation.py references forbidden real-profile identifiers: {sorted(found)}"


def test_new_context_never_receives_storage_state_argument():
    """
    Structural check that every call whose func ends in '.new_context' (the
    only place a persisted/real profile could sneak back in) passes NO
    'storage_state' keyword -- not just that the literal word never appears,
    since the identifier 'storage_state' legitimately appears in this
    test's own forbidden-name reasoning elsewhere; the precise check is on
    new_context()'s actual call-site keywords.
    """
    _, tree = _source_and_tree()
    checked_any = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            is_new_context = (isinstance(f, ast.Attribute) and f.attr == "new_context") or \
                              (isinstance(f, ast.Name) and f.id == "new_context")
            if is_new_context:
                checked_any = True
                kw_names = {kw.arg for kw in node.keywords if kw.arg}
                assert "storage_state" not in kw_names, (
                    f"new_context() call at line {node.lineno} passes storage_state -- "
                    f"this would load persisted/real session state."
                )
    assert checked_any, "expected at least one new_context() call site to verify"


def test_expected_identifiers_present():
    _, tree = _source_and_tree()
    ids = _collect_identifiers(tree)
    missing = EXPECTED_IDENTIFIERS - ids
    assert not missing, f"expected identifiers missing (broken/empty file?): {sorted(missing)}"
