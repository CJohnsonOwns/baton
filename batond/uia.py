"""Eyes, rung zero: read a window as text through Windows UI Automation.

One cached request fetches a whole window in a single cross-process call, so a look costs
tens of milliseconds, not a screenshot and a model.
"""
from __future__ import annotations

import ctypes
import re
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Any, Optional

from .mask import mask

sys.coinit_flags = 0  # multithreaded COM, set before comtypes loads
import comtypes  # noqa: E402
import comtypes.client  # noqa: E402

comtypes.client.GetModule("UIAutomationCore.dll")
from comtypes.gen import UIAutomationClient as U  # noqa: E402

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.IsWindowVisible.argtypes = (wintypes.HWND,)
user32.IsIconic.argtypes = (wintypes.HWND,)
user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
user32.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
user32.GetWindow.restype = wintypes.HWND
user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = (ENUMPROC, wintypes.LPARAM)
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
kernel32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD))
kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

user32.IsWindow.argtypes = (wintypes.HWND,)

ROLES = {
    50000: "button", 50001: "calendar", 50002: "checkbox", 50003: "combobox", 50004: "textbox",
    50005: "link", 50006: "image", 50007: "listitem", 50008: "list", 50009: "menu",
    50010: "menubar", 50011: "menuitem", 50012: "progressbar", 50013: "radio", 50014: "scrollbar",
    50015: "slider", 50016: "spinner", 50017: "statusbar", 50018: "tablist", 50019: "tab",
    50020: "text", 50021: "toolbar", 50022: "tooltip", 50023: "tree", 50024: "treeitem",
    50025: "custom", 50026: "group", 50027: "thumb", 50028: "grid", 50029: "row",
    50030: "document", 50031: "button", 50032: "window", 50033: "pane", 50034: "header",
    50035: "columnheader", 50036: "table", 50037: "titlebar", 50038: "separator",
    50039: "semanticzoom", 50040: "appbar",
}
INTERACTIVE = {"button", "checkbox", "combobox", "textbox", "link", "listitem", "menuitem", "radio",
               "slider", "spinner", "tab", "treeitem", "row", "switch", "document"}
CONTAINERS = {"window", "pane", "group", "list", "menu", "menubar", "toolbar", "tablist", "tree",
              "grid", "table", "statusbar", "titlebar", "custom", "appbar", "header"}
SKIP = {"scrollbar", "thumb", "separator", "tooltip"}
BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe", "arc.exe"}

_PROPS = [
    U.UIA_NamePropertyId, U.UIA_ControlTypePropertyId, U.UIA_BoundingRectanglePropertyId,
    U.UIA_IsEnabledPropertyId, U.UIA_IsOffscreenPropertyId, U.UIA_AutomationIdPropertyId,
    U.UIA_ClassNamePropertyId, U.UIA_HasKeyboardFocusPropertyId,
    U.UIA_IsValuePatternAvailablePropertyId, U.UIA_ValueValuePropertyId,
    U.UIA_IsTogglePatternAvailablePropertyId, U.UIA_ToggleToggleStatePropertyId,
    U.UIA_IsSelectionItemPatternAvailablePropertyId, U.UIA_SelectionItemIsSelectedPropertyId,
    U.UIA_IsExpandCollapsePatternAvailablePropertyId, U.UIA_ExpandCollapseExpandCollapseStatePropertyId,
    U.UIA_IsPasswordPropertyId,
]

_local = threading.local()


def _auto():
    """One automation object per thread, each in the multithreaded apartment."""
    a = getattr(_local, "auto", None)
    if a is None:
        try:
            comtypes.CoInitializeEx(0)
        except OSError:
            pass
        a = comtypes.CoCreateInstance(U.CUIAutomation8._reg_clsid_, interface=U.IUIAutomation2,
                                      clsctx=comtypes.CLSCTX_INPROC_SERVER)
        try:
            a.ConnectionTimeout = 2500
            a.TransactionTimeout = 6000
        except Exception:
            pass
        req = a.CreateCacheRequest()
        for p in _PROPS:
            req.AddProperty(p)
        req.TreeScope = U.TreeScope_Subtree
        req.TreeFilter = a.ControlViewCondition
        _local.auto, _local.req = a, req
    return a


