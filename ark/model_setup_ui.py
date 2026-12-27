"""
First-run model download window (P2): a small Tk window with a progress
bar while ark.model_download fetches the models, and a plain error dialog
(offline / checksum / other) if it can't finish. Returns the environment
that points ARK at the downloaded models, or None if setup failed.
"""

import logging
import threading
from pathlib import Path
from typing import Dict, Optional

from ark import model_download as md

log = logging.getLogger("ark.models")


def ensure_models(models_root: Path, *, show_ui: bool = True, get=None) -> Optional[Dict[str, str]]:
    files = md.plan(models_root)
    todo = md.missing(files)
    env = md.model_env(models_root)
    if not todo:
        return env
    total_mb = round(sum(f.size for f in todo) / 2 ** 20)
    log.info("first run: downloading %d model files (%d MB) to %s", len(todo), total_mb, models_root)
    if not show_ui:
        md.download_all(files, get=get)
        return env

    import tkinter as tk
    from tkinter import messagebox, ttk

    result: Dict[str, object] = {}
    root = tk.Tk()
    root.title("ARK - first-time setup")
    root.resizable(False, False)
    tk.Label(root, text="Downloading ARK's speech and search models (one time only).",
             padx=16, pady=(12)).pack(anchor="w")
    bar = ttk.Progressbar(root, length=420, mode="determinate", maximum=100)
    bar.pack(padx=16)
    status = tk.Label(root, text=f"0 of {total_mb} MB", padx=16, pady=10, fg="#555")
    status.pack(anchor="w")

    def on_progress(done: int, total: int, label: str) -> None:
        pct = 100.0 * done / total if total else 100.0
        text = f"{done / 2 ** 20:.0f} of {total / 2 ** 20:.0f} MB - {label}"
        root.after(0, lambda: (bar.configure(value=pct), status.configure(text=text)))

    def work() -> None:
        try:
            md.download_all(files, get=get, on_progress=on_progress)
        except md.DownloadError as e:
            result["error"] = e
        except Exception as e:  # never leave the window hanging
            result["error"] = md.DownloadError(f"{type(e).__name__}: {e}")
        root.after(0, root.destroy)

    threading.Thread(target=work, name="ark-model-download", daemon=True).start()
    root.mainloop()

    error = result.get("error")
    if error is None:
        log.info("models ready")
        return env
    log.error("model download failed: %s", error)
    title = "ARK can't download its models" if isinstance(error, md.OfflineError) else "ARK setup didn't finish"
    message = str(error) + ("" if isinstance(error, md.OfflineError) else
                            "\n\nStart ARK again to resume the download where it stopped.")
    try:
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror(title, message)
        r.destroy()
    except Exception:
        pass
    return None
