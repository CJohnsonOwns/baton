"""One session at the wheel.

Several agent sessions share this PC's one mouse. The executor plays one queue at a time, but a job is many queues with
thinking in between, and in one of those pauses another session could slip in, move the windows and leave the first one
working from a picture that is no longer true. So a session has the wheel for its job, and the others wait in line.

Like a barber's chair: you don't lose it because you stop to think for a moment, only when you leave, or have plainly
gone. Then the next in line sits down.

  * A turn begins with the first thing that needs the hands. It ends when the session says so (`last`), stops calling
    for IDLE seconds, ends its connection, or its program is gone. An errand keeps it from beginning to end.
  * The wait is part of the call, so nobody has to ask again and again. Whoever gives up waiting keeps their place for
    a while.
  * The user is not in the line. What they say goes first, always; while it is being done, everybody waits.
  * Looking and reading need no turn.
"""
from __future__ import annotations

import ctypes
import logging
import re
import struct
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, NamedTuple, Optional

log = logging.getLogger("baton.wheel")

IDLE = 45.0         # a session that has not called for this long has left.
AFTER = 15.0        # the same after an errand that was done to the end
KEPT = 180.0        # how long the place in line of someone who gave up waiting stays theirs


class Caller(NamedTuple):
    """Who is calling. `key` tells one session from another; "" = there is no telling."""
    key: str
    name: str = "A session"
    pid: int = 0


USER = Caller("user", "the user")


# ---- who is that? ----------------------------------------------------------------------------------------

NAMES = ((re.compile(r"codex", re.I), "Codex"), (re.compile(r"claude[-_ ]?code|^claude$", re.I), "Claude Code"), (re.compile(r"claude", re.I), "Claude"),
         (re.compile(r"gemini", re.I), "Gemini"), (re.compile(r"cursor", re.I), "Cursor"))


def nice(name: str, title: str = "") -> str:
    """A client's name as a person would say it."""
    for rx, said in NAMES:
        if rx.search(name or ""):
            return said
    t = re.sub(r"[-_]+", " ", title or name or "").strip()
    return (t[:1].upper() + t[1:])[:24] or "A session"


def owner_of_port(port: int, server_port: int) -> int:
    """The program at the other end of a connection from this PC to this PC. A caller that sends no session id can still
    be told apart by it, and it tells when a caller has crashed. 0 = not found."""
    try:
        size = ctypes.c_ulong(0)
        table = ctypes.windll.iphlpapi.GetExtendedTcpTable
        table(None, ctypes.byref(size), False, 2, 5, 0)
        for _ in range(3):
            buf = ctypes.create_string_buffer(size.value + 4096)
            size = ctypes.c_ulong(len(buf))
            if table(buf, ctypes.byref(size), False, 2, 5, 0) == 0:
                break
        else:
            return 0
        swap = lambda p: ((p & 0xFF) << 8) | (p >> 8 & 0xFF)
        rows = struct.unpack_from("<I", buf, 0)[0]
        for _, _, here, _, there, pid in struct.iter_unpack("<6I", buf.raw[4:4 + rows * 24]):
            if swap(here) == port and swap(there) == server_port:
                return pid
    except Exception:
        log.debug("could not tell who is calling", exc_info=True)
    return 0


def alive(pid: int) -> bool:
    if not pid:
        return True                             # unknown: assume so
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(0x00101000, False, pid)   # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
    if not h:
        return ctypes.get_last_error() == 5     # not allowed to look at it: then it is there
    try:
        return k.WaitForSingleObject(ctypes.c_void_p(h), 0) == 0x102
    finally:
        k.CloseHandle(ctypes.c_void_p(h))


# ---- what the hands have done, and for whom ------------------------------------------------------------------

@dataclass
class Move:
    n: int
    who: Caller
    goal: str
    at: float = field(default_factory=time.monotonic)

    def told(self) -> str:
        return f'the user had Baton do "{self.goal}"' if self.who.key == USER.key else f'{self.who.name} did "{self.goal}"'