@dataclass
class El:
    ref: int
    role: str
    name: str
    rect: tuple[int, int, int, int]  # left, top, right, bottom in screen pixels
    enabled: bool = True
    offscreen: bool = False
    focused: bool = False
    value: Optional[str] = None
    state: Optional[str] = None      # on/off/mixed, selected, expanded/collapsed
    aid: str = ""
    cls: str = ""
    depth: int = 0
    group: str = ""                  # nearest named container, for telling twins apart
    num: int = 0                     # the number a caller knows it by (sight.py); 0 = its place in this list
    com: Any = field(default=None, repr=False)

    @property
    def center(self) -> tuple[int, int]:
        l, t, r, b = self.rect
        return (l + r) // 2, (t + b) // 2

    @property
    def interactive(self) -> bool:
        return self.role in INTERACTIVE

    @property
    def no(self) -> int:
        return self.num or self.ref

    def line(self) -> str:
        bits = [f"[{self.no}]", self.role, f'"{_clip(self.name, 70)}"' if self.name else '""']
        if self.value and self.value != self.name:
            # Line breaks are shown: a poem that reads as one line looks like Enter didn't work, and gets typed again.
            room = 140 if self.role in ("document", "textbox") else 60
            text = " ".join(re.sub(r"\s*(?:\r\n|\r|\n)", " ↵ ", mask(self.value[:400]).strip()).split())
            bits.append(f'= "{_clip(text, room)}"' + (f" ({len(self.value)} characters)" if len(self.value) > 400 or len(text) > room else ""))
        if self.state:
            bits.append(self.state)
        if self.focused:
            bits.append("focused")
        if not self.enabled:
            bits.append("disabled")
        if self.offscreen:
            bits.append("offscreen")
        return " ".join(bits)


@dataclass
class Snapshot:
    hwnd: int
    title: str
    app: str
    els: list[El]
    taken: float
    truncated: bool = False
    windows: list[int] = field(default_factory=list)
    numbered: int = 0                # whose numbers its controls carry (sight.py)

    def by_ref(self, ref: int) -> Optional[El]:
        return self.els[ref - 1] if 1 <= ref <= len(self.els) else None

    def signature(self) -> tuple:
        """Cheap fingerprint to tell 'something changed' from 'nothing happened'."""
        return (self.hwnd, self.title, len(self.els),
                hash(tuple((e.role, e.name, e.state, e.value, e.focused, e.rect) for e in self.els[:400])))

    @property
    def page(self) -> Optional[El]:
        """The web page or document filling this window, if there is one."""
        docs = [e for e in self.els if e.role == "document" and not e.offscreen]
        return max(docs, key=lambda e: (e.rect[2] - e.rect[0]) * (e.rect[3] - e.rect[1]), default=None)

    def url(self) -> str:
        """The address of the page in front, in a browser."""
        if self.app.lower() not in BROWSERS:
            return ""
        for e in self.els:
            if e.role in ("textbox", "combobox") and e.value and re.search(r"address|url|location", e.name, re.I):
                v = e.value.strip()
                if " " in v or "." not in v:
                    return ""
                return v if "://" in v else "https://" + v
        return ""

    def _shown(self, e: El, interactive_only: bool = False) -> bool:
        if e.offscreen or (e.role == "window" and e.depth == 0):
            return False
        return e.interactive or (not interactive_only and bool(e.name) and (e.role == "text" or e.role in CONTAINERS))

    def text(self, limit: int = 170, interactive_only: bool = False) -> str:
        lines = [f'window "{_clip(self.title, 90)}" ({self.app}) #{self.hwnd}']
        els = [e for e in self.els if self._shown(e, interactive_only)]
        page = self.page if self.app.lower() in BROWSERS else None
        toolbar: list[El] = []
        if page is not None:
            inside = self._inside(page)
            toolbar = [e for e in els if e.ref not in inside]
            els = [e for e in els if e.ref in inside and e is not page]
            tabs = [e for e in toolbar if e.role == "tab"]
            if tabs:
                lines.append("tabs: " + " | ".join(f"[{e.no}] {_clip(e.name, 40)}" + ("*" if e.state == "selected" else "")
                                                   for e in tabs[:12]))
            if self.url():
                lines.append("address: " + _clip(self.url(), 160))
            toolbar = [e for e in toolbar if e.role != "tab" and e.interactive and e.name]
            lines.append(f'page "{_clip(page.name, 90)}":')
        base = page.depth + 1 if page is not None else 0
        last = ""
        shown = 0
        for e in els:
            if e.role == "text" and e.name == last:
                continue                        # the label inside a button or link, said twice
            if shown >= limit:
                lines.append("  ... more controls not shown (ask for a narrower look)")
                break
            lines.append("  " * min(max(e.depth - base, 0), 3) + e.line())
            last = e.name
            shown += 1
        if toolbar:
            lines.append("browser buttons: " + ", ".join(f"[{e.no}] {_clip(e.name, 24)}" for e in toolbar[:18]))
        if self.truncated:
            lines.append("  ... window has more controls than were read")
        return "\n".join(lines)

    def _inside(self, top: El) -> set[int]:
        """Everything under one element (els is in reading order, depth first)."""
        out = {top.ref}
        for e in self.els[top.ref:]:
            if e.depth <= top.depth:
                break
            out.add(e.ref)
        return out


