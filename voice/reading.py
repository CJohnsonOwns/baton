"""What the speech model says it heard, and whether to believe it.

The model is given the names on screen as a glossary, so "LibreOffice" isn't written "libra office". With a long or
repetitive glossary it sometimes recites the glossary instead of listening. The rule here is the one a
court clerk would use: if the record looks like the seating plan rather than the testimony, hear it again
with the seating plan put away, and keep whichever the two hearings agree on.
"""
from __future__ import annotations

import re

from rapidfuzz import fuzz

MOST = 24                   # names in the glossary; more than this and it starts to be recited
UNSURE = -0.35              # average log-probability per word piece: real speech is nearly always above this
HOPELESS = -1.0             # words read with less certainty than this are noise (the least certain real sentence so far: -0.5)
# How a window, tab or button is, not what it is called. These sit on screen by the dozen and nobody says them.
STATES = {"modified", "unmodified", "edited", "saved", "unsaved", "selected", "unselected", "pinned", "unpinned", "minimize", "minimise", "maximize",
          "maximise", "restore", "restore down", "close", "close tab", "close window", "more", "more options", "options", "back", "forward", "reload", "refresh",
          "new tab", "add new tab", "tab search", "search tabs", "extensions", "menu", "system", "application", "text editor", "scroll up", "scroll down",
          "page up", "page down", "drop down button", "expand", "collapse", "show more", "toggle", "loading", "unread", "read", "online", "offline", "secret"}
_TAIL = re.compile(r"(?:[\s.,:;()\[\]*•–—-]+(?:" + "|".join(sorted(map(re.escape, STATES), key=len, reverse=True)) + r"))+[\s.)\]*]*$", re.I)


class Reading(str):
    """The words, with how sure the model was of them. `clear` is False when there was speech in the clip but
    nothing in this reading can be trusted; the words are then empty."""
    sure: float
    squash: float
    clear: bool

    def __new__(cls, text: str = "", sure: float = 0.0, squash: float = 1.0, clear: bool = True):
        r = super().__new__(cls, text)
        r.sure, r.squash, r.clear = sure, squash, clear
        return r


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def tidy(hints, most: int = MOST) -> list[str]:
    """A few names worth listening for: no states ("Notes. Modified." is just "Notes"), nothing twice."""
    out: dict[str, str] = {}
    for hint in hints:
        name = " ".join(str(hint).split())
        name = _TAIL.sub("", name).strip(" .,:;*•–—-")
        key = name.lower()
        if 2 <= len(name) <= 40 and key not in STATES and key not in out and re.search(r"[^\W\d_]{2}", name) and "[secret]" not in name:
            out[key] = name
        if len(out) >= most:
            break
    return list(out.values())


URGENT = {"stop", "no", "wait", "please", "go", "yes", "help", "hey", "now", "it", "back", "hold", "on"}      # people do say these ten times


def loops(text: str) -> bool:
    """The same thing over and over, more often than a person would say it."""
    ws = words(text)
    if set(ws) <= URGENT:
        return False
    if len(ws) >= 4 and len(set(ws)) == 1 and getattr(text, "sure", 0.0) < UNSURE:
        return True                             # "Clip Clip Clip Clip": a chair, a keyboard
    return len(ws) >= 6 and len(set(ws)) <= len(ws) // 4


def muddled(text: Reading, names: list[str]) -> bool:
    """Is this worth a second hearing without the names?"""
    ws = words(text)
    if not ws:
        return False
    if text.squash > 2.4 and not set(ws) <= URGENT or loops(text) or text.sure < HOPELESS:
        return True
    if text.sure > UNSURE or not names:
        return False
    known = {w for n in names for w in words(n)} | {w for s in STATES for w in words(s)}
    first = words(re.split(r"[.!?]", text, maxsplit=1)[0])
    return set(ws) <= known or bool(first and set(first) <= known and len(first) < len(ws)) or len(ws) <= 2


def better(text: Reading, plain: Reading) -> Reading:
    """The first reading, with names, or the second, without: whichever is real."""
    if not words(plain) or loops(plain) or plain.sure < HOPELESS:
        return Reading("", plain.sure, plain.squash, clear=False)
    same = fuzz.ratio(" ".join(words(text)), " ".join(words(plain)))
    return text if same >= 70 and not loops(text) and text.sure > HOPELESS else plain
