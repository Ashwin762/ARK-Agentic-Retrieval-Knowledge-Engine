"""
Real, end-to-end integration tests for browser slice 2 (browser_click,
browser_type) over a REAL Playwright-launched Chromium against a REAL
local HTTP server, driven through ToolRegistry.invoke() -- the exact
object ExecutionBoundary.execute() calls in production -- NOT
app.browser_automation's functions directly. This is the same gap the
consolidation pass caught for the read-only slice (see
test_integration_browser_automation_via_tool_registry.py): calling the
module's functions directly can pass even when the real sync bridge
would not, so every action here goes through registry.invoke().

Proves:
  1. discover -> click a benign button -> the real page's own DOM
     changes as a result (test-side verification only, never the module).
  2. discover -> type into a text field via fill -> the real field's
     value is exactly the literal text (replace semantics).
  3. Typing into a real type=password field is refused end to end (the
     live, immediately-before-fill gate -- discover() already excludes
     password fields from the actionable surface, so this manually
     mints a reference pointing at the real password input to exercise
     the SECOND, defense-in-depth gate for real).
  4. A click that opens a popup (window.open) is contained: the spawned
     page is closed and never adopted -- the session stays pinned to the
     original page (addition 3: proven by actually triggering a popup
     and checking it is gone, not by checking a handler is registered).
  5. A handle from a discovery made BEFORE a navigation is refused
     (StaleBrowserReference) when used AFTER that navigation.

Run with: pytest --run-integration tests/test_integration_browser_click_type.py -s
"""

import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(sys.platform != "win32", reason="Phase 5 is exercised/targeted on Windows in this project"),
]

PORT = 8871

HTML_MAIN = """<html><body>
<button id="clickme" onclick="document.getElementById('status').innerText='clicked!'">Click Me</button>
<p id="status">not clicked</p>
<label for="comment">Comment</label>
<input id="comment" type="text" name="comment">
<label for="pwd">Password</label>
<input id="pwd" type="password" name="pwd">
<button id="popupbtn" onclick="window.open('/other', '_blank')">Open Popup</button>
</body></html>"""

HTML_OTHER = "<html><body><p>other page</p></body></html>"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a): pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        body = HTML_OTHER if self.path == "/other" else HTML_MAIN
        self.wfile.write(body.encode())


_SERVER_STARTED = False


def _ensure_server():
    global _SERVER_STARTED
    if not _SERVER_STARTED:
        s = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        _SERVER_STARTED = True


@pytest.fixture
def registry(monkeypatch):
    from app.tool_registry import (
        ToolRegistry, build_browser_navigate_tool, build_browser_discover_tool,
        build_browser_click_tool, build_browser_type_tool,
    )
    import app.browser_safety as safety

    _ensure_server()

    monkeypatch.setattr("app.browser_allowed_domains_config.load_browser_allowed_domains",
                        lambda: [f"127.0.0.1:{PORT}"])
    # See tests/test_integration_browser_automation.py's module docstring: the
    # SSRF IP floor hard-denies loopback regardless of the domain allowlist,
    # by design -- bypassed ONLY here, for this test process, so a local
    # server can stand in for "an allowlisted host."
    monkeypatch.setattr(safety, "is_ip_ssrf_denied", lambda ip: (False, ""))

    reg = ToolRegistry()
    reg.register(build_browser_navigate_tool())
    reg.register(build_browser_discover_tool())
    reg.register(build_browser_click_tool())
    reg.register(build_browser_type_tool())

    yield reg

    from app.browser_automation import close_browser_session
    close_browser_session()


def _handle_for(discover_result, name):
    for el in discover_result.output["elements"]:
        if el["name"] == name:
            return el["handle"]
    raise AssertionError(f"no discovered element named {name!r}: {discover_result.output['elements']}")


def test_click_a_benign_button_changes_the_real_dom(registry):
    import app.browser_automation as ba

    nav = registry.invoke("browser_navigate", {"url": f"http://127.0.0.1:{PORT}/"})
    assert nav.success and nav.output["success"], nav.output

    disc = registry.invoke("browser_discover", {})
    assert disc.success and disc.output["success"], disc.output
    handle = _handle_for(disc, "Click Me")

    click = registry.invoke("browser_click", {"handle": handle})
    print("\nclick result:", click.success, click.output)
    assert click.success is True, click.error
    assert click.output["success"] is True, click.output

    # Test-side verification only -- never app.browser_automation's own concern.
    status_text = ba._run_coro(ba._page.locator("#status").inner_text())
    assert status_text == "clicked!", f"expected the real page's own onclick handler to have fired, got {status_text!r}"

    # Every executed action clears the whole handle map.
    assert ba._last_handle_references == {}


