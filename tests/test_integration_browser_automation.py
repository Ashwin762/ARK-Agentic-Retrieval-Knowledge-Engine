"""
Real, end-to-end integration tests for Phase 5's read-only browser
automation (app/browser_automation.py), over a REAL Playwright-launched
Chromium against REAL local HTTP servers.

Proves:
  1. navigate() + read_page() on an allowlisted host return the REAL page
     text.
  2. An HTTP 302 to a NON-allowlisted host is refused by the pre-flight
     resolver; the real browser never shows the denied host's content.
  3. A JS-driven redirect (occurring only once the allowed page has
     loaded) off the allowlist is aborted LIVE by the route() guard; the
     denied content is never shown.
  4. The launched context has zero cookies before any navigation -- the
     real browser's profile is never loaded (same check as the Phase 5
     design report's verification #1, now a committed regression test).

The SSRF IP floor (loopback/private) is, by design, hard-denied
REGARDLESS of the domain allowlist -- which makes it structurally
impossible to reach ANY local test server (necessarily loopback) without
disabling that one check for this test process. This file monkeypatches
ONLY app.browser_safety.is_ip_ssrf_denied to allow loopback, exactly for
this reason; the domain allowlist, the scheme check, the pre-flight
chain walk, and the live route() guard all run FOR REAL, unmocked. The
SSRF floor itself (refusing loopback/private even when allowlisted by
name) is covered, unmocked, by tests/test_browser_automation_safety.py.

CONSOLIDATION-PASS NOTE: these tests call navigate()/discover()/
read_page() as ordinary SYNC function calls now, with NO asyncio.run()
wrapping anywhere -- that wrapping (and the "share one event loop" rule
it used to require) is exactly what the fix removed. Each public function
dispatches onto its own persistent background loop internally and
survives being called from genuinely separate calls; see
app/browser_automation.py's module docstring. The REAL multi-call-
through-the-actual-tool-invocation-path coverage (the gap that let the
original bug ship) is in
tests/test_integration_browser_automation_via_tool_registry.py.

Marked @pytest.mark.integration. Run with:
  pytest --run-integration tests/test_integration_browser_automation.py -s
"""

import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytestmark = [pytest.mark.integration]

PORT_ALLOWED = 8841
PORT_DENIED = 8842

REAL_TEXT_MARKER = "REAL PAGE TEXT MARKER XYZ123"
DENIED_MARKER = "DENIED CONTENT MARKER SHOULD NEVER APPEAR"


class AllowedHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a): pass

    def do_GET(self):
        if self.path == "/ok":
            self._html(f"<html><body><p>{REAL_TEXT_MARKER}</p></body></html>")
        elif self.path == "/redir302":
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{PORT_DENIED}/landed")
            self.end_headers()
        elif self.path == "/redir-js":
            self._html(
                f'<html><body><script>'
                f'location.href="http://127.0.0.1:{PORT_DENIED}/landed";'
                f'</script></body></html>'
            )
        else:
            self.send_response(404)
            self.end_headers()

    def _html(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body.encode())


class DeniedHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a): pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(f"<html><body>{DENIED_MARKER}</body></html>".encode())


def _serve(port, handler_cls):
    s = ThreadingHTTPServer(("127.0.0.1", port), handler_cls)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


_SERVERS_STARTED = False


def _ensure_servers():
    global _SERVERS_STARTED
    if not _SERVERS_STARTED:
        _serve(PORT_ALLOWED, AllowedHandler)
        _serve(PORT_DENIED, DeniedHandler)
        _SERVERS_STARTED = True


@pytest.fixture
def browser_stack(monkeypatch):
    if sys.platform != "win32":
        pytest.skip("Phase 5 is exercised/targeted on Windows in this project")

    import app.browser_automation as ba
    import app.browser_safety as safety

    _ensure_servers()

    monkeypatch.setattr("app.browser_allowed_domains_config.load_browser_allowed_domains",
                        lambda: [f"127.0.0.1:{PORT_ALLOWED}"])
    # See module docstring: bypass ONLY the loopback/SSRF check for this
    # test process, so a local server can stand in for "an allowlisted
    # host" -- everything else runs unmocked.
    monkeypatch.setattr(safety, "is_ip_ssrf_denied", lambda ip: (False, ""))

    yield ba

    ba.close_browser_session()


def test_navigate_and_read_page_return_real_text(browser_stack):
    ba = browser_stack

    nav = ba.navigate(f"http://127.0.0.1:{PORT_ALLOWED}/ok")
    assert nav["success"] is True, nav
    rp = ba.read_page()

    print("\nread_page() result:", rp["text"][:200])
    assert rp["success"] is True, rp
    assert REAL_TEXT_MARKER in rp["text"]
    assert ba.BEGIN_PAGE_DELIM in rp["text"] and ba.END_PAGE_DELIM in rp["text"]


def test_302_to_denied_host_is_refused_content_never_shown(browser_stack):
    ba = browser_stack

    result = ba.navigate(f"http://127.0.0.1:{PORT_ALLOWED}/redir302")
    rp = ba.read_page()

    print("\n302-to-denied navigate() result:", result)
    assert result["success"] is False
    assert "refused" in result["error"].lower()
    assert result["message"] == result["error"], "failure dicts must carry a matching message key"
    assert DENIED_MARKER not in rp.get("text", ""), \
        "the denied host's content must never have been shown to the page"


def test_js_redirect_off_allowlist_aborted_live(browser_stack):
    ba = browser_stack

    result = ba.navigate(f"http://127.0.0.1:{PORT_ALLOWED}/redir-js")
    rp = ba.read_page()

    print("\nJS-redirect-off-allowlist navigate() result:", result)
    print("page text after JS-redirect attempt:", rp.get("text", "")[:200])
    assert DENIED_MARKER not in rp.get("text", ""), \
        "the live route() guard must have aborted the JS redirect before the denied content loaded"


def test_launched_context_has_zero_cookies_before_navigation(browser_stack):
    ba = browser_stack

    ba._run_coro(ba._ensure_page_async())
    cookies = ba._run_coro(ba._context.cookies())

    print("\ncookies before any navigation:", cookies)
    assert cookies == [], "the sandboxed context must start with zero cookies -- no real profile loaded"


def test_discover_finds_real_elements_on_the_allowed_page(browser_stack):
    ba = browser_stack

    ba.navigate(f"http://127.0.0.1:{PORT_ALLOWED}/ok")
    result = ba.discover()

    print("\ndiscover() result:", result)
    assert result["success"] is True


def test_navigate_then_discover_then_read_page_as_three_separate_calls(browser_stack):
    """
    The exact real-world pattern (navigate, THEN discover, THEN read_page,
    as three genuinely separate calls with nothing sharing a caller-side
    event loop) that originally broke: confirms the session survives all
    three in sequence.
    """
    ba = browser_stack

    nav = ba.navigate(f"http://127.0.0.1:{PORT_ALLOWED}/ok")
    assert nav["success"] is True, nav

    disc = ba.discover()
    assert disc["success"] is True, disc

    rp = ba.read_page()
    assert rp["success"] is True, rp
    assert REAL_TEXT_MARKER in rp["text"]
