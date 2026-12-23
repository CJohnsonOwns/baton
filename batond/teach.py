""""Watch me": show Baton a routine once and it can play it back by name.

It writes down what you did the way you would explain it to a person ("click Export, then Save"),
never where the mouse was. So the routine still works when the window has moved.

What it notices: which control was under each click, what a text box said when you left it, and the
Enter key. It does not record keys, and a password box is never read. It watches only between
"watch me" and "done".
"""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Callable, Optional

from . import hands, uia, winman
from .stage import Stage

log = logging.getLogger("baton.teach")
TEXTY = {"textbox", "combobox", "document"}
LIMIT = 40


class Recorder:
    """Turns what happened into steps. No Windows calls in here, so it can be tested on its own."""

    def __init__(self, open_step: Callable[[str, str, str], Optional[dict]]):
        self.open_step = open_step          # (app, title, url) -> the step that gets back to that window
        self.steps: list[dict] = []
        self.where = ""
        self.last: tuple[float, str] = (0.0, "")
        self.box: Optional[dict] = None     # the text box being typed in: name, role, was, now

    def go(self, app: str, title: str, url: str = "") -> None:
        """The window being worked in. A new one becomes an open or switch step."""
        if not app or app == self.where:
            return
        self.where = app
        self.leave_box()
        step = self.open_step(app, title, url)
        if step:
            self.steps.append(step)

    def click(self, role: str, name: str, at: float, kind: str = "click", value: Optional[str] = None) -> None:
        self.leave_box()
        name = " ".join((name or "").split())[:80]
        if role in TEXTY and value is not None:
            self.box = {"role": role, "name": name, "was": value, "now": value}
            if not name:
                self.steps.append({"do": "click", "target": {"role": role}, "say": "Click the text box"})
            return
        if not name:
            return                          # an unnamed spot can't be found again; better to leave it out
        key = f"{role}/{name}"
        if kind == "click" and self.last[1] == key and at - self.last[0] < 0.5 and self.steps and self.steps[-1].get("do") == "click":
            self.steps[-1]["do"], self.steps[-1]["say"] = "double_click", f"Open “{name[:40]}”"
        else:
            say = f"{'Right-click' if kind == 'right_click' else 'Click'} “{name[:40]}”"
            self.steps.append({"do": kind, "target": {"role": role, "name": name}, "say": say})
        self.last = (at, key)

    def text_now(self, value: str) -> None:
        if self.box is not None and value:
            self.box["now"] = value

    def leave_box(self, enter: bool = False) -> None:
        box, self.box = self.box, None
        if box is None:
            return
        if box["now"] != box["was"] and box["now"].strip():
            target = {"role": box["role"], "name": box["name"]} if box["name"] else {"role": box["role"]}
            step = {"do": "fill", "target": target, "text": box["now"][:400], "say": f"Fill in {box['name'][:40] or 'the box'}"}
            if enter:
                step["submit"] = True
            self.steps.append(step)
        else:
            if box["name"]:
                self.steps.append({"do": "click", "target": {"role": box["role"], "name": box["name"]}, "say": f"Click {box['name'][:40]}"})
            if enter:
                self.steps.append({"do": "press", "keys": "enter", "say": "Press Enter"})

    def enter(self) -> None:
        if self.box is not None:
            self.leave_box(enter=True)
        else:
            self.steps.append({"do": "press", "keys": "enter", "say": "Press Enter"})


