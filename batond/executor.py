"""The executor owns the present.

A caller posts an intention: a goal and a short queue of steps. Each step is a small closed
loop (find the control, wait for it, act, check what was expected). The queue is drawn on
screen while it plays, the human can pause, skip, redirect or cancel it at any instant, and
the run stops at the first thing nobody planned for. The caller gets back a receipt: what
happened, and what is on screen now.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from . import eyes, hands, uia, winman
from .locate import Found, Locator, find, name_score, parse, says
from .stage import Stage
from .undo import Ledger
from .wheel import USER, Caller, Moves, Wheel

# Control names that suggest an effect which can't be taken back. A backstop only: the
# caller is expected to mark such steps itself with commit=true.
TRIPWIRE = re.compile(
    r"\b(send|delete|remove|erase|pay|buy|purchase|order|checkout|submit|post|publish|format|"
    r"uninstall|discard|empty|permanently|transfer|sign out|log out|shut ?down|restart|reset|wipe|"
    r"unsubscribe|deactivate|confirm)\b", re.I)
RISKY_KEYS = {"delete", "del", "shift+delete", "shift+del", "alt+f4", "ctrl+enter"}

log = logging.getLogger("baton")

ACTIONS = {"open", "focus", "click", "double_click", "right_click", "hover", "fill", "type",
           "press", "scroll", "drag", "stroke", "wait", "window", "volume", "layout", "guide", "revert"}
# Where Enter sends something, or runs it: chats, mail, terminals and coding sessions.
CHATTY_APP = re.compile(r"claude|chatgpt|codex|cursor|slack|discord|teams|whatsapp|telegram|signal|messenger|element|skype|zoom|outlook|^olk|thunderbird|"
                        r"phoneexperiencehost|windowsterminal|openconsole|conhost|powershell|pwsh|^cmd\.exe|wezterm|alacritty|mintty|putty|warp", re.I)
CHATTY_PAGE = re.compile(r"\b(claude|chatgpt|gemini|copilot|grok|perplexity|gmail|inbox|outlook|messenger|messages|whatsapp|discord|slack|teams|telegram|chat)\b", re.I)
NEW_PAGE = {"ctrl+n", "control+n", "ctrl+t", "control+t"}
ENTERS = {"enter", "return", "ctrl+enter", "ctrl+return", "control+enter", "alt+enter"}
QUIET_KEYS = re.compile(r"^(?:(?:ctrl|shift|alt)\+)*(?:up|down|left|right|home|end|pageup|pagedown|pgup|pgdn|tab|esc|escape|f\d+|volumeup|volumedown|mute|"
                        r"playpause|nexttrack|prevtrack)$|^ctrl\+(?:c|a|f|s|z|y|p|l|t|n|o|0|plus|minus)$|^ctrl\+(?:alt|shift)\+z$|^win\+|^alt\+")
# What "never" can mean when a job is given limits: judged by the name of the control, or by the key.
NEVER = {"send": re.compile(r"\b(send|post|publish|submit|reply|share|tweet|forward)\b", re.I),
         "delete": re.compile(r"\b(delete|remove|erase|discard|trash|empty|wipe|uninstall|permanently)\b", re.I),
         "buy": re.compile(r"\b(buy|pay|purchase|order|checkout|check out|subscribe|donate|transfer)\b", re.I),
         "install": re.compile(r"\b(install|update now|run anyway|allow)\b", re.I),
         "sign": re.compile(r"\b(sign in|log in|sign out|log out|sign up)\b", re.I)}
# Said as an action of their own, these are all "window" with a state.
WINDOW_VERBS = {"close": "closed", "close_window": "closed", "minimize": "minimized", "minimise": "minimized",
                "maximize": "maximized", "maximise": "maximized", "restore": "restored", "move": "", "move_window": "",
                "arrange": "", "snap": ""}
URL = re.compile(r"^(https?://|www\.)\S+$|^[\w-]+(\.[\w-]+)*\.(com|org|net|io|dev|ai|gov|edu|co|uk|app|tv|me|info)(/\S*)?$", re.I)


class Halt(Exception):
    def __init__(self, status: str, reason: str = "", extra: Optional[dict] = None):
        super().__init__(reason)
        self.status, self.reason, self.extra = status, reason, extra or {}


class Retry(Exception):
    """The step was interrupted by a pause; do it again from the top once resumed."""


class SkipStep(Exception):
    pass


class Detour(Exception):
    """What the step's fallback was waiting for has shown up. `acted`: the step itself is already done."""
    def __init__(self, acted: bool):
        super().__init__("fallback")
        self.acted = acted


@dataclass
class Step:
    n: int
    do: str
    say: str = ""
    target: Optional[Locator] = None
    to: Optional[Locator] = None
    text: Optional[str] = None
    keys: Optional[str] = None
    direction: str = "down"
    amount: float = 5
    times: int = 1
    expect: Optional[dict] = None
    commit: bool = False
    timeout: float = 4.0
    clear: bool = True
    submit: bool = False
    status: str = "pending"      # pending, active, done, skipped, blocked
    detail: str = ""
    by_user: bool = False
    app: str = ""                # open: the app's everyday name, to find its window if it was already running
    seen: Optional[dict] = None  # the control this step's target turned out to be (role, name)
    state: str = ""              # window: minimized, maximized, restored, closed, back
    place: str = ""              # window: "left monitor", "right half", "top left of monitor 2"
    every: bool = False          # window: all of that program's windows, not just the front one
    level: Optional[int] = None  # volume: 0-100
    by: int = 0                  # volume: up or down by this much
    mute: Optional[bool] = None
    keep: bool = False           # scroll: go on until told to stop
    exact: bool = False          # wait: the full time, not "until the screen has settled"
    paths: Optional[list] = None # stroke: lists of points, one list for each press of the pen
    in_picture: bool = False     # stroke: the points are in pixels of the last picture from `see`
    drawn: int = 0               # stroke: how many are on the canvas, so a pause carries on from there
    window: str = ""             # the window this step is for, by name or #number; keys never go anywhere else
    pressed: int = 0             # press: how many of the times are done, so a pause carries on from there
    fallback: Optional[dict] = None     # {"when": expectation, "steps": [Step]}: a hiccup that was foreseen
    detoured: bool = False
    begun: bool = False          # it has been its turn: whatever became of it, the screen may be different

    def caption(self) -> str:
        if self.say:
            return self.say
        if self.do == "focus" and self.text and re.fullmatch(r"#\d+", self.text.strip()):       # a number means nothing to the user
            title = uia.window_title(int(self.text.strip()[1:]))
            self.say = f"Switch to {_short_title(title)}" if title else ""
            return self.say or "Switch windows"
        t = f"“{self.target.name}”" if self.target and self.target.name else (self.target.describe() if self.target else "")
        return {
            "open": f"Open {self.text or t}", "focus": f"Switch to {self.text or t}",
            "click": f"Click {t}", "double_click": f"Open {t}", "right_click": f"Right-click {t}",
            "hover": f"Point at {t}", "fill": f"Type into {t}", "type": "Type text",
            "press": f"Press {self.keys}", "scroll": f"Scroll {self.direction}",
            "drag": f"Drag {t}", "stroke": "Draw", "wait": "Wait", "window": self._window_caption(),
            "volume": "Set the volume", "layout": f"Arrange windows: {self.text or ''}", "guide": f"Your turn: click {t}",
            "revert": f"Put {t} back as it was",
        }.get(self.do, self.do).strip()

    def _window_caption(self) -> str:
        what = self.text or "this window"
        verb = {"minimized": "Minimize", "maximized": "Maximize", "restored": "Restore", "closed": "Close",
                "back": "Put back"}.get(self.state, "Move")
        return f"{verb} {what}" + (f" to {self.place}" if self.place else "")


def _short_title(title: str) -> str:
    """"Bookings | Harbour House - Google Chrome" -> "Bookings"."""
    return re.split(r" [-|–—•·] ", title.strip())[0][:40]


def same_state(have: str, want: str) -> bool:
    """A radio button is "selected" where a switch is "on", and a caller can't always know which it will be."""
    on, off = ("on", "selected", "checked", "true"), ("off", "unselected", "not selected", "unchecked", "false")
    have, want = have.lower(), want.lower()
    return have == want or want in on and have in on or want in off and have in off


@dataclass
class Intention:
    gen: int
    goal: str
    steps: list[Step]
    status: str = "running"
    note: str = ""
    go_all: bool = False
    amendments: list[str] = field(default_factory=list)
    started: float = field(default_factory=time.monotonic)
    pin: tuple = ()
    observe: Any = None
    live: Any = None             # a LiveQueue while the plan is still being written
    raw: list = field(default_factory=list)   # the steps as the caller wrote them
    tag: Any = None              # who is waiting for it, so a late "never mind" can't stop somebody else's queue
    owner: str = ""              # "brain" for the built-in session's own plans
    quiet: bool = False          # a one-step command: just do it, no checklist unless something goes wrong
    trusted: bool = False        # the user's own words turned into steps (or an undo): Enter goes where they are looking
    sight: Any = None            # what the caller has been shown (sight.py): what it means by [12]
    aim: Optional[int] = None    # the window it was looking at when it wrote this: keys are meant for that one, not for whatever is in front by now. 0 = any
    group: str = ""              # the request it belongs to, for undo
    limits: Optional[dict] = None       # {"only": [windows], "never": ["send", ...]}, agreed for the whole job
    job: Optional[dict] = None   # the job sheet it belongs to (work.py)
    page: Optional[tuple] = None        # the page that was in front when it asked for a new one
    who: Caller = USER           # who it is done for: the user (by voice), or one of the sessions
    whose: str = ""              # what the checklist says about that


