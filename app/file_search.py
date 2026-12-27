"""
File search over ARK's already-approved watched directories (see
app.watched_dirs_config.load_watched_dirs() -- config/watched_dirs.json's
"watched_directories" list, the SAME human-curated folders
discover_and_answer already searches) -- Phase 2 "daily skills" (see
docs/SIRI_ROADMAP.md).

Two deliberately separate operations, not one:
  search_file_names()     -- filename substring match only. Never opens
                              a file's contents. LOW risk, ALLOW.
  search_file_contents()  -- opens and reads matching text files to find
                              a substring inside them. A materially
                              bigger exposure than names alone (content,
                              not metadata, crosses the trust boundary),
                              so this is its OWN capability at MEDIUM/ASK
                              -- see docs/SIRI_ROADMAP.md's classification
                              table and the correction note there for why
                              this isn't folded into the names-only tier.

Every path visited is additionally checked against
app.path_safety.is_path_hard_denied() before being opened or returned --
defense in depth in case a watched directory ever contains a symlink/
junction that resolves outside the approved tree (the same reasoning
app.path_safety.py's own module docstring gives for being a SEPARATE
layer under every other filesystem capability, not a one-off here).

No LLM call anywhere in this module -- both operations are deterministic
local filesystem walks, zero Groq usage.
"""

import os

MAX_RESULTS = 50
MAX_FILE_BYTES = 2 * 1024 * 1024  # 2MB -- skip anything larger, bounds cost/time per search
MAX_MATCHES_PER_FILE = 5
MAX_QUERY_LENGTH = 200

# Skipped outright for content search -- binary/compiled/media files a
# text substring search can never meaningfully match, so opening them
# would only waste time (and risk a decode error path) for zero benefit.
_SKIP_CONTENT_EXTENSIONS = {
    ".exe", ".dll", ".pyc", ".pyo", ".so", ".o", ".obj",
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp",
    ".mp3", ".mp4", ".wav", ".avi", ".mov", ".mkv",
    ".zip", ".7z", ".rar", ".tar", ".gz",
    ".pdf",  # pypdf extraction, not a raw text read -- out of scope for a simple grep-style search
}


def _validate_query(query: str) -> str:
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query is required and must be a non-empty string.")
    query = query.strip()
    if len(query) > MAX_QUERY_LENGTH:
        raise ValueError(f"query is too long ({len(query)} chars, max {MAX_QUERY_LENGTH}).")
    return query


def _iter_watched_files():
    """Yields (full_path, watched_label) for every real file under every
    currently-watched directory, skipping anything path_safety hard-denies."""
    from app.watched_dirs_config import load_watched_dirs
    from app.path_safety import is_path_hard_denied

    for watched in load_watched_dirs():
        root = watched["path"]
        for dirpath, _dirnames, filenames in os.walk(root):
            denied, _reason = is_path_hard_denied(dirpath)
            if denied:
                continue
            for filename in filenames:
                full_path = os.path.join(dirpath, filename)
                denied, _reason = is_path_hard_denied(full_path)
                if denied:
                    continue
                yield full_path, watched.get("label", "")


def search_file_names(query: str) -> list:
    """
    Case-insensitive filename substring search across every watched
    directory. Returns up to MAX_RESULTS {"path", "name", "watched_label"}
    dicts. Never opens a file.
    """
    query = _validate_query(query).lower()
    results = []
    for full_path, label in _iter_watched_files():
        name = os.path.basename(full_path)
        if query in name.lower():
            results.append({"path": full_path, "name": name, "watched_label": label})
            if len(results) >= MAX_RESULTS:
                break
    return results


def search_file_contents(query: str) -> list:
    """
    Case-insensitive substring search inside the text content of files
    under every watched directory. Returns up to MAX_RESULTS
    {"path", "name", "watched_label", "matches": [{"line_number", "line"}]}
    dicts (at most MAX_MATCHES_PER_FILE matches per file). Skips files
    over MAX_FILE_BYTES, known-binary extensions, and anything that
    fails to decode as UTF-8 text -- never raises on an individual
    unreadable file, it's simply excluded from results.
    """
    query = _validate_query(query).lower()
    results = []
    for full_path, label in _iter_watched_files():
        if len(results) >= MAX_RESULTS:
            break
        ext = os.path.splitext(full_path)[1].lower()
        if ext in _SKIP_CONTENT_EXTENSIONS:
            continue
        try:
            if os.path.getsize(full_path) > MAX_FILE_BYTES:
                continue
        except OSError:
            continue

        try:
            with open(full_path, "r", encoding="utf-8") as f:
                lines = f.readlines()
        except (OSError, UnicodeDecodeError):
            continue

        matches = []
        for line_number, line in enumerate(lines, start=1):
            if query in line.lower():
                matches.append({"line_number": line_number, "line": line.strip()[:300]})
                if len(matches) >= MAX_MATCHES_PER_FILE:
                    break
        if matches:
            results.append({
                "path": full_path, "name": os.path.basename(full_path),
                "watched_label": label, "matches": matches,
            })
    return results
