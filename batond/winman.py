"""Windows, monitors, layouts and the volume knob: things Windows will do directly when asked, with
no cursor, no reading of the screen and no model. "Put Chrome on my left monitor" is one call.

Every move remembers where the window was, so "put it back" works.
"""
from __future__ import annotations

import ctypes
import json
import logging
import re
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from rapidfuzz import fuzz

from . import uia

log = logging.getLogger("baton.windows")
user32 = uia.user32
dwmapi = ctypes.WinDLL("dwmapi")

SW_MAXIMIZE, SW_SHOWNOACTIVATE, SW_MINIMIZE, SW_RESTORE = 3, 4, 6, 9
SWP_NOZORDER, SWP_NOACTIVATE = 0x0004, 0x0010
WM_CLOSE = 0x0010


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT), ("showCmd", wintypes.UINT),
                ("ptMin", wintypes.POINT), ("ptMax", wintypes.POINT), ("rcNormal", wintypes.RECT)]


MONPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
user32.EnumDisplayMonitors.argtypes = (wintypes.HDC, ctypes.c_void_p, MONPROC, wintypes.LPARAM)
user32.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.POINTER(MONITORINFO))
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
user32.GetWindowPlacement.argtypes = (wintypes.HWND, ctypes.POINTER(WINDOWPLACEMENT))
user32.SetWindowPlacement.argtypes = (wintypes.HWND, ctypes.POINTER(WINDOWPLACEMENT))
user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.IsZoomed.argtypes = (wintypes.HWND,)
user32.IsWindow.argtypes = (wintypes.HWND,)
dwmapi.DwmGetWindowAttribute.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)


@dataclass
class Monitor:
    rect: tuple[int, int, int, int]
    work: tuple[int, int, int, int]
    primary: bool

    @property
    def cx(self) -> int:
        return (self.rect[0] + self.rect[2]) // 2

    @property
    def cy(self) -> int:
        return (self.rect[1] + self.rect[3]) // 2


def monitors() -> list[Monitor]:
    """Every display, left to right (then top to bottom)."""
    out: list[Monitor] = []

    def cb(h, _dc, _r, _l):
        mi = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
        if user32.GetMonitorInfoW(h, ctypes.byref(mi)):
            a, b = mi.rcMonitor, mi.rcWork
            out.append(Monitor((a.left, a.top, a.right, a.bottom), (b.left, b.top, b.right, b.bottom), bool(mi.dwFlags & 1)))
        return True

    user32.EnumDisplayMonitors(None, None, MONPROC(cb), 0)
    return sorted(out, key=lambda m: (m.rect[0], m.rect[1]))


def monitor_of(rect, mons: Optional[list[Monitor]] = None) -> int:
    mons = mons or monitors()
    x, y = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
    best, dist = 0, None
    for i, m in enumerate(mons):
        dx = max(m.rect[0] - x, 0, x - m.rect[2])
        dy = max(m.rect[1] - y, 0, y - m.rect[3])
        d = dx * dx + dy * dy
        if dist is None or d < dist:
            best, dist = i, d
    return best


# ---- which window -----------------------------------------------------------------------------

LABELS = {"explorer.exe": "file explorer", "chrome.exe": "google chrome", "msedge.exe": "microsoft edge",
          "code.exe": "visual studio code", "windowsterminal.exe": "terminal", "systemsettings.exe": "settings",
          "winword.exe": "word", "powerpnt.exe": "powerpoint", "calculatorapp.exe": "calculator",
          "soffice.bin": "libreoffice", "soffice.exe": "libreoffice", "taskmgr.exe": "task manager",
          "mspaint.exe": "paint", "snippingtool.exe": "snipping tool"}
SAID_AS = {"vs code": "visual studio code", "vscode": "visual studio code", "explorer": "file explorer",
           "files": "file explorer", "chat gpt": "chatgpt",
           "calc": "calculator", "edge": "microsoft edge", "chrome": "google chrome", "the browser": "google chrome",
           "browser": "google chrome", "libre": "libreoffice", "libra office": "libreoffice", "open office": "libreoffice"}
_FILLER = re.compile(r"\b(the|my|a|an|app|application|window|windows|program|browser|page|please|up)\b")


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", (s or "").lower().replace("_", " ")).split())


def _squash(s: str) -> str:
    return re.sub(r"\W|_", "", (s or "").lower())


