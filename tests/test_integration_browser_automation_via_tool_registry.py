"""
THE critical test gap identified in the consolidation audit: every other
browser integration test calls app.browser_automation's functions
DIRECTLY (or, before the fix, inside one shared asyncio.run() per test),
which never exercises the REAL execution path a live agent task actually
uses -- ToolRegistry.invoke() -> NativeTool.invoke() -- and so never
caught the real, shipped bug: each separate tool call going through that
sync bridge used to run a FRESH asyncio.run(), which closed its event
loop and killed Playwright's Node-driver subprocess pipe, breaking any
SECOND browser call in the same task.

This file drives the three REAL, registered tools through
ToolRegistry.invoke() -- the exact object real HTTP /tasks and /resume
requests call through ExecutionBoundary -- issuing navigate, THEN
read_page, THEN discover as three SEPARATE registry.invoke() calls, the
same shape a real multi-step plan produces. Confirmed (see the
consolidation-pass report) to FAIL against the pre-fix code with
"'NoneType' object has no attribute 'send'" on the second call, and to
PASS after the fix (app.browser_automation's public functions are now
plain sync, dispatching onto one persistent background loop, so
ToolRegistry.invoke() never crosses an asyncio.run() boundary between
calls at all).

Run with: pytest --run-integration tests/test_integration_browser_automation_via_tool_registry.py -s
"""

import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(sys.platform != "win32", reason="Phase 5 is exercised/targeted on Windows in this project"),
]

PORT = 8861
REAL_TEXT_MARKER = "REAL PAGE TEXT MARKER VIA REGISTRY 456"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a): pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(
            f'<html><body><button id="b1">Click Me</button><p>{REAL_TEXT_MARKER}</p></body></html>'.encode()
        )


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
        build_browser_read_page_tool,
    )
    import app.browser_safety as safety

    _ensure_server()

    monkeypatch.setattr("app.browser_allowed_domains_config.load_browser_allowed_domains",
                        lambda: [f"127.0.0.1:{PORT}"])
    monkeypatch.setattr(safety, "is_ip_ssrf_denied", lambda ip: (False, ""))

    reg = ToolRegistry()
    reg.register(build_browser_navigate_tool())
    reg.register(build_browser_discover_tool())
    reg.register(build_browser_read_page_tool())

    yield reg

    from app.browser_automation import close_browser_session
    close_browser_session()


def test_navigate_then_read_page_then_discover_through_real_tool_invoke(registry):
    """
    The exact real-world sequence: THREE separate ToolRegistry.invoke()
    calls -- the same object ExecutionBoundary.execute() calls, the real
    production path -- never app.browser_automation's functions directly.
    """
    nav_result = registry.invoke("browser_navigate", {"url": f"http://127.0.0.1:{PORT}/"})
    print("\n[1] browser_navigate via registry.invoke():", nav_result.success, nav_result.output)
    assert nav_result.success is True, nav_result.error
    assert nav_result.output["success"] is True, \
        f"navigate's own result must report success: {nav_result.output}"

    read_result = registry.invoke("browser_read_page", {})
    print("[2] browser_read_page via registry.invoke():", read_result.success, read_result.output)
    assert read_result.success is True, read_result.error
    assert read_result.output["success"] is True, (
        "read_page must succeed on the SECOND separate tool call -- this is exactly the call "
        f"that failed with \"'NoneType' object has no attribute 'send'\" before the fix: "
        f"{read_result.output}"
    )
    assert REAL_TEXT_MARKER in read_result.output["text"]

    discover_result = registry.invoke("browser_discover", {})
    print("[3] browser_discover via registry.invoke():", discover_result.success, discover_result.output)
    assert discover_result.success is True, discover_result.error
    assert discover_result.output["success"] is True, (
        f"discover must succeed on the THIRD separate tool call: {discover_result.output}"
    )
    assert discover_result.output["count"] >= 1
