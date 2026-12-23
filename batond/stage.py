"""Stage: everything the overlay draws, kept as one small dictionary.

The queue on screen and the queue being executed are the same object; this is where it lives.
Any thread may change it; subscribers (the overlay) get the whole state again on each change.
"""
from __future__ import annotations

import asyncio
import copy
import threading
import time
from typing import Any, Optional


class Stage:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._rev = 0
        self._subs: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = []
        self._timers: dict[str, threading.Timer] = {}
        self.state: dict[str, Any] = {
            "queue": None,     # {goal, status, note, steps:[{n, say, status, detail}]}
            "bubble": None,    # {text, tone}
            "marks": [],       # [{id, rect, kind, label}]
            "hints": [],       # [{n, rect}]
            "notes": [],       # [{text, done}]
            "layers": [],      # [{id, svg}] raw SVG in screen pixels
            "ear": {"state": "off", "text": "", "key": ""},
            "card": None,      # {id, title, blocks}: a fuller answer (cards.py)
            "timers": [],      # [{id, name, ends (epoch ms), total (s), ringing}]
            "floor": 0,        # epoch ms until which no key and no phrase is needed; 0 = closed
            "mic": False,      # latched open by the talk key: everything said is for Baton until it is tapped again
            "mode": "",        # "dictating", "watching": something that stays on until told to stop
            "jobs": [],        # [{id, name, started (epoch ms)}]: what is being done in the background
            "next": [],        # [{id, name}]: what is waiting its turn
            "line": [],        # names of the sessions waiting for the one at the wheel (wheel.py)
            "errand": None,    # {id, who, goal}: a session's errand that is being done (errand.py)
            "thinking": "",    # who is working out what to do next ("Baton", "Opus 5.6", "Claude Code"), while nothing moves (thinking.py)
            "look": "",        # how the light around the icon moves with the voice (looks.py)
        }

    # -- subscriptions ---------------------------------------------------------------------
    def subscribe(self, loop: asyncio.AbstractEventLoop) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=64)
        with self._lock:
            self._subs.append((loop, q))
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._subs = [(l, x) for l, x in self._subs if x is not q]

    @property
    def watchers(self) -> int:
        return len(self._subs)

    def snapshot(self) -> dict:
        with self._lock:
            s = copy.deepcopy(self.state)
            s["rev"] = self._rev
            return s

    def _changed(self) -> None:
        self._rev += 1
        snap = copy.deepcopy(self.state)
        snap["rev"] = self._rev
        for loop, q in list(self._subs):
            def put(q=q, snap=snap):
                if q.full():
                    try:
                        q.get_nowait()
                    except Exception:
                        pass
                q.put_nowait(snap)
            try:
                loop.call_soon_threadsafe(put)
            except RuntimeError:
                pass

    def voice(self, levels: list[int]) -> None:
        """How the voice sounds this instant, fifty times a second: too often for the whole state, and worthless a
        moment later, so it goes out by itself and is dropped if the overlay is behind."""
        for loop, q in list(self._subs):
            def put(q=q):
                if q.qsize() < 4:
                    q.put_nowait({"voice": levels})
            try:
                loop.call_soon_threadsafe(put)
            except RuntimeError:
                pass

    # -- writers ---------------------------------------------------------------------------
    def set(self, **changes: Any) -> None:
        with self._lock:
            self.state.update(changes)
            self._changed()

    def touch(self) -> None:
        with self._lock:
            self._changed()

    def bubble(self, text: Optional[str], tone: str = "act", ttl: Optional[float] = None) -> None:
        """The caption that rides at the cursor. ttl clears it after that many seconds."""
        with self._lock:
            self.state["bubble"] = {"text": text, "tone": tone} if text else None
            self._changed()
        self._expire("bubble", ttl, lambda: self._clear_bubble(text))

    def _clear_bubble(self, text: Optional[str]) -> None:
        with self._lock:
            b = self.state["bubble"]
            if b and b["text"] == text:
                self.state["bubble"] = None
                self._changed()

    def mark(self, mark_id: str, rect, kind: str = "target", label: str = "", ttl: Optional[float] = None) -> None:
        with self._lock:
            self.state["marks"] = [m for m in self.state["marks"] if m["id"] != mark_id]
            self.state["marks"].append({"id": mark_id, "rect": list(rect), "kind": kind, "label": label})
            self._changed()
        self._expire("mark:" + mark_id, ttl, lambda: self.unmark(mark_id))

    def unmark(self, mark_id: Optional[str] = None, prefix: Optional[str] = None) -> None:
        with self._lock:
            before = len(self.state["marks"])
            if mark_id is None and prefix is None:
                self.state["marks"] = []
            else:
                self.state["marks"] = [m for m in self.state["marks"]
                                       if not (m["id"] == mark_id or (prefix and m["id"].startswith(prefix)))]
            if len(self.state["marks"]) != before:
                self._changed()

    def hints(self, items: list[dict]) -> None:
        self.set(hints=items)

    def ear(self, state: str, text: str = "") -> None:
        with self._lock:
            self.state["ear"] = {**self.state["ear"], "state": state, "text": text}
            self._changed()

    def _expire(self, key: str, ttl: Optional[float], fn) -> None:
        old = self._timers.pop(key, None)
        if old:
            old.cancel()
        if ttl:
            t = threading.Timer(ttl, fn)
            t.daemon = True
            self._timers[key] = t
            t.start()

    def later(self, key: str, ttl: float, fn) -> None:
        self._expire(key, ttl, fn)


def now() -> float:
    return time.monotonic()
