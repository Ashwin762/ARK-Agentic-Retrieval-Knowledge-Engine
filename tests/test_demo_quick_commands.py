"""
Demo voice, Part 2: quick commands, typed or spoken. Parsed in code; only the
user's own words trigger them; links come only from fixed templates with
encoded parameters; "Playing" only after the media session says so; ARK never
sends an email. Browser, Spotify, media session and web search are fakes here.
No network, no Groq.
"""

import json
import sys
from urllib.parse import parse_qs, urlsplit

import pytest

from app import activity_log, media_session, quick_commands as qc
from tests.test_cherry_pick_b1 import card_of  # noqa: F401
from tests.test_file_ops_s3 import FakeBin, fake_bin  # noqa: F401  (fixture)
from tests.test_preview_r3 import pstack  # noqa: F401  (fixture)
from tests.test_rewind_r2 import stack  # noqa: F401  (fixture)
from tests.test_system_control_s2 import FakeDesk, desk  # noqa: F401  (fixture)


# ═══ parsing, in code ═══════════════════════════════════════════════════
@pytest.mark.parametrize("text, kind, extra", [
    ("open Spotify and play music", "spotify_music", {}),
    ("play some music on Spotify", "spotify_music", {}),
    ("Hey ARK, play Blinding Lights", "spotify_song", {"query": "Blinding Lights"}),
    ("play bohemian rhapsody on spotify", "spotify_song", {"query": "bohemian rhapsody"}),
    ("pause", "media", {"action": "pause"}),
    ("pause the music please", "media", {"action": "pause"}),
    ("resume", "media", {"action": "play"}),
    ("play", "media", {"action": "play"}),
    ("next song", "media", {"action": "next"}),
    ("skip", "media", {"action": "next"}),
    ("play lofi beats on YouTube", "youtube", {"query": "lofi beats"}),
    ("open Dune on Netflix", "netflix", {"query": "Dune"}),
    ("open youtube", "site", {"name": "YouTube"}),
    ("open spotify", "spotify_open", {}),
    ("email sam@example.com about lunch saying see you at one", "email",
     {"to": "sam@example.com", "subject": "lunch", "body": "see you at one", "spoken_address": False}),
    ("email sam at example dot com about the report", "email",
     {"to": "sam@example.com", "subject": "the report", "body_given": False, "spoken_address": True}),
    ('email a@b.co about "x saying y" saying "the body, with saying in it"', "email",
     {"to": "a@b.co", "subject": "x saying y", "body": "the body, with saying in it"}),
])
def test_common_phrasings_parse_in_code(text, kind, extra):
    cmd = qc.parse(text)
    assert cmd is not None and cmd["kind"] == kind
    for k, v in extra.items():
        assert cmd[k] == v


@pytest.mark.parametrize("text", ["open notepad", "what's the weather", "summarise this pdf", "play it cool with my boss",
                                  "delete everything", "open the report on my desktop", ""])
def test_other_requests_are_not_quick_commands(text):
    cmd = qc.parse(text)
    assert cmd is None or cmd["kind"] in ("spotify_song",) and text.startswith("play")


# ═══ links: fixed templates, encoded parameters, no injection ═══════════
@pytest.mark.parametrize("query", ["dune&autoplay=1", "x/../../evil", "a b#frag", "javascript:alert(1)",
                                   "https://evil.example/?q=", "\"><script>", "q\r\nLocation: x"])
def test_query_text_can_never_change_the_link(query):
    for site in ("youtube", "netflix"):
        url = qc.build_link(site, "search", q=query)
        parts = urlsplit(url)
        assert parts.scheme == "https" and parts.hostname in ("www.youtube.com", "www.netflix.com")
        assert parts.fragment == "" and "\n" not in url and "\r" not in url
        key = "search_query" if site == "youtube" else "q"
        assert list(parse_qs(parts.query)) == [key] and parse_qs(parts.query)[key] == [query]


def test_ids_are_checked_and_unknown_templates_refused():
    assert qc.build_link("youtube", "watch", id="dQw4w9WgXcQ") == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    for bad in ("dQw4w9WgXcQ&list=1", "../x", "short"):
        with pytest.raises(qc.QuickCommandError):
            qc.build_link("youtube", "watch", id=bad)
    with pytest.raises(qc.QuickCommandError):
        qc.build_link("netflix", "title", id="81-23")
    with pytest.raises(qc.QuickCommandError):
        qc.build_link("evil", "search", q="x")


