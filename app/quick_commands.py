"""Quick commands (demo voice, Part 2): Spotify, YouTube, Netflix, an email draft
and "open <site>", typed or spoken.

Rules this module keeps:
  * Parsed here, in code. The model is used only for a request this parser
    doesn't recognise (the normal planner) or to write an email body the user
    didn't dictate. agent_runtime calls parse() only for the user's own words
    (_user_words): text from a file, a web page or a tool's output never
    reaches it.
  * Every link comes from a fixed template in TEMPLATES with its parameters
    URL-encoded, or from the Settings site list (each https URL checked by
    app.open_url_safety on save and again before opening). No step ever
    carries a free-form URL: the tools take a site + kind + parameters.
  * The plans use the existing approval rules: open_link is MEDIUM (asks; a
    spoken yes is accepted), compose_email is HIGH (a click on screen, so a
    spoken address is always checked on screen), media_control is LOW (asks).
"""

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlsplit

# ── fixed link templates ────────────────────────────────────────────────
# Only these. Each {param} is URL-encoded (quote(..., safe="")) before it's
# put in. The two spotify: forms are the installed app's own fixed scheme
# (open the app; open its search) -- the only non-https templates.
TEMPLATES: Dict[Tuple[str, str], str] = {
    ("youtube", "watch"): "https://www.youtube.com/watch?v={id}",
    ("youtube", "search"): "https://www.youtube.com/results?search_query={q}",
    ("netflix", "title"): "https://www.netflix.com/title/{id}",
    ("netflix", "search"): "https://www.netflix.com/search?q={q}",
    ("gmail", "compose"): "https://mail.google.com/mail/?view=cm&fs=1&to={to}&su={su}&body={body}",
    ("spotify", "app"): "spotify:",
    ("spotify", "search"): "spotify:search:{q}",
}
_ID_RULES = {"youtube": re.compile(r"^[A-Za-z0-9_-]{11}$"), "netflix": re.compile(r"^\d{4,12}$")}
MAX_QUERY = 120
MAX_SUBJECT = 150
MAX_BODY = 2000

DEFAULT_SITES: List[Dict[str, str]] = [
    {"name": "YouTube", "url": "https://www.youtube.com/"},
    {"name": "Gmail", "url": "https://mail.google.com/"},
    {"name": "Netflix", "url": "https://www.netflix.com/"},
    {"name": "Google Calendar", "url": "https://calendar.google.com/"},
    {"name": "Wikipedia", "url": "https://www.wikipedia.org/"},
    {"name": "GitHub", "url": "https://github.com/"},
]
MAX_SITES = 20
_SITE_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9 .'-]{0,29}$")
_EMAIL = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})*\.[A-Za-z]{2,24}$")


class QuickCommandError(ValueError):
    pass


def build_link(site: str, kind: str, **params: str) -> str:
    """The URL for a fixed template, parameters encoded and checked."""
    template = TEMPLATES.get((site, kind))
    if template is None:
        raise QuickCommandError(f"There's no {site} {kind} link.")
    values = {}
    for key in re.findall(r"\{(\w+)\}", template):
        value = params.get(key)
        if not isinstance(value, str):
            raise QuickCommandError(f"The {site} link needs '{key}'.")
        if key == "id":
            if not _ID_RULES[site].match(value):
                raise QuickCommandError(f"That isn't a {site} id.")
        elif key == "to":
            value = valid_address(value)
        else:
            limit = {"su": MAX_SUBJECT, "body": MAX_BODY}.get(key, MAX_QUERY)
            value = value.strip()
            if not value and key == "q":
                raise QuickCommandError("Say what to look for.")
            if len(value) > limit:
                raise QuickCommandError(f"That's too long (at most {limit} characters).")
        values[key] = quote(value, safe="")
    return template.format(**values)


def valid_address(text: str) -> str:
    addr = str(text or "").strip()
    if len(addr) > 254 or not _EMAIL.match(addr) or ".." in addr:
        raise QuickCommandError(f"'{addr}' isn't an email address I can use.")
    return addr


def spoken_address(text: str) -> Tuple[str, bool]:
    """'bob at example dot com' -> ('bob@example.com', True). Already-written
    addresses come back unchanged with False."""
    t = " ".join(str(text or "").split())
    if "@" in t:
        return t.replace(" ", ""), False
    t2 = re.sub(r"\s+at\s+", "@", t, count=1, flags=re.I)
    t2 = re.sub(r"\s+dot\s+", ".", t2, flags=re.I)
    t2 = re.sub(r"\s+(?:underscore)\s+", "_", t2, flags=re.I)
    t2 = re.sub(r"\s+(?:dash|hyphen)\s+", "-", t2, flags=re.I)
    return t2.replace(" ", "").lower(), t2 != t


