"""
Real, deterministic tests of app.open_url_safety (the hard pre-check)
and app.tool_registry's registered open_url tool's wiring to it. No
mocking needed for the safety function itself -- it's a pure function
over a string. The real tool is used (not re-implemented) to prove the
pre_permission_check is actually wired, not merely present as a
standalone function nobody calls.
"""

import pytest

import app.open_url_safety as open_url_safety
from app.tool_registry import build_open_url_tool


@pytest.mark.parametrize("url", [
    "https://example.com",
    "https://youtube.com/watch?v=abc",
    "https://sub.example.com:8443/path",
])
def test_https_urls_allowed(url):
    denied, reason = open_url_safety.is_url_hard_denied(url)
    assert denied is False
    assert reason == ""


@pytest.mark.parametrize("url", [
    "http://example.com",           # plain http -- this task's stricter-than-roadmap correction
    "ftp://example.com",
    "javascript:alert(1)",
    "file:///C:/Windows/System32",
    "data:text/html,<script>alert(1)</script>",
])
def test_non_https_schemes_denied(url):
    denied, reason = open_url_safety.is_url_hard_denied(url)
    assert denied is True
    assert "https" in reason.lower()


@pytest.mark.parametrize("url", [
    "https://localhost/",
    "https://127.0.0.1/admin",
    "https://192.168.1.1/",
    "https://10.0.0.5/",
    "https://169.254.169.254/latest/meta-data/",
    "https://172.20.0.5/",
])
def test_private_and_metadata_hosts_denied(url):
    denied, reason = open_url_safety.is_url_hard_denied(url)
    assert denied is True


def test_172_outside_private_range_not_denied():
    """172.16.0.0/12 is private; 172.1.x and 172.32.x are not -- must not be swept in by a naive string prefix."""
    denied, _ = open_url_safety.is_url_hard_denied("https://172.1.0.5/")
    assert denied is False
    denied, _ = open_url_safety.is_url_hard_denied("https://172.32.0.5/")
    assert denied is False


@pytest.mark.parametrize("url", ["", None, "   ", "not a url at all"])
def test_malformed_input_fails_closed(url):
    denied, reason = open_url_safety.is_url_hard_denied(url)
    assert denied is True
    assert reason


def test_real_open_url_tool_pre_permission_check_blocks_http():
    """Proves the real registered tool's pre_permission_check -- not a standalone copy -- refuses http before approval."""
    tool = build_open_url_tool()
    denied, reason = tool.definition.pre_permission_check({"url": "http://example.com"})
    assert denied is True
    assert "https" in reason.lower()


def test_real_open_url_tool_pre_permission_check_allows_https():
    tool = build_open_url_tool()
    denied, reason = tool.definition.pre_permission_check({"url": "https://example.com"})
    assert denied is False
    assert reason == ""


def test_real_open_url_tool_missing_url_is_not_a_hard_denial():
    """A missing/blank url is an ordinary validation error for the handler, not a hard denial -- same convention as every other pre_permission_check in this codebase."""
    tool = build_open_url_tool()
    for bad_args in ({}, {"url": ""}, {"url": None}):
        denied, reason = tool.definition.pre_permission_check(bad_args)
        assert denied is False
        assert reason == ""


def test_real_open_url_tool_handler_refuses_denied_url_even_if_somehow_invoked():
    """Defense in depth: even if pre_permission_check were ever bypassed, the handler itself refuses too."""
    tool = build_open_url_tool()

    result = tool.invoke({"url": "http://example.com"})
    assert result.success is False
    assert "https" in str(result.error).lower()