def _clip(s: str, n: int) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _prop(el, pid, default=None):
    try:
        v = el.GetCachedPropertyValue(pid)
    except Exception:
        return default
    return default if v is None else v


def _walk(root, els: list[El], depth: int, group: str, cap: int, clip_rect) -> bool:
    """Depth-first over the cached tree. Returns False when the cap was hit."""
    stack = [(root, depth, group)]
    while stack:
        el, d, grp = stack.pop()
        if len(els) >= cap:
            return False
        try:
            ctype = el.CachedControlType
            name = mask(el.CachedName or "")
            r = el.CachedBoundingRectangle
            rect = (int(r.left), int(r.top), int(r.right), int(r.bottom))
        except Exception:
            continue
        role = ROLES.get(ctype, "custom")
        cls = _prop(el, U.UIA_ClassNamePropertyId, "") or ""
        state = None
        if _prop(el, U.UIA_IsTogglePatternAvailablePropertyId, False):
            ts = _prop(el, U.UIA_ToggleToggleStatePropertyId, None)
            state = {0: "off", 1: "on", 2: "mixed"}.get(ts)
            if role == "button" and ("ToggleSwitch" in cls or "Toggle" in cls):
                role = "switch"
        if state is None and _prop(el, U.UIA_IsSelectionItemPatternAvailablePropertyId, False):
            if _prop(el, U.UIA_SelectionItemIsSelectedPropertyId, False):
                state = "selected"
        if state is None and _prop(el, U.UIA_IsExpandCollapsePatternAvailablePropertyId, False):
            ec = _prop(el, U.UIA_ExpandCollapseExpandCollapseStatePropertyId, None)
            state = {0: "collapsed", 1: "expanded", 2: "expanded"}.get(ec)
        value = None
        if _prop(el, U.UIA_IsValuePatternAvailablePropertyId, False):
            if _prop(el, U.UIA_IsPasswordPropertyId, False):
                value = "(hidden)"
            else:
                value = _prop(el, U.UIA_ValueValuePropertyId, None)
                if value is not None:
                    value = str(value)
        offscreen = bool(_prop(el, U.UIA_IsOffscreenPropertyId, False))
        empty = rect[2] - rect[0] <= 0 or rect[3] - rect[1] <= 0
        if clip_rect and not empty and not offscreen:
            if rect[2] <= clip_rect[0] or rect[0] >= clip_rect[2] or rect[3] <= clip_rect[1] or rect[1] >= clip_rect[3]:
                offscreen = True
        if role not in SKIP:
            els.append(El(
                ref=len(els) + 1, role=role, name=name, rect=rect,
                enabled=bool(_prop(el, U.UIA_IsEnabledPropertyId, True)),
                offscreen=offscreen or empty,
                focused=bool(_prop(el, U.UIA_HasKeyboardFocusPropertyId, False)),
                value=value, state=state,
                aid=_prop(el, U.UIA_AutomationIdPropertyId, "") or "", cls=cls,
                depth=d, group=grp, com=el,
            ))
        if role in SKIP:
            continue
        try:
            kids = el.GetCachedChildren()
            n = kids.Length if kids else 0
        except Exception:
            n = 0
        child_group = name if (role in CONTAINERS and name) else grp
        for i in range(n - 1, -1, -1):
            try:
                stack.append((kids.GetElement(i), d + 1, child_group))
            except Exception:
                pass
    return True


# ---- windows -------------------------------------------------------------------------------

def window_title(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return mask(buf.value)


def exists(hwnd: int) -> bool:
    return bool(user32.IsWindow(hwnd))


def shown(hwnd: int) -> bool:
    return bool(user32.IsWindowVisible(hwnd))


def owner_of(hwnd: int) -> int:
    """The window a dialog belongs to."""
    return user32.GetWindow(hwnd, 4) or 0


def listing(rows, title: int = 50) -> str:
    """Open windows for a model to read. The #number is the window itself: two windows can share a title, and a
    title changes with every edit, but the number stays the same for as long as the window is open."""
    return "; ".join(f'"{t[:title]}" ({a}) #{h}' for h, t, a in rows)


def window_class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def window_pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


_app_cache: dict[int, str] = {}


def app_name(pid: int) -> str:
    if pid in _app_cache:
        return _app_cache[pid]
    name = "?"
    h = kernel32.OpenProcess(0x1000, False, pid)
    if h:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            name = buf.value.rsplit("\\", 1)[-1]
        kernel32.CloseHandle(h)
    _app_cache[pid] = name
    return name


def foreground() -> int:
    return user32.GetForegroundWindow() or 0


_dwm = ctypes.WinDLL("dwmapi")
_dwm.DwmGetWindowAttribute.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)