class Moves:
    """The last things that were done, numbered, so a caller can be told what happened since it last looked."""

    def __init__(self) -> None:
        self.n = 0
        self.rows: deque[Move] = deque(maxlen=40)

    def add(self, who: Caller, goal: str) -> None:
        self.n += 1
        self.rows.append(Move(self.n, who, goal))

    def since(self, n: int, but: str) -> list[Move]:
        """Everything done for somebody else after number n."""
        return [m for m in self.rows if m.n > n and m.who.key != but]


# ---- the turn, and the line -----------------------------------------------------------------------------------

@dataclass
class Turn:
    who: Caller
    doing: str
    errand: Any = None              # it is held by this errand, from beginning to end
    since: float = field(default_factory=time.monotonic)
    last: float = field(default_factory=time.monotonic)
    calls: int = 0                  # calls of theirs that are going on right now
    resting: bool = False           # its errand was done to the end, so there is probably nothing more to come


@dataclass
class Place:
    who: Caller
    doing: str
    errand: Any = None
    here: int = 0                   # calls waiting in it right now; 0 = they went away and may come back
    left: float = 0.0
    sent_away: str = ""


@dataclass(eq=False)
class Word:
    """Something the user said while a session was only thinking: it gets it with its next call."""
    said: str
    pointing: str = ""
    note: str = ""
    aside: bool = False             # only good to know: it stops nothing
    at: float = field(default_factory=time.monotonic)


class No(NamedTuple):
    """Why somebody can't have the wheel."""
    how: str                        # "waiting", "stopped", "errand" (their own is still going) or "gone"
    why: str


