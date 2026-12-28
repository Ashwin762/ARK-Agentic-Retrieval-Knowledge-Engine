"""
Read-only text extraction for laptop research: PDF (pypdf), DOCX, XLSX and
PPTX (their zip XML, standard library only), TXT, MD and CSV.

Every passage keeps where it came from: "page 4", "sheet Budget, rows 2-9",
"slide 3" or "lines 10-24", so a citation points at the real place.

Runs inside a separate worker process (see ExtractWorker), so one bad file
can be stopped after a time limit without stopping the index, at low CPU
priority. Files are opened read-only and never changed; passwords are never
tried (a protected file is reported as protected and skipped).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
import queue
import subprocess
import time
import zipfile
from typing import Callable, Dict, List, Optional
from xml.etree import ElementTree as ET

MAX_BYTES = {".pdf": 60 * 2**20, ".docx": 40 * 2**20, ".xlsx": 30 * 2**20, ".pptx": 80 * 2**20,
             ".txt": 8 * 2**20, ".md": 8 * 2**20, ".csv": 15 * 2**20}
MAX_PAGES = 400
MAX_CHARS = 2_000_000          # text kept per file
PASSAGE_CHARS = 900
FILE_SECONDS = 25.0            # per-file time limit (enforced by the worker's parent)

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"   # encrypted Office files are OLE, not zip


class Skip(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _clean(text: str) -> str:
    text = text.replace("\x00", " ")
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def split_passages(text: str, limit: int = PASSAGE_CHARS) -> List[str]:
    text = _clean(text)
    if not text:
        return []
    paras = [p.strip() for p in re.split(r"\n\s*\n|\n", text) if p.strip()]
    out, cur = [], ""
    for p in paras:
        while len(p) > limit:
            cut = p.rfind(". ", 0, limit)
            cut = cut + 1 if cut > limit // 3 else limit
            if cur:
                out.append(cur)
                cur = ""
            out.append(p[:cut].strip())
            p = p[cut:].strip()
        if len(cur) + len(p) + 1 > limit and cur:
            out.append(cur)
            cur = p
        else:
            cur = (cur + "\n" + p).strip()
    if cur:
        out.append(cur)
    return out


# ── readers: each returns [(kind, number, label, text)] ────────────────────
def read_pdf(path: str) -> List[tuple]:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    try:
        reader = PdfReader(path, strict=False)
    except PdfReadError:
        raise Skip("unreadable")
    if reader.is_encrypted:
        try:
            if not reader.decrypt(""):
                raise Skip("password")
        except Skip:
            raise
        except Exception:
            raise Skip("password")
    units, total = [], 0
    n = len(reader.pages)
    for i, page in enumerate(reader.pages[:MAX_PAGES]):
        try:
            t = page.extract_text() or ""
        except Exception:
            t = ""
        total += len(t.strip())
        units.append(("page", i + 1, f"page {i + 1}", t))
        if total > MAX_CHARS:
            break
    if n and total < 20 * min(n, MAX_PAGES):
        raise Skip("scanned")
    return units


def _zip(path: str) -> zipfile.ZipFile:
    with open(path, "rb") as f:
        head = f.read(8)
    if head == OLE_MAGIC:
        raise Skip("password")
    try:
        return zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise Skip("unreadable")


def _xml(z: zipfile.ZipFile, name: str):
    info = z.getinfo(name)
    if info.file_size > 50 * 2**20:
        raise Skip("too_large")
    return ET.fromstring(z.read(name))


def read_docx(path: str) -> List[tuple]:
    with _zip(path) as z:
        try:
            root = _xml(z, "word/document.xml")
        except KeyError:
            raise Skip("unreadable")
    units, page, buf = [], 1, []

    def flush():
        if buf:
            units.append(("page", page, f"page {page}", "\n".join(buf)))
            buf.clear()

    body = root.find(W + "body")
    for p in (body.iter(W + "p") if body is not None else []):
        texts = []
        for el in p.iter():
            if el.tag == W + "lastRenderedPageBreak" or (el.tag == W + "br" and el.get(W + "type") == "page"):
                if texts:
                    buf.append("".join(texts))
                    texts = []
                flush()
                page += 1
            elif el.tag == W + "t" and el.text:
                texts.append(el.text)
            elif el.tag == W + "tab":
                texts.append(" ")
        if texts:
            buf.append("".join(texts))
    flush()
    return units


def _col_index(ref: str) -> int:
    letters = re.match(r"[A-Z]+", ref or "A")
    n = 0
    for ch in (letters.group(0) if letters else "A"):
        n = n * 26 + (ord(ch) - 64)
    return n


def read_xlsx(path: str) -> List[tuple]:
    with _zip(path) as z:
        names = set(z.namelist())
        shared = []
        if "xl/sharedStrings.xml" in names:
            for si in _xml(z, "xl/sharedStrings.xml").iter(S + "si"):
                shared.append("".join(t.text or "" for t in si.iter(S + "t")))
        try:
            wb = _xml(z, "xl/workbook.xml")
        except KeyError:
            raise Skip("unreadable")
        rels = {}
        if "xl/_rels/workbook.xml.rels" in names:
            for rel in _xml(z, "xl/_rels/workbook.xml.rels"):
                rels[rel.get("Id")] = rel.get("Target", "")
        units = []
        for idx, sheet in enumerate(wb.iter(S + "sheet")):
            sname = sheet.get("name") or f"Sheet{idx + 1}"
            target = rels.get(sheet.get(R + "id"), f"worksheets/sheet{idx + 1}.xml")
            target = target.lstrip("/")
            target = target if target.startswith("xl/") else "xl/" + target
            if target not in names:
                continue
            rows, first, last = [], None, None
            for row in _xml(z, target).iter(S + "row"):
                rnum = int(row.get("r") or 0)
                cells = []
                for c in row.iter(S + "c"):
                    v = c.find(S + "v")
                    t = c.get("t")
                    if t == "inlineStr":
                        val = "".join(x.text or "" for x in c.iter(S + "t"))
                    elif v is None:
                        continue
                    elif t == "s":
                        try:
                            val = shared[int(v.text)]
                        except (ValueError, IndexError):
                            val = ""
                    else:
                        val = v.text or ""
                    if val.strip():
                        cells.append(val.strip())
                if cells:
                    rows.append(" | ".join(cells))
                    first = rnum if first is None else first
                    last = rnum
                if len(rows) >= 30:
                    units.append(("sheet", idx + 1, f"sheet {sname}, rows {first}-{last}", "\n".join(rows)))
                    rows, first = [], None
            if rows:
                units.append(("sheet", idx + 1, f"sheet {sname}, rows {first}-{last}", "\n".join(rows)))
        return units


def read_pptx(path: str) -> List[tuple]:
    with _zip(path) as z:
        slides = sorted((n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                        key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
        units = []
        for n in slides:
            num = int(re.search(r"(\d+)\.xml$", n).group(1))
            paras = []
            for p in _xml(z, n).iter(A + "p"):
                t = "".join(x.text or "" for x in p.iter(A + "t"))
                if t.strip():
                    paras.append(t)
            units.append(("slide", num, f"slide {num}", "\n".join(paras)))
        return units


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def read_text(path: str) -> List[tuple]:
    with open(path, "rb") as f:
        raw = f.read(MAX_CHARS * 2)
    if b"\x00" in raw[:4096] and raw[:2] not in (b"\xff\xfe", b"\xfe\xff"):
        raise Skip("unreadable")                  # binary pretending to be text
    lines = _decode(raw).splitlines()
    units, start = [], 1
    step = 40
    for i in range(0, len(lines), step):
        chunk = "\n".join(lines[i:i + step])
        a, b = i + 1, min(i + step, len(lines))
        units.append(("lines", a, f"lines {a}-{b}", chunk))
    return units


def _in_use(path: str) -> bool:
    """True when another program holds the file open without sharing it (a
    sharing violation), as opposed to the file being unreadable."""
    if os.name != "nt":
        return False
    try:
        import pywintypes
        import win32file
        h = win32file.CreateFile(path, win32file.GENERIC_READ,
                                 win32file.FILE_SHARE_READ | win32file.FILE_SHARE_WRITE | win32file.FILE_SHARE_DELETE,
                                 None, win32file.OPEN_EXISTING, 0, None)
        h.Close()
        return False
    except Exception as e:
        return getattr(e, "winerror", None) in (32, 33)


READERS = {".pdf": read_pdf, ".docx": read_docx, ".xlsx": read_xlsx, ".pptx": read_pptx,
           ".txt": read_text, ".md": read_text, ".csv": read_text}


def extract(path: str) -> Dict:
    """{"status": "ok", "passages": [{"kind","num","label","text"}], "sha1", "size", "mtime"}
    or {"status": <skip reason>}. Never raises."""
    ext = os.path.splitext(path)[1].lower()
    reader = READERS.get(ext)
    if reader is None:
        return {"status": "type"}
    try:
        st = os.stat(path)
        if st.st_size > MAX_BYTES.get(ext, 20 * 2**20):
            return {"status": "too_large"}
        h = hashlib.sha1()
        with open(path, "rb") as f:            # read-only; also proves it isn't locked
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        units = reader(path)
    except Skip as s:
        return {"status": s.reason}
    except OSError as e:
        return {"status": "locked" if getattr(e, "winerror", None) in (32, 33) or _in_use(path) else "unreadable"}
    except Exception:
        return {"status": "unreadable"}
    passages = []
    for kind, num, label, text in units:
        for i, part in enumerate(split_passages(text)):
            passages.append({"kind": kind, "num": num, "label": label, "text": part})
    if not passages:
        return {"status": "empty", "sha1": h.hexdigest(), "size": st.st_size, "mtime": st.st_mtime}
    return {"status": "ok", "passages": passages, "sha1": h.hexdigest(), "size": st.st_size, "mtime": st.st_mtime}


# ── worker process ────────────────────────────────────────────────────────
def _worker_main() -> None:
    """stdin: one JSON request per line, {"path": ...} or {"embed": [texts]};
    stdout: one JSON reply per line."""
    out = sys.stdout
    embedder = None
    for line in sys.stdin:
        try:
            req = json.loads(line)
        except ValueError:
            continue
        if "path" in req:
            reply = extract(req["path"])
        elif "embed" in req:
            try:
                if embedder is None:
                    from app.onnx_models import get_embedder
                    embedder = get_embedder()
                vecs = embedder.encode(list(req["embed"]))
                import base64
                import numpy as np
                arr = np.asarray(vecs, dtype=np.float16)
                reply = {"status": "ok", "dim": int(arr.shape[1]) if arr.ndim == 2 else 0,
                         "b64": base64.b64encode(arr.tobytes()).decode("ascii")}
            except Exception as e:
                reply = {"status": "error", "error": type(e).__name__}
        else:
            reply = {"status": "error"}
        out.write(json.dumps(reply) + "\n")
        out.flush()


class ExtractWorker:
    """A long-lived extraction process at idle priority. request() waits at
    most `timeout` seconds; on a timeout the process is killed and restarted
    and the file is reported as too slow."""

    def __init__(self, low_priority: bool = True):
        self._proc: Optional[subprocess.Popen] = None
        self._q: "queue.Queue" = queue.Queue()
        self._low = low_priority
        self._lock = threading.Lock()

    def _start(self) -> None:
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if self._low and os.name == "nt":
            flags |= getattr(subprocess, "IDLE_PRIORITY_CLASS", 0x40)
        self._proc = subprocess.Popen([sys.executable, "-m", "app.doc_extract", "--worker"], cwd=repo, env=env,
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      text=True, encoding="utf-8", bufsize=1, creationflags=flags)
        if self._low and os.name != "nt":
            try:
                os.setpriority(os.PRIO_PROCESS, self._proc.pid, 19)
            except Exception:
                pass
        self._q = queue.Queue()
        proc, q = self._proc, self._q

        def pump():
            for line in proc.stdout:
                q.put(line)
            q.put(None)
        threading.Thread(target=pump, daemon=True).start()

    def request(self, payload: Dict, timeout: float = FILE_SECONDS,
                should_stop: Optional[Callable[[], bool]] = None) -> Dict:
        """should_stop (checked every 0.1 s): when it says yes, the worker is
        killed (restarted on the next request) and {"status": "stopped"} returned."""
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self._start()
            try:
                self._proc.stdin.write(json.dumps(payload) + "\n")
                self._proc.stdin.flush()
                end = time.time() + timeout
                while True:
                    try:
                        line = self._q.get(timeout=min(0.1, max(0.0, end - time.time())) if should_stop else timeout)
                        break
                    except queue.Empty:
                        if time.time() >= end or not should_stop:
                            raise
                        if should_stop():
                            self.close()
                            return {"status": "stopped"}
            except queue.Empty:
                self.close()
                return {"status": "too_slow"}
            except (OSError, ValueError):
                self.close()
                return {"status": "unreadable"}
            if line is None:
                self.close()
                return {"status": "unreadable"}
            try:
                return json.loads(line)
            except ValueError:
                return {"status": "unreadable"}

    def extract(self, path: str, timeout: float = FILE_SECONDS,
                should_stop: Optional[Callable[[], bool]] = None) -> Dict:
        return self.request({"path": path}, timeout, should_stop)

    def close(self) -> None:
        p, self._proc = self._proc, None
        if p is not None and p.poll() is None:
            try:
                p.kill()
                p.wait(timeout=5)
            except Exception:
                pass


if __name__ == "__main__" and "--worker" in sys.argv:
    _worker_main()
