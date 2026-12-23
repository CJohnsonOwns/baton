"""Windows low-level hook. Own one physical key, including repeat and up."""
import ctypes as ct
from ctypes import wintypes as w
from time import monotonic

_KEYS = {
    "right ctrl": 0xA3, "left ctrl": 0xA2, "left alt": 0xA4, "right alt": 0xA5,
    "left shift": 0xA0, "right shift": 0xA1, "caps lock": 0x14, "scroll lock": 0x91,
    "space": 0x20, "tab": 9, "escape": 27, "insert": 0x2D, "pause": 0x13,
    "menu": 0x5D, **{f"f{i}": 0x6F + i for i in range(1, 25)},
    **{c.lower(): ord(c) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"},
}


def key_code(name):
    name = " ".join(name.casefold().replace("_", " ").replace("control", "ctrl").split())
    name = {"rctrl": "right ctrl", "lctrl": "left ctrl", "capslock": "caps lock",
            "esc": "escape", "spacebar": "space"}.get(name, name)
    if name not in _KEYS:
        raise ValueError(f"Choose one physical key, e.g. 'right ctrl', 'caps lock' or 'f8', got {name!r}")
    return _KEYS[name]


class _Key(ct.Structure):
    _fields_ = [("vk", w.DWORD), ("scan", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", ct.c_size_t)]


class Hook:
    def __init__(self, key, edge):
        self.key = key
        self.edge = edge
        self.held = False
        self.tid = None

    def _consume(self, event):
        if event.vk != self.key or event.flags & 0x10:  # LLKHF_INJECTED
            return False
        down = not event.flags & 0x80
        if not down and not self.held:
            return False  # key was already down when installed
        if down != self.held:
            self.held = down
            self.edge(down, monotonic())
        return True

    def wake(self):
        if self.tid:
            ct.windll.user32.PostThreadMessageW(self.tid, 0x0012, 0, 0)  # WM_QUIT

    def run(self, stopped, installed):
        user = ct.WinDLL("user32", use_last_error=True)
        kernel = ct.WinDLL("kernel32", use_last_error=True)
        proc = ct.WINFUNCTYPE(ct.c_ssize_t, ct.c_int, w.WPARAM, w.LPARAM)
        user.SetWindowsHookExW.argtypes = [ct.c_int, proc, w.HINSTANCE, w.DWORD]
        user.SetWindowsHookExW.restype = w.HANDLE
        user.CallNextHookEx.argtypes = [w.HANDLE, ct.c_int, w.WPARAM, w.LPARAM]
        user.CallNextHookEx.restype = ct.c_ssize_t
        user.UnhookWindowsHookEx.argtypes = [w.HANDLE]
        kernel.GetModuleHandleW.restype = w.HMODULE
        kernel.GetCurrentThreadId.restype = w.DWORD

        @proc
        def callback(code, msg, param):
            if code == 0 and self._consume(_Key.from_address(param)):
                return 1
            return user.CallNextHookEx(None, code, msg, param)

        message = w.MSG()
        user.PeekMessageW(ct.byref(message), None, 0, 0, 0)  # ensure wake() can post
        handle = user.SetWindowsHookExW(13, callback, kernel.GetModuleHandleW(None), 0)
        if not handle:
            raise ct.WinError(ct.get_last_error())
        try:
            self.tid = kernel.GetCurrentThreadId()
            installed.set()
            while not stopped.is_set():
                rc = user.GetMessageW(ct.byref(message), None, 0, 0)
                if rc == -1:
                    raise ct.WinError(ct.get_last_error())
                if not rc:
                    break
                user.TranslateMessage(ct.byref(message))
                user.DispatchMessageW(ct.byref(message))
        finally:
            self.tid = None
            user.UnhookWindowsHookEx(handle)
