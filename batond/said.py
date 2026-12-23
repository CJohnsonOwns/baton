"""Three things about a sentence that matter before anyone asks what it means.

  * Did it end, or only stop? "Hey, can you..." is held for a moment and joined to whatever comes next.
  * Is there a "stop" in it? While Baton is working that is acted on here, at once, without asking a model.
  * What was said just now, including what was thrown away? The last minute or so is kept (in memory only), so
    "did you hear me?" can be answered by doing the thing.
"""
from __future__ import annotations

import re
import time
from collections import deque
from typing import NamedTuple, Optional

from .commands import HEAD, clean

# Words nobody ends a request on. (Shorter than the list that decides how long to wait: "play" and "scroll" can end one.)
_OPEN_END = re.compile(
    r"(?:^|\s)(?:and|and then|then|or|but|to|the|a|an|my|your|his|her|their|into|onto|for|from|with|of|at|by|about|called|named|if|so|so that|"
    r"because|which|whose|is|are|was|were|than|as|like|also|um+|uh+|i want|i want you|i need|i need you|i'd like|let's|remind me|remind me to|"
    r"(?:can|could|would|will|do|did|are|should) (?:you|i|we)|(?:can|could|would|will) you (?:please|just|maybe|also)|go ahead and|"
    r"search for|look for|look up|how about|what about|put it|make it|move it|turn it)$", re.I)
# Two-word commands and full questions that happen to end that way.
_WHOLE = re.compile(r"(?:^|\s)(?:who|what|where|how|which|when) (?:is|are|was|were|am) (?:that|this|it|they|he|she|there|these|those|\w+ (?:from|for|with|about|at))$"
                    r"|(?:what|who|where)\b.*\b(?:for|from|with|about|at|to|of|like)$|^(?:me too|you too)$"
                    # "take me to where the map is", "tell me what time it is"; but not "what I want is"
                    r"|\b(?:where|who|how|when|which|what(?! (?:i|we|you)\b))\s+(?!the (?:is|are)\b)\w.*\s(?:is|are|was|were)$"
                    # "leave the rest as it is", "keep them the way they were", "send it as is"; but not "as it is" to begin with
                    r"|\w\s+(?:as|like|than|the way|how) (?:it|they|that|this|these|those|things|everything|all of it|the (?:rest|others?)) (?:all |now |already )?"
                    r"(?:is|are|was|were)$|\w\s+as(?:-| )is$", re.I)


def unfinished(raw: str) -> bool:
    """Did they stop half way? Only ever asked about a sentence that isn't a complete command."""
    text = clean(raw)
    if not text or raw.rstrip().endswith(("?", "!")) and not re.search(r"\b(?:can|could|would|will) you$", text):
        return False
    if _WHOLE.search(text):
        return False
    return bool(_OPEN_END.search(text)) or raw.rstrip().endswith(("...", "…", "-", "—", ",")) or only_opener(raw)


def only_opener(raw: str) -> bool:
    """"Hey, can you": polite noises with no request in them yet. Nothing is lost by waiting for the rest."""
    text = clean(raw)
    return bool(text) and HEAD.sub("", text + " x", count=1).strip() == "x" and bool(re.search(r"\b(?:you|to|let's|lets|and|please|wanna)$", text))


def join(first: str, then: str) -> str:
    """The two halves of a request, as one."""
    if only_opener(first) and HEAD.match(then):
        return then                             # they began again from the start
    first = re.sub(r"[\s.,…—–-]+$", "", first)
    return f"{first} {then}".strip()


# ---- stop --------------------------------------------------------------------------------------------

_LEAD = (r"^(?:(?:hey|ok|okay|alright|right|no|nope|oh|god|shit|dude|please|just|now|computer|baton|claude|haiku|sonnet|opus|fable|um+|uh+|can you|could you|will you|would you|"
         r"you can|you need to|you have to|you should|i need you to|i want you to|i'd like you to|i said|i told you to|i asked you to|and|so|but|for now|actually|"
         r"wait|whoa|hang on|hold on|full|fully|completely|immediately)\s+)*")
_TAIL = (r"(?:\s+(?:please|now|right now|right there|there|here|again|it|that|this|everything|all of (?:it|that|this)|all that|immediately|already|for now|for a (?:second|sec|minute|moment|bit)|a (?:second|sec|minute|moment)|"
         r"the (?:job|task|queue|painting|drawing|work)|(?:doing|working on|with) (?:it|that|this|everything|anything|what you're doing|what you are doing)|what you're doing|what you are doing|"
         r"working|painting|drawing|typing|clicking|moving|scrolling|going|thank you|thanks|okay|computer|baton|claude))*$")
