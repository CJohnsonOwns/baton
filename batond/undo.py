"""The action ledger: what Baton did, step by step, and how to take each step back.

It works like the paper trail of a careful assistant: before anything is changed, what was there is noted
down. "Undo what you just did" plays those notes backwards, as an ordinary queue you can watch and stop.
Some things have no way back (a message that was sent), and then it says so instead of pretending.

Kept in memory only: it holds what your text boxes said before.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Optional

KEEP = 120
FRESH = 1800.0              # older than this and "what you just did" no longer means it


@dataclass
class Entry:
    group: str                              # everything done for one request has the same one
    what: str                               # "Typed 40 characters into "Notes""
    back: list = field(default_factory=list)        # steps that put it right
    call: Optional[Callable[[], str]] = None        # or something done here directly (a file, the clipboard)
    why: str = ""                           # why it can't be taken back
    at: float = field(default_factory=time.monotonic)


class Ledger:
    def __init__(self):
        self._lock = threading.Lock()
        self.rows: deque[Entry] = deque(maxlen=KEEP)
        self.undoing = False                # what undo itself does is not written down

    def add(self, group: str, what: str, back: Optional[list] = None, call=None, why: str = "") -> None:
        if self.undoing:
            return
        with self._lock:
            self.rows.append(Entry(group, what, back or [], call, why))

    def last(self, whole: bool = True, mine: str = "") -> list[Entry]:
        """The entries of the latest request, newest first (or only the very last one). `mine`: only of this session's."""
        with self._lock:
            rows = [e for e in self.rows if time.monotonic() - e.at < FRESH and e.group.startswith(mine)]
            if not rows:
                return []
            return [e for e in reversed(rows) if e.group == rows[-1].group] if whole else [rows[-1]]

    def drop(self, entries: list[Entry]) -> None:
        with self._lock:
            for e in entries:
                try:
                    self.rows.remove(e)
                except ValueError:
                    pass

    def brief(self, n: int = 12) -> str:
        with self._lock:
            rows = list(self.rows)[-n:]
        return "\n".join(f"- {e.what}" + ("" if e.back or e.call else f" (no way back: {e.why})") for e in rows)


def take_back(ledger: Ledger, ex, whole: bool = True, mine: str = "", **more) -> tuple[bool, str]:
    """Undo the latest request. Returns (did everything come back, what to say). `mine`: whose, for a session: it can
    only take back what it did itself."""
    rows = ledger.last(whole, mine)
    if not rows and mine and ledger.last():
        return False, "There's nothing recent of yours to undo. The last thing was done for somebody else"
    if not rows:
        return False, "There's nothing recent of mine to undo"
    undone, stuck = [], []
    ledger.undoing = True
    try:
        for e in rows:
            if not e.back and e.call is None:
                stuck.append(e)
                continue
            try:
                if e.call is not None:
                    e.call()
                else:
                    r = ex.run("Undo: " + e.what[:60], e.back, trusted=True, **more)
                    if r["status"] in ("cancelled", "user_said", "taken_over"):
                        ledger.drop(undone)
                        return False, "Stopped undoing"
                    if r["status"] != "done":
                        e.why = r.get("reason", "")
                        stuck.append(e)
                        continue
                undone.append(e)
            except Exception as err:
                e.why = str(err)
                stuck.append(e)
    finally:
        ledger.undoing = False
    ledger.drop(rows)
    if not undone:
        return False, f"I can't take that back: {stuck[0].what[:1].lower() + stuck[0].what[1:]}"
    text = f"Undone: {undone[0].what[:1].lower() + undone[0].what[1:]}" + (f" and {len(undone) - 1} more" if len(undone) > 1 else "")
    if stuck:
        text += f". Not this: {stuck[0].what[:1].lower() + stuck[0].what[1:]}"
    return not stuck, text
