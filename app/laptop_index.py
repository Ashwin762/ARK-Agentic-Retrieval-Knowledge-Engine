"""
The laptop research index (SQLite, in ARK's local data folder only).

  Stage 1  names, types, sizes and dates of every allowed document (no file
           is opened);
  Stage 2  contents, Documents / Desktop / Downloads first, through the
           low-priority extraction worker (per-file size and time limits);
  Stage 3  local embeddings in the background (keyword search works first).

Incremental and resumable: only new or changed files are read again, and a
restart carries on where it stopped. Duplicate copies are read once.
Private items (app.private_items) are never stored, and marking something
private removes it at once (remove_private). Nothing is written to logs;
counts only leave this module.

Content indexing starts only after the user has reviewed the folder list
(app.private_items.load_research_settings()["reviewed"]) and only while the
full-disk opt-in (ARK_ALLOW_FULL_DISK_ACCESS) is on.
"""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import threading
import time
from collections import Counter
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from app import private_items, research_index_paths, research_scope

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
  id INTEGER PRIMARY KEY, path TEXT UNIQUE, display_path TEXT, name TEXT, ext TEXT,
  size INTEGER, mtime REAL, folder TEXT, priority INTEGER, status TEXT, reason TEXT,
  sha1 TEXT, dup_of INTEGER, indexed_at REAL, gen INTEGER);
CREATE INDEX IF NOT EXISTS files_status ON files(status, priority, mtime);
CREATE TABLE IF NOT EXISTS passages (
  id INTEGER PRIMARY KEY, file_id INTEGER, kind TEXT, num INTEGER, label TEXT, text TEXT);
CREATE INDEX IF NOT EXISTS passages_file ON passages(file_id);
CREATE VIRTUAL TABLE IF NOT EXISTS passages_fts USING fts5(
  text, content='passages', content_rowid='id', tokenize='porter unicode61');
CREATE TABLE IF NOT EXISTS vectors (passage_id INTEGER PRIMARY KEY, v BLOB);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def full_disk_enabled() -> bool:
    return os.getenv("ARK_ALLOW_FULL_DISK_ACCESS", "").strip().lower() in {"1", "true", "yes"}


def on_battery() -> bool:
    try:
        import psutil
        b = psutil.sensors_battery()
        return bool(b is not None and not b.power_plugged)
    except Exception:
        return False


def _home() -> str:
    return os.path.expanduser("~")


def folder_group(path: str) -> str:
    """The folder shown in the review list: two levels below the home folder
    or below a drive root (names only)."""
    home = os.path.normcase(os.path.abspath(_home()))
    p = os.path.abspath(os.path.dirname(path))
    np_ = os.path.normcase(p)
    if np_ == home or np_.startswith(home + os.sep):
        rel = os.path.relpath(p, _home())
        parts = [] if rel == "." else rel.split(os.sep)
        return os.path.join("~", *parts[:2]) if parts else "~"
    drive, rest = os.path.splitdrive(p)
    parts = [x for x in rest.split(os.sep) if x]
    return drive + os.sep + os.sep.join(parts[:2])


