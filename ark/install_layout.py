"""
Where things live when ARK runs from the installer (P2) vs a dev checkout.

Installed (%LOCALAPPDATA%\\ARK):
    python\\   bundled CPython runtime          app\\   ARK code (this package)
    window\\   Electron runtime + window code   models\\  downloaded on first run
    app\\ark_install.json marks an installed copy.
Dev checkout: no marker; models come from the normal Hugging Face cache.
"""

import json
import os
import sys
from pathlib import Path
from typing import Optional

APP_DIR = Path(__file__).resolve().parent.parent
INSTALL_MARKER = "ark_install.json"


def install_root(app_dir: Path = APP_DIR) -> Optional[Path]:
    return app_dir.parent if (app_dir / INSTALL_MARKER).exists() else None


def install_info(app_dir: Path = APP_DIR) -> dict:
    try:
        return json.loads((app_dir / INSTALL_MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def models_root(app_dir: Path = APP_DIR) -> Optional[Path]:
    override = os.getenv("ARK_MODELS_DIR")
    if override:
        return Path(override)
    root = install_root(app_dir)
    return root / "models" if root else None


def window_exe(app_dir: Path = APP_DIR) -> Optional[Path]:
    """The Electron settings/history window, installed or dev."""
    root = install_root(app_dir)
    if root and (root / "window" / "electron.exe").exists():
        return root / "window" / "electron.exe"
    dev = app_dir / "node_modules" / "electron" / "dist" / "electron.exe"
    return dev if dev.exists() else None


def pythonw(app_dir: Path = APP_DIR) -> str:
    exe = Path(sys.executable)
    candidate = exe.with_name("pythonw.exe")
    return str(candidate if candidate.exists() else exe)
