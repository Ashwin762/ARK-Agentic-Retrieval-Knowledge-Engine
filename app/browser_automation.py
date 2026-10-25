"""
Phase 5, read-only slice: controlled, sandboxed browser automation.

ISOLATION (never weakened): ONE dedicated, ephemeral, headed Chromium
instance, launched via Playwright with NO persistent profile. This module
never calls connect_over_cdp, connect, or launch_persistent_context, and
never passes storage_state (or any real user_data_dir) to new_context() --
the user's real browser and its cookies/logins/history are never touched.
See tests/test_browser_automation_no_forbidden_calls.py for the AST proof.

THREE-LAYER REDIRECT ENFORCEMENT, verified live against a real browser
before this module was written (not assumed):
  1. PRE-FLIGHT chain resolution: before any page.goto(), the whole
     candidate redirect chain is walked ourselves via the browser
     context's own HTTP client (`context.request`, max_redirects=0 at
     every hop) -- an HTTP 3xx redirect is NOT re-exposed as a routable
     request by Playwright's live route() interception (confirmed: only
     JS/meta redirects are), so pre-flight resolution is the PRIMARY
     control for ordinary server redirects. Each hop's scheme, the
     ACTUAL CONNECTED IP (via response.server_addr(), confirmed to work
     at this layer), and the domain allowlist are all checked BEFORE
     the real page is ever driven to a disallowed host.
  2. LIVE route() interception during the real navigation: catches
     JS-driven (`location = ...`) and <meta http-equiv="refresh"> client-
     side redirects, which only exist once a page has loaded and so
     cannot be predicted by step 1. Confirmed live: aborting here stops
     the browser before it ever shows the disallowed page's content.
  3. POST-NAVIGATION landed-URL re-check: after goto() completes on a
     pre-validated URL, the ACTUAL landed page.url is re-checked against
     the same scheme/SSRF/domain policy. This is a deliberate second net
     for a real, named gap: the pre-flight probe and the real navigation
     are two separate HTTP requests, so a server could in principle
     serve something different the second time (TOCTOU). If the landed
     URL is ever outside policy despite steps 1-2, this is treated as a
     security event: the page is stopped and discover()/read_page() are
     never run against it.

INJECTION QUARANTINE: every discovered element's role/accessible-name is
neutralized with the SAME function used for Phase 4's desktop control
labels (app.agent_runtime._neutralize_untrusted_label, imported lazily to
avoid a heavy reverse import at module load) before it is ever returned
to a caller. read_page()'s full body text -- long-form, unlike a short
control label -- is capped to MAX_PAGE_TEXT_CHARS and wrapped in explicit
untrusted delimiters BEFORE it is returned as the tool's output (not only
at display), with any literal occurrence of the delimiter text inside the
page itself neutralized first, so a hostile page cannot forge its own
closing delimiter and escape the quarantine.

ZERO evaluate-family calls anywhere in this module: evaluate,
evaluate_handle, eval_on_selector, add_script_tag, add_init_script,
expose_function, expose_binding are never referenced. Discovery is done
entirely via Locator.aria_snapshot() (parsed for role/accessible-name,
which Chromium itself computes per the real ARIA accessible-name
algorithm) + get_by_role()/get_attribute()/bounding_box() for per-element
identity and geometry, plus a best-effort CDP Accessibility.getFullAXTree()
lookup (a distinct, non-evaluate mechanism) for backend_node_id -- verified
live, all without a single evaluate call.

SESSION LIFECYCLE (consolidation-pass fix): the PUBLIC functions
(navigate, discover, read_page, close_browser_session) are plain SYNC
functions. Internally, every one of them dispatches its real async
implementation onto ONE dedicated background thread running a SINGLE
persistent asyncio event loop (via asyncio.run_coroutine_threadsafe),
never via asyncio.run(). This matters for a real, confirmed reason:
NativeTool.invoke() -- the real execution path every HTTP-submitted task
actually uses -- runs each tool call synchronously, and FastAPI/Starlette
dispatches sync route handlers through anyio's worker THREADPOOL, which
can and does hand different requests to different OS threads. Two
alternatives were tried and rejected before this one, both confirmed
live:
  - A fresh `asyncio.run()` per call (the original design): closes its
    event loop when each call returns, which tears down Playwright's
    Node-driver subprocess pipe -- confirmed live, a second browser call
    in the same task fails with "'NoneType' object has no attribute
    'send'". This was the real, shipped bug this fix addresses.
  - Playwright's own sync_api (a seemingly simpler swap): confirmed live
    to have its OWN hard thread-affinity -- its greenlet-based dispatcher
    is bound to the exact OS thread that started it, and a call from a
    genuinely different thread fails immediately with
    "greenlet.error: cannot switch to a different thread". Since
    anyio's threadpool does not guarantee the same worker thread across
    two separate calls, this does not actually fix the real bug -- it
    only changes the error.
  - The dedicated-background-thread design here was confirmed live to
    survive calls issued from three GENUINELY DIFFERENT OS threads
    (not just different asyncio loops) before being written into this
    module -- the actual failure mode shipped tasks hit.

SIGNED DOM REFERENCES: browser_discover() returns short handles (e1, e2,
...) to the planner -- never a signed token -- alongside a server-side
handle -> signed-reference map (HMAC'd with this module's OWN per-process
secret, generated fresh at import, never logged, never sent to the LLM).
Stored for the slice-2 action tools (click/type), which will re-validate
a reference against the live DOM before acting; slice 1 registers no tool
that ever acts on a reference. expand_handle() (unknown-handle refusal) is
implemented and tested now so slice 2 has a ready, already-tested seam.

TOP-FRAME ONLY: discovery operates on `page` (the top-level Page), never
on `page.frames[1:]` -- confirmed live that aria_snapshot()/get_by_role()/
the CDP AX tree are all naturally scoped to the main frame by default (an
iframe shows up as an opaque node, never descended into); this module
additionally never iterates child frames, so top-frame-only is both the
observed default AND an architectural invariant.

SLICE 2 (browser_click / browser_type): the highest-risk capability in
this module, since ARK can now ACT on an attacker-controlled page, not
just read one. See the design report for the full threat model; summary
of what changes here:

  HANDLE-ONLY ADDRESSING: the ONLY way to name a target is a handle
  ("e1", "e2", ...) from the most recent discover() -- never a role,
  name, or selector argument. This is stricter than app.desktop_input's
  single-action tools (which accept raw automation_id/name text), on
  purpose: that vocabulary is developer-authored and trusted, while a
  web page's own labels are attacker content. expand_handle() (built and
  tested in slice 1 for exactly this) is the only path from a handle to
  the signed reference that identifies the real target.

  THE CARD IS THE LAST LINE: click()/type_text() cannot stop a planner
  from choosing a real, correctly-discovered, but semantically wrong
  element -- neutralization stops a label from escaping its slot in a
  prompt, not from being persuasive. The /approvals card (rendered
  server-side from the signed reference via describe_browser_reference,
  never from planner-supplied text) is what a human actually reviews
  before anything happens; see agent_communication.py.

  RE-VALIDATION (_revalidate_browser_reference): immediately before every
  action -- navigation_id vs the live counter first (catches any full
  navigation since discovery), then a FRESH re-locate by role/accessible-
  name/ordinal (never a cached element handle), then backend_node_id
  (best-effort) and origin cross-checks, then a bounding-box sanity
  check. Any mismatch fails closed (StaleBrowserReference /
  TargetElementChanged); never retargets.

  EVERY EXECUTED ACTION CLEARS THE WHOLE HANDLE MAP, unconditionally. A
  click or fill can mutate the page (navigation, SPA re-render, a modal)
  in ways this module cannot reliably classify without an evaluate call
  it will never make, so rather than guess which other outstanding
  handles are still good, none of them are: a follow-up action always
  needs a fresh discover() and a fresh approval. No browser-sequence tool
  exists in this slice.

  A CLICK/TYPE THAT ITSELF TRIGGERS NAVIGATION is not exempt from the
  three-layer redirect enforcement above: the same live route() guard
  (_install_live_redirect_guard) is installed for the duration of the
  action and the same post-action landed-URL re-check runs afterward.
  Pre-flight resolution (layer 1) doesn't apply -- there's no URL to
  pre-walk before a click produces one -- but that is exactly the case
  live interception (layer 2) exists for.

  TYPING: Locator.fill() only (atomic replace, one input/change event),
  never page.keyboard.* -- no key-combo DSL, same posture as
  app.desktop_input's SetValue. Hard, non-waivable password-field
  refusal, checked both at discover() time (excluded from the actionable
  surface entirely -- see _is_password_like) and again live, immediately
  before fill(). Unlike UIA's single authoritative IsPasswordPropertyId,
  the web has no universal signal: type="password" is authoritative,
  autocomplete current-password/new-password is a secondary signal, and
  a name/id substring match is a weak heuristic kept anyway because
  missing a real password field is the worse failure mode. ANY read
  failure fails closed (treated as a password field). A custom JS-masked
  field with none of these signals is a real, honest, un-closeable gap
  given the no-evaluate constraint -- the approval card showing the
  literal text to be typed is the backstop for it.

  CAPTCHA SOFT DENYLIST: browser_click refuses a control whose
  neutralized accessible name matches a conservative heuristic set
  (CAPTCHA_LABEL_SUBSTRINGS) -- "captcha", "recaptcha", "i'm not a
  robot", and close variants. This is a cheap, deliberately conservative
  guard, NOT a complete anti-bot detector: a page can label a captcha
  control anything else, and this would miss it entirely.

  DOWNLOADS/POPUPS: the session's context is created with
  accept_downloads=False, plus a "download" event handler that cancels
  defensively; a "popup" event handler closes any page a click spawns
  (target="_blank", window.open) immediately, without ever adopting it
  into _context/_page -- the session stays pinned to the one page it
  already had. Both are proven live by integration tests that actually
  trigger a download/popup, not merely that a handler was registered.
"""

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import threading
from urllib.parse import urlsplit

