"""What one caller has been shown, so that what it says about the screen still means the same thing a moment later.

A model reads the screen, thinks for a few seconds, then writes "click 12, then type". Meanwhile a notification has
arrived, a list has grown by a line, or another window has come to the front. So for each caller Baton remembers:

  * a number for every control, which it keeps for as long as it exists: [12] is the same button in every receipt,
    even after ten new lines have appeared above it;
  * the window it was last shown, because that is the one its keys are for;
  * what it has already read, so that a receipt only needs to say what changed.

It works like coat-check tickets: the number belongs to the coat, not to the hook it happens to hang on.
"""
from __future__ import annotations

import threading
from collections import OrderedDict, defaultdict, deque
from typing import Optional

from .locate import Found, Locator, find
from .uia import El, Snapshot, _clip

WINDOWS = 8         # how many windows' numbers are remembered at once


class Sight:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.views: OrderedDict[int, Snapshot] = OrderedDict()      # window -> as it was last shown
        self.last: Optional[Snapshot] = None
        self._next = 1
        self._whole: set[int] = set()       # windows shown in full, nothing left out
        self.upto: Optional[int] = None     # how many things had been done (wheel.py, Moves) when it last looked; None = it never has

    @staticmethod
    def _who(e: El) -> tuple:
        return e.role, e.name, e.aid, e.group

    @property
    def aim(self) -> int:
        return self.last.hwnd if self.last is not None else 0

    def number(self, snap: Snapshot) -> None:
        """Give every control the number this caller knows it by; new ones get the next number."""
        with self._lock:
            if snap.numbered == id(self):
                return
            known: dict[tuple, deque] = defaultdict(deque)
            before = self.views.get(snap.hwnd)
            for e in before.els if before is not None else ():
                if e.num:
                    known[self._who(e)].append(e.num)
            for e in snap.els:
                e.num = 0
                if e.interactive or e.name:
                    same = known.get(self._who(e))
                    if same:
                        e.num = same.popleft()
                    else:
                        e.num, self._next = self._next, self._next + 1
            snap.numbered = id(self)

    def show(self, snap: Snapshot, limit: Optional[int] = None) -> None:
        """This is what the caller is looking at now. `limit`: how many lines of it were sent."""
        with self._lock:
            self.number(snap)
            self.views[snap.hwnd] = self.last = snap
            self.views.move_to_end(snap.hwnd)
            while len(self.views) > WINDOWS:
                self._whole.discard(self.views.popitem(last=False)[0])
            if limit is not None:
                (self._whole.add if sum(1 for e in snap.els if snap._shown(e)) <= limit and not snap.truncated else self._whole.discard)(snap.hwnd)

    def forget(self) -> None:
        """Somebody new is looking: the numbers stay good, but nothing counts as already read."""
        with self._lock:
            self._whole.clear()

    def find(self, n: int) -> tuple[Optional[Snapshot], Optional[El]]:
        with self._lock:
            for snap in reversed(self.views.values()):
                for e in snap.els:
                    if e.num == n:
                        return snap, e
        return None, None

    def resolve(self, snap: Snapshot, loc: Locator) -> Found:
        """Like `find`, but a number means the control that was shown with it, wherever it is by now."""
        if loc.ref is None or loc.name:
            return find(snap, loc)
        self.number(snap)
        hit = next((e for e in snap.els if e.num == loc.ref), None)
        if hit is not None:
            return Found(el=hit, score=1.0)
        view, was = self.find(loc.ref)
        if was is None:
            return Found()
        # Its name has changed ("Play" is "Pause" now): the same kind of control in the very same place is still it.
        if view.hwnd == snap.hwnd:
            same = [e for e in snap.els if e.role == was.role and (e.aid == was.aid if was.aid else True)
                    and abs(e.rect[0] - was.rect[0]) + abs(e.rect[1] - was.rect[1]) <= 6]
            if len(same) == 1:
                return Found(el=same[0], score=1.0)
        return Found(near=[was])

    def changes(self, snap: Snapshot, limit: int = 110) -> str:
        """The screen for a receipt: the whole window the first time, afterwards only what is different."""
        with self._lock:
            before = self.views.get(snap.hwnd) if snap.hwnd in self._whole else None
            self.number(snap)
            new = {e.num: e.line() for e in snap.els if snap._shown(e)}
            old = {e.num: e.line() for e in before.els if before._shown(e)} if before is not None else {}
            diff = [line for n, line in new.items() if old.get(n) != line]
            if before is None or len(diff) > max(12, 0.6 * len(new)) or len(new) > limit:
                self.show(snap, limit)
                return snap.text(limit=limit)
            self.show(snap, limit)
            gone = [n for n in old if n not in new]
            out = [f'window "{_clip(snap.title, 90)}" ({snap.app}) #{snap.hwnd}, as you last saw it' + (" except:" if diff or gone else ", nothing changed")]
            if snap.url() and snap.url() != before.url():
                out.append("address: " + _clip(snap.url(), 160))
            out += ["  " + line for line in diff]
            if gone:
                out.append("gone: " + " ".join(f"[{n}]" for n in gone[:40]) + (" and more" if len(gone) > 40 else ""))
            if diff or gone:
                out.append(f"the other {len(new) - len(diff)} controls are unchanged and keep their numbers (look shows them all)")
            return "\n".join(out)