def ghost(hwnd: int) -> bool:
    """A window that claims to be visible but isn't drawn: a suspended Settings page, an app on
    another virtual desktop. Switching to one looks like nothing happened."""
    v = ctypes.c_int(0)
    return _dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(v), 4) == 0 and v.value != 0


def top_windows() -> list[tuple[int, str, str]]:
    """Visible top-level windows with a title, front to back: (hwnd, title, app)."""
    out: list[tuple[int, str, str]] = []

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            title = window_title(hwnd)
            ex = user32.GetWindowLongW(hwnd, -20)
            if title and not (ex & 0x80) and window_class(hwnd) not in ("Progman", "Shell_TrayWnd", "Microsoft.UI.Content.PopupWindowSiteBridge"):      # the last: tooltips and menus of newer apps
                l, t, r, b = window_rect(hwnd)
                if (r - l > 40 and b - t > 40 or user32.IsIconic(hwnd)) and not ghost(hwnd):
                    out.append((hwnd, title, app_name(window_pid(hwnd))))
        return True

    user32.EnumWindows(ENUMPROC(cb), 0)
    return out


def _companions(hwnd: int) -> list[int]:
    """Popups that belong with a window: its menus, dropdowns and owned dialogs."""
    pid = window_pid(hwnd)
    found: list[int] = []

    def cb(h, _):
        if h != hwnd and user32.IsWindowVisible(h) and not user32.IsIconic(h):
            cls = window_class(h)
            owner = user32.GetWindow(h, 4)
            if cls == "#32768" or owner == hwnd or (window_pid(h) == pid and cls in (
                    "Xaml_WindowedPopupClass", "DropDown", "ComboLBox", "Chrome_WidgetWin_2")):
                l, t, r, b = window_rect(h)
                if r - l > 4 and b - t > 4:
                    found.append(h)
        return True

    user32.EnumWindows(ENUMPROC(cb), 0)
    return found[:4]


# Start, its search and the notification centre. They lie over every window and keep the keyboard until they are closed; now and then
# Search still has it when nothing of it is on the screen any more, and then Windows won't give it to anybody who asks.
PANELS = ("startmenuexperiencehost.exe", "searchhost.exe", "searchapp.exe", "shellexperiencehost.exe")


def focus_window(hwnd: int) -> bool:
    """Bring a window to the front. Windows refuses this from a background process unless
    there was recent input, so we tap Alt first, the documented way around the foreground lock."""
    from . import hands
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)
    if foreground() == hwnd:
        return True
    for go in range(3):
        fg = foreground()
        if app_name(window_pid(fg)).lower() in PANELS:
            hands.press("esc" if not go and not ghost(fg) else "win+b")         # Win+B: the keyboard goes to the taskbar, which does give it away
            time.sleep(0.15)
        hands._key(0x12)
        hands._key(0x12, flags=hands.KEYEVENTF_KEYUP)
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.06)
        if foreground() == hwnd:
            return True
    return foreground() == hwnd


class _GuiInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD), ("active", wintypes.HWND), ("focus", wintypes.HWND), ("capture", wintypes.HWND),
                ("menu", wintypes.HWND), ("moving", wintypes.HWND), ("caret", wintypes.HWND), ("rect", wintypes.RECT)]


def late_reader() -> bool:
    """Is the keyboard in the text box of Windows 11's Notepad? It reads which letter was typed after the fact, and gets the next one when they come faster
    than about 100 a second ("The uun nnnns"). Browsers and the older text boxes keep up."""
    try:
        i = _GuiInfo(cbSize=ctypes.sizeof(_GuiInfo))
        return bool(user32.GetGUIThreadInfo(0, ctypes.byref(i)) and i.focus and window_class(i.focus).startswith("RichEditD2D"))
    except Exception:
        return False


def find_window(needle: str) -> Optional[int]:
    """Best visible window for a title or app name, spoken or written."""
    from . import winman
    rows = winman.matching(needle)
    return rows[0][0] if rows else None


