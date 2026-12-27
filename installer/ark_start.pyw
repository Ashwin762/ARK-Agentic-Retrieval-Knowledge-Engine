"""
Entry point for the installed ARK (Start-menu shortcut, "Start ARK when I
sign in"). Shortcuts and the Run key can't rely on a working directory, so
this puts its own folder (%LOCALAPPDATA%\\ARK\\app) on sys.path and runs
`ark` with the given arguments (none = start ARK).
"""

import os
import sys

APP_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, APP_DIR)
os.chdir(APP_DIR)

from ark.__main__ import main  # noqa: E402

sys.exit(main(sys.argv[1:]))
