"""
One-off: remove entries the test suite wrote into the REAL audit log
(vector_store/activity_log.json) before S2 isolated it, then rebuild the
hash chain.

    venv\\Scripts\\python.exe scripts\\clean_test_activity_log.py            # dry run: shows what it would do
    venv\\Scripts\\python.exe scripts\\clean_test_activity_log.py --apply    # writes a backup, then the cleaned log

Optional: --remove-between START END  (ISO times, e.g. 2026-12-17T19:00 2026-12-17T19:05)
removes everything in that window as well (use it for test runs you know
happened then).

What counts as test-origin (removed):
  * the tool name isn't one of ARK's real tools (test doubles such as
    write_file, fake_click, t0, a_tool, calendar_today stand-ins), or
  * the task ID isn't in the form the agent runtime generates
    (task_<10 digits>_<6 hex>), e.g. "t1", "task_s1", "api_task_1".
Policy events (tool "ark.policy") are always kept.

Limits: an entry a test wrote using a real tool name AND a runtime-style
task ID looks exactly like real use; this script keeps it. --remove-between
is the way to drop those if you know when the test runs were.

Run this only while ARK is not running. It never touches anything but the
audit log file and its backup.
"""

import argparse
import json
import os
import re
import shutil
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
RUNTIME_TASK_ID = re.compile(r"^task_\d{10}_[0-9a-f]{6}$")


def real_tool_names() -> set:
    flags = ("ARK_ALLOW_DESKTOP_INPUT", "ARK_ALLOW_BROWSER", "ARK_ALLOW_CLIPBOARD_READ", "ARK_ALLOW_CLIPBOARD_WRITE",
             "ARK_ALLOW_SCREEN_READ", "ARK_ALLOW_GOOGLE", "ARK_ALLOW_FULL_DISK_ACCESS",
             "ARK_ALLOW_WINDOW_CONTROL", "ARK_ALLOW_SYSTEM_SETTINGS")
    saved = {f: os.environ.get(f) for f in flags}
    os.environ.update({f: "1" for f in flags})  # this process only, just to list every tool
    try:
        from app.tool_registry import ToolRegistry, register_default_tools
        reg = ToolRegistry()
        register_default_tools(reg)
        return set(reg.list_tool_names())
    finally:
        for f, v in saved.items():
            if v is None:
                os.environ.pop(f, None)
            else:
                os.environ[f] = v


def is_test_origin(entry: dict, tools: set) -> str:
    if entry.get("tool_name") == "ark.policy":
        return ""
    if entry.get("tool_name") not in tools:
        return "not a real ARK tool"
    task_id = entry.get("task_id")
    if task_id is not None and not RUNTIME_TASK_ID.match(str(task_id)):
        return "test-style task ID"
    return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", default=str(REPO / "vector_store" / "activity_log.json"))
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--remove-between", nargs=2, metavar=("START", "END"))
    args = ap.parse_args()

    path = Path(args.log)
    if not path.exists():
        print(f"No audit log at {path}.")
        return 0
    entries = json.loads(path.read_text(encoding="utf-8")).get("entries", [])
    tools = real_tool_names()
    window = None
    if args.remove_between:
        window = tuple(datetime.fromisoformat(t).timestamp() for t in args.remove_between)

    keep, removed = [], Counter()
    for e in entries:
        if not isinstance(e, dict):
            removed["not an entry"] += 1
            continue
        why = is_test_origin(e, tools)
        if not why and window and window[0] <= float(e.get("timestamp") or 0) <= window[1]:
            why = "inside --remove-between"
        if why:
            removed[f"{why}: {e.get('tool_name')}"] += 1
        else:
            keep.append(e)

    print(f"{len(entries)} entries; would keep {len(keep)}, remove {len(entries) - len(keep)}")
    for reason, n in removed.most_common(30):
        print(f"  {n:5d}  {reason}")

    # Rebuild the chain over what's kept (older entries without hashes get one).
    from app.activity_log import _entry_hash
    prev = ""
    for e in keep:
        e.pop("hash", None)
        e["prev_hash"] = prev
        e["hash"] = _entry_hash(prev, e)
        prev = e["hash"]

    if not args.apply:
        print("Dry run: nothing written. Add --apply to write (a backup is kept).")
        return 0
    backup = path.with_name(f"activity_log.backup-{time.strftime('%Y%m%d-%H%M%S')}.json")
    shutil.copy2(path, backup)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"entries": keep}, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    print(f"Written. Backup: {backup}")
    from app import activity_log
    activity_log.LOG_PATH = str(path)
    print("Chain check:", activity_log.verify_chain())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