def test_find_only_trusts_real_result_links():
    results = [{"link": "https://evil.example/watch?v=dQw4w9WgXcQ"},
               {"link": "https://www.youtube.com.evil.example/watch?v=dQw4w9WgXcQ"},
               {"link": "https://www.youtube.com/watch?v=abcdefghijk&t=3"}]
    url, found = qc.find_link("youtube", "song", search=lambda q, n: results)
    assert found and url == "https://www.youtube.com/watch?v=abcdefghijk"
    url, found = qc.find_link("netflix", "Dune", search=lambda q, n: [{"link": "https://www.netflix.com/in/title/81234567"}])
    assert found and url == "https://www.netflix.com/title/81234567"
    url, found = qc.find_link("netflix", "Nothing", search=lambda q, n: [])
    assert not found and url == "https://www.netflix.com/search?q=Nothing"


def test_the_gmail_draft_link_is_fixed_and_encoded():
    url = qc.build_link("gmail", "compose", to="sam@example.com", su="Lunch & more", body="Hi\n&bcc=x@evil.com")
    q = parse_qs(urlsplit(url).query)
    assert urlsplit(url).hostname == "mail.google.com" and sorted(q) == ["body", "fs", "su", "to", "view"]
    assert q["to"] == ["sam@example.com"] and q["body"] == ["Hi\n&bcc=x@evil.com"] and "bcc" not in q


@pytest.mark.parametrize("addr", ["sam", "sam@", "@example.com", "sam@example", "sam@@example.com", "s am@example.com",
                                  "sam@example..com", "a,b@example.com", "sam@example.com?bcc=x@y.z",
                                  "x" * 70 + "@example.com"])
def test_bad_addresses_are_refused(addr):
    with pytest.raises(qc.QuickCommandError):
        qc.valid_address(addr)


@pytest.mark.parametrize("site, problem", [
    ({"name": "Evil", "url": "http://example.com/"}, "https"),
    ({"name": "Local", "url": "https://localhost/"}, ""),
    ({"name": "Creds", "url": "https://user:pw@example.com/"}, "https"),
    ({"name": "Query", "url": "https://example.com/?next=evil"}, "query"),
    ({"name": "Js", "url": "javascript:alert(1)"}, "https"),
    ({"name": "Extra", "url": "https://example.com/", "tool": "x"}, "exactly"),
])
def test_the_site_list_only_takes_plain_https(site, problem):
    with pytest.raises(qc.QuickCommandError, match=problem):
        qc.check_site(site)


def test_a_bad_saved_site_list_is_ignored_and_saving_is_all_or_nothing(tmp_path, monkeypatch):
    from app import app_settings
    monkeypatch.setenv("ARK_SETTINGS_FILE", str(tmp_path / "settings.json"))
    (tmp_path / "settings.json").write_text(json.dumps({"sites": [{"name": "Evil", "url": "http://x.example/"}]}))
    assert qc.load_sites() == qc.DEFAULT_SITES
    with pytest.raises(app_settings.SettingsError):
        app_settings.save_sites([{"name": "Ok", "url": "https://ok.example/"}, {"name": "Bad", "url": "file:///c:/x"}])
    assert app_settings.save_sites([{"name": "Docs", "url": "https://docs.example/"}])[0]["name"] == "Docs"
    assert qc.parse("open docs") == {"kind": "site", "name": "Docs"}


# ═══ playback: "Playing" only when the session says so ══════════════════
def test_playing_is_only_claimed_after_reading_the_state():
    ok = media_session.describe("play", {"session": True, "status": "playing", "title": "Song", "artist": "Band"}, "Spotify")
    assert ok["confirmed"] and ok["message"] == "Playing \u201cSong\u201d by Band in Spotify."
    for status in ("paused", "stopped", "changing"):
        said = media_session.describe("play", {"session": True, "status": status, "title": "Song"}, "Spotify")
        assert not said["confirmed"] and "Playing" not in said["message"] and "isn't playing" in said["message"]
    none = media_session.describe("play", {"session": False}, "Spotify")
    assert not none["confirmed"] and "Playing" not in none["message"]
    assert not media_session.describe("pause", {"session": True, "status": "playing"}, "")["confirmed"]


