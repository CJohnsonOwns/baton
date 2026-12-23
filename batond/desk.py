"""The front desk: while one job is being done, somebody still has to listen.

There is one cursor and one model driving it. When you say something new in the middle of its work, that used to
interrupt it, whatever it was. Now it goes past the desk first, like a receptionist who takes the call while the
craftsman keeps working:

  change      about the job in hand: it is told at once, as before
  next        a separate job that needs the screen: it waits its turn
  background  a separate job that doesn't: the back room starts on it now (backroom.py)
  question    answered from here, and the work goes on
  stop, ignore

Plain cases are sorted by their words, here on the PC. For the rest there is one small conversation with a fast model,
begun while a job is going on and you start to speak, and closed again after. If it is slow or gone, the words count
as a change, which is what always happened.
"""
from __future__ import annotations

import logging
import queue
import re
import threading
import time
from typing import Any, Callable, NamedTuple, Optional

from .mask import mask
from .phone import Line

log = logging.getLogger("baton.desk")
IDLE = 60.0


class Chat:
    """A small conversation with no tools at all: words (and pictures) in, words out."""

    def __init__(self, engine: Any, who: Line, system: str):
        self.talk = engine.talk(who.model, who.effort, system)
        self.asked = 0

    def alive(self) -> bool:
        return self.talk.alive

    def ask(self, text: str, pictures: Any = (), timeout: float = 30.0, stop: Callable[[], bool] = lambda: False) -> Optional[str]:
        """None if there was no answer in time; the conversation is no use after that. "" if it went wrong."""
        if not self.talk.alive:
            return None
        self.talk.send(text, [("", p) for p in pictures])
        self.asked += 1
        end = time.monotonic() + timeout
        while time.monotonic() < end and not stop():
            try:
                ev = self.talk.next(timeout=0.1)
            except queue.Empty:
                continue
            if ev is None:
                return None
            if ev.get("type") == "result":
                return "" if ev.get("is_error") else (ev.get("result") or "").strip()
        self.close()
        return None

    def close(self) -> None:
        self.talk.close()


class Sorted(NamedTuple):
    what: str                   # change, next, background, question, stop, ignore
    kind: str = ""              # background: web or files
    text: str = ""              # question: the answer. Otherwise the request, without the "meanwhile"
    title: str = ""             # background: two or three words to call it by


# ---- by the words alone ---------------------------------------------------------------------------------

_POLITE = r"(?:(?:hey|okay|ok|oh|so|and|also|um|uh|baton|computer|alright)[\s,.]+)*"
_BACK = re.compile(rf"^{_POLITE}(?:in the background|meanwhile|in the meantime|at the same time|while (?:you're|you are|that's|that is|it's) (?:doing|at|working on|busy with|going|running|painting|drawing)?\s*(?:that|it|this)?)[\s,]+(?P<rest>.{{6,}})$"
                   r"|^(?P<first>.{6,}?)[\s,]+(?:in the background|in the meantime|meanwhile|at the same time)[.!]?$", re.I)
_NEXT = re.compile(rf"^{_POLITE}(?:(?:after (?:that|this|you're done(?: with (?:that|this))?)|when (?:you're|you are|that's|it's) (?:done|finished|ready)(?: with (?:that|this|it))?|once (?:you're|that's|it's) (?:done|finished)|"
                   rf"next(?: up)?|afterwards|then after)[\s,]+)(?P<rest>.{{4,}})$|^(?P<first>.{{4,}}?)[\s,]+(?:after (?:that|this)|when (?:you're|that's) (?:done|finished)|afterwards|once (?:you're|that's) done)[.!]?$", re.I)
_CHANGE = re.compile(rf"^{_POLITE}(?:no\b|not\b|nope|actually|instead|wait|rather|make (?:it|that|this|them|the)\b|(?:a (?:bit|little)|much|way|more|less|bigger|smaller|darker|lighter|brighter|faster|slower|further|higher|lower|left|right|up|down)\b|"
                     r"use (?:the|a|that|this|less|more)\b|don't|do not|try\b|change|undo|redo|fix|leave|keep|remove|get rid|that's (?:wrong|not|good|enough|too)|it(?:'s| is| should| needs| looks)|that (?:one|should|looks|isn't)|you (?:missed|forgot|need|should)|"
                     r"i (?:said|meant|don't|didn't|want (?:it|that|them))|the (?:\w+ )?(?:one|other)\b|with\b|without\b|add (?:a|an|some|more|the)\b)", re.I)
_OF_WEB = re.compile(r"\b(?:look up|search|research|find out|google|online|the web|internet|news|weather|price|prices|review|reviews|compare|best|cheapest|latest|recipe|website|article)\b", re.I)
_OF_FILES = re.compile(r"\b(?:files?|folders?|downloads|documents|desktop|csv|text file|rename|sort (?:my|the|out)|organi[sz]e|tidy|notes file|markdown|handoff)\b", re.I)


