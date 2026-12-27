"""
search_watched_folders (M13): find files by name and/or content inside the
human-approved watched folders only (app.file_search, which already walks
config/watched_dirs.json and skips anything app.path_safety hard-denies),
then optionally answer a question from ONE chosen match using the existing
document Q&A pipeline (app.doc_mode.process_document + ask_document).

The file to answer from is chosen among the search results only -- by the
1-based `pick` index, or the top result -- never from a path supplied by
the planner.
"""

from typing import Callable, Optional

MODES = ("name", "content", "both")


def search_watched_folders(query: str, mode: str = "both", question: Optional[str] = None, pick: Optional[int] = None,
                           *, search_names: Optional[Callable] = None, search_contents: Optional[Callable] = None,
                           answer_from_file: Optional[Callable] = None) -> dict:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}, got {mode!r}.")
    if search_names is None or search_contents is None:
        from app.file_search import search_file_contents, search_file_names
        search_names = search_names or search_file_names
        search_contents = search_contents or search_file_contents

    results, seen = [], set()
    if mode in ("name", "both"):
        for r in search_names(query):
            if r["path"] not in seen:
                seen.add(r["path"])
                results.append({"path": r["path"], "name": r["name"], "matched": "name"})
    if mode in ("content", "both"):
        for r in search_contents(query):
            snippet = (r.get("matches") or [{}])[0].get("line", "")
            if r["path"] in seen:
                for existing in results:
                    if existing["path"] == r["path"]:
                        existing.update(matched="name+content", snippet=snippet)
                continue
            seen.add(r["path"])
            results.append({"path": r["path"], "name": r["name"], "matched": "content", "snippet": snippet})

    if not results:
        return {"results": [], "answer": None, "message": f"No files in your watched folders matched \"{query}\"."}

    names = ", ".join(r["name"] for r in results[:5])
    more = f" and {len(results) - 5} more" if len(results) > 5 else ""
    out = {"results": results, "answer": None,
           "message": f"Found {len(results)} file(s) in your watched folders: {names}{more}."}
    if not question:
        return out

    index = 1 if pick is None else int(pick)
    if not 1 <= index <= len(results):
        raise ValueError(f"pick must be between 1 and {len(results)}.")
    chosen = results[index - 1]
    if answer_from_file is None:
        answer_from_file = _answer_from_file
    answer = answer_from_file(chosen["path"], question)
    out.update(chosen_file=chosen["name"], answer=answer.get("answer"), confidence=answer.get("confidence"),
               sources=answer.get("sources", []),
               message=answer.get("answer") or f"I couldn't find an answer in {chosen['name']}.")
    return out


def _answer_from_file(path: str, question: str) -> dict:
    from app.doc_mode import ask_document, process_document

    processed = process_document(path)
    if not processed.get("success"):
        raise ValueError(f"Could not read that file: {processed.get('message', 'unknown error')}")
    return ask_document(question)
