"""
Windows clipboard read/write -- Phase 2 "daily skills" (see
docs/SIRI_ROADMAP.md). Uses pywin32's win32clipboard (already a pinned
project dependency), text only -- never reads/writes any other
clipboard format (images, files, HTML fragments), which keeps this
module's whole surface to exactly what the two tools claim.

Both read_clipboard() and write_clipboard() are opt-in, structurally
absent unless their own ARK_ALLOW_CLIPBOARD_READ / _WRITE env flag is
set (see app.tool_registry.register_default_tools()) -- the clipboard
routinely holds the single most sensitive thing on the machine at any
given moment, so this follows the same "never even registered" posture
as ARK_ALLOW_DESKTOP_INPUT/ARK_ALLOW_FULL_DISK_ACCESS, not merely a
policy-level deny.
"""

MAX_WRITE_LENGTH = 5000


def read_clipboard() -> str:
    """Returns the clipboard's current text contents, or "" if the clipboard holds no text (e.g. an image)."""
    import win32clipboard

    win32clipboard.OpenClipboard()
    try:
        if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
            return win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT)
        return ""
    finally:
        win32clipboard.CloseClipboard()


def write_clipboard(text: str) -> dict:
    """Replaces the clipboard's contents with `text`. Raises ValueError on invalid/oversized input."""
    import win32clipboard
    import win32con

    if not isinstance(text, str):
        raise ValueError("text must be a string.")
    if len(text) > MAX_WRITE_LENGTH:
        raise ValueError(f"text is too long ({len(text)} chars, max {MAX_WRITE_LENGTH}).")

    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
    finally:
        win32clipboard.CloseClipboard()
    return {"written_length": len(text)}