class Wheel:
    def __init__(self, user: Callable[[], str] = lambda: "", changed: Callable[[list], None] = lambda names: None,
                 alive: Callable[[int], bool] = alive):
        self.user, self.changed, self.alive = user, changed, alive
        self._cv = threading.Condition(threading.RLock())
        self.turn: Optional[Turn] = None
        self.line: list[Place] = []
        self._first: set[str] = set()           # sessions that are acting on something the user said
        self.stopped: dict[str, str] = {}       # key -> what the user said while that session was only thinking
        self.words: dict[str, list[Word]] = {}  # key -> what was said for that session and has not reached it yet
        self._own = 0                           # things the user asked for that are being done right now
        self._shown: list = []
        self._n = 0
        self._looked = 0.0

    # -- the user, who never waits ------------------------------------------------------------------------
    def __enter__(self) -> "Wheel":
        """`with wheel:` around everything done for the user directly."""
        with self._cv:
            self._own += 1
        return self

    def __exit__(self, *a) -> None:
        with self._cv:
            self._own -= 1
            self._cv.notify_all()

    def _users(self) -> str:
        return self.user() or ("what they just asked for" if self._own else "")

    # -- taking it -------------------------------------------------------------------------------------------
    def nobody(self) -> Caller:
        """A caller there is no telling apart from others: every call of theirs is a job of its own."""
        with self._cv:
            self._n += 1
            return Caller(f"?{self._n}")

    def take(self, who: Caller, doing: str, patience: float, gone: Callable[[], bool] = lambda: False, errand: Any = None) -> Optional[No]:
        """None: it is yours (say `done` when the call is over). Otherwise why not, after waiting that long."""
        with self._cv:
            said = self.stopped.pop(who.key, None)
            if said is not None:
                return No("stopped", said)
            place = next((p for p in self.line if p.who.key == who.key and p.errand is errand), None)
            if place is None:
                place = Place(who, doing, errand)
                self.line.append(place)
            if who.key in self._first:
                self.line.remove(place)
                self.line.insert(0, place)
            place.here, place.doing = place.here + 1, doing
            end = time.monotonic() + patience
            try:
                while True:
                    if place.sent_away:
                        return No("stopped", place.sent_away)
                    if gone():
                        place.left = -1.0
                        return No("gone", "")
                    t = self.turn
                    if t is not None and t.who.key == who.key and t.errand is not None and t.errand is not errand:
                        place.left = -1.0
                        return No("errand", t.doing)
                    if self._free(place) and not self._users():
                        self._sit(place)
                        return None
                    self._show()
                    left = end - time.monotonic()
                    if left <= 0:
                        place.left = time.monotonic()
                        return No("waiting", self._why(place))
                    self._cv.wait(min(left, 0.2))
            finally:
                place.here -= 1
                if place in self.line and not place.here and (place.sent_away or place.left < 0 or self.turn is not None and self.turn.who.key == who.key and self.turn.errand is errand):
                    self.line.remove(place)
                self._show()

    def _sit(self, place: Place) -> None:
        t = self.turn
        if t is None or t.who.key != place.who.key or t.errand is not place.errand:
            if t is not None:
                log.info("%s has left the wheel (%s)", t.who.name, "gone" if not self.alive(t.who.pid) else f"quiet for {time.monotonic() - t.last:.0f} s")
            t = self.turn = Turn(place.who, place.doing, place.errand)
        t.doing, t.resting = place.doing, False
        t.calls += 1
        self._first.discard(place.who.key)

    def _free(self, place: Place) -> bool:
        t = self.turn
        if t is not None and t.who.key == place.who.key:
            return True
        between = t is not None and place.who.key in self._first and t.errand is None and not t.calls
        if t is not None and not between and not self._left(t):
            return False
        return next((p for p in self.line if p.here), None) is place

    def _left(self, t: Turn) -> bool:
        """Has whoever had it gone?"""
        now = time.monotonic()
        if t.errand is None and not t.calls and now - t.last > IDLE:
            return True
        if now - self._looked > 1.0:            # (asking Windows is cheap, but not twenty times a second)
            self._looked = now
            if not self.alive(t.who.pid):
                t.last, t.calls = now - IDLE - 1, 0
                if t.errand is not None:
                    t.errand.stop("cancelled", "the session it was for has closed")
                    return False                # it lets go by itself
                return True
        return False

    def _why(self, place: Place) -> str:
        now, users, t = time.monotonic(), self._users(), self.turn
        if users:
            return f"the user comes first, and Baton is busy with {users}"
        ahead = [p for p in self.line[:self.line.index(place)] if p.here]
        if t is None or self._left(t):
            return f"{ahead[0].who.name} was first in line" if ahead else "somebody else was quicker"
        what = f'{t.who.name} has the wheel ({"an errand: " if t.errand is not None else ""}"{t.doing}", for {_ago(now - t.since)} now'
        what += ")" if t.calls or t.errand is not None else f", last heard of {_ago(now - t.last)} ago)"
        return what + (f", and {len(ahead)} more before you" if ahead else "; you are next")

    # -- keeping it, and letting go ------------------------------------------------------------------------------
    def done(self, who: Caller, last: bool = False) -> None:
        """A call of theirs is over. The turn goes on unless it was the last."""
        with self._cv:
            t = self.turn
            if t is not None and t.who.key == who.key:
                t.calls, t.last = max(0, t.calls - 1), time.monotonic()
                if (last or who.key.startswith("?")) and not t.calls:
                    self.turn = None
                self._cv.notify_all()

    def errand_over(self, errand: Any, soon: bool = False) -> None:
        """The errand is over, but not yet the job of the session that sent it: it goes on from the report. `soon`: there is
        probably nothing left to do, so the next in line need not wait long."""
        with self._cv:
            t = self.turn
            if t is not None and t.errand is errand:
                t.errand, t.calls, t.last, t.resting = None, 0, time.monotonic() - (IDLE - AFTER if soon else 0), soon
            self._cv.notify_all()

    def spoken(self, who: Caller) -> None:
        """This session has just been given the user's own words to act on: it goes first, as they would."""
        with self._cv:
            self._first.add(who.key)

    def touch(self, who: Caller) -> None:
        """They looked or read: still at it."""
        t = self.turn
        if t is not None and t.who.key == who.key:
            t.last = time.monotonic()

    def leave(self, key: str) -> bool:
        """They have gone, or don't want it any more: their turn and their place in line are free."""
        with self._cv:
            self.stopped.pop(key, None)
            left = [w for w in self.words.pop(key, []) if not w.aside]
            if left:                            # (somebody is still waiting to see whether these arrive)
                self.words[key] = left
            had = self.turn is not None and self.turn.who.key == key
            if had:
                errand, self.turn = self.turn.errand, None
                if errand is not None:
                    errand.stop("cancelled", "the session it was for took it back")
            for p in [p for p in self.line if p.who.key == key]:
                p.sent_away = "the session took it back"
                if p.errand is not None:
                    p.errand.stop("cancelled", "the session it was for took it back")
                if not p.here:
                    self.line.remove(p)
            self._show()
            self._cv.notify_all()
            return had

    def stop(self, words: str = "stop") -> str:
        """The user said stop. Whoever had the wheel loses it, and nothing that was waiting starts by itself after that.
        Returns who it was."""
        with self._cv:
            t, self.turn = self.turn, None
            now = time.monotonic()
            self.words.clear()
            if t is not None and t.errand is None and not t.calls and now - t.last <= IDLE:
                self.stopped[t.who.key] = "the user said stop after your last queue"
            for p in self.line:
                p.sent_away = "the user said stop while you were waiting, so nothing starts by itself. It may not have been meant for you"
                if p.errand is not None:
                    p.errand.stop("stopped", "the user said stop before it began")
            self.line = [p for p in self.line if p.here]
            self._show()
            self._cv.notify_all()
            return t.who.name if t is not None and (t.errand is not None or t.calls or now - t.last <= IDLE) else ""

    def at_it(self) -> Optional[Turn]:
        """The session that is in the middle of a job right now, thinking or acting."""
        t = self.turn
        return t if t is not None and (t.errand is not None or t.calls or time.monotonic() - t.last <= IDLE) else None

    def between(self) -> Optional[Turn]:
        """The session that has the wheel and is thinking about its next queue, if there is one that can be told apart."""
        t = self.at_it()
        return t if t is not None and t.errand is None and not t.resting and not t.who.key.startswith("?") else None

    # -- what is said to a session that is only thinking --------------------------------------------------------------
    def keep(self, key: str, word: Word) -> None:
        with self._cv:
            self.words[key] = (self.words.get(key, []) + [word])[-6:]
            t = self.turn
            if t is not None and t.who.key == key and not word.aside:
                t.last = time.monotonic()       # there is something for it to do: its turn isn't over yet

    def hear(self, key: str, asides: bool = False) -> list[Word]:
        """What has been said for this session since it last called. Without `asides`, only if there is something to act on."""
        with self._cv:
            ws = self.words.get(key, [])
            if not ws or not asides and all(w.aside for w in ws):
                return []
            return self.words.pop(key)

    def take_back(self, key: str, word: Word) -> bool:
        """It never came for it: somebody else will have to. False if it has been delivered."""
        with self._cv:
            ws = self.words.get(key, [])
            if word not in ws:
                return False
            ws.remove(word)
            if not ws:
                del self.words[key]
            return True

    # -- showing ----------------------------------------------------------------------------------------------------
    def waiting(self) -> list[Place]:
        return [p for p in self.line if p.here and not p.sent_away]

    def _show(self) -> None:
        now = time.monotonic()
        self.line = [p for p in self.line if p.here or p.left > 0 and now - p.left < KEPT]
        names = [p.who.name for p in self.waiting() if self.turn is None or p.who.key != self.turn.who.key]
        if names != self._shown:
            self._shown = names
            self.changed(names)

    def brief(self) -> dict:
        with self._cv:
            t = self.at_it()
            return {"has_it": t.who.name if t else "", "doing": t.doing if t else "", "errand": bool(t and t.errand is not None), "waiting": [p.who.name for p in self.waiting()]}


def _ago(s: float) -> str:
    return f"{s:.0f} s" if s < 90 else f"{s / 60:.0f} min"