def snapshot(hwnd: Optional[int] = None, cap: int = 1800) -> Snapshot:
    """Read one window (default: the foreground one) and its popups."""
    a = _auto()
    hwnd = hwnd or foreground()
    els: list[El] = []
    complete = True
    targets = _companions(hwnd) + [hwnd] if hwnd else []
    for h in targets:  # popups first: when a menu is open it is what matters
        try:
            root = a.ElementFromHandleBuildCache(h, _local.req)
        except Exception:
            continue
        clip = window_rect(h) if h == hwnd else None
        complete = _walk(root, els, 0, "", cap, clip) and complete
    global _last
    _last = Snapshot(hwnd=hwnd or 0, title=window_title(hwnd) if hwnd else "", app=app_name(window_pid(hwnd)) if hwnd else "",
                     els=els, taken=time.perf_counter(), truncated=not complete, windows=targets)
    return _last


_last: Optional[Snapshot] = None


def recent(max_age: float) -> Optional[Snapshot]:
    """The last read of the window in front, if it was only a moment ago."""
    s = _last
    return s if s is not None and s.els and s.hwnd == foreground() and time.perf_counter() - s.taken <= max_age else None


def element_at(x: int, y: int) -> Optional[El]:
    """What is under a screen point: used for 'this one' when the human points."""
    a = _auto()
    try:
        pt = wintypes.POINT(x, y)
        el = a.ElementFromPointBuildCache(pt, _point_req(a))
        r = el.CachedBoundingRectangle
        return El(ref=0, role=ROLES.get(el.CachedControlType, "custom"), name=mask(el.CachedName or ""),
                  rect=(int(r.left), int(r.top), int(r.right), int(r.bottom)), com=el)
    except Exception:
        return None


def _point_req(a):
    req = getattr(_local, "point_req", None)
    if req is None:
        req = a.CreateCacheRequest()
        for p in (U.UIA_NamePropertyId, U.UIA_ControlTypePropertyId, U.UIA_BoundingRectanglePropertyId):
            req.AddProperty(p)
        _local.point_req = req
    return req


MOST_TEXT = 400_000


def _text_pattern(el):
    pat = el.com.GetCurrentPattern(U.UIA_TextPatternId) if el.com is not None else None
    return pat.QueryInterface(U.IUIAutomationTextPattern) if pat else None


def full_text(el: El) -> Optional[str]:
    """Everything a text box or document says, however long, straight from the app. None if it can't say."""
    try:
        if el.com is not None and el.com.CurrentIsPassword:
            return None
        pat = _text_pattern(el)
        if pat is not None:
            return (pat.DocumentRange.GetText(MOST_TEXT) or "").replace("\r\n", "\n").replace("\r", "\n")
    except Exception:
        pass
    return el.value.replace("\r\n", "\n").replace("\r", "\n") if el.value and el.value != "(hidden)" else None


def selected_text(el: El) -> Optional[str]:
    try:
        pat = None if el.com is None or el.com.CurrentIsPassword else _text_pattern(el)
        if pat is None:
            return None
        got = pat.GetSelection()
        return "\n".join(got.GetElement(i).GetText(MOST_TEXT) or "" for i in range(got.Length)).replace("\r", "\n") if got else ""
    except Exception:
        return None


def set_value(el: El, text: str) -> bool:
    """Put text in a box directly, with no typing. Many apps refuse, so look afterwards."""
    try:
        pat = el.com.GetCurrentPattern(U.UIA_ValuePatternId)
        if not pat:
            return False
        v = pat.QueryInterface(U.IUIAutomationValuePattern)
        if v.CurrentIsReadOnly:
            return False
        v.SetValue(text)
        return True
    except Exception:
        return False


def scroll_into_view(el: El) -> bool:
    try:
        pat = el.com.GetCurrentPattern(U.UIA_ScrollItemPatternId)
        if pat:
            pat.QueryInterface(U.IUIAutomationScrollItemPattern).ScrollIntoView()
            return True
    except Exception:
        pass
    return False


def live_rect(el: El) -> Optional[tuple[int, int, int, int]]:
    """Where the control is right now (it may have moved since the snapshot)."""
    try:
        r = el.com.CurrentBoundingRectangle
        rect = (int(r.left), int(r.top), int(r.right), int(r.bottom))
        return rect if rect[2] > rect[0] and rect[3] > rect[1] else None
    except Exception:
        return None


user32.WindowFromPoint.argtypes = (wintypes.POINT,)
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
user32.GetAncestor.restype = wintypes.HWND


def point_root(x, y):
    hwnd = user32.WindowFromPoint(wintypes.POINT(x, y))
    return user32.GetAncestor(hwnd, 2) if hwnd else None