def score(needle: str, title: str, app: str) -> int:
    """How well a spoken or written name fits a window, 0-100. Built for speech: "libra office" finds
    LibreOffice. A window is never picked because its short program name happens to sit inside a
    longer sentence."""
    n = _norm(needle)
    if not n:
        return 0
    slim = _norm(_FILLER.sub(" ", n)) or n
    names = {n, slim, SAID_AS.get(n, n), SAID_AS.get(slim, slim)}
    t, stem = _norm(title), _norm(app.lower().removesuffix(".exe").removesuffix(".bin"))
    label = LABELS.get(app.lower(), "")
    tail = _norm(re.split(r"\s[-–—|]\s", title)[-1]) if title else ""
    best = 0
    for w in names:
        sq = _squash(w)
        if w in (stem, label):
            s = 100
        elif w == t:
            s = 100
        elif sq and sq in (_squash(stem), _squash(label), _squash(tail)):
            s = 97
        elif t.startswith(w + " ") or t.endswith(" " + w):
            s = 85
        elif re.search(rf"\b{re.escape(w)}\b", t):
            s = 72
        else:
            s = 0
            if len(sq) >= 5:
                r = max(fuzz.ratio(sq, _squash(x)) for x in (stem, label, tail, title, "-") if x)
                if r >= 84:
                    s = int(r - 12)
                elif sq in _squash(title):
                    s = 60
        best = max(best, s)
    return best


def matching(needle: str, least: int = 60) -> list[tuple[int, str, str]]:
    """Windows fitting a name, best first, then front to back. "#328412" is one particular window."""
    m = re.fullmatch(r"\s*(?:window\s*)?#(\d+)\s*", needle or "")
    if m:
        return [w for w in uia.top_windows() if w[0] == int(m[1])]
    rows = [(score(needle, t, a), i, (h, t, a)) for i, (h, t, a) in enumerate(uia.top_windows())]
    rows = [r for r in rows if r[0] >= least]
    if not rows:
        return []
    top = max(r[0] for r in rows)
    # A program-name match covers every window of that program; a title match only those titles.
    keep = [r for r in rows if r[0] >= min(top, 97) or (top < 97 and r[0] >= top - 6)]
    return [w for _, _, w in sorted(keep, key=lambda r: (-min(r[0], 97), r[1]))]


# ---- moving windows --------------------------------------------------------------------------

HALVES = {
    "left half": (0, 0, .5, 1), "right half": (.5, 0, 1, 1), "top half": (0, 0, 1, .5), "bottom half": (0, .5, 1, 1),
    "top left": (0, 0, .5, .5), "top right": (.5, 0, 1, .5), "bottom left": (0, .5, .5, 1), "bottom right": (.5, .5, 1, 1),
    "left third": (0, 0, 1 / 3, 1), "middle third": (1 / 3, 0, 2 / 3, 1), "right third": (2 / 3, 0, 1, 1),
    "left two thirds": (0, 0, 2 / 3, 1), "right two thirds": (1 / 3, 0, 1, 1), "center": (.15, .08, .85, .92),
}
_NUM = {"one": 1, "first": 1, "1": 1, "two": 2, "second": 2, "2": 2, "three": 3, "third": 3, "3": 3}
_SCREEN = r"(?:monitor|screen|display)"


def parse_place(text: str) -> Optional[dict]:
    """"left monitor", "other screen", "monitor two", "left half", "the right side", "top right corner of my left
    monitor" -> {"monitor": ..., "area": ...}. None if it isn't a place."""
    t = _norm(re.sub(r"\bcentre\b", "center", text.lower()))
    t = re.sub(r"\b(my|the|of|on|to|in|onto|over|side|corner|part)\b", " ", t)
    t = " ".join(t.split())
    out: dict = {}
    m = re.search(rf"\b{_SCREEN}\s+(?:number\s+)?(one|two|three|1|2|3)\b", t) \
        or re.search(rf"\b(left|right|middle|center|top|bottom|other|next|main|primary|big|second|first|third|one|two|three|1|2|3)\s+{_SCREEN}\b", t)
    if m:
        out["monitor"] = m.group(1)
        t = " ".join((t[:m.start()] + " " + t[m.end():]).split())
    if t:
        area = {"left": "left half", "right": "right half", "top": "top half", "bottom": "bottom half", "middle": "center",
                "left top": "top left", "right top": "top right", "left bottom": "bottom left",
                "right bottom": "bottom right"}.get(t, t)
        if area not in HALVES:
            return None
        out["area"] = area
    return out or None


