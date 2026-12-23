"""Hands: the real cursor and keyboard, plus the watcher that knows when the human touches the mouse.

Everything here is tiny on purpose. Each SendInput call carries one event, so a physical
movement can always land between two of ours, and cancellation lives below every model.
"""
from __future__ import annotations

import ctypes
import math
import threading
import time
from ctypes import wintypes
from typing import Callable, Optional

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

ULONG_PTR = ctypes.c_size_t
LRESULT = ctypes.c_ssize_t
OURS = 0xBA70  # dwExtraInfo tag on every event we inject

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x1000
MOUSEEVENTF_VIRTUALDESK, MOUSEEVENTF_ABSOLUTE = 0x4000, 0x8000
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x0001, 0x0002, 0x0004
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD)
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = (wintypes.HHOOK,)
user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
user32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
kernel32.GetModuleHandleW.restype = wintypes.HMODULE


def set_dpi_aware() -> None:
    """Per-monitor DPI awareness, so our pixels are the same pixels UI Automation reports."""
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


def cursor_pos() -> tuple[int, int]:
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def _send(inp: INPUT) -> None:
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _mouse(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> None:
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, OURS)
    _send(inp)


def move_to(x: int, y: int) -> None:
    vx, vy = user32.GetSystemMetrics(SM_XVIRTUALSCREEN), user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw, vh = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN), user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    nx = int(round((x - vx) * 65535 / max(1, vw - 1)))
    ny = int(round((y - vy) * 65535 / max(1, vh - 1)))
    _mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)


def glide(x: int, y: int, abort: Callable[[], bool], speed: float = 1.0) -> bool:
    """Move the real cursor to (x, y) along an eased path. Returns False if aborted on the way."""
    sx, sy = cursor_pos()
    dist = math.hypot(x - sx, y - sy)
    if dist < 2:
        return not abort()
    duration = min(0.38, 0.11 + dist / 6500.0) / max(0.2, speed)
    steps = max(6, int(duration / 0.008))
    start = time.perf_counter()
    for i in range(1, steps + 1):
        if abort():
            return False
        t = i / steps
        e = 1 - (1 - t) ** 3  # ease-out: quick start, soft landing
        move_to(int(sx + (x - sx) * e), int(sy + (y - sy) * e))
        wait = start + duration * t - time.perf_counter()
        if wait > 0:
            time.sleep(wait)
    move_to(x, y)
    return not abort()


_BUTTONS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}


def mouse_down(button: str = "left") -> None:
    _mouse(_BUTTONS[button][0])


def mouse_up(button: str = "left") -> None:
    _mouse(_BUTTONS[button][1])


def stroke(points: list[tuple[int, int]], abort: Callable[[], bool], pace: float = 0.004) -> bool:
    """One press of the pen, along the points. A single point is a dot. The pen always comes up again;
    False if it was cut short."""
    move_to(*points[0])
    time.sleep(pace)
    mouse_down()
    try:
        time.sleep(pace)
        x, y = points[0]
        for nx, ny in points[1:]:
            n = max(1, round(math.hypot(nx - x, ny - y) / 24))     # long lines in short hops, so the app sees a line
            for i in range(1, n + 1):
                if abort():
                    return False
                move_to(round(x + (nx - x) * i / n), round(y + (ny - y) * i / n))
                time.sleep(pace)
            x, y = nx, ny
    finally:
        mouse_up()
    time.sleep(pace)
    return not abort()


def click(button: str = "left", count: int = 1) -> None:
    for i in range(count):
        mouse_down(button)
        time.sleep(0.02)
        mouse_up(button)
        if i + 1 < count:
            time.sleep(0.06)


def creep(units: int) -> None:
    """A sliver of a wheel click (120 units), for smooth reading-speed scrolling."""
    _mouse(MOUSEEVENTF_WHEEL, data=units)


def wheel(notches: float, horizontal: bool = False) -> None:
    """Positive scrolls up (or right); one notch is one wheel click."""
    _mouse(MOUSEEVENTF_HWHEEL if horizontal else MOUSEEVENTF_WHEEL, data=int(notches * 120))