class LaptopIndex:
    def __init__(self, db_path: Optional[str] = None):
        if db_path is None:
            research_index_paths.ensure_private_dir()
            db_path = research_index_paths.db_path()
        self.db_path = db_path
        self._lock = threading.RLock()
        self._db = sqlite3.connect(db_path, check_same_thread=False, timeout=30)
        self._db.executescript(SCHEMA)
        self._db.commit()
        self._vec_cache: Optional[Tuple[int, object, List[int]]] = None

    # ── meta ──────────────────────────────────────────────────────────────
    def meta(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set_meta(self, key: str, value) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, str(value)))
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ── stage 1: names ────────────────────────────────────────────────────
    def scan_names(self, roots: Iterable[str], private, *, first_folders: Iterable[str] = (),
                   stop: Callable[[], bool] = lambda: False, on_dir: Optional[Callable[[str], None]] = None) -> Dict:
        gen = int(self.meta("gen", "0")) + 1
        firsts = [os.path.normcase(os.path.abspath(f)) for f in first_folders]
        skipped = Counter()
        seen = 0
        t0 = time.time()
        rows = []
        for kind, a, b in research_scope.walk(list(roots), private, stop=stop, on_dir=on_dir):
            if kind == "skip":
                skipped[a] += 1
                continue
            path, st = a, b
            key = os.path.normcase(os.path.abspath(path))
            prio = 0 if any(key.startswith(f + os.sep) for f in firsts) else 1
            rows.append((key, path, os.path.basename(path), os.path.splitext(path)[1].lower(),
                         int(st.st_size), float(st.st_mtime), folder_group(path), prio, gen))
            seen += 1
            if len(rows) >= 500:
                self._upsert(rows)
                rows = []
        if stop():
            if rows:
                self._upsert(rows)
            return {"stopped": True}
        self._upsert(rows)
        with self._lock:
            gone = [r[0] for r in self._db.execute("SELECT id FROM files WHERE gen<>?", (gen,))]
            self._delete_ids(gone)
            self._db.commit()
        self.set_meta("gen", gen)
        self.set_meta("scan_skipped", ",".join(f"{k}:{v}" for k, v in skipped.items()))
        self.set_meta("scan_at", time.time())
        self.set_meta("scan_seconds", round(time.time() - t0, 1))
        return {"documents": seen, "skipped": dict(skipped), "removed": len(gone)}

    def _upsert(self, rows) -> None:
        if not rows:
            return
        with self._lock:
            for key, path, name, ext, size, mtime, folder, prio, gen in rows:
                old = self._db.execute("SELECT id, size, mtime FROM files WHERE path=?", (key,)).fetchone()
                if old is None:
                    self._db.execute(
                        "INSERT INTO files(path, display_path, name, ext, size, mtime, folder, priority, status, gen)"
                        " VALUES(?,?,?,?,?,?,?,?, 'pending', ?)", (key, path, name, ext, size, mtime, folder, prio, gen))
                elif old[1] != size or abs((old[2] or 0) - mtime) > 1e-3:
                    self._delete_passages([old[0]])
                    self._db.execute("UPDATE files SET size=?, mtime=?, status='pending', reason=NULL, sha1=NULL,"
                                     " dup_of=NULL, gen=?, display_path=?, priority=? WHERE id=?",
                                     (size, mtime, gen, path, prio, old[0]))
                else:
                    self._db.execute("UPDATE files SET gen=?, priority=? WHERE id=?", (gen, prio, old[0]))
            self._db.commit()

    def _delete_passages(self, file_ids: List[int]) -> None:
        for fid in file_ids:
            ids = [r[0] for r in self._db.execute("SELECT id FROM passages WHERE file_id=?", (fid,))]
            for pid in ids:
                row = self._db.execute("SELECT text FROM passages WHERE id=?", (pid,)).fetchone()
                if row:
                    self._db.execute("INSERT INTO passages_fts(passages_fts, rowid, text) VALUES('delete', ?, ?)",
                                     (pid, row[0]))
            self._db.execute("DELETE FROM passages WHERE file_id=?", (fid,))
            if ids:
                self._db.execute(f"DELETE FROM vectors WHERE passage_id IN ({','.join('?' * len(ids))})", ids)
        self._vec_cache = None

    def _delete_ids(self, file_ids: List[int]) -> None:
        if not file_ids:
            return
        self._delete_passages(file_ids)
        for fid in file_ids:
            self._db.execute("UPDATE files SET dup_of=NULL, status='pending' WHERE dup_of=?", (fid,))
            self._db.execute("DELETE FROM files WHERE id=?", (fid,))

    # ── private items ─────────────────────────────────────────────────────
    def remove_private(self, private) -> int:
        """Removes everything now private, at once (names, passages, vectors)."""
        with self._lock:
            rows = self._db.execute("SELECT id, display_path FROM files").fetchall()
            ids = [fid for fid, p in rows if private.is_private(p)]
            self._delete_ids(ids)
            self._db.commit()
        return len(ids)

    # ── stage 2: contents ─────────────────────────────────────────────────
    def next_pending(self, limit: int = 20) -> List[Tuple[int, str]]:
        with self._lock:
            return self._db.execute(
                "SELECT id, display_path FROM files WHERE status='pending' ORDER BY priority, mtime DESC LIMIT ?",
                (limit,)).fetchall()

    def store_extraction(self, file_id: int, result: Dict) -> None:
        status = result.get("status")
        with self._lock:
            if status != "ok":
                self._db.execute("UPDATE files SET status='skipped', reason=?, sha1=?, indexed_at=? WHERE id=?",
                                 (status, result.get("sha1"), time.time(), file_id))
                self._db.commit()
                return
            sha1 = result.get("sha1")
            dup = self._db.execute("SELECT id FROM files WHERE sha1=? AND status='indexed' AND id<>? LIMIT 1",
                                   (sha1, file_id)).fetchone()
            if dup:
                self._db.execute("UPDATE files SET status='skipped', reason='duplicate', sha1=?, dup_of=?,"
                                 " indexed_at=? WHERE id=?", (sha1, dup[0], time.time(), file_id))
                self._db.commit()
                return
            self._delete_passages([file_id])
            for p in result.get("passages", []):
                cur = self._db.execute("INSERT INTO passages(file_id, kind, num, label, text) VALUES(?,?,?,?,?)",
                                       (file_id, p["kind"], int(p["num"]), p["label"], p["text"]))
                self._db.execute("INSERT INTO passages_fts(rowid, text) VALUES(?, ?)", (cur.lastrowid, p["text"]))
            self._db.execute("UPDATE files SET status='indexed', reason=NULL, sha1=?, indexed_at=? WHERE id=?",
                             (sha1, time.time(), file_id))
            self._db.commit()

    # ── stage 3: embeddings ───────────────────────────────────────────────
    def passages_without_vectors(self, limit: int = 64) -> List[Tuple[int, str]]:
        with self._lock:
            return self._db.execute(
                "SELECT p.id, p.text FROM passages p LEFT JOIN vectors v ON v.passage_id=p.id"
                " WHERE v.passage_id IS NULL LIMIT ?", (limit,)).fetchall()

    def store_vectors(self, ids: List[int], blob: bytes, dim: int) -> None:
        width = dim * 2
        with self._lock:
            for i, pid in enumerate(ids):
                self._db.execute("INSERT OR REPLACE INTO vectors(passage_id, v) VALUES(?, ?)",
                                 (pid, blob[i * width:(i + 1) * width]))
            self._db.commit()
            self._vec_cache = None

    # ── coverage ──────────────────────────────────────────────────────────
    def coverage(self) -> Dict:
        with self._lock:
            counts = dict(self._db.execute("SELECT status, COUNT(*) FROM files GROUP BY status").fetchall())
            reasons = dict(self._db.execute(
                "SELECT reason, COUNT(*) FROM files WHERE status='skipped' GROUP BY reason").fetchall())
            passages = self._db.execute("SELECT COUNT(*) FROM passages").fetchone()[0]
            vectors = self._db.execute("SELECT COUNT(*) FROM vectors").fetchone()[0]
            folders = self._db.execute("SELECT COUNT(DISTINCT folder) FROM files").fetchone()[0]
        scan_skips = {}
        for part in filter(None, self.meta("scan_skipped").split(",")):
            k, _, v = part.partition(":")
            if k and k != "private":
                scan_skips[k] = int(v or 0)
        for k, v in scan_skips.items():
            reasons[k] = reasons.get(k, 0) + v
        indexed = counts.get("indexed", 0)
        pending = counts.get("pending", 0)
        skipped = sum(reasons.values())
        total = indexed + pending + skipped
        try:
            size = sum(os.path.getsize(os.path.join(os.path.dirname(self.db_path), f))
                       for f in os.listdir(os.path.dirname(self.db_path)))
        except OSError:
            size = 0
        return {"documents": total, "searched": indexed, "not_read_yet": pending, "skipped": skipped,
                "skip_reasons": {research_scope.REASONS.get(k, k): v for k, v in sorted(reasons.items())},
                "passages": passages, "embedded": vectors, "folders": folders, "index_bytes": size,
                "scan_seconds": float(self.meta("scan_seconds", "0") or 0)}

    def coverage_line(self) -> str:
        c = self.coverage()
        line = f"Searched {c['searched']:,} of {c['documents']:,} documents; {c['skipped']:,} skipped"
        if c["not_read_yet"]:
            line += f", {c['not_read_yet']:,} not read yet"
        if c["skip_reasons"]:
            line += " (" + ", ".join(f"{v:,} {k}" for k, v in c["skip_reasons"].items()) + ")"
        return line

    # ── search ────────────────────────────────────────────────────────────
    @staticmethod
    def fts_query(terms: Iterable[str]) -> str:
        clean = []
        for t in terms:
            t = re.sub(r"[^\w]", "", t.lower())
            if len(t) >= 2 and t not in clean:
                clean.append(t)
        return " OR ".join(f'"{t}"' for t in clean[:16])

    def keyword_search(self, terms: List[str], limit: int = 80) -> List[Dict]:
        q = self.fts_query(terms)
        if not q:
            return []
        with self._lock:
            rows = self._db.execute(
                "SELECT p.id, p.file_id, p.label, p.text, bm25(passages_fts) AS s FROM passages_fts"
                " JOIN passages p ON p.id = passages_fts.rowid WHERE passages_fts MATCH ? ORDER BY s LIMIT ?",
                (q, limit)).fetchall()
        return [{"passage_id": r[0], "file_id": r[1], "label": r[2], "text": r[3], "score": -r[4]} for r in rows]

    def term_weights(self, terms: List[str]) -> Dict[str, float]:
        """How rare each word is in the index (inverse document frequency)."""
        import math
        with self._lock:
            n = self._db.execute("SELECT COUNT(*) FROM passages").fetchone()[0] or 1
            out = {}
            for t in terms:
                q = self.fts_query([t])
                df = self._db.execute("SELECT COUNT(*) FROM passages_fts WHERE passages_fts MATCH ?",
                                      (q,)).fetchone()[0] if q else 0
                out[t] = math.log(1 + n / (1 + df))
        return out

    def name_search(self, terms: List[str], limit: int = 30) -> List[Dict]:
        out = []
        with self._lock:
            for t in terms[:8]:
                if len(t) < 3:
                    continue
                for fid, name in self._db.execute("SELECT id, name FROM files WHERE name LIKE ? LIMIT ?",
                                                  (f"%{t}%", limit)):
                    out.append({"file_id": fid, "name": name})
        return out

    def vector_search(self, query_vec, limit: int = 80) -> List[Dict]:
        import numpy as np
        with self._lock:
            n = self._db.execute("SELECT COUNT(*) FROM vectors").fetchone()[0]
            if not n:
                return []
            if self._vec_cache is None or self._vec_cache[0] != n:
                ids, blobs = [], []
                for pid, v in self._db.execute("SELECT passage_id, v FROM vectors"):
                    ids.append(pid)
                    blobs.append(v)
                mat = np.frombuffer(b"".join(blobs), dtype=np.float16).reshape(len(ids), -1).astype(np.float32)
                self._vec_cache = (n, mat, ids)
            _, mat, ids = self._vec_cache
        q = np.asarray(query_vec, dtype=np.float32).reshape(-1)
        if mat.shape[1] != q.shape[0]:
            return []
        sims = mat @ q
        top = np.argsort(-sims)[:limit]
        hits = [(ids[i], float(sims[i])) for i in top]
        with self._lock:
            out = []
            for pid, s in hits:
                row = self._db.execute("SELECT file_id, label, text FROM passages WHERE id=?", (pid,)).fetchone()
                if row:
                    out.append({"passage_id": pid, "file_id": row[0], "label": row[1], "text": row[2], "score": s})
        return out

    def file(self, file_id: int) -> Optional[Dict]:
        with self._lock:
            r = self._db.execute("SELECT id, display_path, name, ext, size, mtime, folder, status, sha1"
                                 " FROM files WHERE id=?", (file_id,)).fetchone()
        if not r:
            return None
        return {"id": r[0], "path": r[1], "name": r[2], "ext": r[3], "size": r[4], "mtime": r[5],
                "folder": r[6], "status": r[7], "sha1": r[8]}

    def folders_searched(self, limit: int = 8) -> List[Tuple[str, int]]:
        with self._lock:
            return self._db.execute("SELECT folder, COUNT(*) c FROM files WHERE status='indexed'"
                                    " GROUP BY folder ORDER BY c DESC LIMIT ?", (limit,)).fetchall()

    def drop_file(self, file_id: int) -> None:
        with self._lock:
            self._delete_ids([file_id])
            self._db.commit()