# app.browser_safety's three check functions are imported LAZILY, at each
# call site, rather than once at module load -- the same convention
# app.desktop_input already uses for app.desktop_input_safety. This keeps
# a test's monkeypatch of app.browser_safety.<fn> effective everywhere
# (a one-time top-level `from ... import fn` would bind a separate name in
# THIS module's namespace that a patch on the source module never reaches).


class BrowserAutomationError(Exception):
    """Base for all Phase 5 browser-automation refusals/errors."""


class NavigationRefused(BrowserAutomationError):
    """
    A navigation -- the initial URL, a pre-flight-resolved redirect hop, a
    live JS/meta redirect, or the final landed URL -- failed the scheme /
    SSRF / domain-allowlist checks. Nothing further was loaded: pre-flight
    refusals never call page.goto() at all; live/post-navigation refusals
    stop the page before discover()/read_page() can run against it.
    """


class UnknownHandle(BrowserAutomationError):
    """A handle was not present in the most recent browser_discover() result."""


class BadBrowserReference(BrowserAutomationError):
    """A signed DOM reference failed HMAC verification (forged/tampered)."""


class StaleBrowserReference(BrowserAutomationError):
    """
    The page has navigated (navigation_id no longer matches the live
    counter) since this reference was discovered -- the whole page this
    reference pointed into may be gone. Fail closed; never retarget.
    """


class TargetElementChanged(BrowserAutomationError):
    """
    The page has NOT navigated, but the specific element this reference
    named could not be re-located with the same role/accessible-name/
    ordinal, or its identity (backend_node_id, origin, layout) no longer
    matches what was discovered. Fail closed; never retarget.
    """


# ---------------------------------------------------------------------------
# Signed DOM references -- own per-process secret, independent of
# app.desktop_input's secret (different trust domain, different module).
# Never logged, never sent to the LLM.
# ---------------------------------------------------------------------------
_REFERENCE_SECRET = secrets.token_bytes(32)