class Teach:
    def __init__(self, stage: Stage, kit: Any):
        self.stage, self.kit = stage, kit
        self.on = False
        self.name = ""
        self.rec: Optional[Recorder] = None
        self._com = None
        self._watch: Optional[hands.HandWatch] = None
        self._stop = threading.Event()

    # -- windows ----------------------------------------------------------------------------------
    def _open_step(self, app: str, title: str, url: str) -> Optional[dict]:
        if url:
            from .journal import page_name
            return {"do": "open", "target": url, "say": f"Open {page_name(title)[:50]}"}
        label = winman.LABELS.get(app.lower()) or re.sub(r"\.exe$", "", app, flags=re.I)
        atlas = getattr(self.kit, "atlas", None)
        hit = atlas.lookup(f"open {label}") if atlas is not None else None
        if hit and hit["kind"] == "app":
            return hit["steps"][0]
        return {"do": "focus", "target": label, "say": f"Switch to {label}"}

    def _here(self) -> None:
        hwnd = uia.foreground()
        if not hwnd or uia.window_class(hwnd) in ("Shell_TrayWnd", "Progman", "WorkerW"):
            return
        app = uia.app_name(uia.window_pid(hwnd))
        if app.lower() in ("electron.exe", "searchhost.exe", "startmenuexperiencehost.exe", "shellexperiencehost.exe"):
            return
        if app != self.rec.where:
            url = ""
            if app.lower() in uia.BROWSERS:
                from .journal import safe_url
                url = safe_url(uia.snapshot(hwnd).url())
            self.rec.go(app, uia.window_title(hwnd), url)

    @staticmethod
    def _value(com) -> Optional[str]:
        """What a text box says, or None for anything that isn't one or is a password."""
        U = uia.U
        try:
            if com.GetCurrentPropertyValue(U.UIA_IsPasswordPropertyId):
                return None
            if not com.GetCurrentPropertyValue(U.UIA_IsValuePatternAvailablePropertyId):
                return None
            return str(com.GetCurrentPropertyValue(U.UIA_ValueValuePropertyId) or "")
        except Exception:
            return None

    def _down(self, x: int, y: int, kind: str = "click") -> None:
        if not self.on or len(self.rec.steps) >= LIMIT:
            return
        try:
            el = uia.element_at(x, y)
            root = uia.point_root(x, y)
            if root and uia.window_class(root) in ("Shell_TrayWnd", "Progman", "WorkerW"):
                self.rec.leave_box()        # the taskbar: where it leads is what matters
                return
            self._here()
            if el is None:
                return
            value = self._value(el.com) if el.role in TEXTY else None
            self._com = el.com if value is not None else None
            self.rec.click(el.role, el.name, time.monotonic(), kind, value)
            self._show()
        except Exception:
            log.exception("could not note that click")

    def _loop(self) -> None:
        """Between clicks: keep up with the text box in use, and notice Enter."""
        user32 = hands.user32
        user32.GetAsyncKeyState(0x0D)
        n = 0
        while not self._stop.wait(0.03):
            n += 1
            if self._com is not None and n % 5 == 0:
                v = self._value(self._com)
                if v:
                    self.rec.text_now(v)
            if user32.GetAsyncKeyState(0x0D) & 1 and self.rec.steps:
                self.rec.enter()
                self._com = None
                self._show()

    # -- start and stop -----------------------------------------------------------------------------
    def start(self, name: str = ""):
        if self.on:
            return "say", "Already watching. Say “done” when you're finished"
        self.name, self.on = name, True
        self.rec = Recorder(self._open_step)
        self._stop.clear()
        self._com = None
        self._watch = hands.HandWatch(lambda x, y: None, lambda x, y: None)
        self._watch.on_down = lambda x, y, right: self._down(x, y, "right_click" if right else "click")
        self._watch.arm()
        try:
            self._here()
        except Exception:
            log.exception("could not note the first window")
        threading.Thread(target=self._loop, name="baton-watch-me", daemon=True).start()
        self.stage.set(mode="watching")
        self._show()
        log.info("watching")

    def _show(self) -> None:
        self.stage.set(queue={"gen": -1, "goal": "Watching you", "status": "watching", "note": "Say “done” when you're finished",
                              "steps": [{"n": i, "say": s.get("say", s["do"]), "status": "done", "detail": "", "commit": False}
                                        for i, s in enumerate(self.rec.steps[-9:], max(1, len(self.rec.steps) - 8))]})

    def finish(self):
        if not self.on:
            return "warn", "I wasn't watching"
        self.on = False
        self._stop.set()
        if self._watch is not None:
            self._watch.disarm()
        self.rec.leave_box()
        self.stage.set(mode="", queue=None)
        steps = self.rec.steps
        log.info("watched %d step(s)", len(steps))
        if not any(s["do"] not in ("open", "focus") for s in steps):
            return "warn", "I didn't see you do anything I could repeat"
        self.kit.last_done = {"words": self.name or "what you showed me", "app": "", "taught": True,
                              "queues": [{"goal": self.name.capitalize() or "What you showed me", "steps": steps}]}
        if self.name:
            return self.kit.name_last(self.name)
        return "say", f"Got it, {len(steps)} steps. Say “call that” and a name"