# ── review list (before the first content index; names only) ─────────────
def review_folders(roots: Optional[List[str]] = None, private=None,
                   stop: Callable[[], bool] = lambda: False) -> Dict:
    """Folders with document counts and suggested private ones. Walks names
    only; no file is opened and nothing is stored."""
    roots = roots or research_scope.fixed_drive_roots()
    private = private or private_items.current()
    counts: Counter = Counter()
    deep: Counter = Counter()          # deeper folders whose own name looks private
    deep_path: Dict[str, str] = {}
    skipped: Counter = Counter()
    t0 = time.time()
    for kind, a, b in research_scope.walk(roots, private, stop=stop):
        if kind == "doc":
            group = folder_group(a)
            counts[group] += 1
            if private_items.looks_private(group):
                continue                  # the whole group is suggested already
            gpath = os.path.normcase(resolve_group(group))
            d, top = os.path.dirname(a), None
            while os.path.normcase(d).startswith(gpath + os.sep):
                if private_items.looks_private(os.path.basename(d)):
                    top = d               # the highest such folder: marking it covers all below
                d = os.path.dirname(d)
            if top:
                key = group + top[len(gpath):]
                deep[key] += 1
                deep_path[key] = top
        else:
            skipped[a] += 1
    folders = [{"folder": f, "path": resolve_group(f), "documents": n,
                "suggest_private": private_items.looks_private(f)} for f, n in counts.most_common()]
    folders += [{"folder": f, "path": deep_path[f], "documents": n, "suggest_private": True}
                for f, n in deep.most_common(60)]
    return {"folders": folders, "documents": sum(counts.values()),
            "skipped": {research_scope.REASONS.get(k, k): v for k, v in skipped.items() if k != "private"},
            "seconds": round(time.time() - t0, 1)}