def pick_monitor(word: str, current: int, mons: list[Monitor]) -> Optional[int]:
    n = len(mons)
    if word in _NUM:
        i = _NUM[word] - 1
        return i if i < n else None
    if word in ("main", "primary"):
        return next((i for i, m in enumerate(mons) if m.primary), 0)
    if word == "big":
        return max(range(n), key=lambda i: (mons[i].rect[2] - mons[i].rect[0]) * (mons[i].rect[3] - mons[i].rect[1]))
    if word in ("other", "next"):
        return (current + 1) % n if n > 1 else None
    if word == "left":
        return min(range(n), key=lambda i: mons[i].cx)
    if word == "right":
        return max(range(n), key=lambda i: mons[i].cx)
    if word == "top":
        return min(range(n), key=lambda i: mons[i].cy)
    if word == "bottom":
        return max(range(n), key=lambda i: mons[i].cy)
    if word in ("middle", "center"):
        return sorted(range(n), key=lambda i: mons[i].cx)[n // 2] if n > 2 else None
    return None


def _placement(hwnd: int) -> WINDOWPLACEMENT:
    wp = WINDOWPLACEMENT(length=ctypes.sizeof(WINDOWPLACEMENT))
    user32.GetWindowPlacement(hwnd, ctypes.byref(wp))
    return wp


def _frame(hwnd: int) -> tuple[int, int, int, int]:
    """The invisible border Windows puts around a window: how far the real rect sticks out past what you see."""
    r = wintypes.RECT()
    if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
        return 0, 0, 0, 0
    o = uia.window_rect(hwnd)
    pads = (r.left - o[0], r.top - o[1], o[2] - r.right, o[3] - r.bottom)
    return pads if all(0 <= p <= 40 for p in pads) else (0, 0, 0, 0)


_history: list[list[tuple[int, WINDOWPLACEMENT, tuple]]] = []
last_move = 0.0
_lock = threading.Lock()


def _remember(hwnds: list[int]) -> None:
    global last_move
    with _lock:
        _history.append([(h, _placement(h), uia.window_rect(h)) for h in hwnds])
        del _history[:-12]
        last_move = time.monotonic()


def _set_rect(hwnd: int, rect) -> None:
    l, t, r, b = rect
    pl, pt, pr, pb = _frame(hwnd)
    for _ in range(2):      # twice: crossing to a display with another scale makes Windows resize it once
        user32.SetWindowPos(hwnd, None, l - pl, t - pt, r - l + pl + pr, b - t + pt + pb, SWP_NOZORDER | SWP_NOACTIVATE)


def arrange(hwnds: list[int], state: str = "", place: Optional[dict] = None) -> str:
    """Move, size, minimise, maximise or restore. Returns a few words on what was done, or raises ValueError."""
    if not hwnds:
        raise ValueError("no window to move")
    mons = monitors()
    state = {"maximised": "maximized", "maximize": "maximized", "maximise": "maximized", "fullscreen": "maximized",
             "full screen": "maximized", "minimize": "minimized", "minimise": "minimized", "minimised": "minimized",
             "restore": "restored", "normal": "restored"}.get(state, state)
    if state not in ("", "maximized", "minimized", "restored"):
        raise ValueError(f"unknown window state {state!r}: use maximized, minimized or restored")
    _remember(hwnds)
    did = []
    for h in hwnds:
        was_max = bool(user32.IsZoomed(h)) or bool(user32.IsIconic(h) and _placement(h).flags & 2)
        if place:
            cur = monitor_of(uia.window_rect(h), mons)
            to = cur
            if place.get("monitor"):
                to = pick_monitor(place["monitor"], cur, mons)
                if to is None:
                    raise ValueError(f"there is no {place['monitor']} monitor ({len(mons)} connected)")
            if user32.IsIconic(h) or was_max:
                user32.ShowWindow(h, SW_RESTORE)
                if user32.IsZoomed(h):              # it was maximised before it was minimised
                    user32.ShowWindow(h, SW_RESTORE)
            work = mons[to].work
            w, ht = work[2] - work[0], work[3] - work[1]
            if place.get("area"):
                a = HALVES[place["area"]]
                _set_rect(h, (work[0] + round(w * a[0]), work[1] + round(ht * a[1]),
                              work[0] + round(w * a[2]), work[1] + round(ht * a[3])))
            elif to != cur or user32.IsIconic(h):
                src, r = mons[cur].work, uia.window_rect(h)
                sw, sh = max(1, src[2] - src[0]), max(1, src[3] - src[1])
                nw, nh = min(r[2] - r[0], w), min(r[3] - r[1], ht)
                x = work[0] + round((r[0] - src[0]) / sw * w)
                y = work[1] + round((r[1] - src[1]) / sh * ht)
                x, y = min(max(x, work[0]), work[2] - nw), min(max(y, work[1]), work[3] - nh)
                for _ in range(2):
                    user32.SetWindowPos(h, None, x, y, nw, nh, SWP_NOZORDER | SWP_NOACTIVATE)
            if was_max and not state and not place.get("area"):
                user32.ShowWindow(h, SW_MAXIMIZE)         # it was maximised over there; keep it so here
            did.append("moved")
        if state == "maximized":
            user32.ShowWindow(h, SW_MAXIMIZE)
        elif state == "minimized":
            user32.ShowWindow(h, SW_MINIMIZE)
        elif state == "restored":
            user32.ShowWindow(h, SW_RESTORE)
        if state:
            did.append(state)
    where = ""
    if place:
        i = monitor_of(uia.window_rect(hwnds[0]), mons)
        where = f"now on monitor {i + 1} of {len(mons)}" + (f", {place['area']}" if place.get("area") else "")
    return ", ".join(dict.fromkeys(did)) + (f" ({where})" if where else "")


def _restore(h: int, wp: WINDOWPLACEMENT, rect) -> None:
    """Put a window back exactly as it was, on the display it was on."""
    if wp.showCmd == SW_MAXIMIZE and user32.IsZoomed(h):    # already maximised, maybe on another display: it has to come
        there = WINDOWPLACEMENT.from_buffer_copy(wp)        # down first, or Windows leaves it where it is
        there.showCmd = SW_SHOWNOACTIVATE
        user32.SetWindowPlacement(h, ctypes.byref(there))
    user32.SetWindowPlacement(h, ctypes.byref(wp))
    if wp.showCmd not in (2, 3, 6):                         # snapped windows need their exact rect
        user32.SetWindowPos(h, None, rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1], SWP_NOZORDER | SWP_NOACTIVATE)


