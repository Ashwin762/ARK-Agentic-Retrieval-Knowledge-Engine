"""
Builds ARK-Setup-<version>.exe (P2; see docs/proposal_packaging.md).

    venv\\Scripts\\python.exe installer\\build_installer.py            full build
    venv\\Scripts\\python.exe installer\\build_installer.py --ci       CI-like: tiny stub payload,
                                                                    proves staging + NSIS script compile
    ... --stage-only                                                 stage, don't compile

Staging (build/stage):
  python\\  the CPython runtime this venv was made from (incl. tkinter), minus
           tests/docs/headers, plus ONLY the installed packages that
           requirements.txt needs (dependency closure, from each package's
           RECORD), minus dev/legacy-only ones, minus model files (downloaded
           on first run) and bytecode caches
  app\\     api, app, ark, config defaults (no personal paths), frontend\\dist,
           ark_start.pyw, ark.ico, ark_install.json
  window\\  Electron runtime from node_modules\\electron\\dist with the window
           code in resources\\app
Then makensis (portable NSIS 3.x: --makensis, ARK_MAKENSIS or PATH)
compiles installer/ark.nsi.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Iterable, List, Optional, Set

REPO = Path(__file__).resolve().parent.parent
BUILD = REPO / "build"
DIST = REPO / "dist"
VERSION = "0.2.0"

# Packages in requirements.txt that the desktop product never imports.
DEV_OR_LEGACY = {"pytest", "pytest-cov", "pytest-timeout", "streamlit"}
APP_DIRS = ("api", "app", "ark")
WINDOW_FILES = ("main.js", "preload.js", "run.js", "staticServer.js", "wakeWordSupervisor.js", "backendLocator.js",
                "assistantPresence.js", "screenshotHarness.js")
PYTHON_EXCLUDE_DIRS = {"Doc", "Tools", "include", "libs", "Scripts", "test", "tests", "idle_test", "__pycache__",
                       "site-packages", "ensurepip", "venv", "turtledemo"}
SITE_EXCLUDE_PATTERNS = [re.compile(p) for p in (
    r"(^|/)__pycache__/", r"\.pyc$",
    r"^openwakeword/resources/models/[^/]+\.(onnx|tflite)$",  # downloaded on first run
)]


def log(msg: str) -> None:
    print(f"[build] {msg}", flush=True)


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


# ── package closure (runs inside the venv interpreter) ────────────────
def requirement_names(requirements: Path) -> List[str]:
    from packaging.requirements import Requirement
    names = []
    for line in requirements.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        req = Requirement(line)
        if req.marker is not None and not req.marker.evaluate():
            continue
        if canonical(req.name) not in DEV_OR_LEGACY:
            names.append(canonical(req.name))
    return names


def package_closure(roots: Iterable[str]) -> Set[str]:
    from importlib import metadata
    from packaging.requirements import Requirement
    by_name = {canonical(d.metadata["Name"]): d for d in metadata.distributions()}
    todo, seen = list(roots), set()
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        dist = by_name.get(name)
        if dist is None:
            raise SystemExit(f"[build] {name} is required but not installed in this venv")
        seen.add(name)
        for raw in dist.requires or []:
            req = Requirement(raw)
            if req.marker is not None and not req.marker.evaluate({"extra": ""}):
                continue
            dep = canonical(req.name)
            if dep in by_name and dep not in seen:
                todo.append(dep)
    return seen


def package_files(names: Set[str], site: Path) -> List[Path]:
    from importlib import metadata
    files = []
    for dist in metadata.distributions():
        if canonical(dist.metadata["Name"]) not in names:
            continue
        for f in dist.files or []:
            rel = Path(str(f))
            full = (site / rel).resolve()
            try:
                inside = full.relative_to(site.resolve())
            except ValueError:
                continue  # scripts etc. outside site-packages
            posix = inside.as_posix()
            if any(p.search(posix) for p in SITE_EXCLUDE_PATTERNS):
                continue
            if full.is_file():
                files.append(inside)
    return files


# ── staging ───────────────────────────────────────────────────────────
def copy_tree(src: Path, dst: Path, skip_dirs: Set[str] = frozenset(), skip_suffixes=(".pyc",)) -> int:
    count = 0
    for root, dirs, names in os.walk(src):
        dirs[:] = [d for d in dirs if d not in skip_dirs and d != "__pycache__"]
        rel = Path(root).relative_to(src)
        for n in names:
            if n.endswith(skip_suffixes):
                continue
            target = dst / rel / n
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(Path(root) / n, target)
            count += 1
    return count


def stage_python(stage: Path) -> None:
    base = Path(sys.base_prefix)
    out = stage / "python"
    log(f"python runtime from {base}")
    n = copy_tree(base, out, skip_dirs=PYTHON_EXCLUDE_DIRS, skip_suffixes=(".pyc", ".pdb"))
    site = Path(next(p for p in sys.path if p.endswith("site-packages")))
    names = package_closure(requirement_names(REPO / "requirements.txt"))
    files = package_files(names, site)
    log(f"{len(names)} packages, {len(files)} files from {site}")
    dst = out / "Lib" / "site-packages"
    for rel in files:
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(site / rel, target)
    (out / "ark-packages.txt").write_text("\n".join(sorted(names)) + "\n", encoding="utf-8")
    log(f"python staged ({n} runtime files)")


def write_default_config(app_out: Path) -> None:
    cfg = app_out / "config"
    cfg.mkdir(parents=True, exist_ok=True)
    for name in ("launchable_apps.json", "known_apps.json", "screen_capture_denylist.json",
                 "browser_allowed_domains.json", "input_target_apps.json"):
        src = REPO / "config" / name
        if src.exists():
            shutil.copy2(src, cfg / name)
    # No personal paths ship: watched folders start empty (the wizard adds them).
    (cfg / "watched_dirs.json").write_text(json.dumps(
        {"watched_directories": [], "watched_audio_directories": []}, indent=2), encoding="utf-8")


def make_icon(target: Path) -> None:
    from PIL import Image
    src = REPO / "electron" / "assets" / "icon.png"
    img = Image.open(src).convert("RGBA")
    img.save(target, sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


def stage_app(stage: Path, version: str) -> None:
    out = stage / "app"
    for d in APP_DIRS:
        copy_tree(REPO / d, out / d)
    if not (REPO / "frontend" / "dist" / "index.html").exists():
        raise SystemExit("[build] frontend/dist missing: run `npm run build` in frontend/ first")
    copy_tree(REPO / "frontend" / "dist", out / "frontend" / "dist")
    if (REPO / "frontend" / "public" / "showcase").is_dir():
        copy_tree(REPO / "frontend" / "public" / "showcase", out / "frontend" / "public" / "showcase")
    write_default_config(out)
    shutil.copy2(REPO / "installer" / "ark_start.pyw", out / "ark_start.pyw")
    make_icon(out / "ark.ico")
    (out / "ark_install.json").write_text(json.dumps(
        {"version": version, "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}), encoding="utf-8")
    log("app staged")


def stage_window(stage: Path) -> None:
    runtime = REPO / "node_modules" / "electron" / "dist"
    if not (runtime / "electron.exe").exists():
        raise SystemExit("[build] node_modules/electron/dist missing: run `npm install` first")
    out = stage / "window"
    copy_tree(runtime, out, skip_suffixes=())
    app = out / "resources" / "app"
    (app / "electron" / "assets").mkdir(parents=True, exist_ok=True)
    for f in WINDOW_FILES:
        if (REPO / "electron" / f).exists():
            shutil.copy2(REPO / "electron" / f, app / "electron" / f)
    copy_tree(REPO / "electron" / "assets", app / "electron" / "assets", skip_suffixes=(".js",))
    copy_tree(REPO / "frontend" / "dist", app / "frontend" / "dist")
    (app / "package.json").write_text(json.dumps(
        {"name": "ark-window", "productName": "ARK", "version": VERSION, "main": "electron/main.js"}, indent=2),
        encoding="utf-8")
    log("window staged")


def precompile(stage: Path) -> None:
    """Bytecode at build time. Without it the first start compiles ~30k
    modules from source while Defender scans the new files: measured 362 s
    just for the core imports from a fresh staged copy."""
    python = stage / "python" / "python.exe"
    started = time.time()
    for target in (stage / "python" / "Lib", stage / "app"):
        subprocess.run([str(python), "-I", "-m", "compileall", "-q", "-j", "0", "-x", r"[\\/]tests?[\\/]",
                        str(target)], capture_output=True, text=True)
    log(f"precompiled bytecode in {time.time() - started:.0f} s")


def stage_ci_stub(stage: Path, version: str) -> None:
    """CI-like: same layout, tiny placeholder payload (no runtimes)."""
    for d in ("python", "window"):
        (stage / d).mkdir(parents=True, exist_ok=True)
        (stage / d / "PLACEHOLDER.txt").write_text("CI build: runtime not included.\n", encoding="utf-8")
    app = stage / "app"
    app.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO / "installer" / "ark_start.pyw", app / "ark_start.pyw")
    write_default_config(app)
    make_icon(app / "ark.ico")
    (app / "ark_install.json").write_text(json.dumps({"version": version, "ci": True}), encoding="utf-8")


def dir_size_kb(path: Path) -> int:
    total = 0
    for root, _dirs, names in os.walk(path):
        for n in names:
            try:
                total += (Path(root) / n).stat().st_size
            except OSError:
                pass
    return total // 1024


def find_makensis(explicit: Optional[str]) -> Optional[str]:
    for candidate in (explicit, os.getenv("ARK_MAKENSIS"), shutil.which("makensis")):
        if candidate and Path(candidate).exists():
            return candidate
    return None


def nsis_defines(stage: Path, outfile: Path, version: str) -> List[str]:
    numeric = ".".join((version.split(".") + ["0", "0", "0"])[:4])
    return [f"/DARK_VERSION={version}", f"/DARK_VERSION_NUMERIC={numeric}", f"/DARK_STAGE={stage}",
            f"/DARK_OUTFILE={outfile}", f"/DARK_SIZE_KB={dir_size_kb(stage)}"]


def compile_installer(makensis: str, stage: Path, outfile: Path, version: str) -> None:
    outfile.parent.mkdir(parents=True, exist_ok=True)
    cmd = [makensis, "/V2", *nsis_defines(stage, outfile, version), str(REPO / "installer" / "ark.nsi")]
    log("makensis " + " ".join(cmd[2:-1]))
    started = time.time()
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(result.stdout[-4000:], result.stderr[-4000:], file=sys.stderr)
        raise SystemExit(f"[build] makensis failed ({result.returncode})")
    log(f"built {outfile} ({outfile.stat().st_size / 2 ** 20:.0f} MB) in {time.time() - started:.0f} s")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ci", action="store_true", help="tiny stub payload; proves staging + NSIS compile")
    ap.add_argument("--stage-only", action="store_true")
    ap.add_argument("--makensis")
    ap.add_argument("--out", default=str(DIST))
    ap.add_argument("--build-dir", default=str(BUILD))
    ap.add_argument("--version", default=VERSION)
    args = ap.parse_args(argv)

    stage = Path(args.build_dir) / ("stage-ci" if args.ci else "stage")
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    if args.ci:
        stage_ci_stub(stage, args.version)
    else:
        stage_python(stage)
        stage_app(stage, args.version)
        stage_window(stage)
        precompile(stage)
    log(f"staged {dir_size_kb(stage) / 1024:.0f} MB in {stage}")
    if args.stage_only:
        return 0
    makensis = find_makensis(args.makensis)
    if makensis is None:
        log("makensis not found (pass --makensis or set ARK_MAKENSIS); staged only")
        return 3
    suffix = "-ci" if args.ci else ""
    compile_installer(makensis, stage, Path(args.out) / f"ARK-Setup-{args.version}{suffix}.exe", args.version)
    return 0


if __name__ == "__main__":
    sys.exit(main())
