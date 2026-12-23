"""Eyes, rung one: pixels, for the places where Windows has no words.

Most windows describe themselves (see uia.py) and that is always the first choice. A game menu, a
3D view, a canvas or a photo of text does not. For those, Windows' own offline text recogniser
reads the window in well under a tenth of a second, and `picture` gives a model that can see an
actual look. Nothing here is saved or sent anywhere by itself.

Only the window's own picture is taken (never the screen as a whole when it can be avoided), so
Baton's drawings on top of it are not mistaken for something to click.
"""
from __future__ import annotations

import asyncio
import ctypes
import io
import logging
import re
import threading
import time
from ctypes import wintypes
from typing import Callable, Optional

from rapidfuzz import fuzz

from . import uia

log = logging.getLogger("baton.eyes")
user32, gdi32 = uia.user32, ctypes.WinDLL("gdi32")
for fn, res, args in (
        (user32.GetWindowDC, wintypes.HDC, (wintypes.HWND,)),
        (user32.ReleaseDC, ctypes.c_int, (wintypes.HWND, wintypes.HDC)),
        (user32.PrintWindow, wintypes.BOOL, (wintypes.HWND, wintypes.HDC, wintypes.UINT)),
        (gdi32.CreateCompatibleDC, wintypes.HDC, (wintypes.HDC,)),
        (gdi32.CreateCompatibleBitmap, wintypes.HBITMAP, (wintypes.HDC, ctypes.c_int, ctypes.c_int)),
        (gdi32.SelectObject, wintypes.HGDIOBJ, (wintypes.HDC, wintypes.HGDIOBJ)),
        (gdi32.DeleteObject, wintypes.BOOL, (wintypes.HGDIOBJ,)),
        (gdi32.DeleteDC, wintypes.BOOL, (wintypes.HDC,)),
        (gdi32.GetDIBits, ctypes.c_int, (wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                                         ctypes.c_void_p, wintypes.UINT))):
    fn.restype, fn.argtypes = res, args


class _BMI(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biX", wintypes.LONG), ("biY", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


own_words: Callable[[], list[str]] = lambda: []     # what Baton itself has on screen; set by the server
last_view: tuple[int, int, float] = (0, 0, 1.0)     # how the last picture maps back to the screen
CAPTION = {"minimize", "maximize", "restore", "close", "system", "minimise", "maximise", "system menu bar", ""}


# ---- taking the picture -------------------------------------------------------------------------

def _window_pixels(hwnd: int):
    """The window as it draws itself, even if something lies on top of it."""
    from PIL import Image
    l, t, r, b = uia.window_rect(hwnd)
    w, h = r - l, b - t
    if w <= 0 or h <= 0 or user32.IsIconic(hwnd):
        return None
    dc = user32.GetWindowDC(hwnd)
    mem = gdi32.CreateCompatibleDC(dc)
    bmp = gdi32.CreateCompatibleBitmap(dc, w, h)
    old = gdi32.SelectObject(mem, bmp)
    try:
        if not user32.PrintWindow(hwnd, mem, 2):
            return None
        info = _BMI(ctypes.sizeof(_BMI), w, -h, 1, 32, 0)
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.SelectObject(mem, old)
        if not gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(info), 0):
            return None
        return Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1)
    finally:
        gdi32.SelectObject(mem, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem)
        user32.ReleaseDC(hwnd, dc)


def _blank(im) -> bool:
    small = im.resize((32, 32)).convert("L")
    lo, hi = small.getextrema()
    return hi - lo < 6


def capture(hwnd: int):
    """(picture, left, top) of one window, or None."""
    l, t, r, b = uia.window_rect(hwnd)
    im = None
    try:
        im = _window_pixels(hwnd)
    except Exception:
        log.debug("PrintWindow failed", exc_info=True)
    if im is None or _blank(im):                # some games hand out black: take that part of the screen
        try:
            from PIL import ImageGrab
            im = ImageGrab.grab(bbox=(l, t, r, b), all_screens=True)
        except Exception:
            log.debug("screen grab failed", exc_info=True)
            return None
    return im, l, t


# ---- reading it -----------------------------------------------------------------------------------

_engine = None
_lock = threading.Lock()


def _ocr_engine():
    global _engine
    if _engine is None:
        from winrt.windows.globalization import Language
        from winrt.windows.media.ocr import OcrEngine
        _engine = (OcrEngine.try_create_from_user_profile_languages()
                   or OcrEngine.try_create_from_language(Language("en-US")))
    return _engine


def read(im) -> list[list[tuple[str, tuple[int, int, int, int]]]]:
    """Every line of text in a picture, as words with their boxes (picture pixels)."""
    import numpy as np
    from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    eng = _ocr_engine()
    if eng is None:
        return []
    scale = 1.0
    top = min(OcrEngine.max_image_dimension, 4000)
    if max(im.size) > top:
        scale = max(im.size) / top
        im = im.resize((round(im.width / scale), round(im.height / scale)))
    rgba = np.asarray(im.convert("RGBA"))[:, :, [2, 1, 0, 3]].copy()
    bmp = SoftwareBitmap(BitmapPixelFormat.BGRA8, im.width, im.height, BitmapAlphaMode.PREMULTIPLIED)
    bmp.copy_from_buffer(rgba.tobytes())

    async def go():
        return await eng.recognize_async(bmp)

    with _lock:
        result = asyncio.run(go())
    lines = []
    for line in result.lines:
        ws = []
        for w in line.words:
            b = w.bounding_rect
            ws.append((w.text, (int(b.x * scale), int(b.y * scale), int((b.x + b.width) * scale),
                                int((b.y + b.height) * scale))))
        if ws:
            lines.append(ws)
    return lines


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", s.lower()).split())