def kind_of(words: str) -> str:
    return "files" if _OF_FILES.search(words) and not _OF_WEB.search(words) else "web" if _OF_WEB.search(words) else ""


def plainly(words: str) -> Optional[Sorted]:
    """What the words say outright, or None."""
    w = " ".join(words.split())
    m = _BACK.match(w)
    if m:
        rest = m["rest"] or m["first"]
        return Sorted("background", kind_of(rest), rest) if kind_of(rest) else None
    m = _NEXT.match(w)
    if m:
        return Sorted("next", "", m["rest"] or m["first"])
    if _CHANGE.match(w):
        return Sorted("change")
    return None


# ---- and what they don't ------------------------------------------------------------------------------------

SORT = """You are the front desk of Baton, a voice assistant that works a Windows PC with its one mouse and keyboard. It is busy with a job right now. The user has just said something else out loud (through speech recognition, so read it generously). You decide where it goes, in one go, without asking anything. Reply with one line, starting with one of these words:

CHANGE   it is about the job in hand: a correction, an addition, a detail, an answer to it, or anything that must reach the one doing that job. Also anything about the window it is working in.
NEXT   a separate job that needs the screen, the mouse or an app: opening, clicking, typing, drawing. It will be done right after this one.
BACKGROUND web | <a name for it, two or three words> | <the job, in full>   a separate job that is only looking things up or researching on the web.
BACKGROUND files | <name> | <the job, in full>   a separate job that is only about reading, sorting or writing files.
QUESTION: <your answer>   a question you can answer right now from what you know or from the state of the job given to you, in plain words, at most 60 words. How far it is, what is left, a fact, a sum, a word. Never guess at anything on their screen, in their files or that may have changed lately: a current fact is BACKGROUND web.
STOP   they want the work stopped.
IGNORE   nothing in it for Baton: talk with somebody else, a video, or a loose remark to themselves that asks for nothing, corrects nothing and tells nothing the job needs ("hm, let me think", "where did I leave my coffee", "or maybe it was Tuesday"). A bare scrap with no link to the job is one too. A complaint, a doubt about what is being done, or a fact for the job is not: that is CHANGE.

When you can't tell whether it belongs to the job in hand, say CHANGE."""
_LINE = re.compile(r"^\W*(CHANGE|NEXT|BACKGROUND|QUESTION|STOP|IGNORE)\b[\s:|]*(?:(web|files?)\b[\s:|]*)?(.*)$", re.S)


class Desk:
    def __init__(self, engine: Any, who: Line):
        self.engine, self.who = engine, who
        self.chat: Optional[Chat] = None
        self._lock = threading.Lock()
        self._used = 0.0

    def warm(self) -> None:
        """Somebody has begun to speak while a job is going on."""
        with self._lock:
            self._used = time.monotonic()
            if self.engine is None or self.chat is not None and self.chat.alive() and self.chat.asked < 12:
                return
            if self.chat is not None:
                self.chat.close()
            self.chat = Chat(self.engine, self.who, SORT)
        threading.Thread(target=self._put_away, name="baton-desk", daemon=True).start()

    def _put_away(self) -> None:
        mine = self.chat
        while mine is not None and self.chat is mine and mine.alive():
            time.sleep(2)
            with self._lock:
                if self.chat is mine and time.monotonic() - self._used > IDLE:
                    self.chat = None
                    mine.close()

    def close(self) -> None:
        with self._lock:
            chat, self.chat = self.chat, None
        if chat is not None:
            chat.close()

    def sort(self, words: str, state: str, timeout: float = 6.0) -> Sorted:
        """Where these words go. `state` is the job in hand, as text."""
        got = plainly(words)
        if got is not None:
            return got
        self.warm()
        chat, t = self.chat, time.monotonic()
        answer = chat.ask(mask(f"The job in hand:\n{state}\n\nThey just said: \"{words}\""), timeout=timeout) if chat is not None else None
        got = read(answer, words)
        self._used = time.monotonic()
        log.info("the desk: %r is %s%s (%.1f s)", words, got.what, f" ({got.kind})" if got.kind else "", time.monotonic() - t)
        return got


def read(answer: Optional[str], words: str) -> Sorted:
    m = _LINE.match(answer or "")
    if not m:
        return Sorted("change")
    what, kind, text = m[1].lower(), (m[2] or "").lower(), m[3].strip()
    if what == "background":
        kind = {"file": "files"}.get(kind, kind) or kind_of(words)
        name, bar, rest = (x.strip() for x in text.partition("|"))
        return Sorted("background", kind, (rest if bar else text) or words, name[:42] if bar else "") if kind else Sorted("next", "", words)
    if what == "question":
        return Sorted("question", "", text) if text else Sorted("change")
    return Sorted(what, "", words if what == "next" else "")
