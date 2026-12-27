"""
Structural (AST-based) proof that Phase 4's Google Calendar + Gmail
integration is read-only by construction, not merely by convention or
by today's Permission Engine policy -- same methodology as tests/
test_desktop_input_no_forbidden_calls.py and tests/test_voice_no_
network_in_wake_stage.py: parse the REAL source, collect genuine
identifiers (not string/docstring text, which would wrongly flag this
module's own prose explaining what it does NOT do), and assert a
denylist of write/send/modify/delete/insert/trash/compose Google API
method names never appears as an attribute access anywhere in the
Phase 4 modules, and that the only OAuth scopes ever requested are the
two exact *.readonly strings.
"""

import ast
import os

APP_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app")

GOOGLE_MODULE_PATHS = [
    os.path.join(APP_DIR, "google_config.py"),
    os.path.join(APP_DIR, "google_oauth.py"),
    os.path.join(APP_DIR, "google_untrusted_content.py"),
    os.path.join(APP_DIR, "calendar_mode.py"),
    os.path.join(APP_DIR, "email_mode.py"),
]

TOOL_REGISTRY_PATH = os.path.join(APP_DIR, "tool_registry.py")
GOOGLE_TOOL_BUILDER_FUNCTIONS = [
    "build_calendar_today_tool",
    "build_calendar_upcoming_tool",
    "build_gmail_unread_summary_tool",
]

# Real Gmail/Calendar API v3/v1 method names that create, change, or
# remove data, or that otherwise mutate account state. Exact-match only
# (not substring) -- so this never false-positives on an unrelated name
# that happens to CONTAIN one of these words, e.g. keyring's own
# `delete_password` (deleting ARK's own local credential-store entry,
# never a Google API call) or this file's own prose.
FORBIDDEN_GOOGLE_WRITE_METHODS = {
    "send", "insert", "update", "patch", "delete", "trash", "untrash",
    "import", "move", "watch", "quickAdd", "create", "batchDelete",
    "batchModify", "modify", "stop",
}

# "refresh" (OAuth token refresh) and "revoke" (killing ARK's own
# authorization grant, required by this task's own disconnect spec) are
# deliberately NOT on the forbidden list -- neither touches Calendar/
# Gmail DATA.
EXPECTED_SAFE_METHODS_PRESENT = {"list", "get", "execute"}


def _collect_attribute_names(tree: ast.AST) -> set:
    return {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}


def _source_and_tree(path: str):
    with open(path, "r", encoding="utf-8") as f:
        source = f.read()
    return source, ast.parse(source, filename=path)


def test_google_modules_exist():
    for path in GOOGLE_MODULE_PATHS:
        assert os.path.exists(path), f"expected Phase 4 module not found: {path}"


def test_no_google_module_calls_a_forbidden_write_method():
    for path in GOOGLE_MODULE_PATHS:
        _, tree = _source_and_tree(path)
        attrs = _collect_attribute_names(tree)
        forbidden_found = attrs & FORBIDDEN_GOOGLE_WRITE_METHODS
        assert not forbidden_found, f"{path} references forbidden write-method name(s): {sorted(forbidden_found)}"


def test_calendar_and_email_mode_use_only_real_read_methods():
    """Positive control: proves the scan above isn't vacuously passing
    against empty/broken files -- the real read-call shape must be
    present."""
    for path in (os.path.join(APP_DIR, "calendar_mode.py"), os.path.join(APP_DIR, "email_mode.py")):
        _, tree = _source_and_tree(path)
        attrs = _collect_attribute_names(tree)
        missing = EXPECTED_SAFE_METHODS_PRESENT - attrs
        assert not missing, f"{path} is missing expected read-call identifiers (broken/empty file?): {sorted(missing)}"


def _extract_function_subtree(tree: ast.Module, function_name: str) -> ast.AST:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == function_name:
            return node
    raise AssertionError(f"function '{function_name}' not found in {TOOL_REGISTRY_PATH}")


def test_google_tool_builders_never_call_a_forbidden_write_method():
    """Scoped to exactly the three Phase 4 tool-builder functions (and
    their nested handler closures) inside tool_registry.py -- NOT the
    whole 3900+ line file, which legitimately contains words like
    'delete' for completely unrelated tools (delete_sandbox_file,
    delete_note). A scoped AST walk, not a whole-file text search."""
    _, tree = _source_and_tree(TOOL_REGISTRY_PATH)
    for func_name in GOOGLE_TOOL_BUILDER_FUNCTIONS:
        subtree = _extract_function_subtree(tree, func_name)
        attrs = _collect_attribute_names(subtree)
        forbidden_found = attrs & FORBIDDEN_GOOGLE_WRITE_METHODS
        assert not forbidden_found, f"tool_registry.{func_name} references forbidden write-method name(s): {sorted(forbidden_found)}"


def test_google_tool_builders_exist():
    _, tree = _source_and_tree(TOOL_REGISTRY_PATH)
    for func_name in GOOGLE_TOOL_BUILDER_FUNCTIONS:
        _extract_function_subtree(tree, func_name)  # raises AssertionError if missing


# ---------------------------------------------------------------------------
# Scopes: exactly the two readonly scopes, nothing else, ever.
# ---------------------------------------------------------------------------
def test_requested_scopes_are_exactly_the_two_readonly_scopes():
    from app.google_config import GOOGLE_SCOPES
    assert GOOGLE_SCOPES == [
        "https://www.googleapis.com/auth/calendar.readonly",
        "https://www.googleapis.com/auth/gmail.readonly",
    ]
    for scope in GOOGLE_SCOPES:
        assert scope.endswith(".readonly"), f"scope '{scope}' is not a .readonly scope"


def test_no_write_scope_string_appears_anywhere_in_the_google_modules():
    """Belt-and-suspenders text scan (in addition to the exact-list
    assertion above): a write-capable scope string must never appear as
    a substring anywhere in these files, even in a comment or a
    docstring example, so a future edit can't silently reintroduce one
    without this test catching it."""
    forbidden_scope_substrings = [
        "auth/calendar\"", "auth/calendar'",  # the full read-write calendar scope, unquoted-terminated
        "gmail.modify", "gmail.send", "gmail.compose", "gmail.insert",
        "gmail.labels", "mail.google.com",  # the Gmail full-access scope
    ]
    for path in GOOGLE_MODULE_PATHS:
        with open(path, "r", encoding="utf-8") as f:
            source = f.read()
        for forbidden in forbidden_scope_substrings:
            assert forbidden not in source, f"{path} contains a forbidden write-scope substring: {forbidden!r}"