# ---- keyboard ----------------------------------------------------------------------------

VK = {
    "ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "windows": 0x5B, "cmd": 0x5B,
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "apps": 0x5D, "menu": 0x5D, "capslock": 0x14,
    "plus": 0xBB, "minus": 0xBD, "comma": 0xBC, "period": 0xBE, "slash": 0xBF,
    "volumeup": 0xAF, "volumedown": 0xAE, "mute": 0xAD, "playpause": 0xB3, "nexttrack": 0xB0, "prevtrack": 0xB1,
}
VK.update({f"f{i}": 0x6F + i for i in range(1, 25)})
_EXTENDED = {0x2E, 0x2D, 0x24, 0x23, 0x21, 0x22, 0x25, 0x26, 0x27, 0x28, 0x5B, 0x5D, 0x2C}
_MODIFIERS = {0x11, 0x10, 0x12, 0x5B}


def _key(vk: int = 0, scan: int = 0, flags: int = 0) -> None:
    inp = INPUT(type=INPUT_KEYBOARD)
    if vk in _EXTENDED:
        flags |= KEYEVENTF_EXTENDEDKEY
    inp.ki = KEYBDINPUT(vk, scan, flags, 0, OURS)
    _send(inp)


def parse_combo(combo: str) -> list[int]:
    """'ctrl+shift+s' -> virtual key codes. Raises ValueError on a name we don't know."""
    out = []
    for raw in combo.replace(" ", "").lower().split("+"):
        if not raw:
            continue
        if raw in VK:
            out.append(VK[raw])
        elif len(raw) == 1:
            code = user32.VkKeyScanW(ord(raw)) & 0xFF
            if code == 0xFF:
                raise ValueError(f"no key for {raw!r}")
            out.append(code)
        else:
            raise ValueError(f"unknown key {raw!r}")
    if not out:
        raise ValueError("empty key combination")
    return out


def press(combo: str) -> None:
    codes = parse_combo(combo)
    for vk in codes:
        _key(vk)
        time.sleep(0.012)
    for vk in reversed(codes):
        _key(vk, flags=KEYEVENTF_KEYUP)
        time.sleep(0.008)


def release_modifiers() -> None:
    """Safety net: make sure nothing we pressed is left held down."""
    for vk in _MODIFIERS:
        if user32.GetAsyncKeyState(vk) & 0x8000:
            _key(vk, flags=KEYEVENTF_KEYUP)


def type_text(text: str, abort: Callable[[], bool], per_char: float = 0.004) -> bool:
    """Type text as Unicode, so the keyboard layout doesn't matter. False if aborted part-way."""
    for ch in text.replace("\r\n", "\n"):
        if abort():
            return False
        if ch == "\n":
            _key(0x0D)
            _key(0x0D, flags=KEYEVENTF_KEYUP)
        elif ch == "\t":
            _key(0x09)
            _key(0x09, flags=KEYEVENTF_KEYUP)
        else:
            data = ch.encode("utf-16-le")
            for i in range(0, len(data), 2):  # surrogate pairs go as two events
                unit = int.from_bytes(data[i:i + 2], "little")
                _key(0, unit, KEYEVENTF_UNICODE)
                _key(0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)
        time.sleep(per_char)
    return True


# ---- the human's hand ----------------------------------------------------------------------

WH_MOUSE_LL = 14
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_RBUTTONDOWN = 0x0200, 0x0201, 0x0202, 0x0204
WM_MOUSEWHEEL, WM_QUIT = 0x020A, 0x0012
LLMHF_INJECTED = 0x01