def put_back() -> int:
    """Undo the last arrange(). Returns how many windows went back."""
    global last_move
    with _lock:
        group = _history.pop() if _history else []
        last_move = 0.0
    n = 0
    for h, wp, rect in group:
        if user32.IsWindow(h):
            _restore(h, wp, rect)
            n += 1
    return n


def close(hwnds: list[int]) -> None:
    """Ask each window to close, the way its X does: an app with unsaved work still gets to ask."""
    for h in hwnds:
        user32.PostMessageW(h, WM_CLOSE, 0, 0)


def still_open(hwnds: list[int]) -> list[int]:
    return [h for h in hwnds if user32.IsWindow(h) and user32.IsWindowVisible(h)]


# ---- layouts: the whole arrangement under one name --------------------------------------------

class Layouts:
    def __init__(self, path: Path):
        self.path = path
        try:
            self.items: dict[str, list[dict]] = json.loads(path.read_text("utf-8"))
        except FileNotFoundError:
            self.items = {}
        except Exception:
            log.exception("could not read %s", path)
            self.items = {}

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items, indent=1), "utf-8")
        tmp.replace(self.path)

    def save(self, name: str) -> int:
        rows = []
        for h, title, app in uia.top_windows():
            wp = _placement(h)
            rows.append({"app": app, "title": re.split(r"\s[-–—|]\s", title)[-1][:60], "rect": list(uia.window_rect(h)),
                         "show": wp.showCmd,
                         "normal": [wp.rcNormal.left, wp.rcNormal.top, wp.rcNormal.right, wp.rcNormal.bottom]})
        self.items[_norm(name)] = rows
        self._save()
        return len(rows)

    def find(self, name: str) -> Optional[str]:
        n = _norm(name)
        if n in self.items:
            return n
        best = max(self.items, key=lambda k: fuzz.ratio(k, n), default=None)
        return best if best is not None and fuzz.ratio(best, n) >= 86 else None

    def restore(self, name: str) -> tuple[int, list[str]]:
        """Put every window that is still open back where the layout had it. Returns (moved, apps not open)."""
        rows = self.items[name]
        left = list(uia.top_windows())
        pairs, missing = [], []
        for row in rows:
            same = [w for w in left if w[2].lower() == row["app"].lower()]
            if not same:
                missing.append(row["title"] or row["app"])
                continue
            w = max(same, key=lambda w: fuzz.ratio(w[1][-60:], row["title"]))
            left.remove(w)
            pairs.append((w[0], row))
        if pairs:
            _remember([h for h, _ in pairs])
        for h, row in reversed(pairs):              # back to front, so the front one ends up in front
            wp = _placement(h)
            wp.showCmd = row["show"] if row["show"] in (2, 3) else SW_SHOWNOACTIVATE
            wp.rcNormal = wintypes.RECT(*row["normal"])
            _restore(h, wp, row["rect"])
        return len(pairs), list(dict.fromkeys(missing))