def resolve_group(group: str) -> str:
    """A review-list folder back to a real path (for marking it private)."""
    if group == "~" or group.startswith("~" + os.sep):
        return os.path.join(_home(), group[2:]) if len(group) > 1 else _home()
    return group


# ── the background service ────────────────────────────────────────────────
class IndexService:
    """Runs stages 1-3 in one background thread. Pauses on battery, while
    any ARK task runs (busy()), or when the user pauses it."""

    RESCAN_SECONDS = 30 * 60

    def __init__(self, busy: Callable[[], bool] = lambda: False, roots: Optional[List[str]] = None):
        self.busy = busy
        self.roots = roots
        self.user_paused = False
        self.state = "idle"
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._index: Optional[LaptopIndex] = None
        self._worker = None
        self._lock = threading.Lock()

    def index(self) -> LaptopIndex:
        with self._lock:
            if self._index is None:
                self._index = LaptopIndex()
            return self._index

    def allowed(self) -> Tuple[bool, str]:
        if not full_disk_enabled():
            return False, "Laptop research is off (full-disk access is not switched on)."
        rs = private_items.load_research_settings()
        if not rs["reviewed"]:
            if rs.get("problem") or os.path.isfile(research_index_paths.db_path()):
                return False, ("Your private folder list is missing or unreadable, so ARK won't search this "
                               "laptop. Open Settings > Research and confirm your folders again.")
            return False, "Waiting for you to review the folder list in Settings."
        return True, ""

    def pause_reason(self) -> str:
        if self.user_paused:
            return "paused by you"
        if on_battery():
            return "paused on battery"
        try:
            if self.busy():
                return "paused while ARK works on a task"
        except Exception:
            return "paused while ARK works on a task"
        return ""

    def start(self) -> bool:
        ok, _ = self.allowed()
        if not ok:
            return False
        if self._thread and self._thread.is_alive():
            return True
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="ark-laptop-index", daemon=True)
        self._thread.start()
        return True

    def stop(self, wait: float = 10.0) -> None:
        self._stop.set()
        t = self._thread
        if t and t.is_alive():
            t.join(wait)
        if self._worker is not None:
            self._worker.close()
            self._worker = None

    def delete_index(self) -> bool:
        self.stop()
        with self._lock:
            if self._index is not None:
                self._index.close()
                self._index = None
        d = research_index_paths.index_dir()
        if os.path.isdir(d):
            shutil.rmtree(d, ignore_errors=True)
        self.state = "deleted"
        return not os.path.exists(d)

    def status(self) -> Dict:
        ok, why = self.allowed()
        out = {"allowed": ok, "why": why, "state": self.state, "pause": self.pause_reason() if ok else ""}
        if os.path.isfile(research_index_paths.db_path()):
            out["coverage"] = self.index().coverage()
        return out

    def _wait(self) -> bool:
        """Sleeps while paused; False when stopping."""
        while not self._stop.is_set():
            why = self.pause_reason()
            if not why:
                return True
            self.state = why
            self._stop.wait(2.0)
        return False

    def _run(self) -> None:
        from app.doc_extract import ExtractWorker
        idx = self.index()
        self._worker = ExtractWorker(low_priority=True)
        last_scan = float(idx.meta("scan_at", "0") or 0)
        try:
            while not self._stop.is_set():
                if not self._wait():
                    break
                ok, why = self.allowed()          # re-checked every round: a lost list stops indexing
                if not ok:
                    self.state = why
                    break
                private = private_items.current()
                if time.time() - last_scan > self.RESCAN_SECONDS:
                    self.state = "reading names"
                    res = idx.scan_names(self.roots or research_scope.fixed_drive_roots(), private,
                                         first_folders=research_scope.user_first_folders(),
                                         stop=lambda: self._stop.is_set() or bool(self.pause_reason()))
                    if res.get("stopped"):
                        continue
                    last_scan = time.time()
                    idx.remove_private(private)
                pending = idx.next_pending(10)
                if pending:
                    self.state = "reading contents"
                    for fid, path in pending:
                        if self._stop.is_set() or self.pause_reason():
                            break
                        ok, reason = research_scope.allowed_to_read(path, private)
                        if not ok:
                            if reason in ("private", "missing"):
                                idx.drop_file(fid)
                            else:
                                idx.store_extraction(fid, {"status": reason})
                            continue
                        idx.store_extraction(fid, self._worker.extract(path))
                        self._stop.wait(0.02)
                    continue
                todo = idx.passages_without_vectors(64)
                if todo:
                    self.state = "embedding"
                    reply = self._worker.request({"embed": [t for _, t in todo]}, timeout=120)
                    if reply.get("status") == "ok":
                        import base64
                        idx.store_vectors([i for i, _ in todo], base64.b64decode(reply["b64"]), reply["dim"])
                    else:
                        self.state = "embeddings unavailable"
                        self._stop.wait(60)
                    self._stop.wait(0.05)
                    continue
                self.state = "up to date"
                self._stop.wait(5.0)
        finally:
            if self._worker is not None:
                self._worker.close()
                self._worker = None


_SERVICE: Optional[IndexService] = None
_SERVICE_LOCK = threading.Lock()


def service(busy: Optional[Callable[[], bool]] = None) -> IndexService:
    global _SERVICE
    with _SERVICE_LOCK:
        if _SERVICE is None:
            _SERVICE = IndexService(busy=busy or (lambda: False))
        elif busy is not None:
            _SERVICE.busy = busy
        return _SERVICE