MAX_ELEMENTS_RETURNED = 40
MAX_LABEL_LEN = 80            # per-element label cap (same shape as desktop control labels)
MAX_PAGE_TEXT_CHARS = 4000    # read_page cap -- applied to the RAW text before wrapping
MAX_REDIRECT_HOPS = 10

# Slice 2 heuristics -- both deliberately conservative/over-inclusive (a
# false positive refuses harmlessly; a false negative is the real risk).
# Neither is a complete, authoritative signal -- see the module docstring's
# "SLICE 2" section and the design report's Future Scope.
CAPTCHA_LABEL_SUBSTRINGS = (
    "captcha", "recaptcha", "hcaptcha",
    "i'm not a robot", "im not a robot", "are you human",
    "prove you are human", "prove you're human",
    "verify you are human", "verify you're human",
)
PASSWORD_NAME_ID_SUBSTRINGS = ("password", "pwd", "passwd")
SUBMIT_LABEL_SUBSTRINGS = (
    "submit", "confirm", "place order", "pay now", "buy now", "checkout", "complete purchase",
)

# Roles browser_discover() surfaces -- the interactive surface of a page.
ACTIONABLE_ROLES = {
    "button", "link", "textbox", "checkbox", "radio", "combobox",
    "menuitem", "switch", "tab",
}

BEGIN_PAGE_DELIM = "----- BEGIN UNTRUSTED PAGE CONTENT -----"
END_PAGE_DELIM = "----- END UNTRUSTED PAGE CONTENT -----"