# ── the Settings site list ──────────────────────────────────────────────
def check_site(obj: Any) -> Dict[str, str]:
    from app.open_url_safety import is_url_hard_denied
    if not isinstance(obj, dict) or set(obj) != {"name", "url"}:
        raise QuickCommandError("each site needs exactly a name and a url")
    name, url = obj["name"], obj["url"]
    if not isinstance(name, str) or not _SITE_NAME.match(name) or name != " ".join(name.split()):
        raise QuickCommandError("a site name is 1-30 letters, digits or spaces")
    if not isinstance(url, str) or len(url) > 300:
        raise QuickCommandError(f"{name}: the address is too long")
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.port:
        raise QuickCommandError(f"{name}: only plain https addresses")
    if parts.query or parts.fragment:
        raise QuickCommandError(f"{name}: no ?query or #part in a saved site")
    denied, reason = is_url_hard_denied(url)
    if denied:
        raise QuickCommandError(f"{name}: {reason}")
    return {"name": name, "url": url}


def check_sites(items: Any) -> List[Dict[str, str]]:
    if not isinstance(items, list) or len(items) > MAX_SITES:
        raise QuickCommandError(f"sites must be a list of at most {MAX_SITES}")
    out, names = [], set()
    for obj in items:
        s = check_site(obj)
        if s["name"].lower() in names:
            raise QuickCommandError(f"{s['name']} is listed twice")
        names.add(s["name"].lower())
        out.append(s)
    return out


def _settings_path() -> Path:
    override = os.getenv("ARK_SETTINGS_FILE")
    return Path(override) if override else Path.home() / ".ark" / "settings.json"


def load_sites() -> List[Dict[str, str]]:
    """The saved site list, checked; the default list when none is saved. A bad
    saved list is ignored as a whole (never half-used)."""
    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
        if isinstance(data, dict) and "sites" in data:
            return check_sites(data["sites"])
    except (OSError, ValueError):
        pass
    return [dict(s) for s in DEFAULT_SITES]


def site_url(name: str) -> str:
    for s in load_sites():
        if s["name"].lower() == str(name or "").strip().lower():
            return check_site(s)["url"]
    raise QuickCommandError(f"'{name}' isn't in your site list (Settings > Apps).")


# ── parsing (code first) ────────────────────────────────────────────────
def _clean(text: str) -> str:
    t = " ".join(str(text or "").replace("\u2019", "'").split())
    t = re.sub(r"^(?:hey ark[,.]?\s+|ark[,.]\s+)", "", t, flags=re.I)
    t = re.sub(r"^(?:please|can you|could you|would you)\s+", "", t, flags=re.I)
    t = re.sub(r"\s+please$", "", t, flags=re.I)
    return t.rstrip(" .!?")


_PAUSE = re.compile(r"^(?:pause|stop)(?: the| my)?(?: music| song| playback| spotify)?$", re.I)
_RESUME = re.compile(r"^(?:resume|unpause|continue|play)(?: the| my)?(?: music| song| playback| playing| spotify)?$",
                     re.I)
_NEXT = re.compile(r"^(?:next|skip)(?: the)?(?: song| track| one)?$|^(?:play the )?next (?:song|track)$", re.I)
_PLAY_MUSIC = re.compile(r"^(?:open spotify and )?(?:play|start) (?:some )?(?:music|songs)(?: on spotify)?$"
                         r"|^open spotify and play$", re.I)
_PLAY_ON = re.compile(r"^(?:play|put on|start|watch|find|open) (.+?) on (spotify|youtube|netflix)$", re.I)
_PLAY_SONG = re.compile(r"^play (?:the song |the track )?(.+)$", re.I)
_EMAIL_CMD = re.compile(r"^(?:send an? |write an? )?(?:e-?mail|mail)(?: to)? (.+?) about (.+?)"
                        r"(?: (?:saying|that says|with the message|and say) (.+))?$", re.I | re.S)
_EMAIL_QUOTED = re.compile(r'^(?:e-?mail)(?: to)? (\S+) about "(.*?)" saying "(.*)"$', re.I | re.S)
_OPEN = re.compile(r"^(?:open|launch|start|go to|show me) (?:the )?(.+?)(?: website| site| app)?$", re.I)


def parse(text: str) -> Optional[Dict[str, Any]]:
    """The quick command a request names, or None (then the normal path runs).
    Returns {"kind": ..., ...fields}."""
    t = _clean(text)
    if not t or len(t) > 2500:
        return None
    if _PAUSE.match(t):
        return {"kind": "media", "action": "pause"}
    if _NEXT.match(t):
        return {"kind": "media", "action": "next"}
    if _PLAY_MUSIC.match(t):
        return {"kind": "spotify_music"}
    if _RESUME.match(t):
        return {"kind": "media", "action": "play"}
    m = _EMAIL_QUOTED.match(t) or _EMAIL_CMD.match(t)
    if m:
        to, was_spoken = spoken_address(m.group(1))
        return {"kind": "email", "to": to, "spoken_address": was_spoken, "subject": m.group(2).strip(),
                "body": (m.group(3) or "").strip() if m.lastindex and m.lastindex >= 3 else "",
                "body_given": bool(m.lastindex and m.lastindex >= 3 and m.group(3))}
    m = _PLAY_ON.match(t)
    if m:
        what, where = m.group(1).strip(), m.group(2).lower()
        if what.lower() in ("music", "some music", "songs"):
            return {"kind": "spotify_music"} if where == "spotify" else None
        return {"kind": {"spotify": "spotify_song", "youtube": "youtube", "netflix": "netflix"}[where],
                "query": what}
    m = _OPEN.match(t)
    if m:
        target = m.group(1).strip()
        if target.lower() == "spotify":
            return {"kind": "spotify_open"}
        for s in load_sites():
            if s["name"].lower() == target.lower():
                return {"kind": "site", "name": s["name"]}
        return None                     # known apps: the existing local intent; anything else: the planner
    m = _PLAY_SONG.match(t)
    if m and not re.search(r"\b(on|in|from) (youtube|netflix|the|my)\b", m.group(1), re.I):
        return {"kind": "spotify_song", "query": m.group(1).strip()}
    return None