def _union(boxes):
    return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)


def _ours(text: str, mine: list[str]) -> bool:
    n = _norm(text)
    return any(fuzz.ratio(n, m) >= 88 or (len(n) >= 12 and n in m) for m in mine)


def locate(lines, name: str, mine: Optional[list[str]] = None) -> Optional[tuple[str, tuple[int, int, int, int]]]:
    """Where a phrase is written, if it is written in exactly one place."""
    want = _norm(name)
    if len(want) < 2:
        return None
    k = len(want.split())
    hits = []
    for line in lines:
        if mine and _ours(" ".join(w for w, _ in line), mine):
            continue
        best = None
        for size in {k, k + 1, max(1, k - 1)}:
            for i in range(0, len(line) - size + 1):
                part = line[i:i + size]
                text = _norm(" ".join(w for w, _ in part))
                s = 100.0 if text == want else fuzz.ratio(text, want)
                if len(want) < 5 and s < 100:
                    continue
                if s >= 86 and (best is None or s > best[0]):
                    best = (s, " ".join(w for w, _ in part), _union([b for _, b in part]), len(line) - size)
        if best:
            hits.append(best)
    if not hits:
        return None
    hits.sort(key=lambda h: (-h[0], h[3]))
    if len(hits) > 1 and hits[0][0] - hits[1][0] < 4 and hits[0][3] == hits[1][3]:
        return None                         # written twice: guessing would be worse than asking
    return hits[0][1], hits[0][2]


def find_text(snap, name: str) -> Optional[uia.El]:
    """A place to click for words that are visible but belong to no control."""
    try:
        t = time.perf_counter()
        shot = capture(snap.hwnd)
        if shot is None:
            return None
        im, l, top = shot
        hit = locate(read(im), name, [_norm(w) for w in own_words()])
        log.info("read the pixels in %.0f ms: %s", (time.perf_counter() - t) * 1000, "found it" if hit else "not there")
        if hit is None:
            return None
        text, (a, b, c, d) = hit
        return uia.El(ref=0, role="seen", name=text, rect=(a + l, b + top, c + l, d + top))
    except Exception:
        log.exception("could not read the pixels")
        return None


# ---- when a window says too little about itself ---------------------------------------------------

def poor(snap) -> bool:
    if not snap.hwnd or not snap.app:
        return False
    page = snap.page if snap.app.lower() in uia.BROWSERS else None
    els = [snap.by_ref(r) for r in snap._inside(page)] if page is not None else snap.els
    named = [e for e in els if e is not None and not e.offscreen and (e.interactive or e.role == "text")
             and e.name.strip().lower() not in CAPTION]
    return len(named) < 6


def supplement(snap, limit: int = 60) -> str:
    """The words visible in a window that has few or no controls to offer, or nothing."""
    try:
        if not poor(snap):
            return ""
        shot = capture(snap.hwnd)
        if shot is None:
            return ""
        im, l, t = shot
        mine = [_norm(w) for w in own_words()]
        out = []
        for line in read(im):
            text = " ".join(w for w, _ in line)
            if len(_norm(text)) < 2 or _ours(text, mine):
                continue
            a, b, c, d = _union([x for _, x in line])
            out.append(f'  seen "{text[:70]}" at {l + (a + c) // 2},{t + (b + d) // 2}')
            if len(out) >= limit:
                break
        if not out:
            return ""
        return ("words visible in this window's picture (they are not controls; click one by its name, or by "
                '{"x":..,"y":..}):\n' + "\n".join(out))
    except Exception:
        log.exception("could not read the pixels")
        return ""


# ---- a real look, for a model that can see ---------------------------------------------------------

def glance(hwnd: int, longest: int = 760) -> Optional[bytes]:
    """A small picture to judge by. Its pixels are not for pointing at, so the last real picture stays the one that is."""
    shot = capture(hwnd)
    if shot is None:
        return None
    im = shot[0]
    scale = max(1.0, max(im.size) / longest)
    if scale > 1:
        im = im.resize((round(im.width / scale), round(im.height / scale)))
    buf = io.BytesIO()
    im.convert("RGB").save(buf, "JPEG", quality=76)
    return buf.getvalue()


def picture(hwnd: int, longest: int = 1400) -> Optional[tuple[bytes, str]]:
    """(jpeg, note on how its pixels map to the screen)."""
    global last_view
    shot = capture(hwnd)
    if shot is None:
        return None
    im, l, t = shot
    scale = max(1.0, max(im.size) / longest)
    if scale > 1:
        im = im.resize((round(im.width / scale), round(im.height / scale)))
    last_view = (l, t, scale)
    buf = io.BytesIO()
    im.convert("RGB").save(buf, "JPEG", quality=82)
    return buf.getvalue(), (f'picture of "{uia.window_title(hwnd)[:80]}", {im.width}x{im.height}. To click something in '
                            'it, use the target {"px": across, "py": down} in picture pixels.')


def to_screen(px: float, py: float) -> tuple[int, int]:
    l, t, scale = last_view
    return round(l + px * scale), round(t + py * scale)