def make_reference(fields: dict) -> str:
    """Same encoding as app.desktop_input.make_reference: base64(json) +
    '.' + hex(HMAC-SHA256), signed with THIS module's own secret."""
    body = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode("utf-8")
    sig = hmac.new(_REFERENCE_SECRET, body, hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(body).decode("ascii") + "." + sig


def decode_reference(token: str) -> dict:
    """Verifies the HMAC and returns the fields dict, or raises BadBrowserReference."""
    if not isinstance(token, str) or "." not in token:
        raise BadBrowserReference("reference is not a valid token string.")
    b64, _, sig = token.rpartition(".")
    try:
        body = base64.urlsafe_b64decode(b64.encode("ascii"))
    except Exception:
        raise BadBrowserReference("reference body could not be decoded.")
    expected = hmac.new(_REFERENCE_SECRET, body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        raise BadBrowserReference("reference signature is invalid (forged, tampered, or from a prior process).")
    try:
        return json.loads(body.decode("utf-8"))
    except Exception:
        raise BadBrowserReference("reference body is not valid JSON.")


def describe_browser_reference(token: str) -> dict:
    """
    Decodes a browser reference and returns ONLY the human-facing fields
    (role, accessible_name, origin, frame_url, likely_submit) for the
    /approvals card serializer -- never raises; returns {} on ANY decode
    failure so the caller can collapse the WHOLE approval to a hard
    refusal rather than ever rendering an "unreadable" but still-
    approvable card (the same rule app.desktop_input.describe_reference's
    caller applies to run_ui_sequence -- see agent_communication.py).
    """
    try:
        f = decode_reference(token)
        return {
            "role": f.get("role", ""),
            "accessible_name": f.get("accessible_name", ""),
            "origin": f.get("origin", ""),
            "frame_url": f.get("frame_url", ""),
            "likely_submit": bool(f.get("likely_submit", False)),
        }
    except Exception:
        return {}


def _neutralize(value, max_len: int = MAX_LABEL_LEN) -> str:
    """
    Reuses the EXISTING Phase 4 neutralization function
    (app.agent_runtime._neutralize_untrusted_label) rather than
    duplicating it -- imported lazily so this module (and its lighter,
    cross-platform-friendly import graph) doesn't eagerly pull in
    agent_runtime's full dependency chain just to decode a reference.
    """
    from app.agent_runtime import _neutralize_untrusted_label
    return _neutralize_untrusted_label(value, max_len=max_len)


def _is_captcha_like(role: str, accessible_name: str) -> bool:
    """
    Conservative, heuristic-only CAPTCHA/anti-bot detector on a control's
    OWN (role, accessible_name) -- the same fields discover() already
    computes and stores in the signed reference, so this runs with no
    live page access needed (usable from the sync pre_permission_check
    hook, before any approval is created, and again defensively inside
    _click_async). A false positive (a legitimately-labeled control that
    happens to match) refuses harmlessly; this is NOT a complete anti-bot
    detector -- see the module docstring and the design report's Future
    Scope.
    """
    name = (accessible_name or "").lower()
    return any(s in name for s in CAPTCHA_LABEL_SUBSTRINGS)


async def _is_password_like(el) -> bool:
    """
    Live, zero-evaluate password-field detector via Locator.get_attribute()
    only. type="password" is authoritative; autocomplete current-password/
    new-password is a secondary signal; a name/id substring match is a
    weak heuristic kept anyway because missing a real password field is
    the asymmetrically worse outcome. ANY failure to read these
    attributes fails closed (treated as a password field) -- same
    posture as app.desktop_input._is_password's own exception handler.
    Unlike UIA's single authoritative IsPasswordPropertyId, the web has
    no universal signal; a custom JS-masked field with none of these
    attributes is a real, named, un-closeable gap given the no-evaluate
    constraint -- the approval card showing the literal text to be typed
    is the backstop for it.
    """
    try:
        type_attr = (await el.get_attribute("type") or "").strip().lower()
        autocomplete_attr = (await el.get_attribute("autocomplete") or "").strip().lower()
        name_attr = (await el.get_attribute("name") or "").strip().lower()
        id_attr = (await el.get_attribute("id") or "").strip().lower()
    except Exception:
        return True

    if type_attr == "password":
        return True
    if autocomplete_attr in ("current-password", "new-password"):
        return True
    if any(s in name_attr or s in id_attr for s in PASSWORD_NAME_ID_SUBSTRINGS):
        return True
    return False


def _is_submit_like(role: str, accessible_name: str, type_attr) -> bool:
    """Heuristic only (role/name/type), used purely to attach an EXTRA,
    non-blocking approval-card warning -- never to refuse or exclude."""
    if (type_attr or "").strip().lower() == "submit":
        return True
    name = (accessible_name or "").lower()
    return any(s in name for s in SUBMIT_LABEL_SUBSTRINGS)


# ---------------------------------------------------------------------------
# Dedicated background thread, ONE persistent asyncio event loop. Every
# public function in this module dispatches its real async work onto this
# SAME loop via run_coroutine_threadsafe, regardless of which OS thread the
# caller (a FastAPI/Starlette sync-endpoint threadpool worker) happens to
# be running on -- see the module docstring's "SESSION LIFECYCLE" section
# for why this specific design, confirmed live, is the one that survives.
# ---------------------------------------------------------------------------
_loop = None
_loop_thread = None
_loop_ready = threading.Event()


def _run_background_loop():
    global _loop
    _loop = asyncio.new_event_loop()
    asyncio.set_event_loop(_loop)
    _loop_ready.set()
    _loop.run_forever()


def _ensure_background_loop():
    global _loop_thread
    if _loop_thread is None:
        _loop_thread = threading.Thread(target=_run_background_loop, daemon=True, name="ark-browser-loop")
        _loop_thread.start()
        _loop_ready.wait()
    return _loop


def _run_coro(coro):
    """
    Runs `coro` to completion on the ONE persistent background loop and
    blocks the CALLING thread until it finishes. This is the only way any
    browser coroutine in this module ever executes -- always on the same
    loop/thread, never via a fresh asyncio.run() (which would close its
    loop -- and kill Playwright's subprocess pipe -- the instant this one
    call returns).
    """
    loop = _ensure_background_loop()
    return asyncio.run_coroutine_threadsafe(coro, loop).result()


# ---------------------------------------------------------------------------
# Module-level, lazily-launched, process-lifetime browser session. ONE
# dedicated sandboxed Chromium instance, persisting across the several
# separate ASK-gated tool calls (navigate, then discover, then read_page)
# that make up a single real task -- they must all see the SAME live page.
# All real Playwright calls happen on the background loop above; these
# globals are only ever read/written from coroutines running on it.
# ---------------------------------------------------------------------------
_playwright = None
_browser = None
_context = None
_page = None
_nav_counter = 0
_last_handle_references = {}  # handle -> signed reference token, from the most recent discover()


async def _ensure_page_async():
    """
    Lazily launches the sandboxed session if not already running. NEVER
    connect_over_cdp / connect / launch_persistent_context; new_context()
    NEVER receives storage_state or any real user_data_dir -- the real
    browser's profile is never loaded (verified live: a fresh context's
    cookie jar and storage_state are empty before any navigation).

    Slice 2 additions: new_context(accept_downloads=False) plus a
    "download" event handler that cancels defensively (belt + suspenders
    -- the context option is the primary guarantee, proven live by an
    integration test that a real download never lands on disk); and a
    "popup" event handler that closes any page a click spawns (target=
    "_blank", window.open) immediately, without ever adopting it into
    _context/_page -- the session stays pinned to the one page it
    already had, proven live by an integration test that actually
    triggers a popup and confirms it's gone, not just that a handler was
    registered.
    """
    global _playwright, _browser, _context, _page, _nav_counter
    if _page is not None:
        return _page

    from playwright.async_api import async_playwright
    _playwright = await async_playwright().start()
    _browser = await _playwright.chromium.launch(headless=False)
    _context = await _browser.new_context(accept_downloads=False)
    _page = await _context.new_page()
    _nav_counter = 0

    def _on_nav(frame):
        global _nav_counter
        if frame == _page.main_frame:
            _nav_counter += 1

    async def _discard_download(download):
        try:
            await download.cancel()
        except Exception:
            pass

    async def _close_popup(popup):
        try:
            await popup.close()
        except Exception:
            pass

    _page.on("framenavigated", _on_nav)
    _page.on("download", lambda d: asyncio.ensure_future(_discard_download(d)))
    _page.on("popup", lambda p: asyncio.ensure_future(_close_popup(p)))
    return _page


async def _close_browser_session_async():
    global _playwright, _browser, _context, _page, _nav_counter, _last_handle_references
    try:
        if _context is not None:
            await _context.close()
        if _browser is not None:
            await _browser.close()
        if _playwright is not None:
            await _playwright.stop()
    finally:
        _playwright = _browser = _context = _page = None
        _nav_counter = 0
        _last_handle_references = {}


def close_browser_session():
    """
    Closes and discards the whole session. Not exposed as an agent tool
    in slice 1 (there is no browser_close_session tool); used by test
    teardown and process shutdown. Plain sync function -- dispatches onto
    the persistent background loop like every other public function here.
    """
    return _run_coro(_close_browser_session_async())


# ---------------------------------------------------------------------------
# Policy checks -- scheme + domain are pure/stateless; the SSRF check needs
# the ACTUAL CONNECTED IP, obtained by the caller via response.server_addr().
# ---------------------------------------------------------------------------
def _check_scheme_and_domain(url: str) -> tuple:
    """(denied: bool, reason: str) for a URL's scheme + domain-allowlist, NOT
    including the SSRF/IP check (which needs a real connection to resolve)."""
    from app.browser_safety import is_scheme_denied, is_host_domain_denied

    parts = urlsplit(url)
    denied, reason = is_scheme_denied(parts.scheme)
    if denied:
        return True, reason
    denied, reason = is_host_domain_denied(parts.hostname or "", parts.port)
    if denied:
        return True, reason
    return False, ""


async def _check_connected_ip(response) -> tuple:
    """(denied: bool, reason: str) from the SSRF floor against the actual
    connected peer IP of `response` (a Playwright APIResponse), via
    response.server_addr() -- confirmed live to return the real IP, not a
    separately-resolved hostname lookup that could diverge (DNS rebinding)."""
    from app.browser_safety import is_ip_ssrf_denied

    try:
        addr = await response.server_addr()
    except Exception:
        return True, "Could not determine the connected IP address -- refusing (fail closed)."
    ip = (addr or {}).get("ipAddress", "")
    return is_ip_ssrf_denied(ip)


async def _resolve_and_validate_chain(context, start_url: str) -> tuple:
    """
    Pre-flight: walks the ENTIRE candidate redirect chain via
    context.request (max_redirects=0 at every hop, so WE see and
    validate every Location header before the real page is ever driven),
    checking scheme + connected-IP (SSRF) + domain allowlist at every
    hop, including the final (non-redirect) response.

    Returns (ok: bool, final_url_or_None, chain: list, reason_or_None).
    Refuses on the FIRST hop that fails policy -- the chain is never
    walked further once refused.
    """
    url = start_url
    chain = [url]
    for _ in range(MAX_REDIRECT_HOPS):
        denied, reason = _check_scheme_and_domain(url)
        if denied:
            return False, None, chain, reason

        try:
            resp = await context.request.get(url, max_redirects=0, timeout=15000)
        except Exception as e:
            return False, None, chain, f"Could not reach '{url}': {e}"

        denied, reason = await _check_connected_ip(resp)
        if denied:
            return False, None, chain, reason

        if 300 <= resp.status < 400:
            loc = resp.headers.get("location")
            if not loc:
                return False, None, chain, "Redirect response had no Location header -- refusing."
            if loc.startswith("/"):
                p = urlsplit(url)
                loc = f"{p.scheme}://{p.netloc}{loc}"
            chain.append(loc)
            url = loc
            continue

        return True, url, chain, None

    return False, None, chain, f"More than {MAX_REDIRECT_HOPS} redirect hops -- refusing."


async def _install_live_redirect_guard(page):
    """
    Registers a page.route() handler that catches redirects which only
    occur DURING the real navigation (JS `location = ...` and
    <meta http-equiv="refresh">) -- confirmed live that these ARE
    re-exposed as fresh routable requests, unlike a plain HTTP 3xx.

    The routed request itself (hop 0) is fetched via route.fetch() so it
    can later be used to fulfill() the route; if ITS response is ALSO a
    redirect (a JS/meta hop landing on a further HTTP 3xx -- otherwise
    the same un-intercepted-redirect gap would reopen one level down),
    every further hop is walked and validated the same way via
    context.request, exactly mirroring _resolve_and_validate_chain's
    loop, BEFORE anything is ever handed back to the browser. Only a
    fully hop-by-hop-validated, non-redirect response is ever fulfilled.
    """
    context = page.context
    refusal = {"reason": None}

    async def handler(route):
        url = route.request.url
        for hop in range(MAX_REDIRECT_HOPS):
            denied, reason = _check_scheme_and_domain(url)
            if denied:
                refusal["reason"] = reason
                await route.abort()
                return
            try:
                fetched = await route.fetch(max_redirects=0) if hop == 0 else \
                    await context.request.get(url, max_redirects=0, timeout=15000)
            except Exception as e:
                refusal["reason"] = f"Could not fetch '{url}': {e}"
                await route.abort()
                return

            denied, reason = await _check_connected_ip(fetched)
            if denied:
                refusal["reason"] = reason
                await route.abort()
                return

            if 300 <= fetched.status < 400:
                loc = fetched.headers.get("location")
                if not loc:
                    refusal["reason"] = "Redirect response had no Location header -- refusing."
                    await route.abort()
                    return
                if loc.startswith("/"):
                    p = urlsplit(url)
                    loc = f"{p.scheme}://{p.netloc}{loc}"
                url = loc
                continue

            await route.fulfill(response=fetched)
            return

        refusal["reason"] = f"More than {MAX_REDIRECT_HOPS} redirect hops -- refusing."
        await route.abort()

    await page.route("**/*", handler)
    return handler, refusal


# ---------------------------------------------------------------------------
# browser_navigate
# ---------------------------------------------------------------------------
def navigate(url: str) -> dict:
    """
    The browser_navigate tool's real implementation. Plain sync function
    (see the module docstring's "SESSION LIFECYCLE" section) -- dispatches
    onto the persistent background loop. Never raises for an expected
    refusal -- returns {"success": False, "error": ..., "message": ...}
    with a clear, honest reason (both keys, so a tool-call failure's
    message is never silently replaced by a generic "completed
    successfully" fallback -- consolidation-pass fix), the same tool-
    contract posture as app.desktop_input's functions.
    """
    return _run_coro(_navigate_async(url))


async def _navigate_async(url: str) -> dict:
    if not isinstance(url, str) or not url.strip():
        msg = "url must be a non-empty string."
        return {"success": False, "error": msg, "message": msg}
    url = url.strip()

    page = await _ensure_page_async()
    context = _context

    ok, final_url, chain, reason = await _resolve_and_validate_chain(context, url)
    if not ok:
        msg = f"Navigation refused: {reason}"
        return {
            "success": False,
            "error": msg,
            "message": msg,
            "attempted_chain": chain,
        }

    guard_handler, refusal = await _install_live_redirect_guard(page)
    try:
        await page.goto(final_url, wait_until="load", timeout=30000)
    except Exception as e:
        await page.unroute("**/*", guard_handler)
        if refusal["reason"]:
            msg = f"Navigation refused: {refusal['reason']}"
            return {"success": False, "error": msg, "message": msg}
        msg = f"Navigation failed: {e}"
        return {"success": False, "error": msg, "message": msg}
    await page.unroute("**/*", guard_handler)

    if refusal["reason"]:
        msg = f"Navigation refused: {refusal['reason']}"
        return {"success": False, "error": msg, "message": msg}

    # Layer 3: post-navigation landed-URL re-check (TOCTOU net).
    landed = page.url
    denied, reason = _check_scheme_and_domain(landed)
    if denied:
        await page.goto("about:blank")
        msg = f"Landed URL failed policy after navigation: {reason}"
        return {"success": False, "error": msg, "message": msg}

    return {"success": True, "url": landed, "message": f"Navigated to {landed}."}


# ---------------------------------------------------------------------------
# browser_discover
# ---------------------------------------------------------------------------
_ARIA_LINE_RE = re.compile(r'^-\s+([a-zA-Z]+)(?:\s+"([^"]*)")?')


def _parse_actionable_roles(aria_text: str) -> list:
    """
    Scans every line of an aria_snapshot() string (regardless of
    indentation -- confirmed live that non-semantic wrapper elements are
    pruned from the snapshot, and that a genuinely nested interactive
    element, e.g. inside a <fieldset>'s "group" role, still appears on
    its OWN line that this line-by-line scan still matches) and returns
    [(role, name), ...] in document order for every line whose role is in
    ACTIONABLE_ROLES.
    """
    out = []
    for line in aria_text.splitlines():
        m = _ARIA_LINE_RE.match(line.strip())
        if not m:
            continue
        role = m.group(1)
        if role in ACTIONABLE_ROLES:
            out.append((role, m.group(2) or ""))
    return out


async def _best_effort_backend_node_ids(page, role_name_pairs: list) -> list:
    """
    Best-effort CDP correlation: fetches the real Chromium accessibility
    tree via Accessibility.getFullAXTree() (confirmed live: naturally
    top-frame-scoped, returns backendDOMNodeId per node) and, for each
    (role, name) pair in `role_name_pairs` (document order), returns the
    Nth AX node with that same (role, name) -- i.e. the same ordinal-
    correlation technique used to re-locate elements via get_by_role().
    Returns a list the same length as `role_name_pairs`, with None for any
    entry that can't be matched or if the CDP call fails entirely (never
    raises -- this field is explicitly best-effort, never trusted alone).
    """
    try:
        cdp = await page.context.new_cdp_session(page)
        await cdp.send("Accessibility.enable")
        tree = await cdp.send("Accessibility.getFullAXTree")
    except Exception:
        return [None] * len(role_name_pairs)

    by_key = {}
    for n in tree.get("nodes", []):
        role = (n.get("role") or {}).get("value")
        name = (n.get("name") or {}).get("value", "")
        if role in ACTIONABLE_ROLES:
            by_key.setdefault((role, name), []).append(n.get("backendDOMNodeId"))

    consumed = {}
    out = []
    for key in role_name_pairs:
        idx = consumed.get(key, 0)
        candidates = by_key.get(key, [])
        out.append(candidates[idx] if idx < len(candidates) else None)
        consumed[key] = idx + 1
    return out


def discover() -> dict:
    """
    Top-frame-only discovery of actionable elements on the CURRENT page.
    Plain sync function (see the module docstring's "SESSION LIFECYCLE"
    section) -- dispatches onto the persistent background loop. Zero
    evaluate-family calls: role/accessible-name come from
    Locator.aria_snapshot() (Chromium's own ARIA accessible-name
    computation), re-located per element via get_by_role() +
    get_attribute()/bounding_box() for identity/geometry, with a best-
    effort backend_node_id via CDP's Accessibility domain.

    Returns {"success": True, "elements": [{handle, role, name}, ...],
    "_handle_references": {...}} -- the handle->signed-reference map is
    runtime-only (the agent runtime strips it before the planner or any
    API response ever sees it, the same convention as Phase 3b's desktop
    discovery), stored here for the slice-2 action tools via
    expand_handle(); nothing in slice 1 acts on it.
    """
    return _run_coro(_discover_async())


async def _discover_async() -> dict:
    page = await _ensure_page_async()
    global _last_handle_references
    _last_handle_references = {}

    try:
        aria_text = await page.locator("body").aria_snapshot()
    except Exception as e:
        msg = f"Could not read the page's accessibility tree: {e}"
        return {"success": False, "error": msg, "message": msg}

    pairs = _parse_actionable_roles(aria_text)[:MAX_ELEMENTS_RETURNED]
    backend_ids = await _best_effort_backend_node_ids(page, pairs)

    frame_url = page.url
    origin_parts = urlsplit(frame_url)
    origin = f"{origin_parts.scheme}://{origin_parts.netloc}"

    elements = []
    consumed = {}
    handle_counter = 0
    for i, (role, name) in enumerate(pairs):
        ordinal = consumed.get((role, name), 0)
        consumed[(role, name)] = ordinal + 1

        loc = page.get_by_role(role, name=name, exact=True) if name else page.get_by_role(role)
        try:
            el = loc.nth(ordinal)
            bbox = await el.bounding_box()
            # Extra identity hints, zero-evaluate: the element's own `id`
            # (if any), `href` for links, and `type` -- carried in the
            # reference purely as additional identity signal for slice-2
            # re-validation and the submit-likelihood heuristic below,
            # never trusted alone (same posture as backend_node_id above).
            el_id = await el.get_attribute("id")
            el_href = await el.get_attribute("href") if role == "link" else None
            el_type = await el.get_attribute("type")
        except Exception:
            el = None
            bbox = None
            el_id = None
            el_href = None
            el_type = None

        # Slice 2: a textbox that IS (or whose password status cannot be
        # confirmed) a password field is EXCLUDED from the actionable
        # surface entirely -- it never gets a handle or a reference, so
        # there is nothing for the planner to even be offered, let alone
        # act on. Re-checked LIVE again immediately before fill() (see
        # _type_async) since real time passes between discovery and
        # action. See _is_password_like for the exact signals/coverage.
        if role == "textbox":
            if el is None:
                continue  # could not even locate it to check -- fail closed
            try:
                if await _is_password_like(el):
                    continue
            except Exception:
                continue

        handle_counter += 1
        handle = f"e{handle_counter}"
        safe_name = _neutralize(name)
        elements.append({
            "handle": handle,
            "role": role,
            "name": safe_name,
        })

        _last_handle_references[handle] = make_reference({
            "frame_url": frame_url,
            "origin": origin,
            "navigation_id": _nav_counter,
            "backend_node_id": backend_ids[i],
            "role": role,
            "accessible_name": name,  # byte-faithful for slice-2 re-validation
            "dom_path": f"{role}[name={name!r}][{ordinal}]",
            "bbox": bbox,
            "element_id": el_id,
            "href": el_href,
            "likely_submit": _is_submit_like(role, name, el_type),
        })

    return {
        "success": True,
        "url": frame_url,
        "count": len(elements),
        "elements": elements,
        "_handle_references": dict(_last_handle_references),
        "capped": len(pairs) >= MAX_ELEMENTS_RETURNED,
    }


def expand_handle(handle: str) -> str:
    """
    Server-side: returns the signed reference token for `handle` from the
    MOST RECENT discover() call, or raises UnknownHandle. For the
    slice-2 action tools (not called by any registered tool in slice 1,
    but implemented and tested now as a ready, already-verified seam --
    see the module docstring).
    """
    ref = _last_handle_references.get(handle)
    if ref is None:
        raise UnknownHandle(f"Handle '{handle}' is not from the current page's discovery result. Refused.")
    return ref


# ---------------------------------------------------------------------------
# browser_read_page
# ---------------------------------------------------------------------------
def _escape_delimiter_lookalikes(text: str) -> str:
    """
    Breaks up any literal occurrence of the untrusted-block delimiter
    strings inside page-derived text, so a hostile page cannot embed a
    fake closing delimiter and trick a planner into treating what follows
    as trusted. Inserts a zero-width space inside the dash run, visually
    and semantically indistinguishable to a human/model reading the text,
    but no longer an exact match for the real delimiter.
    """
    for marker in (BEGIN_PAGE_DELIM, END_PAGE_DELIM):
        if marker in text:
            broken = marker.replace("-----", "-​----")
            text = text.replace(marker, broken)
    return text


def _cap_and_wrap_page_text(raw_text: str) -> str:
    """
    Applies the length cap to the RAW text FIRST, then wraps -- so the
    cap is enforced before the text ever becomes part of any tool output
    (and therefore before it could enter planner input), not only when
    something chooses to display it. Truncation keeps the leading BEGIN
    delimiter; both delimiters are always present in the result,
    regardless of input length, since the cap bounds what sits between
    them.
    """
    text = _escape_delimiter_lookalikes(raw_text)
    if len(text) > MAX_PAGE_TEXT_CHARS:
        text = text[:MAX_PAGE_TEXT_CHARS] + "... [truncated]"
    return f"{BEGIN_PAGE_DELIM}\n{text}\n{END_PAGE_DELIM}"


def read_page() -> dict:
    """
    Returns the current page's visible body text, capped and wrapped in
    explicit untrusted delimiters BEFORE being returned (see
    _cap_and_wrap_page_text) -- the cap+wrap IS the returned value, not a
    presentation-layer addition some caller might skip. Plain sync
    function (see the module docstring's "SESSION LIFECYCLE" section) --
    dispatches onto the persistent background loop. Zero evaluate-family
    calls: uses Locator.inner_text() only.
    """
    return _run_coro(_read_page_async())


async def _read_page_async() -> dict:
    page = await _ensure_page_async()
    try:
        raw = await page.locator("body").inner_text()
    except Exception as e:
        msg = f"Could not read page text: {e}"
        return {"success": False, "error": msg, "message": msg}

    wrapped = _cap_and_wrap_page_text(raw)
    return {
        "success": True,
        "url": page.url,
        "text": wrapped,
        "message": wrapped,
    }


# ---------------------------------------------------------------------------
# browser_click / browser_type (slice 2) -- see the module docstring's
# "SLICE 2" section for the full design.
# ---------------------------------------------------------------------------
async def _revalidate_browser_reference(page, fields: dict):
    """
    THE single re-validation gate for click/type, run immediately before
    every action (mirrors app.desktop_input._revalidate_target's role for
    desktop input, adapted to DOM identity signals). Order, cheapest/most
    decisive first:
      1. navigation_id vs the LIVE _nav_counter -- catches any full
         navigation (including an SPA route change that fires
         framenavigated) since discovery. A mismatch means the whole page
         this reference pointed into may be gone.
      2. Re-locate FRESH by (role, accessible_name, ordinal) -- never a
         cached element handle -- so a renamed/removed/reordered element
         is caught even without a navigation.
      3. Cross-check origin (must still match the discovered origin --
         top-frame-only, so there is no cross-frame case to worry about)
         and backend_node_id (best-effort; only enforced when both the
         stored and a freshly-looked-up id are available -- never
         trusted alone, same posture as discovery's own lookup).
      4. Bounding-box sanity: the element must still have a real layout
         box (exists and is rendered). Exact position is deliberately
         NOT compared -- ordinary reflow/scroll would make that noisy
         without adding real safety (see the design report's "DOM-
         identity fluidity" honest limitation).
    Raises StaleBrowserReference (navigation happened) or
    TargetElementChanged (element-level mismatch) on any failure. Never
    retargets, never falls back to "closest match." Returns the live
    Locator, ready to act on.
    """
    if fields.get("navigation_id") != _nav_counter:
        raise StaleBrowserReference(
            "The page has navigated since this reference was discovered -- refusing. Nothing was sent."
        )

    role = fields.get("role", "")
    name = fields.get("accessible_name", "")
    dom_path = fields.get("dom_path", "") or ""
    ordinal = 0
    m = re.search(r"\[(\d+)\]$", dom_path)
    if m:
        ordinal = int(m.group(1))

    loc = page.get_by_role(role, name=name, exact=True) if name else page.get_by_role(role)
    try:
        count = await loc.count()
        if ordinal >= count:
            raise TargetElementChanged(
                "The referenced element no longer exists at its expected position. Nothing was sent."
            )
        el = loc.nth(ordinal)
        bbox = await el.bounding_box()
    except TargetElementChanged:
        raise
    except Exception:
        raise TargetElementChanged("Could not re-locate the referenced element live. Nothing was sent.")

    if bbox is None:
        raise TargetElementChanged(
            "The referenced element is no longer visible or has no layout box. Nothing was sent."
        )

    frame_url = page.url
    origin_parts = urlsplit(frame_url)
    origin = f"{origin_parts.scheme}://{origin_parts.netloc}"
    if origin != fields.get("origin", ""):
        raise TargetElementChanged("The page's origin has changed since discovery. Nothing was sent.")

    stored_backend_id = fields.get("backend_node_id")
    if stored_backend_id is not None:
        fresh_ids = await _best_effort_backend_node_ids(page, [(role, name)] * (ordinal + 1))
        fresh_id = fresh_ids[-1] if fresh_ids else None
        if fresh_id is not None and fresh_id != stored_backend_id:
            raise TargetElementChanged(
                "The referenced element's identity has changed since discovery. Nothing was sent."
            )

    return el


def click(handle: str) -> dict:
    """
    The browser_click tool's real implementation. Plain sync function
    (see the module docstring's "SESSION LIFECYCLE" section) -- dispatches
    onto the persistent background loop. Never raises for an expected
    refusal.
    """
    return _run_coro(_click_async(handle))


async def _click_async(handle: str) -> dict:
    if not isinstance(handle, str) or not handle.strip():
        msg = "handle must be a non-empty string from the most recent browser_discover() result."
        return {"success": False, "error": msg, "message": msg}

    token = _last_handle_references.get(handle)
    if token is None:
        msg = f"Handle '{handle}' is not from the current page's discovery result. Refused."
        return {"success": False, "error": msg, "message": msg}
    try:
        fields = decode_reference(token)
    except BadBrowserReference as e:
        msg = f"Reference failed verification: {e}"
        return {"success": False, "error": msg, "message": msg}

    if _is_captcha_like(fields.get("role", ""), fields.get("accessible_name", "")):
        msg = "Refusing: this control's label matches a CAPTCHA/anti-bot heuristic -- not acted on."
        return {"success": False, "error": msg, "message": msg}

    page = await _ensure_page_async()
    try:
        el = await _revalidate_browser_reference(page, fields)
    except (StaleBrowserReference, TargetElementChanged) as e:
        msg = str(e)
        return {"success": False, "error": msg, "message": msg}

    # Every EXECUTED action -- we're past all refusal gates and are about
    # to really touch the live page -- unconditionally invalidates the
    # WHOLE handle map, regardless of what happens next. See the module
    # docstring: a click can mutate the page in ways this module cannot
    # reliably classify, so no outstanding handle is trusted afterward.
    guard_handler, refusal = await _install_live_redirect_guard(page)
    _last_handle_references.clear()
    try:
        await el.click(timeout=10000)
    except Exception as e:
        await page.unroute("**/*", guard_handler)
        if refusal["reason"]:
            msg = f"Click refused: {refusal['reason']}"
            return {"success": False, "error": msg, "message": msg}
        msg = f"Click failed: {e}"
        return {"success": False, "error": msg, "message": msg}
    await page.unroute("**/*", guard_handler)

    if refusal["reason"]:
        msg = f"Click refused: {refusal['reason']}"
        return {"success": False, "error": msg, "message": msg}

    # Layer 3 equivalent: if the click navigated, re-check the landed URL.
    landed = page.url
    denied, reason = _check_scheme_and_domain(landed)
    if denied:
        await page.goto("about:blank")
        msg = f"Landed URL failed policy after a click-triggered navigation: {reason}"
        return {"success": False, "error": msg, "message": msg}

    return {"success": True, "url": landed, "message": f"Clicked. Current URL: {landed}."}


def type_text(handle: str, text: str) -> dict:
    """
    The browser_type tool's real implementation. Plain sync function --
    dispatches onto the persistent background loop. Literal text only,
    via Locator.fill() (atomic replace, one input/change event) -- NEVER
    page.keyboard.* (no key-combo DSL, same posture as app.desktop_input's
    SetValue). Never raises for an expected refusal.
    """
    return _run_coro(_type_async(handle, text))


async def _type_async(handle: str, text: str) -> dict:
    if not isinstance(text, str):
        msg = "text must be a string."
        return {"success": False, "error": msg, "message": msg}
    if not isinstance(handle, str) or not handle.strip():
        msg = "handle must be a non-empty string from the most recent browser_discover() result."
        return {"success": False, "error": msg, "message": msg}

    token = _last_handle_references.get(handle)
    if token is None:
        msg = f"Handle '{handle}' is not from the current page's discovery result. Refused."
        return {"success": False, "error": msg, "message": msg}
    try:
        fields = decode_reference(token)
    except BadBrowserReference as e:
        msg = f"Reference failed verification: {e}"
        return {"success": False, "error": msg, "message": msg}

    page = await _ensure_page_async()
    try:
        el = await _revalidate_browser_reference(page, fields)
    except (StaleBrowserReference, TargetElementChanged) as e:
        msg = str(e)
        return {"success": False, "error": msg, "message": msg}

    # Live, immediately-before-fill password check -- fail closed on
    # ambiguity. Discovery already excludes password-like textboxes from
    # ever getting a handle; this is the defense-in-depth re-check for
    # whatever changed in the time between discovery and this action.
    try:
        is_pw = await _is_password_like(el)
    except Exception:
        is_pw = True
    if is_pw:
        msg = "Refusing to type into a password field (or a field whose password status could not be confirmed)."
        return {"success": False, "error": msg, "message": msg}

    guard_handler, refusal = await _install_live_redirect_guard(page)
    _last_handle_references.clear()
    try:
        await el.fill(text, timeout=10000)
    except Exception as e:
        await page.unroute("**/*", guard_handler)
        if refusal["reason"]:
            msg = f"Type refused: {refusal['reason']}"
            return {"success": False, "error": msg, "message": msg}
        msg = f"Type failed: {e}"
        return {"success": False, "error": msg, "message": msg}
    await page.unroute("**/*", guard_handler)

    if refusal["reason"]:
        msg = f"Type refused: {refusal['reason']}"
        return {"success": False, "error": msg, "message": msg}

    landed = page.url
    denied, reason = _check_scheme_and_domain(landed)
    if denied:
        await page.goto("about:blank")
        msg = f"Landed URL failed policy after a type-triggered navigation: {reason}"
        return {"success": False, "error": msg, "message": msg}

    return {"success": True, "message": "Typed the literal text into the field."}