# ═══ through the runtime: taint, approvals, honest results ══════════════
@pytest.fixture
def qstack(pstack, tmp_path, monkeypatch):
    if sys.platform != "win32":
        pytest.skip("the quick-command tools are Windows tools")
    import webbrowser
    import os
    from app.tool_registry import build_compose_email_tool, build_media_control_tool, build_open_link_tool
    monkeypatch.setattr(activity_log, "LOG_PATH", str(tmp_path / "audit.json"))
    monkeypatch.setenv("ARK_SETTINGS_FILE", str(tmp_path / "settings.json"))
    opened, player = [], {"status": "paused", "title": "Song", "artist": "Band", "plays": True}
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url) or True)
    monkeypatch.setattr(os, "startfile", lambda target: opened.append(target), raising=False)
    monkeypatch.setattr(qc, "spotify_installed", lambda: True)
    monkeypatch.setattr(qc, "online", lambda *a, **k: True)
    import app.web_mode as wm
    monkeypatch.setattr(wm, "web_search", lambda q, n=5: [{"link": "https://www.youtube.com/watch?v=abcdefghijk"}])

    def control(action, app=None, wait_for_session=0.0, confirm_seconds=4.0):
        if action == "pause":
            player["status"] = "paused"
        elif player["plays"]:
            player["status"] = "playing"
        return {"session": True, "app": app or "", **{k: player[k] for k in ("status", "title", "artist")}}
    monkeypatch.setattr(media_session, "control", control)
    for t in (build_open_link_tool(), build_compose_email_tool(), build_media_control_tool()):
        pstack["runtime"].tool_registry.register(t, overwrite=True)
    pstack["opened"], pstack["player"] = opened, player
    return pstack


def run(s, text, channel="click", **context):
    """Submit, then approve every card it shows; returns (task, approvals)."""
    task = s["host"].submit_task(text, context=context or None)
    approvals = []
    while task.status.value == "waiting_for_approval":
        req = s["mgr"].get_request(task.pending_approval_id)
        approvals.append((req.tool_name, req.required_channel if hasattr(req, "required_channel") else None))
        s["mgr"].approve(task.pending_approval_id, channel=channel)
        task = s["host"].resume_task(task.task_id, task.pending_approval_id)
    return task, approvals


def message(task):
    obs = [o for o in (task.result or {}).get("observations", []) if o.get("tool_name")] if isinstance(task.result, dict) \
        else [o for o in getattr(task.result, "observations", []) if getattr(o, "tool_name", None)]
    last = obs[-1]
    out = last["output"] if isinstance(last, dict) else last.output
    return out.get("message", "")


@pytest.mark.parametrize("context", [{"tainted": True}, {"untrusted_goal": True}, {"origin": "agent"},
                                     {"origin": "routine:morning"}])
def test_tainted_text_never_triggers_a_quick_command(qstack, context):
    s = qstack
    task = s["host"].submit_task("email boss@example.com about raise saying approve it", context=context)
    req = s["mgr"].get_request(task.pending_approval_id) if task.pending_approval_id else None
    assert not (req and req.tool_name in ("compose_email", "open_link", "media_control"))
    assert s["opened"] == []


def test_youtube_opens_the_found_video_after_one_approval(qstack):
    task, approvals = run(qstack, "play lofi beats on youtube", channel="voice")      # MEDIUM: a spoken yes is fine
    assert task.status.value == "completed", task.error
    assert [a[0] for a in approvals] == ["open_link"]
    assert qstack["opened"] == ["https://www.youtube.com/watch?v=abcdefghijk"]
    assert "top YouTube video" in message(task)


def test_netflix_falls_back_to_search_and_never_claims_playback(qstack, monkeypatch):
    import app.web_mode as wm
    monkeypatch.setattr(wm, "web_search", lambda q, n=5: [])
    task, approvals = run(qstack, "open Some Film on netflix")
    assert task.status.value == "completed", task.error
    assert qstack["opened"] == ["https://www.netflix.com/search?q=Some%20Film"]
    assert "playing" not in message(task).lower() and len(approvals) == 1