class HandWatch:
    """Tells the human's mouse from ours. Windows flags every synthetic event as injected, so
    anything without the flag is a real hand on a real device.

    on_grab(x, y) fires once when real movement starts (after a few pixels, to ignore a bumped desk).
    on_click(x, y) fires on a real left-button release.
    The hook callback only reads a struct and sets fields; all real work happens on other threads.
    """

    def __init__(self, on_grab: Callable[[int, int], None], on_click: Callable[[int, int], None],
                 threshold_px: int = 6, quiet_s: float = 0.6):
        self.on_grab, self.on_click = on_grab, on_click
        self.on_down: Optional[Callable[[int, int, bool], None]] = None    # (x, y, right button) as it goes down
        self.threshold, self.quiet = threshold_px, quiet_s
        self.last_real = 0.0          # perf_counter of the last physical mouse event
        self.last_press = 0.0         # and of the last button that went down
        self._origin: Optional[tuple[int, int]] = None
        self._grabbed = False
        self._thread: Optional[threading.Thread] = None
        self._tid = 0
        self._hook = None
        self._proc = HOOKPROC(self._callback)
        self._events: list[tuple[str, int, int]] = []
        self._wake = threading.Event()
        self._dispatcher = False

    def human_active(self, within: float = 0.25) -> bool:
        return (time.perf_counter() - self.last_real) < within

    def _callback(self, code, wparam, lparam):
        if code >= 0:
            info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            if not (info.flags & LLMHF_INJECTED):
                now = time.perf_counter()
                x, y = info.pt.x, info.pt.y
                if wparam == WM_MOUSEMOVE:
                    if now - self.last_real > self.quiet:
                        self._origin, self._grabbed = (x, y), False
                    if not self._grabbed and self._origin is not None:
                        if abs(x - self._origin[0]) + abs(y - self._origin[1]) >= self.threshold:
                            self._grabbed = True
                            self._events.append(("grab", x, y))
                            self._wake.set()
                    self.last_real = now
                else:
                    self.last_real = now
                    if wparam in (WM_LBUTTONDOWN, WM_RBUTTONDOWN):
                        self.last_press = now
                    if self.on_down is not None and wparam in (WM_LBUTTONDOWN, WM_RBUTTONDOWN):
                        self._events.append(("right" if wparam == WM_RBUTTONDOWN else "left", x, y))
                        self._wake.set()
                    if wparam in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MOUSEWHEEL) and not self._grabbed:
                        self._grabbed = True
                        self._events.append(("grab", x, y))
                        self._wake.set()
                    if wparam == WM_LBUTTONUP:
                        self._events.append(("click", x, y))
                        self._wake.set()
        return user32.CallNextHookEx(self._hook, code, wparam, lparam)

    def _pump(self, ready: threading.Event):
        self._tid = kernel32.GetCurrentThreadId()
        self._hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._proc, kernel32.GetModuleHandleW(None), 0)
        ready.set()
        if not self._hook:
            self._tid = 0
            return
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            pass
        user32.UnhookWindowsHookEx(self._hook)
        self._hook, self._tid = None, 0

    def _dispatch(self):
        while True:
            self._wake.wait()
            self._wake.clear()
            while self._events:
                kind, x, y = self._events.pop(0)
                try:
                    if kind in ("left", "right"):
                        self.on_down(x, y, kind == "right")
                    else:
                        (self.on_grab if kind == "grab" else self.on_click)(x, y)
                except Exception:
                    pass

    def start(self) -> None:
        """Get ready. The mouse is not watched until arm(): a mouse hook sits in the path of every
        mouse movement on the PC, so it is only in place while Baton is actually driving."""
        if not self._dispatcher:
            self._dispatcher = True
            threading.Thread(target=self._dispatch, name="baton-handwatch-dispatch", daemon=True).start()

    def arm(self) -> None:
        self.start()
        if self._thread is not None and self._thread.is_alive():
            return
        self._origin, self._grabbed, self.last_real = None, False, 0.0
        ready = threading.Event()
        self._thread = threading.Thread(target=self._pump, args=(ready,), name="baton-handwatch", daemon=True)
        self._thread.start()
        ready.wait(0.5)

    def disarm(self) -> None:
        t = self._thread
        if t is not None and t.is_alive() and self._tid:
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            t.join(0.5)

    def stop(self) -> None:
        self.disarm()
