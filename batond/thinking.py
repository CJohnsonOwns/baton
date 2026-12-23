"""Is anybody thinking right now, and who?

A model that works out its next move looks exactly like a program that has gone to sleep: nothing on the screen moves.
So this keeps an eye on everyone who may be thinking for you and tells the overlay, which sends a spark around the icon
for as long as it lasts. A plain question ten times a second, answered from memory: it reads nothing and asks nobody.
"""
from __future__ import annotations

import threading
import time
from typing import Any

EVERY = 0.1
LINGER = 15.0       # a session that has not called for this long may just as well be done: it doesn't say so


class Thinking:
    def __init__(self, stage: Any, ex: Any, kit: Any, interp: Any):
        self.stage, self.ex, self.kit, self.interp = stage, ex, kit, interp

    def start(self) -> None:
        threading.Thread(target=self._watch, name="baton-thinking", daemon=True).start()

    def _watch(self) -> None:
        while True:
            self.tell()
            time.sleep(EVERY)

    def tell(self) -> None:
        try:
            who = self.who()
        except Exception:                           # something changed under our eyes: the next look is in a moment
            return
        if who != self.stage.state["thinking"]:
            self.stage.set(thinking=who)

    def who(self) -> str:
        """The name of whoever is thinking, or ""."""
        ex, brain, errands = self.ex, getattr(self.kit, "brain", None), getattr(self.kit, "errands", None)
        if self.interp is not None and self.interp.sorting:
            return "Baton"                          # whether that was meant for it
        helper = brain.line.nice if getattr(brain, "senior", False) else "Baton"
        if ex.busy():
            it = ex.cur
            if it.live is None or it.live.closed or it.status != "running" or not it.steps or any(s.status in ("active", "pending") for s in it.steps):
                return ""                           # the hands are at work
            return helper if it.owner == "brain" else it.who.name if it.owner != "errand" else "Baton"     # it has caught up with a plan that is still being written
        if brain is not None and brain.state == "thinking":
            return helper
        if errands is not None and errands.current is not None:
            return "Baton"
        turn = ex.wheel.between()
        return turn.who.name if turn is not None and (turn.calls or time.monotonic() - turn.last < LINGER) else ""
