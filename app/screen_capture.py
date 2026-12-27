"""
In-memory, Windows-only full-screen capture + PNG encoding -- used ONLY
by app.screen_qa's ask_about_screen tool (see docs/SIRI_ROADMAP.md,
"what's on my screen" Q&A). Deliberately writes the captured image to
NO file at any point: GDI BitBlt captures straight into a DIB section
already in process memory (win32ui's CreateCompatibleBitmap), its raw
pixel bytes are read back via GetBitmapBits() (also in-memory, no disk
I/O), and the PNG bytes this module returns live only in the caller's
local variables -- not written anywhere, not cached at module level.

No PIL/Pillow dependency: PNG encoding below is a small, from-scratch
encoder (stdlib zlib only) producing an uncompressed-filter, zlib-
deflated 24-bit RGB PNG -- the same "write the handful of bytes the
format actually needs, no new dependency" approach already used for
electron/assets/generate-icon.js (pure Node zlib) elsewhere in this
project. Not a general-purpose PNG encoder -- it only needs to
round-trip one in-memory RGB buffer to a byte string a vision model's
multipart/data-URI upload can read, which every mainstream decoder
(including Groq's) supports.
"""

import struct
import zlib


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data)) + chunk_type + data
        + struct.pack(">I", zlib.crc32(chunk_type + data) & 0xFFFFFFFF)
    )


def encode_png(width: int, height: int, rgb_bytes: bytes) -> bytes:
    """
    rgb_bytes must be exactly width*height*3 bytes, row-major, top-down,
    3 bytes (R, G, B) per pixel, no padding. Returns real, valid PNG
    bytes (signature + IHDR + one zlib-compressed IDAT + IEND).
    """
    expected = width * height * 3
    if len(rgb_bytes) != expected:
        raise ValueError(f"rgb_bytes must be exactly {expected} bytes for a {width}x{height} RGB image, got {len(rgb_bytes)}.")

    raw = bytearray()
    stride = width * 3
    for row in range(height):
        raw.append(0)  # filter type 0 (None) for every scanline
        raw.extend(rgb_bytes[row * stride:(row + 1) * stride])

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # bit depth 8, color type 2 = RGB
    idat = zlib.compress(bytes(raw), level=6)

    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def capture_screen_rgb() -> tuple:
    """
    Captures the full virtual screen (all monitors) via GDI BitBlt into
    an in-memory device-independent bitmap. Returns (width, height,
    rgb_bytes) -- rgb_bytes already converted from GDI's native BGR(X)
    row layout to top-down RGB, ready for encode_png(). No file is
    created at any point.
    """
    import win32gui
    import win32ui
    import win32con
    import win32api

    left = win32api.GetSystemMetrics(win32con.SM_XVIRTUALSCREEN)
    top = win32api.GetSystemMetrics(win32con.SM_YVIRTUALSCREEN)
    width = win32api.GetSystemMetrics(win32con.SM_CXVIRTUALSCREEN)
    height = win32api.GetSystemMetrics(win32con.SM_CYVIRTUALSCREEN)

    hdesktop = win32gui.GetDesktopWindow()
    desktop_dc = win32gui.GetWindowDC(hdesktop)
    img_dc = win32ui.CreateDCFromHandle(desktop_dc)
    mem_dc = img_dc.CreateCompatibleDC()

    bitmap = win32ui.CreateBitmap()
    bitmap.CreateCompatibleBitmap(img_dc, width, height)
    mem_dc.SelectObject(bitmap)
    try:
        mem_dc.BitBlt((0, 0), (width, height), img_dc, (left, top), win32con.SRCCOPY)

        # GDI's native bottom-up BGRX (32-bit) buffer, straight from memory.
        # Reshaped/reordered with numpy (already a real, pinned project
        # dependency -- see requirements.txt) rather than a pure-Python
        # per-pixel loop, which is far too slow for a full-screen capture.
        import numpy as np

        bgr_bottom_up = bitmap.GetBitmapBits(True)
        arr = np.frombuffer(bgr_bottom_up, dtype=np.uint8).reshape((height, width, 4))
        arr = arr[:, :, [2, 1, 0]]  # BGRX -> RGB (drop the X/alpha channel)
        arr = np.flipud(arr)  # GDI rows are bottom-up; PNG/encode_png expects top-down
        return width, height, np.ascontiguousarray(arr).tobytes()
    finally:
        win32gui.DeleteObject(bitmap.GetHandle())
        mem_dc.DeleteDC()
        img_dc.DeleteDC()
        win32gui.ReleaseDC(hdesktop, desktop_dc)


def capture_screen_png() -> bytes:
    """Captures the full screen and returns real PNG bytes -- the one function app.screen_qa calls. No disk I/O."""
    width, height, rgb_bytes = capture_screen_rgb()
    return encode_png(width, height, rgb_bytes)
