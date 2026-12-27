"""
ark                 start ARK (backend + tray assistant + wake word + hotkey)
ark doctor          run the startup checks and print them
ark assistant       the tray assistant alone, against an already-running backend
ark models          download / verify the first-run models (installed app)
ark stop            stop a running ARK (used by the installer/uninstaller)
"""

import sys


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    command = argv[0] if argv else "start"
    if command in ("start", "run"):
        from ark.launcher import main as launch
        return launch()
    if command == "doctor":
        from ark.doctor import main as doctor
        return doctor(argv[1:])
    if command == "models":
        # Download/verify the first-run models without starting ARK.
        from ark.install_layout import models_root
        from ark.model_setup_ui import ensure_models
        root = models_root()
        if root is None:
            print("Not an installed ARK (set ARK_MODELS_DIR to download models into a folder).")
            return 2
        return 0 if ensure_models(root, show_ui="--console" not in argv) is not None else 4
    if command == "stop":
        # Used by the uninstaller/installer: stop a running ARK (assistant,
        # backend, window) so its files can be removed or replaced.
        from ark.runtime_files import stop_running_ark
        stopped = stop_running_ark()
        print(f"Stopped {len(stopped)} ARK process(es).")
        return 0
    if command == "forget-credentials":
        # Uninstaller, when the user chose to delete their data: remove ARK's
        # entries from Windows Credential Manager (Groq key, Google token).
        from app.credentials import delete_groq_key
        delete_groq_key()
        try:
            from app import google_oauth
            if google_oauth.is_connected():
                google_oauth.disconnect()
        except Exception:
            pass
        print("Removed ARK's saved credentials.")
        return 0
    if command == "assistant":
        from ark.assistant.__main__ import main as assistant
        return assistant()
    if command in ("-h", "--help", "help"):
        print(__doc__.strip())
        return 0
    print(f"Unknown command '{command}'.\n\n{__doc__.strip()}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
