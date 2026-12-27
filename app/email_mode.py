"""
Gmail, READ-ONLY (Phase 4). Only ever calls users().messages().list()
and users().messages().get() (both reads, the latter with
format='metadata' so the full message body is never fetched from
Google at all). No send/modify/delete/insert/trash/untrash/import/
batchModify method is called anywhere in this file -- see tests/
test_google_structural_read_only.py's AST scan for the structural
proof, not just this sentence's promise.

Data minimization (item 4): only sender, subject, date, and the
API-provided snippet (a short, Google-generated excerpt, not the full
body) are read -- format='metadata' means the full body and any
attachment are never even downloaded, let alone kept.
"""

from typing import Any, Dict, List

from app.google_config import DEFAULT_GMAIL_MAX_RESULTS
from app.google_untrusted_content import neutralize_untrusted_text, summarize_untrusted_content

_METADATA_HEADERS = ["From", "Subject", "Date"]


class EmailError(Exception):
    """Raised when Gmail access fails (not connected, API error, etc.)."""


def _build_gmail_service(credentials):
    from googleapiclient.discovery import build
    return build("gmail", "v1", credentials=credentials, cache_discovery=False)


def _headers_to_dict(headers: List[Dict[str, str]]) -> Dict[str, str]:
    return {h.get("name"): h.get("value", "") for h in (headers or []) if h.get("name") in _METADATA_HEADERS}


def _minimize_message(raw_message: Dict[str, Any]) -> Dict[str, Any]:
    """Keeps ONLY sender/subject/date/snippet -- the full body,
    attachments, labels, and thread context in the real API response
    are discarded here, never returned further."""
    headers = _headers_to_dict((raw_message.get("payload") or {}).get("headers") or [])
    return {
        "sender": neutralize_untrusted_text(headers.get("From", "(unknown sender)")),
        "subject": neutralize_untrusted_text(headers.get("Subject", "(no subject)")),
        "date": neutralize_untrusted_text(headers.get("Date", "")),
        "snippet": neutralize_untrusted_text(raw_message.get("snippet") or ""),
    }


def get_unread_summary(max_results: int = DEFAULT_GMAIL_MAX_RESULTS) -> Dict[str, Any]:
    """
    Real unread Gmail messages, metadata + snippet only -- never a
    full body, never an attachment. Returns {"messages": [...],
    "max_results": int, "message": str}.
    """
    from app.google_oauth import get_credentials

    if not isinstance(max_results, int) or max_results < 1 or max_results > 50:
        raise EmailError("max_results must be an integer between 1 and 50.")

    credentials = get_credentials()
    if credentials is None:
        raise EmailError("Gmail is not connected. Use the Connect action in the Google card first.")

    service = _build_gmail_service(credentials)
    list_response = service.users().messages().list(
        userId="me", q="is:unread", maxResults=max_results,
    ).execute()

    minimized_messages = []
    for ref in (list_response.get("messages") or []):
        raw_message = service.users().messages().get(
            userId="me", id=ref["id"], format="metadata", metadataHeaders=_METADATA_HEADERS,
        ).execute()
        minimized_messages.append(_minimize_message(raw_message))

    summary = summarize_untrusted_content("unread emails", minimized_messages)
    return {"messages": minimized_messages, "max_results": max_results, "message": summary}
