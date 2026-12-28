"""
Private folders, files and name patterns for laptop research: read-only.

Private items are never opened, indexed, sent to the model or named on
screen. This module only READS the list (settings.json, key "research");
the only writer is app.app_settings, used by the Settings window alone
(api/settings_api.py), so no tool, model output, file text or voice can
change what is private -- the same split as app.watched_dirs_config.

Matching is done on the resolved real path (junctions and symlinks
resolved, case folded), and a Windows shortcut marked private also makes
its target private. Anything that cannot be resolved counts as private
(fails closed).
"""

from __future__ import annotations

import fnmatch
import json
import os
from pathlib import Path
from typing import Dict, Iterable, List, Optional

KEY = "research"
KINDS = ("folder", "file", "pattern")


def settings_file() -> Path:
    override = os.getenv("ARK_SETTINGS_FILE")
    return Path(override) if override else Path.home() / ".ark" / "settings.json"


def load_research_settings() -> Dict:
    """The saved list. Fails closed: if the settings file is missing or
    unreadable, or the list itself is missing or damaged, "reviewed" is False
    and "problem" says why -- laptop research then refuses until the user
    confirms the folders again; it never searches everything by default."""
    problem = ""
    try:
        data = json.loads(settings_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}                                 # never set up (laptop_index says "confirm again" if an index exists)
    except (OSError, ValueError):
        data, problem = {}, "unreadable"
    if not isinstance(data, dict):
        data, problem = {}, "unreadable"
    raw = data.get(KEY)
    if raw is not None and not isinstance(raw, dict):
        problem = problem or "unreadable"
    raw = raw if isinstance(raw, dict) else {}
    listed = raw.get("private")
    items = [i for i in (listed if isinstance(listed, list) else []) if isinstance(i, dict)
             and i.get("kind") in KINDS and isinstance(i.get("value"), str) and i["value"].strip()]
    if raw.get("reviewed") and not isinstance(listed, list):
        problem = problem or "missing"            # reviewed, but the list itself is gone
    elif isinstance(listed, list) and len(items) != len(listed):
        problem = problem or "unreadable"         # a damaged entry: never silently dropped
    return {"private": items, "reviewed": bool(raw.get("reviewed")) and not problem,
            "reviewed_at": raw.get("reviewed_at") or "", "problem": problem}


def _norm(path: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def _lnk_target(path: str) -> Optional[str]:
    if not path.lower().endswith(".lnk"):
        return None
    try:
        from app import lnk_scan
        info = lnk_scan.read(path)
        target = info.get("target") or info.get("local_base_path") or ""
        return target or None
    except Exception:
        return None


class PrivateSet:
    """The private list, resolved once. is_private() is the single check
    used at indexing and at reading."""

    def __init__(self, items: Iterable[Dict]):
        self.roots: List[str] = []
        self.patterns: List[str] = []
        for item in items:
            value = item["value"].strip()
            if item["kind"] == "pattern":
                self.patterns.append(value.lower())
                continue
            for candidate in filter(None, (value, _lnk_target(value))):
                for form in self._forms(candidate):
                    if form not in self.roots:
                        self.roots.append(form)

    @staticmethod
    def _forms(path: str) -> List[str]:
        out = []
        try:
            out.append(os.path.normcase(os.path.abspath(path)).rstrip("\\/") or path)
            out.append(_norm(path).rstrip("\\/") or path)
        except Exception:
            pass
        return list(dict.fromkeys(out))

    def __len__(self) -> int:
        return len(self.roots) + len(self.patterns)

    def _under(self, p: str) -> bool:
        for r in self.roots:
            if p == r or p.startswith(r + os.sep) or (r.endswith(":") and p.startswith(r)):
                return True
        return False

    def _pattern_hit(self, p: str) -> bool:
        if not self.patterns:
            return False
        parts = [s for s in p.replace("/", "\\").split("\\") if s]
        for part in parts:
            low = part.lower()
            for pat in self.patterns:
                if fnmatch.fnmatchcase(low, pat) or ("*" not in pat and "?" not in pat and pat in low):
                    return True
        return False

    def is_private(self, path: str) -> bool:
        if not self.roots and not self.patterns:
            return False
        try:
            raw = os.path.normcase(os.path.abspath(path))
            real = _norm(path)
        except Exception:
            return True
        for p in (raw, real):
            if self._under(p) or self._pattern_hit(p):
                return True
        target = _lnk_target(path)
        if target and self.is_private(target):
            return True
        return False


def current(extra: Iterable[Dict] = ()) -> PrivateSet:
    """The saved list plus `extra` (e.g. the list an approval was bound to:
    the stricter union always applies)."""
    items = load_research_settings()["private"] + [i for i in extra if isinstance(i, dict)]
    return PrivateSet(items)


SUGGEST_WORDS = ("id", "ids", "passport", "aadhaar", "aadhar", "pan", "license", "licence", "bank",
                 "banking", "statement", "statements", "salary", "payslip", "payslips", "tax", "taxes",
                 "itr", "medical", "health", "hospital", "insurance", "work", "office", "personal",
                 "private", "legal", "finance", "finances", "loan", "loans", "credit", "invoice",
                 "invoices", "family", "kyc", "certificates")


def looks_private(name: str) -> bool:
    """Suggestion only (the user decides): folder names that often hold IDs,
    bank, salary, medical or work papers."""
    import re
    words = [w for w in re.split(r"[^a-z0-9]+", name.lower()) if w]
    return any(w in SUGGEST_WORDS for w in words)