def test_type_into_a_text_field_sets_the_real_value(registry):
    import app.browser_automation as ba

    nav = registry.invoke("browser_navigate", {"url": f"http://127.0.0.1:{PORT}/"})
    assert nav.success and nav.output["success"], nav.output

    disc = registry.invoke("browser_discover", {})
    assert disc.success and disc.output["success"], disc.output
    handle = _handle_for(disc, "Comment")

    typed = registry.invoke("browser_type", {"handle": handle, "text": "hello from ARK"})
    print("\ntype result:", typed.success, typed.output)
    assert typed.success is True, typed.error
    assert typed.output["success"] is True, typed.output

    value = ba._run_coro(ba._page.locator("#comment").input_value())
    assert value == "hello from ARK", f"expected the literal text to replace the field's contents, got {value!r}"


def test_password_field_is_never_discoverable_and_refuses_live_if_referenced_anyway(registry):
    """
    discover() already excludes password-like textboxes (never gets a
    handle at all). This also manually mints a reference pointing at the
    REAL password input -- bypassing that exclusion on purpose -- to
    prove the SECOND, defense-in-depth gate (live, immediately before
    fill()) refuses for real, against a real password field, rather than
    only ever being exercised against a fake one.
    """
    import app.browser_automation as ba

    nav = registry.invoke("browser_navigate", {"url": f"http://127.0.0.1:{PORT}/"})
    assert nav.success and nav.output["success"], nav.output

    disc = registry.invoke("browser_discover", {})
    assert disc.success and disc.output["success"], disc.output
    names = [el["name"] for el in disc.output["elements"]]
    assert "Password" not in names, f"password field must never get a handle at all, got elements: {disc.output['elements']}"

    pwd_token = ba.make_reference({
        "frame_url": nav.output["url"], "origin": f"http://127.0.0.1:{PORT}",
        "navigation_id": ba._nav_counter, "backend_node_id": None,
        "role": "textbox", "accessible_name": "Password",
        "dom_path": "textbox[name='Password'][0]",
        "bbox": {"x": 0, "y": 0, "width": 1, "height": 1}, "element_id": None, "href": None,
        "likely_submit": False,
    })
    ba._last_handle_references["e_manual_pwd"] = pwd_token

    typed = registry.invoke("browser_type", {"handle": "e_manual_pwd", "text": "supersecret"})
    print("\ntype-into-password result:", typed.success, typed.output)
    assert typed.success is True, "the TOOL CALL succeeds; the REFUSAL is in its own output, not an exception"
    assert typed.output["success"] is False
    assert "password" in typed.output["error"].lower()

    real_value = ba._run_coro(ba._page.locator("#pwd").input_value())
    assert real_value == "", f"nothing must have been typed into the real password field, got {real_value!r}"


def test_click_that_opens_a_popup_is_contained(registry):
    """
    Addition 3: actually triggers a real popup (window.open) via a real
    click and confirms the spawned page is CLOSED and never adopted into
    _context/_page -- "a handler exists" is not what this asserts.
    """
    import app.browser_automation as ba

    nav = registry.invoke("browser_navigate", {"url": f"http://127.0.0.1:{PORT}/"})
    assert nav.success and nav.output["success"], nav.output

    disc = registry.invoke("browser_discover", {})
    assert disc.success and disc.output["success"], disc.output
    handle = _handle_for(disc, "Open Popup")

    original_page = ba._page
    click = registry.invoke("browser_click", {"handle": handle})
    print("\npopup-click result:", click.success, click.output)
    assert click.success is True, click.error
    assert click.output["success"] is True, click.output

    # Give the "popup" event's async close handler a moment to run.
    deadline = time.time() + 5.0
    pages_count = None
    while time.time() < deadline:
        pages_count = ba._run_coro(_count_pages())
        if pages_count == 1:
            break
        time.sleep(0.2)

    print("context pages after popup click+wait:", pages_count)
    assert pages_count == 1, "the spawned popup must have been closed, not left open in the context"
    assert ba._page is original_page, "the session must stay pinned to the ORIGINAL page, never the popup"


async def _count_pages():
    import app.browser_automation as ba
    return len(ba._context.pages)


def test_reference_used_after_navigation_is_refused(registry):
    nav = registry.invoke("browser_navigate", {"url": f"http://127.0.0.1:{PORT}/"})
    assert nav.success and nav.output["success"], nav.output

    disc = registry.invoke("browser_discover", {})
    assert disc.success and disc.output["success"], disc.output
    handle = _handle_for(disc, "Click Me")

    nav2 = registry.invoke("browser_navigate", {"url": f"http://127.0.0.1:{PORT}/other"})
    assert nav2.success and nav2.output["success"], nav2.output

    stale_click = registry.invoke("browser_click", {"handle": handle})
    print("\nstale-handle click result:", stale_click.success, stale_click.output)
    assert stale_click.success is True, "the TOOL CALL succeeds; the REFUSAL is in its own output, not an exception"
    assert stale_click.output["success"] is False
    assert "navigated" in stale_click.output["error"].lower()
