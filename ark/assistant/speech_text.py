"""
Final spoken-text sanitiser. Whatever the runtime returns (even after its
own voice-style rewrite), this is the last step before TTS:

  - strips markdown (headings, emphasis, bullets, tables, code blocks,
    inline code), links (keeps the link text), bare URLs and citation
    markers like 【Source 1】 or [2];
  - keeps at most MAX_SENTENCES sentences and MAX_WORDS words;
  - when it cut anything, ends with "Details are on screen." -- the full
    answer is always shown in the overlay.

Pure functions, no I/O.
"""

import re
from typing import Tuple

MAX_SENTENCES = 2
MAX_WORDS = 40
DETAILS_ON_SCREEN = "Details are on screen."

_CODE_BLOCK = re.compile(r"```.*?(```|$)", re.DOTALL)
_INLINE_CODE = re.compile(r"`([^`]*)`")
_MD_LINK = re.compile(r"\[([^\]]+)\]\((?:[^)]+)\)")
_URL = re.compile(r"(?:https?://|www\.)[^\s)\]>]+", re.IGNORECASE)
_CITATION = re.compile(r"【[^】]*】|\[\d+(?:,\s*\d+)*\]|\[(?:source|ref)[^\]]*\]", re.IGNORECASE)
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*", re.MULTILINE)
_BULLET = re.compile(r"^\s*(?:[-*+•]|\d{1,2}[.)])\s+", re.MULTILINE)
_TABLE_LINE = re.compile(r"^\s*\|.*$", re.MULTILINE)
_HR = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$", re.MULTILINE)
_EMPHASIS = re.compile(r"(\*\*|__|\*|_|~~)(?=\S)(.+?)(?<=\S)\1")
_BLOCKQUOTE = re.compile(r"^\s*>\s?", re.MULTILINE)
_EMPTY_PARENS = re.compile(r"\(\s*(?:e\.g\.|i\.e\.|see)?[\s,;:.]*\)", re.IGNORECASE)

# Abbreviations that end with a period but don't end a sentence.
_ABBREVIATIONS = ("e.g.", "i.e.", "etc.", "vs.", "mr.", "mrs.", "ms.", "dr.", "st.", "approx.", "a.m.", "p.m.")
_SENTENCE_END = re.compile(r"(?<=[.!?])[\"')\]]*\s+(?=[\"'(\[]?[A-Z0-9])")


def strip_markup(text: str) -> str:
    if not isinstance(text, str):
        return ""
    t = _CODE_BLOCK.sub(" ", text)
    t = _TABLE_LINE.sub(" ", t)
    t = _HR.sub(" ", t)
    t = _MD_LINK.sub(r"\1", t)
    t = _URL.sub("", t)
    t = _CITATION.sub("", t)
    t = _INLINE_CODE.sub(r"\1", t)
    t = _HEADING.sub("", t)
    t = _BLOCKQUOTE.sub("", t)
    # A bullet/numbered line becomes its own sentence.
    t = _BULLET.sub("\n", t)
    for _ in range(2):  # nested emphasis
        t = _EMPHASIS.sub(r"\2", t)
    t = t.replace("*", "").replace("#", "")
    t = _EMPTY_PARENS.sub("", t)
    lines = []
    for line in t.splitlines():
        line = line.strip()
        if not line:
            continue
        if lines:
            if lines[-1].endswith(":"):
                lines[-1] = lines[-1][:-1] + "."  # "listed below:" + new block -> its own sentence
            elif not lines[-1].endswith((".", "!", "?", ";", ",")):
                lines[-1] += "."
        lines.append(line)
    t = " ".join(lines)
    t = re.sub(r"\s+([,.;:!?])", r"\1", t)
    t = re.sub(r"\s{2,}", " ", t).strip()
    return t


def split_sentences(text: str) -> list:
    protected = text
    for i, abbr in enumerate(_ABBREVIATIONS):
        protected = re.sub(re.escape(abbr), f"\x00{i}\x00", protected, flags=re.IGNORECASE)
    parts = [p.strip() for p in _SENTENCE_END.split(protected) if p.strip()]

    def restore(s):
        return re.sub(r"\x00(\d+)\x00", lambda m: _ABBREVIATIONS[int(m.group(1))], s)

    return [restore(p) for p in parts]


def to_speech(text: str, max_sentences: int = MAX_SENTENCES, max_words: int = MAX_WORDS) -> Tuple[str, bool]:
    """Returns (speakable_text, truncated)."""
    clean = strip_markup(text)
    if not clean:
        return "", False
    sentences = split_sentences(clean)
    kept = sentences[:max_sentences]
    truncated = len(sentences) > max_sentences

    words = " ".join(kept).split()
    if len(words) > max_words:
        words = words[:max_words]
        truncated = True
        spoken = " ".join(words).rstrip(",;:-–—")
        if not spoken.endswith((".", "!", "?")):
            spoken += "."
    else:
        spoken = " ".join(kept)
    if truncated:
        spoken = f"{spoken} {DETAILS_ON_SCREEN}"
    return spoken, truncated


_TABLE_SEPARATOR = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


def for_display(text: str) -> str:
    """Lighter clean-up for the overlay: keeps every fact (table rows become
    'a - b' lines, links stay), only drops markdown symbols."""
    if not isinstance(text, str):
        return ""
    lines = []
    for line in _CODE_BLOCK.sub(lambda m: m.group(0).strip("`"), text).splitlines():
        if _TABLE_SEPARATOR.match(line):
            continue
        if line.strip().startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            line = " - ".join(c for c in cells if c)
        line = _HEADING.sub("", line)
        for _ in range(2):
            line = _EMPHASIS.sub(r"\2", line)
        lines.append(line.rstrip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