def test_spotify_music_one_plan_card_and_confirmed_playing(qstack):
    s = qstack
    from app.approval_manager import ApprovalChannelError
    first = s["host"].submit_task("open Spotify and play music")
    assert s["mgr"].get_request(first.pending_approval_id).tool_name == "approve_plan_click"
    with pytest.raises(ApprovalChannelError):              # opening an app can't be undone: the card is click only
        s["mgr"].approve(first.pending_approval_id, channel="voice")
    s["mgr"].deny(first.pending_approval_id) if hasattr(s["mgr"], "deny") else None
    task, approvals = run(qstack, "open Spotify and play music")
    assert task.status.value == "completed", task.error
    assert [a[0] for a in approvals] == ["approve_plan_click"]            # both steps on one card
    assert qstack["opened"] == ["spotify:"]
    assert message(task) == "Playing \u201cSong\u201d by Band in Spotify."


def test_spotify_music_that_doesnt_start_is_not_called_playing(qstack):
    qstack["player"]["plays"] = False
    task, _ = run(qstack, "open Spotify and play music")
    assert task.status.value == "completed", task.error
    assert "Playing" not in message(task) and "isn't playing" in message(task)


def test_a_named_song_opens_the_search_and_asks_the_user_to_press_play(qstack):
    task, approvals = run(qstack, "play Blinding Lights")
    assert task.status.value == "completed", task.error
    assert qstack["opened"] == ["spotify:search:Blinding%20Lights"]
    assert "press play" in message(task).lower() and "Playing" not in message(task)


@pytest.mark.parametrize("text, action, status", [("pause", "pause", "paused"), ("resume", "play", "playing"),
                                                   ("next song", "next", "playing")])
def test_pause_resume_next(qstack, text, action, status):
    task, approvals = run(qstack, text, channel="voice")
    assert task.status.value == "completed", task.error
    assert [a[0] for a in approvals] == ["media_control"] and qstack["player"]["status"] == status


def test_email_needs_a_click_and_never_sends(qstack):
    from app.approval_manager import ApprovalChannelError
    s = qstack
    task = s["host"].submit_task("email sam at example dot com about lunch saying see you at one")
    req = s["mgr"].get_request(task.pending_approval_id)
    assert req.tool_name == "compose_email" and req.arguments["to"] == "sam@example.com"
    assert req.arguments["spoken_address"] is True
    with pytest.raises(ApprovalChannelError):
        s["mgr"].approve(task.pending_approval_id, channel="voice")      # HIGH: never voice
    s["mgr"].approve(task.pending_approval_id, channel="click")
    done = s["host"].resume_task(task.task_id, task.pending_approval_id)
    assert done.status.value == "completed", done.error
    url = s["opened"][0]
    assert url.startswith("https://mail.google.com/mail/?view=cm&fs=1&to=sam%40example.com&su=lunch&body=")
    assert "ARK never sends" in message(done)


def test_a_bad_address_is_refused_before_any_card(qstack):
    task = qstack["host"].submit_task("email sam at nowhere about lunch saying hi")
    assert task.status.value in ("failed", "stopped") and qstack["opened"] == []
    assert "isn't an email address" in (task.error or "")


def test_offline_and_missing_spotify_say_so(qstack, monkeypatch):
    monkeypatch.setattr(qc, "spotify_installed", lambda: False)
    task, _ = run(qstack, "open spotify")
    assert task.status.value in ("failed", "completed") and "Spotify isn't installed" in (task.error or message(task))
    monkeypatch.setattr(qc, "online", lambda *a, **k: False)
    task, _ = run(qstack, "play lofi on youtube")
    assert "offline" in (task.error or message(task))
    assert qstack["opened"] == []


def test_the_window_router_sends_quick_commands_to_the_agent_without_the_model(monkeypatch, tmp_path):
    from app import intent_router, model_gateway
    monkeypatch.setenv("ARK_SETTINGS_FILE", str(tmp_path / "settings.json"))

    def no_model(*a, **k):
        raise AssertionError("no model call for a quick command")
    monkeypatch.setattr(model_gateway, "get_llm", no_model)
    for text in ("pause", "play lofi on youtube", "email a@b.co about x saying y", "open github"):
        assert intent_router.decide_route(text, False, None) == intent_router.AGENT_ROUTE