class LiveQueue:
    """A plan that is played while it is still being written.

    The caller's model writes its plan one step at a time. Instead of waiting for the last word,
    each step is handed over the moment it is complete, and the first one is already playing
    while the rest arrive. Like a cook who starts chopping when the first line of the order comes
    off the printer.
    """

    def __init__(self, ex: "Executor", it: Intention):
        self.ex, self.it = ex, it
        self.raw: list[dict] = it.raw
        self.closed = False
        self.adopted = False
        self.broken = ""
        self.result: Optional[dict] = None
        self.done = threading.Event()
        self.dropped = ""            # stopped by the user before it got its turn
        self.playing = False
        self.created = self.touched = self.finished = time.monotonic()

    def goal(self, text: str) -> None:
        if text and text != self.it.goal:
            self.it.goal = text
            if self.playing:
                self.ex._show()

    def add(self, raw: dict) -> bool:
        if self.closed or self.broken:
            return False
        n = len(self.it.steps) + 1
        try:
            step = build_steps([raw])[0]
        except (ValueError, TypeError) as e:
            self.broken = str(e).replace("step 1:", f"step {n}:")
            self.closed = True
            return False
        step.n = n
        self.raw.append(raw)
        self.it.steps.append(step)
        self.touched = time.monotonic()
        if self.playing:
            self.ex._show()
        return True

    def close(self) -> None:
        self.closed = True

    def fits(self, raw_steps: list, who: str = USER.key) -> bool:
        if self.it.who.key != who or self.adopted or not self.raw or list(raw_steps[:len(self.raw)]) != self.raw:
            return False
        # A queue that finished a while ago belongs to an earlier request, however alike it looks.
        return not self.done.is_set() or time.monotonic() - self.finished < 20

    def finish(self, raw_steps: list) -> dict:
        """The complete plan has arrived by the normal route. Top up anything the live feed
        missed, then wait for the queue that is already playing."""
        self.adopted = True
        log.info("full plan arrived %.1f s after its first step; %d of %d steps had already been done",
                 time.monotonic() - self.created, sum(1 for s in self.it.steps if s.status == "done"), len(raw_steps))
        for raw in raw_steps[len(self.raw):]:
            if not self.add(raw):
                break
        self.closed = True
        self.done.wait()
        if self in self.ex._lives:
            self.ex._lives.remove(self)
        if self.broken:
            ran = sum(1 for s in self.it.steps if s.status == "done")
            raise ValueError(self.broken + (f" (the {ran} step(s) before it already ran)" if ran else ""))
        return self.result or {"status": "blocked", "reason": "the live queue ended without a result",
                               "steps": [], "amendments": []}

    def _run(self) -> None:
        try:
            if not self.ex._take_turn(60.0, lambda: bool(self.dropped)):
                self.result = {"status": "cancelled" if self.dropped else "busy",
                               "reason": self.dropped or "another queue kept playing", "steps": [], "amendments": []}
                return
            self.playing = True
            self.touched = max(self.touched, time.monotonic())
            self.result = self.ex._run_locked(self.it)
        except Exception as e:      # never leave a caller waiting on done
            self.result = {"status": "blocked", "reason": f"internal error: {e}", "steps": [], "amendments": []}
        finally:
            self.closed = True
            self.finished = time.monotonic()
            self.done.set()


MAX_PATHS, MAX_POINTS = 400, 6000


def _paths(i: int, given: Any) -> list[list[tuple[float, float]]]:
    """Check a drawing's points. Forgives one path given without its outer list."""
    say = f'step {i}: \'stroke\' needs "px_paths": a list of paths, each a list of [x, y] points, such as [[[10,20],[30,25]], [[50,50]]]'
    if not isinstance(given, list) or not given:
        raise ValueError(say)
    if all(isinstance(p, (list, tuple)) and len(p) == 2 and all(isinstance(v, (int, float)) for v in p) for p in given):
        given = [given]
    try:
        out = [[(float(x), float(y)) for x, y in path] for path in given if path]
    except (TypeError, ValueError):
        raise ValueError(say) from None
    if len(out) > MAX_PATHS or sum(map(len, out)) > MAX_POINTS:
        raise ValueError(f"step {i}: too much for one step; split it into several of at most {MAX_PATHS} paths and {MAX_POINTS} points")
    if not out:
        raise ValueError(say)
    return out


NAMED = ("open", "focus", "window", "layout")      # their target is a window, app or name, not a control


def _named(tgt: Any) -> str:
    return str(tgt.get("name") or tgt.get("window") or "") if isinstance(tgt, dict) else str(tgt)


def build_steps(raw: list[dict]) -> list[Step]:
    steps: list[Step] = []
    for i, r in enumerate(raw, 1):
        if not isinstance(r, dict):
            raise ValueError(f"step {i}: expected an object, got {type(r).__name__}")
        do = str(r.get("do", "")).lower().replace("-", "_").replace(" ", "_")
        do = {"doubleclick": "double_click", "rightclick": "right_click", "key": "press", "keys": "press",
              "launch": "open", "switch": "focus", "expect": "wait", "activate": "click", "tap": "click",
              "sketch": "stroke", "strokes": "stroke", "freehand": "stroke"}.get(do, do)
        state = str(r.get("state") or "").lower()
        if do in WINDOW_VERBS:
            state, do = state or WINDOW_VERBS[do], "window"
        if do not in ACTIONS:
            raise ValueError(f"step {i}: unknown action {r.get('do')!r}. Use one of: {', '.join(sorted(ACTIONS))}")
        tgt = r.get("target")
        if do in NAMED and tgt is None and r.get("window"):
            tgt = r["window"]
        s = Step(n=i, do=do, say=str(r.get("say") or ""), window="" if do in NAMED else str(r.get("window") or ""), fallback=_fallback(i, r.get("fallback")),
                 target=parse(tgt) if tgt is not None and do not in NAMED else None,
                 to=parse(r["to"]) if r.get("to") is not None else None,
                 text=r.get("text") if r.get("text") is not None else (_named(tgt) if do in NAMED and tgt is not None else None),
                 keys=r.get("keys"), direction=str(r.get("direction", "down")).lower(),
                 amount=float(r.get("amount", 5)), times=int(r.get("times", 1)),
                 expect=_norm_expect(r.get("expect")), commit=bool(r.get("commit", False)),
                 timeout=float(r.get("timeout", 6.0 if do == "open" else 4.0)),
                 clear=bool(r.get("clear", True)), submit=bool(r.get("submit", False)),
                 app=str(r.get("app") or ""), state=state, place=str(r.get("place") or r.get("to_place") or ""),
                 keep=bool(r.get("keep", False)), every=bool(r.get("all", False)), by=int(r.get("by", 0)), exact=bool(r.get("exact", False)),
                 level=int(r["level"]) if r.get("level") is not None else None,
                 mute=bool(r["mute"]) if r.get("mute") is not None else None)
        if do in ("click", "double_click", "right_click", "hover", "fill", "drag", "guide", "revert") and s.target is None:
            raise ValueError(f"step {i}: '{do}' needs a target")
        if do == "stroke":
            s.in_picture = r.get("px_paths") is not None
            s.paths = _paths(i, r.get("px_paths") if s.in_picture else r.get("paths"))
        if do in ("fill", "type") and s.text is None:
            raise ValueError(f"step {i}: '{do}' needs text")
        if do == "press":
            if not s.keys:
                raise ValueError(f"step {i}: 'press' needs keys, for example \"ctrl+s\"")
            hands.parse_combo(s.keys)
        if do in ("open", "focus") and not s.text:
            raise ValueError(f"step {i}: '{do}' needs a target (an app, file, address or window title)")
        if do == "window":
            s.state = {"minimize": "minimized", "maximize": "maximized", "restore": "restored", "close": "closed",
                       "normal": "restored", "fullscreen": "maximized"}.get(s.state, s.state)
            if s.state not in ("", "minimized", "maximized", "restored", "closed", "back"):
                raise ValueError(f"step {i}: window state must be minimized, maximized, restored, closed or back")
            if s.place and winman.parse_place(s.place) is None:
                raise ValueError(f'step {i}: place {s.place!r} not understood. Use words such as "left monitor", '
                                 f'"other monitor", "right half" or "top left of monitor 2"')
            if not s.state and not s.place:
                raise ValueError(f"step {i}: 'window' needs a state or a place")
        if do == "volume" and s.level is None and not s.by and s.mute is None:
            raise ValueError(f"step {i}: 'volume' needs level, by or mute")
        if do == "layout" and not s.text:
            raise ValueError(f"step {i}: 'layout' needs a name")
        if do == "drag" and s.to is None:
            raise ValueError(f"step {i}: 'drag' needs 'to'")
        if do == "wait" and s.expect is None and "seconds" not in r:
            raise ValueError(f"step {i}: 'wait' needs expect, or seconds")
        if do == "wait" and "seconds" in r:
            s.amount = float(r["seconds"])
        steps.append(s)
    return steps


def _fallback(i: int, f: Any) -> Optional[dict]:
    if not f:
        return None
    if not isinstance(f, dict) or not f.get("when") or not isinstance(f.get("do"), (list, dict)):
        raise ValueError(f'step {i}: fallback must be {{"when": expectation, "do": [steps]}}, for example '
                         '{"when": {"visible": "Replace"}, "do": [{"do": "click", "target": "Replace"}]}')
    steps = f["do"] if isinstance(f["do"], list) else [f["do"]]
    if not 1 <= len(steps) <= 6 or any(isinstance(s, dict) and s.get("fallback") for s in steps):
        raise ValueError(f"step {i}: a fallback is 1 to 6 plain steps")
    return {"when": _norm_expect(f["when"]), "steps": build_steps(steps)}


def _norm_expect(e: Any) -> Optional[dict]:
    if e is None or e == "" or e == {}:
        return None
    if isinstance(e, str):
        return {"text": e}
    if not isinstance(e, dict):
        raise ValueError("expect must be an object such as {\"window\": \"Save As\"}")
    known = {"window", "visible", "gone", "text", "state", "value", "changed", "any", "ready"}
    bad = set(e) - known
    if bad:
        raise ValueError(f"expect: unknown key {sorted(bad)[0]!r}. Use one of: {', '.join(sorted(known))}")
    if "any" in e:
        options = e["any"]
        if not isinstance(options, list) or not options:
            raise ValueError("any requires nonempty expectations")
        normalized = [_norm_expect(v) for v in options]
        if any(not v or "changed" in v for v in normalized):
            raise ValueError("any requires concrete expectations")
        e = dict(e, any=normalized)
    if "ready" in e and e["ready"] is not True:
        raise ValueError("ready requires true")
    return e


def _tag(say: str) -> str:
    """The few words that fit on a mark: what to do, without the why, and never half a word."""
    parts = [p.strip() for p in re.split(r"[:;.,(]\s|[:;.,(]$|\s[-–—]\s", (say or "").strip()) if p.strip()]
    short = next((p for p in parts if re.match(r"(?i)(?:now |then |and |first )*(?:double-?click|right-?click|click|press|type|choose|pick|select|open|tick|turn|drag|write|enter|scroll|hold)\b", p)), parts[0] if parts else "")
    if len(short) > 40:
        short = short[:40].rsplit(" ", 1)[0] + "…"
    return short or "Click here"