_STOP = re.compile(_LEAD + r"(?:(?:full |hard |emergency )?stop|cancel|abort|halt|freeze|quit it|knock it off|cut it out|never ?mind|forget it|stand down|enough)" + _TAIL)
_WAIT = re.compile(_LEAD + r"(?:wait|pause|hold on|hang on|hold it|hold up|one (?:second|sec|moment|minute)|give me a (?:second|sec|moment|minute)|wait up)" + _TAIL)
_LATER = re.compile(r"\b(?:when|whenever|if|once|after|until|till|unless|before|as soon as|then)\b", re.I)
_DID_YOU = re.compile(r"^(?:(?:hey|hello|okay|ok|computer|claude|baton|are you)\s*)*(?:(?:can|did|do|could) you (?:even )?hear (?:me|that|what i said)|are you (?:there|listening|deaf)|hello|you there|hear me)?$")


def _kind(text: str) -> str:
    t = re.sub(r"\b(\w+)(?: \1\b)+", r"\1", text)         # "stop stop stop"
    return "stop" if _STOP.match(t) else "wait" if _WAIT.match(t) else ""


def _apart(bit: str) -> list[str]:
    """"Stop drawing and close Paint", "stop please the tree is wrong": the stop, then the rest."""
    for rx in (r"^(.+?)\s+(?:and then|and|then|because|cause|cuz)\s+(.+)$", r"^(.+?\b(?:please|now))\s+(.+)$", r"^(.+?)\s+(let me .+|i .+|i'm .+)$"):
        m = re.match(rx, bit.strip(), re.I)
        if m and _kind(clean(m[1])) and not _LATER.match(clean(m[2])):
            return [m[1], m[2]]
    return [bit]


class Stop(NamedTuple):
    how: str            # "stop" or "wait"
    rest: str           # what else they said, for whoever decides what happens next


def stop_in(raw: str) -> Optional[Stop]:
    """A stop anywhere in what they said: "Are you there? Could you full stop, please?" counts, "stop the music" and
    "stop when it's done" don't. Only asked while Baton is working, where stopping for nothing costs a second and
    not stopping costs a painting."""
    bits = [b for b in re.split(r"[.!?;…,]+|\s[-–—]+\s", raw) if clean(b)]
    how = _kind(clean(raw))
    if how:
        return Stop(how, "")
    bits = [p for b in bits for p in _apart(b)]
    found, rest = "", []
    for i, b in enumerate(bits):
        t = clean(b)
        how = _kind(t)
        if how and not (rest and _LATER.search(rest[-1])) and not (i + 1 < len(bits) and re.match(r"(?:when|once|if|after|until|as soon as)\b", clean(bits[i + 1]))):
            found = "stop" if "stop" in (how, found) else how
        elif not _DID_YOU.match(t) and HEAD.sub("", t + " x", count=1).strip() != "x":
            rest.append(b.strip())
    return Stop(found, ". ".join(rest)) if found else None


# ---- the last minute ---------------------------------------------------------------------------------------

class Heard:
    """Everything the ear picked up lately and what became of it. Never written to disk."""

    def __init__(self, seconds: float = 90.0):
        self.seconds = seconds
        self._rows: deque = deque(maxlen=24)

    def add(self, words: str, fate: str) -> None:
        if words.strip():
            self._rows.append([time.monotonic(), " ".join(words.split())[:240], fate])

    def joined(self, words: str) -> None:
        """The last two were halves of one sentence."""
        for _ in range(min(2, len(self._rows))):
            self._rows.pop()
        self.add(words, "")

    def fate(self, fate: str, words: str = "") -> None:
        """What became of the last one (or of these words), once that is known."""
        want = " ".join(words.split())[:240]
        row = next((r for r in reversed(self._rows) if not want or r[1] == want), None)
        if row is not None:
            row[2] = fate

    def brief(self, now_saying: str = "") -> str:
        """For the model: what it may have missed. Empty unless something was missed or thrown away."""
        rows = [r for r in self._rows if time.monotonic() - r[0] < self.seconds]
        if rows and rows[-1][1] == " ".join(now_saying.split())[:240]:
            rows = rows[:-1]
        if not any(r[2] for r in rows):
            return ""
        return "\n".join(f'- {time.monotonic() - at:.0f} s ago: "{words}"' + (f" ({fate})" if fate else "") for at, words, fate in rows[-8:])
