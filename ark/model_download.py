"""
First-run model download for the installed app (P2). Models are not
bundled in the installer; they're fetched once from pinned URLs
(ark/models_manifest.json) and every file is size- and SHA-256-checked.

  - resumes: data goes to "<file>.part"; a retry continues with an HTTP
    Range request from where it stopped (a server that ignores Range simply
    restarts the file);
  - checksum: a mismatching file is deleted and downloaded once more from
    scratch, then the download stops with ChecksumError;
  - offline: no connection at all raises OfflineError with a plain message;
    nothing is left half-installed (partial files stay as .part for resume).

The HTTP layer is injectable (`get`) so tests need no network.
"""

import hashlib
import importlib.util
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

MANIFEST_PATH = Path(__file__).resolve().parent / "models_manifest.json"
CHUNK = 1 << 20
OFFLINE_MESSAGE = ("ARK needs to download its speech and search models once (about {mb} MB), "
                   "but there's no internet connection. Connect to the internet and start ARK again.")


class DownloadError(Exception):
    pass


class OfflineError(DownloadError):
    pass


class ChecksumError(DownloadError):
    pass


@dataclass
class ModelFile:
    group: str
    path: str
    url: str
    size: int
    sha256: str
    dest: Path

    @property
    def part(self) -> Path:
        return self.dest.with_name(self.dest.name + ".part")


def load_manifest(path: Path = MANIFEST_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def openwakeword_resources_dir() -> Optional[Path]:
    spec = importlib.util.find_spec("openwakeword")
    if spec is None or not spec.origin:
        return None
    return Path(spec.origin).parent / "resources" / "models"


def plan(models_root: Path, manifest: Optional[dict] = None,
         wake_dir: Optional[Path] = None) -> List[ModelFile]:
    manifest = manifest or load_manifest()
    files = []
    for f in manifest["files"]:
        group = manifest["groups"][f["group"]]
        if group.get("dest") == "openwakeword_resources":
            base = wake_dir or openwakeword_resources_dir() or (models_root / "openwakeword")
        else:
            base = models_root / f["group"]
        files.append(ModelFile(f["group"], f["path"], f["url"], int(f["size"]), f["sha256"].lower(),
                               base / Path(f["path"])))
    return files


def is_present(f: ModelFile) -> bool:
    """Cheap startup check: right size, and verified once (marker written
    after its checksum matched)."""
    try:
        return f.dest.stat().st_size == f.size and _marker(f).exists()
    except OSError:
        return False


def _marker(f: ModelFile) -> Path:
    return f.dest.with_name(f.dest.name + ".sha256ok")


def missing(files: List[ModelFile]) -> List[ModelFile]:
    return [f for f in files if not is_present(f)]


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def _default_get(url: str, headers: Dict[str, str], timeout: float):
    import requests
    return requests.get(url, headers=headers, stream=True, timeout=timeout, allow_redirects=True)


def _is_connection_error(e: Exception) -> bool:
    try:
        import requests
        if isinstance(e, (requests.ConnectionError, requests.Timeout)):
            return True
    except ImportError:
        pass
    return isinstance(e, (ConnectionError, TimeoutError, OSError)) and not isinstance(e, DownloadError)


def _fetch(f: ModelFile, get, progress: Callable[[int], None], timeout: float) -> None:
    """Downloads into f.part, resuming if it exists. Raises on HTTP errors."""
    f.part.parent.mkdir(parents=True, exist_ok=True)
    have = f.part.stat().st_size if f.part.exists() else 0
    if have > f.size:
        f.part.unlink()
        have = 0
    if have == f.size:
        return
    headers = {"User-Agent": "ARK-model-downloader/1"}
    if have:
        headers["Range"] = f"bytes={have}-"
    resp = get(f.url, headers, timeout)
    try:
        status = getattr(resp, "status_code", 200)
        if status == 416:  # range not satisfiable: start over
            f.part.unlink()
            raise DownloadError(f"server refused to resume {f.path}")
        if status not in (200, 206):
            raise DownloadError(f"{f.path}: HTTP {status}")
        mode = "ab" if (status == 206 and have) else "wb"
        if mode == "wb" and have:
            progress(-have)  # server ignored Range: those bytes are re-downloaded
        with open(f.part, mode) as out:
            for chunk in resp.iter_content(CHUNK):
                if chunk:
                    out.write(chunk)
                    progress(len(chunk))
    finally:
        close = getattr(resp, "close", None)
        if close:
            close()


def download_all(files: List[ModelFile], *, get=None, on_progress: Optional[Callable[[int, int, str], None]] = None,
                 timeout: float = 30.0, attempts: int = 3) -> None:
    """Downloads every missing file. on_progress(done_bytes, total_bytes, label)."""
    get = get or _default_get
    todo = missing(files)
    total = sum(f.size for f in todo)
    done = [sum(f.part.stat().st_size for f in todo if f.part.exists() and f.part.stat().st_size <= f.size)]
    mb = max(1, round(total / 2 ** 20))

    def tick(n: int, label: str) -> None:
        done[0] += n
        if on_progress:
            on_progress(max(0, done[0]), total, label)

    for f in todo:
        checksum_retries = 1
        tries = 0
        while True:
            tries += 1
            try:
                _fetch(f, get, lambda n: tick(n, f.path), timeout)
            except DownloadError:
                if tries >= attempts:
                    raise
                continue
            except Exception as e:
                if _is_connection_error(e):
                    if tries >= attempts:
                        raise OfflineError(OFFLINE_MESSAGE.format(mb=mb)) from e
                    continue  # transient drop: resume from the .part on the next try
                raise
            if f.part.stat().st_size != f.size or sha256_of(f.part) != f.sha256:
                tick(-f.part.stat().st_size, f.path)
                f.part.unlink()
                if checksum_retries > 0:
                    checksum_retries -= 1
                    continue
                raise ChecksumError(f"{f.path} failed its checksum twice; the download may be corrupted "
                                    f"or blocked. Try again later.")
            os.replace(f.part, f.dest)
            _marker(f).write_text(f.sha256, encoding="utf-8")
            break


def model_env(models_root: Path, manifest: Optional[dict] = None) -> Dict[str, str]:
    """Environment that points ARK at the downloaded models and keeps
    Hugging Face libraries offline (no surprise network calls)."""
    manifest = manifest or load_manifest()
    env = {"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}
    for name, group in manifest["groups"].items():
        if group.get("env"):
            env[group["env"]] = str(models_root / name)
    return env