class Executor:
    def __init__(self, stage: Stage, auto_resume_s: float = 0.0, speed: float = 1.0):
        self.stage = stage
        self.speed = speed
        self.auto_resume_s = auto_resume_s      # used only when there is no ear to say "go" to
        self.gen = 0
        self.cur: Optional[Intention] = None
        self._run_lock = threading.Lock()
        self._cv = threading.Condition()
        self.paused: Optional[str] = None
        self._cancel: Optional[str] = None
        self._interrupt: Optional[dict] = None
        self._skip = False
        self._go = False
        self._commit_rect: Optional[tuple[int, int, int, int]] = None
        self._user_clicked = False
        self._heard: list[dict] = []            # utterances for the caller, oldest first
        self._heard_cv = threading.Condition()
        self._home_is: Optional[int] = None     # window we believe we're working in
        self._pid = 0                           # and the program it belongs to
        self._opens = ""                        # what the last step may bring to the front: "any" window, one of the "same" program, or none
        self._listening = 0                     # callers currently blocked in listen()
        self._paused_at = 0.0
        self._lives: list[LiveQueue] = []       # plans being played (or waiting to) while still being written
        self._fresh: Any = None                 # the last screen read, reused if it is a moment old
        self.layouts: Any = None                # winman.Layouts, set by __main__
        self.pace = 1.0                         # how fast "keep scrolling" goes; "faster" and "slower" change it
        self.on_receipt: Optional[Callable[[Intention, dict], None]] = None
        self.on_step: Optional[Callable[[Intention], None]] = None      # after each step, while the queue is still playing
        self.confirm = False                   # wait for "go" before irreversible steps (config: confirm_irreversible)
        self.floor: Any = None                 # opens the microphone for an answer, for so many seconds
        self.hand_back_s = 45.0                 # a hand-pause longer than this returns the queue to the caller
        self.on_idle: Optional[Callable[[], None]] = None
        self.hand = hands.HandWatch(self._on_grab, self._on_click)
        self.ear_ready = False
        self.hushed = False                     # someone is talking to Baton: nothing moves and nothing new starts
        self.wait_next = False                  # they said "wait" before there was anything to hold still: the next queue begins paused
        self.ledger = Ledger()                  # what was done and how to take it back
        self._named: set[int] = set()           # windows this queue has called by name: Enter may go there
        self.wheel = Wheel(changed=lambda names: self.stage.set(line=names))      # which session's turn it is
        self.moves = Moves()                    # what was done lately, and for whom
        self.for_user = 0.0                     # when a queue of the user's own last ended

    @property
    def _home(self) -> Optional[int]:
        return self._home_is

    @_home.setter
    def _home(self, hwnd: Optional[int]) -> None:
        if hwnd != self._home_is:
            self._home_is, self._pid = hwnd, uia.window_pid(hwnd) if hwnd else 0

    # ---- the human's controls: all of these are instant and need no model -----------------
    def _on_grab(self, x: int, y: int) -> None:
        if self.cur and self.cur.status == "running" and self._commit_rect is None:
            self.pause("hand")

    def _on_click(self, x: int, y: int) -> None:
        r = self._commit_rect
        if r and r[0] <= x <= r[2] and r[1] <= y <= r[3]:
            with self._cv:
                self._user_clicked = True
                self._cv.notify_all()

    def hush(self, on: bool) -> None:
        """Someone started (or stopped) talking. Hands are still from the first syllable to the last, and a queue
        that was only about to start waits too: "stop" must never have to race the next plan."""
        self.hushed = on
        if on:
            self.pause("listening")

    def pause(self, reason: str = "voice") -> bool:
        with self._cv:
            if self.cur and self.cur.status == "paused" and self.paused == "listening" and reason == "voice":
                self.paused, self.cur.note = "voice", "Paused"          # they said "wait": it stays still when they stop talking
                self._cv.notify_all()
                return True
            if not self.cur or self.cur.status not in ("running",):
                return False
            if self.paused is None:
                self.paused = reason
                self._paused_at = time.monotonic()
                self.cur.status = "paused"
                self.cur.note = {"hand": "You have the mouse", "listening": "Listening",
                                 "voice": "Paused"}.get(reason, "Paused")
                self._cv.notify_all()
        self._show()
        return True

    def resume(self) -> bool:
        with self._cv:
            if self._commit_rect is not None:
                self._go = True
                self._cv.notify_all()
                return True
            if not self.cur or self.paused is None:
                return False
            self.paused = None
            self.cur.status, self.cur.note = "running", ""
            self._cv.notify_all()
        self._show()
        return True

    def go_all(self) -> bool:
        with self._cv:
            if not self.cur:
                return False
            self.cur.go_all = True
            self.cur.amendments.append("user approved every step in this queue")
        return self.resume() or True

    def toggle(self) -> None:
        if self._commit_rect is not None or self.paused is not None:
            self.resume()
        else:
            self.pause("voice")

    def skip(self) -> bool:
        with self._cv:
            if not self.cur or self.cur.status in ("done", "cancelled"):
                return False
            self._skip = True
            self.paused = None
            self.cur.status, self.cur.note = "running", ""
            self._cv.notify_all()
        return True

    def cancel(self, why: str = "cancelled by the user", tag: Any = None) -> bool:
        waiting = [q for q in self._lives if not q.playing and not q.done.is_set() and (tag is None or q.it.tag is tag)]
        for q in waiting:
            q.dropped = why
        mine = tag is None or self.cur is not None and self.cur.tag is tag
        return mine and self._cancel_current(why) or bool(waiting)

    def _cancel_current(self, why: str) -> bool:
        with self._cv:
            if not self.cur or self.cur.status in ("done", "cancelled", "blocked", "interrupted"):
                return False
            self._cancel = self._cancel or why      # the first reason is the real one
            self._cv.notify_all()
        return True

    def busy(self) -> bool:
        return bool(self.cur and self.cur.status in ("running", "paused", "waiting_go"))

    def tell(self, note: str) -> bool:
        """Something for whoever made the plan that is playing to know. It is in the receipt, and stops nothing."""
        with self._cv:
            if not self.busy():
                return False
            self.cur.amendments.append(note[:400])
            return True

    def hand_back(self, words: str, pointing: str = "", note: str = "") -> None:
        """Something the human said that only the caller can handle. If a run is in flight it
        ends now with those words; otherwise they wait for the next listen()."""
        item = {"said": words, "pointing": pointing, "note": note, "at": time.monotonic()}
        with self._cv:
            if self.busy():
                self._interrupt = item
                self._cv.notify_all()
                return
        with self._heard_cv:
            self._heard.append(item)
            del self._heard[:-8]
            self._heard_cv.notify_all()

    def hear(self, timeout: float, cancelled: Callable[[], bool] = lambda: False) -> Optional[dict]:
        end = time.monotonic() + timeout
        with self._heard_cv:
            while not cancelled():                  # (one that has gone takes no words with it)
                if self._heard:
                    return self._heard.pop(0)
                left = end - time.monotonic()
                if left <= 0:
                    break
                self._heard_cv.wait(min(left, 0.5))
            return None

    @property
    def listeners_waiting(self) -> bool:
        return getattr(self, "_listening", 0) > 0

    # ---- running an intention ------------------------------------------------------------
    def run(self, goal: str, raw_steps: list[dict], go_all: bool = False, *, pin=(), observe=None,
            quiet: bool = False, patience: float = 8.0, owner: str = "", tag: Any = None, **more) -> dict:
        if not pin:
            for live in list(self._lives):
                if live.fits(raw_steps, more["who"].key if "who" in more else USER.key):
                    live.goal(goal)
                    live.it.tag = tag
                    return live.finish(raw_steps)       # this plan is already playing: join it
        steps = build_steps(raw_steps)
        if not self._take_turn(patience):
            g = self.cur.goal if self.cur else "something"
            return {"status": "busy", "reason": f'another queue is playing ("{g}"). Wait, or call cancel.',
                    "steps": [], "amendments": []}
        self.gen += 1
        return self._run_locked(Intention(gen=self.gen, goal=goal or "Working", steps=steps, go_all=go_all,
                                          raw=list(raw_steps), pin=pin, observe=observe, quiet=quiet, owner=owner, tag=tag, **more))

    def _take_turn(self, patience: float, dropped: Callable[[], bool] = lambda: False) -> bool:
        """One queue plays at a time. A new one waits its turn for a moment instead of being refused."""
        end = time.monotonic() + patience
        while not dropped():
            if self._run_lock.acquire(timeout=0.05):
                if dropped():
                    self._run_lock.release()
                    return False
                return True
            if time.monotonic() >= end:
                return False
        return False

    def begin(self, goal: str = "", owner: str = "", **more) -> LiveQueue:
        """Start a queue whose steps will arrive one at a time. If something is still playing it
        goes next, so a plan is never lost to bad timing."""
        self.gen += 1
        it = Intention(gen=self.gen, goal=goal or "Working", steps=[], owner=owner, **more)
        live = it.live = LiveQueue(self, it)
        self._lives = [q for q in self._lives if not q.done.is_set() or time.monotonic() - q.finished < 20]
        self._lives.append(live)
        threading.Thread(target=live._run, name="baton-live-queue", daemon=True).start()
        return live

    def _run_locked(self, it: Intention) -> dict:
        """Play an intention. The run lock is already held and is released here."""
        try:
            with self._cv:
                self.cur = it
                self.paused = self._cancel = self._interrupt = None
                self._skip = self._go = self._user_clicked = False
                self._home = None               # start from whatever is in front now, never a stale window
                self._named, self._opens = set(), ""
                it.group = it.group or f"q{it.gen}"
                if it.sight is not None and it.aim is None:
                    it.aim = it.sight.aim
                if self.hushed or self.wait_next:       # they are in the middle of saying something, or said "wait"
                    self.paused, self._paused_at = "voice" if self.wait_next else "listening", time.monotonic()
                    it.status, it.note = "paused", "Paused" if self.wait_next else "Listening"
                self.wait_next = False
            self._fresh = None
            self.stage.unmark()
            if self.stage.state["hints"]:
                self.stage.hints([])
            self._show()
            self.hand.arm()                     # watch for the human's hand only while we are driving
            result = self._play(it)
            if any(s.begun and not self._slight(s) for s in it.steps):
                self.moves.add(it.who, it.goal)
            if it.who.key == USER.key:
                self.for_user = time.monotonic()
            if it.observe:
                try:
                    it.observe(it, result)
                except Exception as err:
                    result["observation"] = f"Observation unavailable: {err}"
            if self.on_receipt and not it.pin:
                try:
                    self.on_receipt(it, result)
                except Exception:
                    log.exception("on_receipt failed")
            return result
        finally:
            self.hand.disarm()
            hands.release_modifiers()
            self._commit_rect = None
            self._run_lock.release()
            if self.on_idle:
                try:
                    self.on_idle()
                except Exception:
                    pass

    @staticmethod
    def _slight(s: Step) -> bool:
        """Something that leaves the screen as it was: the sound, a wait, the next song."""
        return s.do in ("volume", "wait") or s.do == "press" and bool(re.search(r"volume|mute|track|playpause", s.keys or "", re.I))

    def _play(self, it: Intention) -> dict:
        status, reason, extra = "done", "", {}
        try:
            i = 0
            while True:
                if i >= len(it.steps):
                    live = it.live
                    if live is None or live.closed:
                        break
                    if self._abort():
                        self._gate()            # stop, skip and spoken words still work while we wait
                    if time.monotonic() - live.touched > 25:
                        live.closed = True      # the writer went quiet; play what we have
                    time.sleep(0.02)
                    continue
                step = it.steps[i]
                i += 1
                step.status, step.begun = "active", True
                while True:
                    try:
                        self._gate()
                        self.stage.bubble(step.caption(), "act")
                        self._do(it, step)
                        if step.status == "active":
                            step.status = "done"
                        break
                    except Detour as d:
                        self._aside(it, step)
                        if not d.acted:
                            continue
                        self._verify(step, None)
                        step.status = "done"
                        break
                    except Retry:
                        self.stage.unmark(prefix="t")
                        continue
                    except SkipStep:
                        step.status, step.detail = "skipped", "skipped by the user"
                        it.amendments.append(f"user skipped step {step.n}")
                        break
                self.stage.unmark(prefix="t")
                self._show()
                if self.on_step:
                    self.on_step(it)
        except Halt as h:
            status, reason, extra = h.status, h.reason, h.extra
            for s in it.steps:
                if s.status == "active":
                    s.status = "blocked" if status == "blocked" else "pending"
                    if status == "blocked":
                        s.detail = reason
        except Exception as e:  # a bug in us must still produce an honest receipt
            status, reason = "blocked", f"internal error: {type(e).__name__}: {e}"
        it.status = {"done": "done", "blocked": "blocked", "cancelled": "cancelled", "taken_over": "cancelled",
                     "user_said": "interrupted"}.get(status, status)
        it.note = {"done": "", "taken_over": "You kept the mouse, so I stopped here",
                   "user_said": ""}.get(status, reason)
        self.paused = None
        self.stage.unmark(prefix="t")
        self._show()
        tone = {"done": "ok", "blocked": "warn", "cancelled": "warn", "user_said": "hear"}.get(status, "warn")
        text = {"done": "Done", "cancelled": "Stopped", "user_said": "Got it, thinking",
                "taken_over": "Stopped: it's all yours", "blocked": "Stopped: " + reason}.get(status, reason)
        log.info("queue %d %r -> %s%s in %.1f s (%d/%d steps)", it.gen, it.goal, status,
                 f" ({reason})" if reason else "", time.monotonic() - it.started,
                 sum(1 for s in it.steps if s.status == "done"), len(it.steps))
        if it.quiet and status == "done":
            text = next((s.detail for s in reversed(it.steps) if s.detail and s.do in ("window", "volume", "layout")), it.goal)
        self.stage.bubble(text, tone, ttl=(1.8 if it.quiet else 3.5) if status != "user_said" else 20)
        gen = it.gen
        if status != "done":
            it.quiet = False                    # something went wrong: show what
            self._show()
        self.stage.later("queue", 4.0 if status == "done" else 9.0, lambda: self._retire(gen))
        receipt = {"status": status, "reason": reason, "goal": it.goal, "generation": it.gen,
                   "steps": [{"n": s.n, "say": s.caption(), "status": s.status, "detail": s.detail} for s in it.steps],
                   "amendments": it.amendments, "drew": any(s.drawn for s in it.steps)}
        receipt.update(extra)
        return receipt

    def _retire(self, gen: int) -> None:
        if self.cur and self.cur.gen == gen and not self.busy():
            self.stage.set(queue=None)

    def _show(self) -> None:
        it = self.cur
        if not it or (it.quiet and it.status in ("running", "done")):
            if self.stage.state["queue"] is not None:
                self.stage.set(queue=None)
            return
        self.stage.set(queue={
            "gen": it.gen, "goal": it.goal, "status": it.status, "note": it.note, "who": it.whose,
            "steps": [{"n": s.n, "say": s.caption(), "status": s.status, "detail": s.detail,
                       "commit": s.commit and self.confirm} for s in it.steps]})

    # ---- gates: where the human's hand and voice reach into a running step ----------------
    def _abort(self) -> bool:
        return bool(self.paused or self._cancel or self._interrupt or self._skip)

    def _gate(self) -> None:
        """Block while paused; leave by resuming, cancelling, being interrupted or skipping."""
        with self._cv:
            while self.paused and not (self._cancel or self._interrupt or self._skip):
                self._cv.wait(0.15)
                if (self.paused == "hand" and self.auto_resume_s
                        and not self.hand.human_active(self.auto_resume_s)):
                    # No "go" needed: once the human's hand has been still for a moment, carry on.
                    self.paused = None
                    if self.cur:
                        self.cur.status, self.cur.note = "running", ""
                elif (self.paused == "hand" and self.hand_back_s
                        and time.monotonic() - self._paused_at > self.hand_back_s):
                    # The human kept the mouse. Don't hold the caller hostage: hand the queue back.
                    raise Halt("taken_over", "the user took the mouse and kept it")
                elif self.paused == "listening" and not self.hushed and time.monotonic() - self._paused_at > 15:
                    self.paused = None          # nobody ever said what the words were for: don't stand still for good
                    if self.cur:
                        self.cur.status, self.cur.note = "running", ""
            if self._cancel:
                raise Halt("cancelled", self._cancel)
            if self._interrupt:
                item, self._interrupt = self._interrupt, None
                raise Halt("user_said", "the user spoke", {"user_said": item["said"], "pointing": item["pointing"], "note": item.get("note", "")})
            if self._skip:
                self._skip = False
                raise SkipStep()
        if self.cur and self.cur.status == "running" and self.cur.note:
            self.cur.note = ""
        self._show()

    def _interrupted(self) -> None:
        """Called when an action stopped part-way: wait out the pause, then redo the step."""
        self._gate()
        raise Retry()

    # ---- one step ------------------------------------------------------------------------
    def _check_pin(self):
        pin = self.cur.pin if self.cur else ()
        if pin:
            hwnd = uia.foreground()
            if hwnd != pin[0] or uia.window_pid(hwnd) != pin[1]:
                raise Halt("blocked", "locked window lost focus. Inspect the new foreground and start a fresh queue")

    def _check_pointer(self):
        self._check_pin()
        if self.cur and self.cur.pin and uia.point_root(*hands.cursor_pos()) != self.cur.pin[0]:
            raise Halt("blocked", "pointer outside locked window or covered by another window")

    def _input_abort(self):
        try:
            self._check_pin()
        except Halt:
            return True
        return self._abort() or bool(self._strayed())

    # -- which window the keys are for ---------------------------------------------------------------
    @staticmethod
    def _called(hwnd: int) -> str:
        return f'"{uia.window_title(hwnd)[:60]}" ({uia.app_name(uia.window_pid(hwnd))})' if hwnd else "nothing"

    def _belongs(self, hwnd: int, to: int) -> bool:
        """The same window, or a dialog or menu of its own."""
        return hwnd == to or uia.owner_of(hwnd) == to or hwnd in uia._companions(to)

    @staticmethod
    def _sensitive(hwnd: int) -> bool:
        """A chat, a mailbox, a terminal: somewhere stray keys do harm."""
        app = uia.app_name(uia.window_pid(hwnd))
        return bool(CHATTY_APP.search(app) or app.lower() in uia.BROWSERS and CHATTY_PAGE.search(uia.window_title(hwnd)))

    def _brought(self, hwnd: int) -> bool:
        """Is this window in front because of what the last step did? "Click the link" may well open the browser. A
        chat that pops up at that moment is a coincidence, unless the step said to expect it."""
        return bool(self._opens and uia.window_pid(hwnd) == self._pid or self._opens == "any" and not self._sensitive(hwnd))

    def _strayed(self) -> int:
        """The window that has come in front of the one these keys are for, or 0. Asked before every single
        key, so it must cost nothing while all is well."""
        fg = uia.foreground()
        if not self._home or fg == self._home:
            return 0
        if not fg:                              # between two windows for an instant
            end = time.monotonic() + 0.3
            while not fg and time.monotonic() < end:
                time.sleep(0.01)
                fg = uia.foreground()
            if fg == self._home:
                return 0
        return 0 if fg and self._belongs(fg, self._home) else fg or -1

    def _halt_if_strayed(self, so_far: str = "") -> None:
        other = self._strayed()
        if other:
            there = self._called(other) if other > 0 else "another window"
            raise Halt("blocked", f"{there} came in front of {self._called(self._home)}, so I stopped{so_far}. Nothing went to the other window. "
                                  "Look at what is there before going on")

    def _turn_to(self, step: Step) -> None:
        """The step says which window it is for: make sure that is the one in front."""
        fg = uia.foreground()
        rows = [h for h, _, _ in winman.matching(step.window)]
        if not rows:
            raise Halt("blocked", f'no open window matches "{step.window}"', {"windows": self._window_list()})
        want = fg if fg in rows else rows[0]
        if fg != want and not self._belongs(fg, want) and not uia.focus_window(want):
            raise Halt("blocked", f"could not bring {self._called(want)} to the front")
        self._home = want
        self._named.add(want)

    def _may_enter(self, it: Intention, step: Step, enters: bool, box=None) -> None:
        """Enter in a chat sends, and in a terminal it runs. It only goes to one that this queue called by name."""
        if not enters or it.trusted or box is not None and re.search(r"\b(address|search|url|find|filter)\b", box.name or "", re.I):
            return
        hwnd = self._home or uia.foreground()
        if "send" in ((it.limits or {}).get("never") or []) and self._sensitive(hwnd):
            raise Halt("blocked", f"outside the limits agreed for this job (never send): Enter in {self._called(hwnd)} would send it. Ask the user before doing it")
        if hwnd not in self._named and uia.owner_of(hwnd) not in self._named and self._sensitive(hwnd):
            raise Halt("blocked", f"Enter was not pressed: {self._called(hwnd)} is a place where Enter sends or runs something, and this plan never named it. "
                                  f'If it is meant for that window, add "window": "#{hwnd}" to the step')

    def _within(self, it: Intention, step: Step, name: str = "") -> None:
        """The limits agreed for this job. Inside them nothing is asked; outside them nothing is done."""
        lim = it.limits
        if not lim or step.do in ("wait", "volume", "hover", "scroll", "guide"):
            return
        only = [str(x) for x in lim.get("only") or []]
        if only:
            if step.do in ("open", "focus", "window", "layout"):
                ok = any(winman.score(o, step.text or "", step.text or "") >= 60 or o.lower() in (step.text or "").lower() for o in only)
            else:
                hwnd = self._home or uia.foreground()
                ok = any(winman.score(o, uia.window_title(hwnd), uia.app_name(uia.window_pid(hwnd))) >= 60 for o in only)
            if not ok:
                raise Halt("blocked", f"outside the limits agreed for this job (only {', '.join(only)}). Ask the user before going there")
        for what in lim.get("never") or []:
            rx = NEVER.get(str(what))
            keys = (step.keys or "").lower().replace(" ", "")
            if rx and (name and rx.search(name) or what == "delete" and step.do == "press" and "del" in keys):
                raise Halt("blocked", f'outside the limits agreed for this job (never {what}): "{name or step.keys}". Ask the user before doing it')

    def _type(self, step: Step, text: str, slowly: bool = False) -> None:
        """Type, looking before every character whether the window it is meant for is still in front. Talking to
        Baton holds it up and it goes on after; anything else ends it, and says how far it got."""
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        step.pressed = 0

        def stop() -> bool:
            if self._input_abort():
                return True
            step.pressed += 1
            return False
        pace = {"per_char": 0.03} if slowly else {"per_char": 0.014} if uia.late_reader() else {}

        def place() -> tuple:
            snap = uia.snapshot()
            return self._in_the_box(snap), next(((e.role, e.name, tuple(e.rect)) for e in snap.els if e.focused), None)
        while True:
            began = time.perf_counter()
            if hands.type_text(text[step.pressed:], stop, **pace):
                break
            sofar = f" after {step.pressed} of {len(text)} characters"
            step.detail = "typed" + sofar[6:]
            self._check_pin()
            self._halt_if_strayed(sofar)
            hand = self.paused == "hand"
            if hand:
                time.sleep(0.15)                    # the last letters may still be landing
                was = place()
            self._gate()
            if hand and (was[0] is None or self.hand.last_press > began or place() != was):
                # They clicked or typed, so the cursor may be somewhere else in the text now. (Only a nudge of the mouse: go on.)
                raise Halt("blocked", f"the user took the mouse{sofar}, so the text is incomplete")
            self._guard_focus()
        step.detail = ""

    @staticmethod
    def _in_the_box(snap) -> Optional[str]:
        """All the text of the box the keyboard is in. None if it is in no box, or the box won't say. A web page is no box."""
        web = snap.page if snap.app.lower() in uia.BROWSERS else None
        box = next((e for e in snap.els if e.focused and e.role in ("textbox", "combobox", "document") and e is not web), None)
        return uia.full_text(box) if box is not None else None

    def _read_back(self, step: Step, text: str, whole: bool) -> None:
        """Keys that were sent are not yet words in the box: a program that is busy can lose some or read them wrong. So look at
        what landed. If the letters aren't there and all of the box is ours (`whole`), type it once more, slowly. Only letters
        and digits count: programs tidy up quotes, spaces and brackets by themselves."""
        def letters(s: str) -> str:
            return "".join(c for c in s.casefold() if c.isalnum())

        def wrong() -> Optional[str]:
            end = time.monotonic() + 0.8
            while True:
                got = self._in_the_box(uia.snapshot())
                if got is None or want in letters(got):
                    return None
                if time.monotonic() >= end or self._abort():
                    return got
                time.sleep(0.1)
        want = letters(text)
        if len(want) < 4 or self._sensitive(self._home or 0):
            return
        got = wrong()
        if got is None:
            return
        if whole and len(letters(got)) * 2 >= len(want):            # much shorter: it was sent off or cut short, not misread
            self._check_pin()
            self._halt_if_strayed(" before typing it again")
            hands.press("ctrl+a")
            time.sleep(0.05)
            self._type(step, text, slowly=True)
            got = wrong()
            if got is None:
                step.detail = "typed again, the letters came out wrong the first time"
                return
        step.detail = f"typed, but the text box reads “{' '.join(got.split())[-80:]}”"

    def _aside(self, it: Intention, step: Step) -> None:
        """The foreseen hiccup: do its steps, then go back to the one that ran into it."""
        step.detoured = True
        self.stage.unmark(prefix="t")
        for s in step.fallback["steps"]:
            while True:
                try:
                    self._gate()
                    self.stage.bubble(s.caption(), "act")
                    self._do(it, s)
                except Retry:
                    continue
                except SkipStep:
                    pass
                break
        step.detail = "after: " + ", ".join(s.caption() for s in step.fallback["steps"])
        it.amendments.append(f"step {step.n} needed its fallback")

    def _foreseen(self, step: Step, acted: bool, snap=None) -> None:
        if step.fallback and not step.detoured and self.check(step.fallback["when"], snap)[0]:
            raise Detour(acted)

    def _find(self, snap, loc: Locator) -> Found:
        """[12] means the control the caller was shown with that number, wherever it is by now."""
        sight = getattr(self.cur, "sight", None)
        return sight.resolve(snap, loc) if sight is not None else find(snap, loc)

    def _do(self, it: Intention, step: Step) -> None:
        self._check_pin()
        if step.window:
            self._turn_to(step)
        self._within(it, step)
        before = pre = None
        if step.do == "open":
            known = {h for h, _, _ in uia.top_windows()}
            self._open(step)
            if self._home:
                self._named.add(self._home)
                if self._home not in known:
                    self.ledger.add(it.group, f"Opened {self._called(self._home)}", [{"do": "window", "target": f"#{self._home}", "state": "closed"}])
        elif step.do == "focus":
            rows = winman.matching(step.text or "")
            hwnd = rows[0][0] if rows else 0
            if not hwnd:
                raise Halt("blocked", f'no open window matches "{step.text}"', {"windows": self._window_list()})
            if len({t for _, t, _ in rows}) < len(rows):        # the same name twice: say which one this is
                step.detail = f"took #{hwnd}; also open under that name: " + ", ".join(f"#{h}" for h, _, _ in rows[1:5])
            uia.focus_window(hwnd)
            self._home = hwnd
            self._named.add(hwnd)
        elif step.do == "wait":
            if step.expect is None:
                self._pause_for(step)
        elif step.do == "window":
            self._window(step)
            if step.state in ("closed", "back"):
                self.ledger.add(it.group, "Closed a window" if step.state == "closed" else "Put windows back", why="a closed window can't be brought back" if step.state == "closed" else "it was itself an undo")
            else:
                self.ledger.add(it.group, f"{(step.state or 'moved').capitalize()} {step.text or 'the window'}", [{"do": "window", "state": "back"}])
            return
        elif step.do == "volume":
            was, quiet = winman.volume()
            level, muted = winman.set_volume(step.level, step.by, step.mute)
            step.detail = "Muted" if muted else f"Volume {level}%"
            self.ledger.add(it.group, f"Set the volume to {level}%", [{"do": "volume", "level": was, "mute": quiet}])
            return
        elif step.do == "layout":
            self._layout(step)
            if step.state != "save":
                self.ledger.add(it.group, "Arranged the windows", [{"do": "window", "state": "back"}])
            return
        elif step.do == "stroke":
            try:
                self._stroke(step)
            finally:
                if step.drawn:
                    back = "ctrl+alt+z" if "photoshop" in uia.app_name(uia.window_pid(self._home or 0)).lower() else "ctrl+z"
                    self.ledger.add(it.group, f"Drew {step.drawn} stroke{'s' * (step.drawn != 1)}",
                                    [{"do": "focus", "target": f"#{self._home}"}, {"do": "press", "keys": back, "times": step.drawn}])
        elif step.do in ("press", "type"):
            self._guard_focus()
            keys = (step.keys or "").lower().replace(" ", "")
            if not (it.quiet and step.expect is None):      # a lone key press needs no second look
                pre = uia.snapshot()
                before = pre.signature()
                if step.do == "type":
                    pre = self._on_the_new_page(it, pre)
                elif keys in NEW_PAGE:
                    it.page = self._which_page(pre)
            self._may_enter(it, step, keys in ENTERS if step.do == "press" else "\n" in (step.text or ""),
                            next((e for e in pre.els if e.focused), None) if pre else None)
            try:
                if step.do == "press":
                    self._commit_gate(it, step, None, keys in RISKY_KEYS)
                    while step.pressed < max(1, step.times):
                        if self._abort():
                            self._interrupted()
                        self._check_pin()
                        self._halt_if_strayed(f" after {step.pressed} of {step.times} presses" if step.times > 1 else "")
                        hands.press(step.keys)
                        step.pressed += 1
                        if step.times <= 4:
                            time.sleep(0.03)
                else:
                    self._commit_gate(it, step, None, False)
                    self._check_pin()
                    empty = pre is not None and self._in_the_box(pre) == ""
                    self._type(step, step.text or "")
                    self._read_back(step, step.text or "", empty)
            finally:
                self._note_keys(it, step, keys, pre)
        elif step.do == "scroll":
            if step.target:
                self._guard_focus()
                el, snap = self._resolve(step, step.target)
                self._approach(el, snap)
            else:
                self._guard_focus(soft=True)
            sign = {"down": -1, "up": 1, "left": -1, "right": 1}.get(step.direction, -1)
            if step.keep:
                self._keep_scrolling(sign)
                return
            horiz = step.direction in ("left", "right")
            notches = int(max(1, step.amount))
            for _ in range(notches):
                if self._abort():
                    self._interrupted()
                self._check_pointer()
                hands.wheel(sign, horizontal=horiz)
                time.sleep(0.012)
        else:
            self._guard_focus()                 # what it wants to click is in that window, not in whatever has come in front
            el, snap = self._resolve(step, step.target)
            self._within(it, step, el.name)
            if step.do == "guide":
                self._guide(it, step, el, snap)
                self._verify(step, None)
                return
            if step.do == "revert":
                self._revert(step, el)
                return
            if step.do == "click" and step.expect and list(step.expect) == ["state"]:
                # "Turn X on" when X is already on: clicking would turn it off. Leave it alone.
                try:
                    same = self._find(snap, parse(step.expect["state"][0]))
                    if same.ok and same.el.ref == el.ref and self.check(step.expect)[0]:
                        step.detail = f"already {step.expect['state'][1]}"
                        return
                except Exception:
                    pass
            if step.do == "fill":
                self._on_the_new_page(it, snap)
            before = snap.signature()
            rect = self._approach(el, snap)
            risky = bool(el.name and TRIPWIRE.search(el.name)) and step.do in ("click", "double_click")
            self._commit_gate(it, step, rect, risky)
            if self._abort():
                self._interrupted()
            self._check_pointer()
            if step.by_user:
                pass                                    # the human made the click; never click again
            elif step.do == "click":
                hands.click()
                self._note_click(it, step, el, snap)
            elif step.do == "double_click":
                hands.click(count=2)
            elif step.do == "right_click":
                hands.click("right")
            elif step.do == "fill":
                hands.click()
                time.sleep(0.07)
                self._home = snap.hwnd or uia.foreground()
                self._check_pin()
                self._halt_if_strayed(" before typing")
                self._may_enter(it, step, step.submit or "\n" in (step.text or ""), el)
                if el.value is not None and el.value != "(hidden)" and el.role in ("textbox", "combobox", "document"):
                    self.ledger.add(it.group, f"Filled in “{el.name[:40] or el.role}”", self._put_right(el, el.value))
                if step.clear:
                    hands.press("ctrl+a")
                    time.sleep(0.03)
                    if not step.text:
                        hands.press("delete")
                self._check_pin()
                self._type(step, step.text or "")
                self._read_back(step, step.text or "", bool(step.clear))
                if step.submit:
                    time.sleep(0.03)
                    self._check_pin()
                    self._halt_if_strayed(" before pressing Enter")
                    hands.press("enter")
                    self.ledger.add(it.group, f"Pressed Enter in {self._called(self._home)}", why="what it sent can't be called back")
            elif step.do == "drag":
                to_el, to_snap = self._resolve(step, step.to)
                self._check_pointer()
                hands.mouse_down()
                time.sleep(0.06)
                tr = uia.live_rect(to_el) or to_el.rect
                ok = hands.glide((tr[0] + tr[2]) // 2, (tr[1] + tr[3]) // 2, self._input_abort, self.speed * 0.7)
                time.sleep(0.05)
                hands.mouse_up()
                if not ok:
                    self._gate()
                    raise Halt("blocked", "the drag was interrupted part-way")
        self._verify(step, before)
        self._settle_in(step)

    @staticmethod
    def _which_page(snap) -> Optional[tuple]:
        """What tells one page of a text program from another. None when the window doesn't say what is in it."""
        box = next((e for e in snap.els if e.focused and e.role in ("document", "textbox")), None) or snap.page
        if box is None or box.value is None:
            return None
        return snap.hwnd, snap.title, tuple((e.name, e.state) for e in snap.els if e.role == "tab"), box.value

    def _on_the_new_page(self, it: Intention, snap):
        """A new page was asked for, and now comes the text for it. If the old page is still the one in front, that text
        would land in the middle of something of theirs."""
        was, it.page = it.page, None
        if was is None or not was[3].strip() and re.match(r"\W*(?:untitled|new tab|document ?\d)", was[1], re.I):
            return snap                         # it was an empty page to begin with
        end = time.monotonic() + 1.5
        while self._which_page(snap) == was:
            if self._abort():
                self._interrupted()
            if time.monotonic() > end:
                raise Halt("blocked", f'no new page opened: {self._called(snap.hwnd)} still shows the same one, so nothing was typed. Use its menu, or open another window')
            time.sleep(0.1)
            snap = uia.snapshot()
        return snap

    def _settle_in(self, step: Step) -> None:
        """Which window the next keys are for. Not simply the one in front: something else may have jumped there."""
        if step.do in ("click", "double_click", "right_click", "drag", "guide", "open") or step.submit or "\n" in (step.text or "") \
                or step.do == "press" and re.search(r"enter|return|^win|^alt", step.keys or "", re.I):
            self._opens = "any"
        elif step.do == "press":
            self._opens = "same"                # ctrl+n: a new window of the same program
        elif step.do not in ("wait", "hover", "scroll"):
            self._opens = ""
        fg = uia.foreground()
        if not fg or fg == self._home:
            return
        met = step.expect and set(step.expect) & {"window", "visible", "text", "state", "value", "any"}
        if not self._home or met or self._belongs(fg, self._home):
            self._home = fg                     # (`met`: it is what the step was told to look for)
        elif self._brought(fg):
            self._home = fg
            step.detail = step.detail or f"now in {self._called(fg)}"

    # -- so that it can be taken back ---------------------------------------------------------------
    def _put_right(self, el, was: str) -> list[dict]:
        target = {"role": el.role, "name": el.name, "exact": True} if el.name else {"role": el.role}
        return [{"do": "focus", "target": f"#{self._home}"}, {"do": "revert", "target": target, "text": was}]

    def _note_keys(self, it: Intention, step: Step, keys: str, pre) -> None:
        """Before keys changed something, what did the box they went to say?"""
        if not step.pressed or step.do == "press" and (it.quiet or QUIET_KEYS.search(keys)):
            return
        where = self._called(self._home or uia.foreground())
        what = f"Typed into {where}" if step.do == "type" else f"Pressed {step.keys} in {where}"
        app = uia.app_name(uia.window_pid(self._home or 0))
        if keys in ENTERS and CHATTY_APP.search(app):
            self.ledger.add(it.group, what, why="what it sent can't be called back")
            return
        box = next((e for e in pre.els if e.focused and e.value is not None and e.value != "(hidden)"), None) if pre else None
        if box is not None and len(box.value) < uia.MOST_TEXT:
            self.ledger.add(it.group, what, self._put_right(box, box.value))
        else:
            self.ledger.add(it.group, what, [{"do": "focus", "target": f"#{self._home}"}, {"do": "press", "keys": "ctrl+z"}])

    def _note_click(self, it: Intention, step: Step, el, snap) -> None:
        if el.role in ("checkbox", "switch") and el.state in ("on", "off") and el.name:
            t = {"role": el.role, "name": el.name, "exact": True}
            self.ledger.add(it.group, f"Turned “{el.name[:40]}” {'off' if el.state == 'on' else 'on'}",
                            [{"do": "focus", "target": f"#{snap.hwnd}"}, {"do": "click", "target": t, "expect": {"state": [t, el.state]}}])
        elif el.name and TRIPWIRE.search(el.name):
            self.ledger.add(it.group, f"Clicked “{el.name[:40]}”", why="that click can't be taken back")

    def _revert(self, step: Step, el) -> None:
        """Put a text box back exactly as it was: directly if the app allows it, else with the app's own undo, looking
        after each one."""
        want = (step.text or "").replace("\r\n", "\n").replace("\r", "\n")
        role, name = el.role, el.name

        def now():
            snap = uia.snapshot()
            f = find(snap, Locator(role=role, name=name or None, exact=bool(name)))
            e = f.el or next((x for x in snap.els if x.focused and x.role == role), None)
            return e, ((e.value or "").replace("\r\n", "\n").replace("\r", "\n") if e else None)
        e, have = now()
        if have == want:
            return
        if e is not None and e.com is not None and uia.set_value(e, step.text or ""):
            time.sleep(0.1)
            if now()[1] == want:
                return
        self._guard_focus()
        for _ in range(12):
            if self._abort():
                self._gate()
            self._halt_if_strayed()
            hands.press("ctrl+z")
            time.sleep(0.12)
            was, have = have, now()[1]
            if have == want:
                return
            if have == was:
                break
        raise Halt("blocked", "the app's own undo did not bring the old text back")

    def _guide(self, it: Intention, step: Step, el, snap) -> None:
        """Teaching: ring the control and let the user do it. Their mouse is theirs throughout."""
        rect, gone = self._where(el), 0.0
        with self._cv:
            self._go = self._user_clicked = False
            self._commit_rect = rect
            it.status, it.note = "waiting_go", "Your turn"
        self._show()
        self.stage.bubble(step.caption(), "wait")
        self.stage.mark("t0", rect, "commit", _tag(step.say))
        end = time.monotonic() + max(step.timeout, 120)
        try:
            while True:
                with self._cv:
                    if self._go or self._user_clicked or self._cancel or self._interrupt or self._skip:
                        step.by_user = self._user_clicked
                        break
                    if time.monotonic() > end:
                        raise Halt("blocked", f"nobody clicked “{el.name[:40]}”")
                    self._cv.wait(0.12)
                now = uia.live_rect(el) if el.com is not None else rect
                if now is None:                 # it is gone. Redrawn, or did they click something else?
                    gone = gone or time.monotonic()
                    if time.monotonic() - gone < 0.7:
                        continue
                    f = self._find(uia.snapshot(), step.target)
                    if not f.ok or f.score < 0.84:
                        raise Halt("blocked", f"the screen changed and “{el.name[:40]}” is no longer there: they may have clicked something else. "
                                              "See where they are now and guide them on from there")
                    el, now = f.el, self._where(f.el)
                gone = 0.0
                if now != rect:                 # the page slid into place, or they scrolled: the ring goes along
                    rect = now
                    with self._cv:
                        self._commit_rect = rect
                    self.stage.mark("t0", rect, "commit", _tag(step.say))
        finally:
            self._commit_rect = None
            it.status, it.note = "running", ""
        if self._cancel or self._interrupt or self._skip:
            self._gate()

    def _stroke(self, step: Step) -> None:
        """Freehand, one path after another. A hand on the mouse lifts the pen; it carries on where it was."""
        from . import eyes
        self._guard_focus()
        l, t, r, b = uia.window_rect(uia.foreground())
        paths = [[eyes.to_screen(x, y) if step.in_picture else (round(x), round(y)) for x, y in path] for path in step.paths]
        out = next((p for path in paths for p in path if not (l <= p[0] < r and t <= p[1] < b)), None)
        if out is not None:
            raise Halt("blocked", f"the drawing goes outside the window in front (a point lands at {out[0]},{out[1]} on the screen; "
                                  f"the window is {l},{t} to {r},{b}). Take a fresh picture with see and use px_paths in its pixels")
        every = [p for path in paths for p in path]
        self.stage.mark("t0", (min(p[0] for p in every), min(p[1] for p in every), max(p[0] for p in every) + 1, max(p[1] for p in every) + 1), "quiet")   # so the checklist steps aside
        while step.drawn < len(paths):
            if self._abort():
                self._interrupted()
            self._check_pointer()
            self._halt_if_strayed(f" after {step.drawn} of {len(paths)} strokes")
            top = uia.point_root(*paths[step.drawn][0])
            if top and uia.window_pid(top) != self._pid and not self._belongs(top, self._home):
                raise Halt("blocked", f"{self._called(top)} is covering the place to draw ({step.drawn} of {len(paths)} strokes are done)")
            if not hands.stroke(paths[step.drawn], self._input_abort, 0.004 / max(0.25, self.speed)):
                step.drawn += 1                     # half a stroke is on the canvas; go on with the next
                self._halt_if_strayed(f" after {step.drawn} of {len(paths)} strokes")
                self._interrupted()
            step.drawn += 1
        step.detail = f"{len(paths)} stroke{'s' * (len(paths) != 1)}"

    def _keep_scrolling(self, sign: int) -> None:
        """Reading speed, until "stop". Small slivers of a wheel click so it glides instead of jumping."""
        self.pace = 1.0
        while True:
            if self._abort():
                self._gate()                # pauses for the hand or the voice, ends on "stop"
            hands.creep(sign * 12)
            time.sleep(max(0.012, 0.075 / self.pace))

    def _pause_for(self, step: Step) -> None:
        """"Wait 3 seconds" almost always means "until the page is there". So look instead of
        counting: carry on as soon as the screen has stopped changing. Long waits are taken literally."""
        start = time.monotonic()
        end = start + step.amount
        look = not step.exact and step.amount <= 6
        last, still = None, 0
        while time.monotonic() < end:
            if self._abort():
                self._interrupted()
            if look and time.monotonic() - start > 0.25:
                snap = uia.snapshot()
                sig = snap.signature()
                still = still + 1 if sig == last and self._loaded(snap) else 0
                last = sig
                if still >= 2:
                    return
                time.sleep(0.1)
            else:
                time.sleep(0.05)

    @staticmethod
    def _loaded(snap) -> bool:
        from .views import loading
        if not snap.els or loading(snap):
            return False
        page = snap.page if snap.app.lower() in uia.BROWSERS else None
        return page is None or len(snap._inside(page)) > 3      # a page with nothing on it yet isn't loaded

    def settled(self, limit: float = 1.5):
        """The screen once it has stopped changing (or as it is after `limit` seconds)."""
        end = time.monotonic() + limit
        last = None
        while True:
            snap = uia.snapshot()
            sig = snap.signature()
            if (sig == last and self._loaded(snap)) or time.monotonic() >= end or self._abort():
                return snap
            last = sig
            time.sleep(0.12)

    def _window(self, step: Step) -> None:
        if step.state == "back":
            n = winman.put_back()
            if not n:
                raise Halt("blocked", "no window has been moved, so there is nothing to put back", {"final": True})
            step.detail = f"Put {n} windows back" if n > 1 else "Put it back"
            return
        name = (step.text or "").strip()
        if name.lower() in ("", "this", "that", "it", "this window", "front", "the window", "this one", "the front window",
                            "current", "current window", "active window"):
            rows = [(uia.foreground(), uia.window_title(uia.foreground()), "")]
        else:
            every = step.every or bool(re.match(r"^(all|every)\b", name, re.I)) or bool(re.search(r"\bwindows$", name, re.I))
            name = re.sub(r"^(all|every)( of)?( the| my)?\s+|\s+windows$", "", name, flags=re.I)
            rows = winman.matching(name)
            if not rows:
                raise Halt("blocked", f'no open window matches "{name}"', {"windows": self._window_list()})
            rows = rows if every else rows[:1]
        hwnds = [r[0] for r in rows if r[0]]
        if not hwnds:
            raise Halt("blocked", "there is no window in front")
        if step.state == "closed":
            self._close(step, hwnds, name or rows[0][1])
            return
        try:
            step.detail = winman.arrange(hwnds, step.state, winman.parse_place(step.place) if step.place else None)
        except ValueError as e:
            raise Halt("blocked", str(e))
        step.detail = step.detail[:1].upper() + step.detail[1:]
        if step.state != "minimized":
            uia.focus_window(hwnds[0])
            self._home = hwnds[0]
        else:
            self._home = None

    def _close(self, step: Step, hwnds: list[int], name: str) -> None:
        winman.close(hwnds)
        end = time.monotonic() + 2.5
        left = hwnds
        while time.monotonic() < end:
            if self._abort():
                self._gate()
            left = winman.still_open(hwnds)
            if not left:
                step.detail = f"Closed {len(hwnds)} windows" if len(hwnds) > 1 else "Closed"
                self._home = None
                return
            time.sleep(0.05)
        asking = [h for h in left if uia._companions(h)]
        uia.focus_window((asking or left)[0])
        raise Halt("blocked", f"{uia.window_title(left[0]) or name} is asking something before it closes",
                   {"screen": uia.snapshot((asking or left)[0]), "final": True})

    def _layout(self, step: Step) -> None:
        if self.layouts is None:
            raise Halt("blocked", "saved layouts are not available")
        if step.state == "save":
            n = self.layouts.save(step.text)
            step.detail = f"Saved the {step.text} layout ({n} windows)"
            return
        key = self.layouts.find(step.text)
        if key is None:
            have = ", ".join(self.layouts.items) or "none yet"
            raise Halt("blocked", f'no saved layout called "{step.text}" (saved: {have})', {"final": True})
        n, missing = self.layouts.restore(key)
        step.detail = f"{key.capitalize()} layout: {n} windows" + (f". Not open: {', '.join(missing[:3])}" if missing else "")

    def _launch(self, target: str) -> None:
        try:
            os.startfile(os.path.expandvars(os.path.expanduser(target)))
        except OSError:
            try:
                subprocess.Popen(["cmd", "/c", "start", "", target], creationflags=0x08000000)
            except OSError as e:
                raise Halt("blocked", f'could not open "{target}": {e}')

    def _open_page(self, step: Step, url: str) -> None:
        """A web address. The browser is usually open already and takes it as a new tab, so no new
        window ever appears; what changes is the browser window's title."""
        if "://" not in url:
            url = "https://" + url

        def browsers() -> dict[int, str]:
            return {h: t for h, t, a in uia.top_windows() if a.lower() in uia.BROWSERS}

        before = browsers()
        self._launch(url)
        start = time.monotonic()
        front = None
        while time.monotonic() - start < step.timeout:
            if self._abort():
                self._gate()
            now = browsers()
            changed = [h for h, t in now.items() if before.get(h) != t]
            front = next(iter(changed), None)
            if front is None and time.monotonic() - start > 1.5 and now:
                front = next(iter(now))         # already on that very page
            if front is not None:
                break
            time.sleep(0.04)
        if front is None:
            if step.expect is None:
                step.detail = "opened, but no browser window appeared"
            return
        if uia.foreground() != front:
            uia.focus_window(front)
        self._home = front
        # Give a new tab the moment it needs to have something on it, but no more than that.
        while time.monotonic() - start < min(step.timeout, 3.5):
            if self._abort():
                self._gate()
            if self._loaded(uia.snapshot(front)):
                return
            time.sleep(0.06)

    def _open(self, step: Step) -> None:
        target = (step.text or "").strip()
        if URL.match(target) and not os.path.exists(target):
            return self._open_page(step, target)
        before_fg = uia.foreground()
        known = {h for h, _, _ in uia.top_windows()}
        odd = 0.0
        self._launch(target)
        # Windows often opens a program behind whatever is in front when a background process
        # starts it, so find the window that appeared and bring it forward ourselves.
        start = time.monotonic()
        end = start + step.timeout
        stem = step.app or ("settings" if target.lower().startswith("ms-settings") else os.path.splitext(os.path.basename(target.rstrip("\\/:")))[0])

        def goes_by(h: int) -> bool:
            return bool(stem) and winman.score(stem, uia.window_title(h), uia.app_name(uia.window_pid(h))) >= 60
        while time.monotonic() < end:
            if self._abort():
                self._gate()
            fg = uia.foreground()
            fresh = [h for h, _, _ in uia.top_windows() if h not in known]
            new = next((h for h in fresh if goes_by(h)), 0)
            if fresh and not new:
                # A window has appeared that goes by another name. Usually that is simply what the program calls it, but
                # it may be a chat popping up while something slow starts: give the right one a moment to show itself.
                odd = odd or time.monotonic()
                if time.monotonic() - odd > 0.35:
                    new = next((h for h in fresh if not self._sensitive(h)), 0)
            if new:
                if fg != new and not uia.focus_window(new) and step.expect is None:
                    step.detail = f"opened, but {self._called(uia.foreground())} stays in front of it"
                self._home = new
                time.sleep(0.12)
                return
            if fg and fg != before_fg and not fresh and (goes_by(fg) or not self._sensitive(fg)):
                self._home = fg
                time.sleep(0.1)
                return
            if time.monotonic() - start > 0.9 and stem:
                # Nothing new: the program was already running and reused its window (Notepad adds a tab).
                old = uia.find_window(stem)
                if old:
                    uia.focus_window(old)
                    self._home = old
                    time.sleep(0.1)
                    return
            time.sleep(0.05)
        if step.expect is None:
            step.detail = "opened, but no new window appeared"

    def _guard_focus(self, soft: bool = False) -> None:
        """Keys go wherever the focus is, so make sure the focus is in the window they are meant for."""
        self._check_pin()
        fg = uia.foreground()
        if not self._home:
            if soft:
                return
            # The queue begins with keys or a click. They are for the window its writer was looking at, a moment ago.
            aim = self.cur.aim if self.cur and not self.cur.pin else 0
            if aim and fg != aim and not self._belongs(fg, aim):
                raise Halt("blocked", f"nothing was done: this plan was written for {self._called(aim) + f' #{aim}' if uia.exists(aim) else 'a window that has closed'}, and "
                                      f"{self._called(fg)} is in front now. If it is still wanted, begin with a focus step")
            self._home = fg
            return
        if fg == self._home or fg and self._belongs(fg, self._home):
            return                              # our window, or a dialog or menu of its own
        gone = not uia.exists(self._home) or not uia.shown(self._home)
        if fg and (self._brought(fg) or gone and uia.window_pid(fg) == self._pid):
            self._home = fg                     # what the last step opened has only just arrived, or the program carries on in another window
            return
        if soft:
            return
        if gone:
            raise Halt("blocked", f"the window it was working in has closed, and {self._called(fg)} is in front now; not touching that")
        if not uia.focus_window(self._home):
            raise Halt("blocked", f"{self._called(fg)} came in front and would not make way; not typing into it")
        if self.cur and fg:
            self.cur.amendments.append(f"{self._called(fg)} had come in front; went back to {self._called(self._home)}")

    def _resolve(self, step: Step, loc: Locator):
        """Auto-wait: keep looking until the control exists, or the timeout says it won't."""
        end = time.monotonic() + step.timeout
        last: Optional[Found] = None
        snap = None
        scrolled = looked = False
        settle = 0.0
        while True:
            if self._abort():
                self._interrupted()
            self._check_pin()
            fresh, self._fresh = self._fresh, None      # read a moment ago to check the last step
            if fresh is not None and fresh.hwnd == uia.foreground() and time.perf_counter() - fresh.taken < 0.3:
                snap = fresh
            else:
                snap = uia.snapshot()
            self._check_pin()
            found = self._find(snap, loc)
            last = found
            if (found.ok or found.twins) and loc.name and loc.ref is None and found.score < 0.84:
                # Only something like it. On a page that is still loading the real one may be about to appear: look a little longer.
                settle = settle or time.monotonic() + 0.8
                if time.monotonic() < min(settle, end):
                    time.sleep(0.1)
                    continue
            if not found.ok:
                self._foreseen(step, False, snap)
            if not found.ok and not found.twins and loc.name and not looked and time.monotonic() > end - step.timeout * 0.55:
                # No control by that name. A game, a 3D view or a canvas shows words that Windows
                # knows nothing about, so read the pixels once.
                looked = True
                seen = eyes.find_text(snap, loc.name)
                if seen is not None:
                    step.detail = "found by reading the screen's pixels"
                    return seen, snap
            if found.ok:
                el = found.el
                if el.offscreen and el.com is not None and not scrolled:
                    scrolled = uia.scroll_into_view(el)
                    if scrolled:
                        time.sleep(0.2)
                        continue
                if not el.enabled and time.monotonic() < end:
                    time.sleep(0.15)
                    continue
                if not el.enabled:
                    raise Halt("blocked", f"{loc.describe()} is disabled", {"screen": snap})
                if loc is step.target:
                    step.seen = {"role": el.role, "name": el.name}
                return el, snap
            if found.twins:
                if self.cur and self.cur.sight is not None:
                    self.cur.sight.number(snap)     # so [ref] below means the same as in the receipt
                self.stage.hints([{"n": i, "rect": list(e.rect)} for i, e in enumerate(found.twins, 1)])
                self.stage.later("hints", 12.0, lambda: self.stage.hints([]))
                lines = "; ".join(f"{i}: {e.line()}" + (f' in "{e.group}"' if e.group else "")
                                  for i, e in enumerate(found.twins, 1))
                raise Halt("blocked", f"{len(found.twins)} controls match {loc.describe()}. Pick one by its "
                                      f"[ref] or add nth. Candidates, numbered on screen: {lines}", {"screen": snap})
            if time.monotonic() >= end:
                break
            time.sleep(0.18)
        near = ", ".join(e.line() for e in (last.near if last else [])[:5])
        raise Halt("blocked", f"could not find {loc.describe()}" + (f". Closest: {near}" if near else ""),
                   {"screen": snap})

    def _approach(self, el, snap) -> tuple[int, int, int, int]:
        """Bring the window forward, ring the target, and glide the real cursor onto it."""
        self._check_pin()
        if el.role not in ("point", "seen"):
            owner = snap.hwnd
            fg = uia.foreground()
            if owner and fg != owner and fg not in snap.windows:
                self._check_pin()
                uia.focus_window(owner)
                time.sleep(0.08)
        rect = self._where(el)
        for _ in range(4):                      # a page that is sliding into place takes its buttons along: go after it
            x, y = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
            if el.role in ("document", "textbox") and rect[3] - rect[1] > 160:
                y = rect[1] + 40
            if el.role != "point":
                self.stage.mark("t0", rect, "target")
            if not hands.glide(x, y, self._abort, self.speed):
                self._interrupted()
            was, rect = rect, (uia.live_rect(el) if el.com is not None else None) or rect
            if max(abs(a - b) for a, b in zip(was, rect)) <= 3:
                break
        return rect

    @staticmethod
    def _where(el) -> tuple[int, int, int, int]:
        """Where a control is at this moment, which need not be where it was when the window was read."""
        return (uia.live_rect(el) if el.com is not None else None) or tuple(el.rect)

    def _commit_gate(self, it: Intention, step: Step, rect, risky: bool) -> None:
        """Irreversible steps wait for one light gesture: the word go, a tap of the key, or the
        human's own click on the parked target. Never a dialog."""
        if not self.confirm or not (step.commit or risky) or it.go_all:
            return                              # (config: confirm_irreversible = false) no waiting, it just clicks
        with self._cv:
            self._go = self._user_clicked = False
            self._commit_rect = rect or (0, 0, -1, -1)
            it.status = "waiting_go"
            it.note = "Say go, or click it yourself" if rect else "Say go to continue"
        self._show()
        self.stage.bubble(it.note, "wait")
        if rect:
            self.stage.mark("t0", rect, "commit", "go?")
        if self.floor is not None:
            self.floor(10.0)                    # "go" needs no wake phrase for a moment; not for long, or a passing "yes" would do
        end = time.monotonic() + 90
        try:
            with self._cv:
                while not (self._go or self._user_clicked or self._cancel or self._interrupt or self._skip):
                    if time.monotonic() > end:
                        raise Halt("blocked", f"step {step.n} needs the user's go and nobody answered in 90 seconds")
                    self._cv.wait(0.2)
                clicked = self._user_clicked
        finally:
            self._commit_rect = None
            it.status, it.note = "running", ""
            if self.floor is not None:
                self.floor(0.0)
        if self._cancel or self._interrupt or self._skip:
            self._gate()
        step.by_user = clicked
        it.amendments.append(f"user {'clicked it themselves' if clicked else 'said go'} for step {step.n}")
        self._show()
        self.stage.bubble(step.caption(), "act")

    # ---- did it work? ---------------------------------------------------------------------
    def _verify(self, step: Step, before) -> None:
        if step.expect is None:
            if before is None or step.do in ("hover", "scroll", "wait"):
                return
            end = time.monotonic() + 0.7
            time.sleep(0.09)
            while True:
                snap = uia.snapshot()
                if snap.signature() != before:
                    self._fresh = snap
                    return
                if time.monotonic() >= end:
                    step.detail = "no visible change"
                    return
                time.sleep(0.12)
        end = time.monotonic() + step.timeout
        why = ""
        while True:
            if self._abort():
                self._gate()
            self._check_pin()
            ok, why = self.check(step.expect)
            if ok:
                return
            self._foreseen(step, True)
            if time.monotonic() >= end:
                break
            time.sleep(0.12)
        raise Halt("blocked", f"step {step.n} acted, but the expected result did not appear: {why}",
                   {"screen": uia.snapshot()})

    def check(self, expect: dict, snap=None) -> tuple[bool, str]:

        def s():
            nonlocal snap
            if snap is None:
                snap = uia.snapshot()
            return snap

        for key, val in expect.items():
            if key == "any":
                reasons = []
                for option in val:
                    ok, reason = self.check(option, s())
                    if ok:
                        break
                    reasons.append(reason)
                else:
                    return False, " or ".join(reasons)
            elif key == "ready":
                from .views import loading
                if not s().els or loading(s()):
                    return False, "still loading"
            elif key == "window":
                title = uia.window_title(uia.foreground())
                if str(val).strip().startswith("#"):
                    if str(val).strip() != f"#{uia.foreground()}":
                        return False, f'window {val} is not in front (front window: "{title}" #{uia.foreground()})'
                elif name_score(str(val), title) < 0.75:
                    return False, f'window "{val}" is not in front (front window: "{title}")'
            elif key == "visible":
                f = self._find(s(), parse(val))
                if not (f.ok or f.twins) or (f.ok and f.el.offscreen):
                    return False, f"{parse(val).describe()} is not visible"
            elif key == "gone":
                f = self._find(s(), parse(val))
                if (f.ok and not f.el.offscreen) or f.twins:
                    return False, f"{parse(val).describe()} is still there"
            elif key == "text":
                if not self.reads(str(val), s()):
                    return False, f'text "{val}" is not on screen'
            elif key in ("state", "value"):
                if not (isinstance(val, (list, tuple)) and len(val) == 2):
                    return False, f'{key} must be [target, "{ "on" if key == "state" else "text" }"]'
                f = self._find(s(), parse(val[0]))
                if not f.ok:
                    return False, f"{parse(val[0]).describe()} not found"
                have = (f.el.state if key == "state" else (f.el.value or f.el.name)) or ""
                want = str(val[1]).lower()
                if key == "value" and want not in have.lower() and f.el.role in ("textbox", "document"):
                    have = uia.full_text(f.el) or have
                if (key == "state" and not same_state(have, want)) or (key == "value" and want not in have.lower() and not says(want, have)):
                    return False, f'{parse(val[0]).describe()} is "{uia._clip(have, 120)}", not "{val[1]}"'
            elif key == "changed":
                pass
        return True, ""

    @staticmethod
    def reads(want: str, snap) -> bool:
        """Do these words stand anywhere in this window?"""
        return any(says(want, e.name) or (e.value and says(want, e.value)) for e in snap.els) or Executor._written(want, snap)

    @staticmethod
    def _written(want: str, snap) -> bool:
        """Not on a control: ask the documents and text boxes for everything they say, not only the part in view."""
        page = snap.page
        boxes = [e for e in snap.els if e.role in ("document", "textbox") and e.com is not None and (e.focused or e is page)]
        return any(says(want, uia.full_text(e) or "") for e in boxes[:3])

    def _window_list(self) -> str:
        return uia.listing(uia.top_windows()[:12])