# ── plans: the steps for a command (existing approval rules apply) ──────
def steps_for(cmd: Dict[str, Any]) -> List[Dict[str, Any]]:
    k = cmd["kind"]
    if k == "media":
        verb = {"play": "Resume", "pause": "Pause", "next": "Skip to the next track"}[cmd["action"]]
        return [{"tool": "media_control", "arguments": {"action": cmd["action"]}, "description": f"{verb} the music"}]
    if k == "spotify_open":
        return [{"tool": "open_link", "arguments": {"site": "spotify", "kind": "app"}, "description": "Open Spotify"}]
    if k == "spotify_music":
        return [{"tool": "open_link", "arguments": {"site": "spotify", "kind": "app"}, "description": "Open Spotify"},
                {"tool": "media_control", "arguments": {"action": "play", "app": "spotify"},
                 "description": "Play music in Spotify"}]
    if k == "spotify_song":
        build_link("spotify", "search", q=cmd["query"])
        return [{"tool": "open_link", "arguments": {"site": "spotify", "kind": "search", "query": cmd["query"]},
                 "description": f"Search Spotify for \u201c{cmd['query']}\u201d"}]
    if k in ("youtube", "netflix"):
        build_link(k, "search", q=cmd["query"])
        what = "the top video" if k == "youtube" else "its title page"
        return [{"tool": "open_link", "arguments": {"site": k, "kind": "find", "query": cmd["query"]},
                 "description": f"Find \u201c{cmd['query']}\u201d on {k.title()} and open {what}"}]
    if k == "site":
        return [{"tool": "open_link", "arguments": {"site": "saved", "kind": "site", "name": cmd["name"]},
                 "description": f"Open {cmd['name']}"}]
    if k == "email":
        valid_address(cmd["to"])
        return [{"tool": "compose_email",
                 "arguments": {"to": cmd["to"], "subject": cmd["subject"][:MAX_SUBJECT], "body": cmd["body"][:MAX_BODY],
                               "spoken_address": bool(cmd.get("spoken_address"))},
                 "description": f"Open a Gmail draft to {cmd['to']} (you press Send)"}]
    raise QuickCommandError(f"unknown quick command {k!r}")


APPROVALS = {
    "media": "1 (asks; a spoken yes is accepted)",
    "spotify_open": "1 (asks; a spoken yes is accepted)",
    "spotify_music": "1 plan card for both steps, a click (opening an app can't be undone)",
    "spotify_song": "1 (asks; a spoken yes is accepted)",
    "youtube": "1 (asks; a spoken yes is accepted)",
    "netflix": "1 (asks; a spoken yes is accepted)",
    "site": "1 (asks; a spoken yes is accepted)",
    "email": "1 click on screen (never voice); ARK never presses Send",
}


# ── the tools' work (called by the tool handlers, through the boundary) ──
def find_link(site: str, query: str, search=None) -> Tuple[str, bool]:
    """(url, found): the top YouTube video / Netflix title page for `query`
    from the existing web search, else that site's own search page."""
    if search is None:
        from app.web_mode import web_search as search
    pattern = {"youtube": re.compile(r"^https://(?:www\.|m\.)?youtube\.com/watch\?v=([A-Za-z0-9_-]{11})(?:[&#].*)?$"),
               "netflix": re.compile(r"^https://(?:www\.)?netflix\.com/(?:[a-z]{2}(?:-[a-z]{2})?/)?title/(\d{4,12})(?:[/?#].*)?$")
               }[site]
    scope = "site:youtube.com/watch" if site == "youtube" else "site:netflix.com/title"
    try:
        results = search(f"{query} {scope}", 5) or []
    except Exception:
        results = []
    for r in results:
        m = pattern.match(str((r or {}).get("link") or ""))
        if m:
            return build_link(site, "watch" if site == "youtube" else "title", id=m.group(1)), True
    return build_link(site, "search", q=query), False


def spotify_installed() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "spotify"):
            return True
    except Exception:
        return False


def online(host: str = "www.google.com", timeout: float = 2.0) -> bool:
    import socket
    try:
        with socket.create_connection((host, 443), timeout=timeout):
            return True
    except OSError:
        return False