# ---- the volume knob ---------------------------------------------------------------------------

def _endpoint():
    import comtypes
    from comtypes import COMMETHOD, GUID, IUnknown

    class IAudioEndpointVolume(IUnknown):
        _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
        _methods_ = [
            COMMETHOD([], comtypes.HRESULT, "RegisterControlChangeNotify", (["in"], ctypes.c_void_p)),
            COMMETHOD([], comtypes.HRESULT, "UnregisterControlChangeNotify", (["in"], ctypes.c_void_p)),
            COMMETHOD([], comtypes.HRESULT, "GetChannelCount", (["out"], ctypes.POINTER(wintypes.UINT))),
            COMMETHOD([], comtypes.HRESULT, "SetMasterVolumeLevel", (["in"], ctypes.c_float), (["in"], ctypes.c_void_p)),
            COMMETHOD([], comtypes.HRESULT, "SetMasterVolumeLevelScalar", (["in"], ctypes.c_float), (["in"], ctypes.c_void_p)),
            COMMETHOD([], comtypes.HRESULT, "GetMasterVolumeLevel", (["out"], ctypes.POINTER(ctypes.c_float))),
            COMMETHOD([], comtypes.HRESULT, "GetMasterVolumeLevelScalar", (["out"], ctypes.POINTER(ctypes.c_float))),
            COMMETHOD([], comtypes.HRESULT, "SetChannelVolumeLevel", (["in"], wintypes.UINT), (["in"], ctypes.c_float),
                      (["in"], ctypes.c_void_p)),
            COMMETHOD([], comtypes.HRESULT, "SetChannelVolumeLevelScalar", (["in"], wintypes.UINT), (["in"], ctypes.c_float),
                      (["in"], ctypes.c_void_p)),
            COMMETHOD([], comtypes.HRESULT, "GetChannelVolumeLevel", (["in"], wintypes.UINT),
                      (["out"], ctypes.POINTER(ctypes.c_float))),
            COMMETHOD([], comtypes.HRESULT, "GetChannelVolumeLevelScalar", (["in"], wintypes.UINT),
                      (["out"], ctypes.POINTER(ctypes.c_float))),
            COMMETHOD([], comtypes.HRESULT, "SetMute", (["in"], wintypes.BOOL), (["in"], ctypes.c_void_p)),
            COMMETHOD([], comtypes.HRESULT, "GetMute", (["out"], ctypes.POINTER(wintypes.BOOL))),
        ]

    class IMMDevice(IUnknown):
        _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_ = [COMMETHOD([], comtypes.HRESULT, "Activate", (["in"], ctypes.POINTER(GUID)), (["in"], wintypes.DWORD),
                               (["in"], ctypes.c_void_p), (["out"], ctypes.POINTER(ctypes.c_void_p)))]

    class IMMDeviceEnumerator(IUnknown):
        _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_ = [
            COMMETHOD([], comtypes.HRESULT, "EnumAudioEndpoints", (["in"], wintypes.DWORD), (["in"], wintypes.DWORD),
                      (["out"], ctypes.POINTER(ctypes.c_void_p))),
            COMMETHOD([], comtypes.HRESULT, "GetDefaultAudioEndpoint", (["in"], wintypes.DWORD), (["in"], wintypes.DWORD),
                      (["out"], ctypes.POINTER(ctypes.POINTER(IMMDevice)))),
        ]

    uia._auto()             # joins this thread to the multithreaded apartment
    en = comtypes.CoCreateInstance(GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"), interface=IMMDeviceEnumerator)
    dev = en.GetDefaultAudioEndpoint(0, 1)
    p = dev.Activate(ctypes.byref(IAudioEndpointVolume._iid_), 23, None)
    return ctypes.cast(p, ctypes.POINTER(IAudioEndpointVolume))


def volume() -> tuple[int, bool]:
    ep = _endpoint()
    return round(ep.GetMasterVolumeLevelScalar() * 100), bool(ep.GetMute())


def set_volume(level: Optional[int] = None, by: int = 0, mute: Optional[bool] = None) -> tuple[int, bool]:
    ep = _endpoint()
    if mute is not None:
        ep.SetMute(int(mute), None)
    if level is None and by:
        level = round(ep.GetMasterVolumeLevelScalar() * 100) + by
    if level is not None:
        ep.SetMasterVolumeLevelScalar(max(0, min(100, level)) / 100, None)
        if level > 0 and mute is None and ep.GetMute():
            ep.SetMute(0, None)
    return round(ep.GetMasterVolumeLevelScalar() * 100), bool(ep.GetMute())
