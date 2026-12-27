"""Drops 3 sample files into the demo Inbox (2 PDFs, 1 image) to trigger "Sort PDFs" live.

    python scripts/demo_drop.py

Each file is written the way a browser downloads: first as "<name>.part", renamed
when complete (the automation waits for finished files). Names that are already
there get "-2", "-3", ... so you can drop again. All content is fake.

Safety: the only folder it ever writes to is C:\\ARK-shots\\demo\\Inbox (refused if
that is a link or resolves anywhere else). Run scripts/demo_reset.py first.
"""

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import demo_reset  # noqa: E402

SAMPLES = (
    ("invoice-2041.pdf", lambda: demo_reset._pdf([["Invoice 2041", "", "Supplier: Riverside Paper Co.",
                                                    "Amount: 412.50 euros", "Due within 30 days of receipt."]])),
    ("meeting-notes.pdf", lambda: demo_reset._pdf([["Meeting notes", "", "Agenda: quarterly plan",
                                                     "Decision: move the review to Friday."]])),
    ("whiteboard.jpg", lambda: demo_reset._image(7)),
)


def inbox_path(root: str = demo_reset.DEMO_ROOT) -> str:
    root = demo_reset.check_target(root, demo_reset.DEMO_ROOT)      # the demo folder itself, no links
    inbox = os.path.join(root, demo_reset.INBOX)
    if not os.path.isdir(inbox):
        raise demo_reset.DemoPathError(f"{inbox} doesn't exist; run scripts/demo_reset.py first")
    if demo_reset._is_link(inbox) or demo_reset._norm(os.path.realpath(inbox)) != demo_reset._norm(inbox):
        raise demo_reset.DemoPathError(f"refusing {inbox}: it is a link or resolves somewhere else")
    return inbox


def _free_name(folder: str, name: str) -> str:
    stem, ext = os.path.splitext(name)
    candidate, n = name, 2
    while os.path.exists(os.path.join(folder, candidate)) or os.path.exists(os.path.join(folder, candidate + ".part")):
        candidate, n = f"{stem}-{n}{ext}", n + 1
    return candidate


def drop(root: str = demo_reset.DEMO_ROOT, pause: float = 0.3) -> list:
    inbox = inbox_path(root)
    made = []
    for name, make in SAMPLES:
        final = _free_name(inbox, name)
        part = os.path.join(inbox, final + ".part")
        with open(part, "wb") as f:
            f.write(make())
        time.sleep(pause)                  # "still downloading"
        os.replace(part, os.path.join(inbox, final))
        made.append(final)
    return made


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--root", default=demo_reset.DEMO_ROOT, help=argparse.SUPPRESS)  # anything else is refused
    args = ap.parse_args(argv)
    try:
        made = drop(args.root)
    except demo_reset.DemoPathError as e:
        print(f"demo_drop: {e}", file=sys.stderr)
        return 2
    print(f"Dropped into {os.path.join(args.root, demo_reset.INBOX)}: {', '.join(made)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
