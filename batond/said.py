"""Four things about a sentence that matter before anyone asks what it means.

  * Did it end, or only stop? "Hey, can you..." is held for a moment and joined to whatever comes next.
  * Is there a "stop" in it? While Baton is working that is acted on here, at once, without asking a model.
  * Was it for Baton at all? "Sorry, I was talking to myself" takes back what was said just before it.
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
                    r"(?:is|are|was|were)$|\w\s+as(?:-| )is$"
                    # "leave it if you don't want to", "the way I used to": the rest was said before
                    r"|\b(?:don't|do not|doesn't|didn't|won't|wouldn't|can't|not|never)\b(?: \S+){0,3} (?:want|need|have|like|able|going|got|supposed|allowed|used|ready|trying|mean|plan) to$"
                    r"|\w\s+(?:if|when|whenever|unless|until|as|like|than|the way|however|wherever|because)\b(?: \S+){1,4} (?:want|wanted|need|needed|have|had|like|able|going|got|supposed|allowed|used|ready|love|prefer) to$", re.I)
# A verb that needs something after it: "The film is done processing, you can hit". The ear puts a full stop behind a
# sentence that came to an end, so one without it needs less to be taken for half.
_TAP = r"(?<!double )(?<!right )(?:hit|press|push|tap|click)"
_TAKE = r"(?:select|choose|pick|open|close|type|say|write|add|put|move|use|send|delete|drag|call)"
_LED = r"(?:you|i|we|i'll|we'll|you'll|please|and|then|now|just|so|also|can|could|should|would|will|must|gonna|wanna|let's|lets|to)"
_BARE_VERB = re.compile(rf"(?:^|\b{_LED}\s+)(?:{_TAP}|{_TAKE})$", re.I)
_WHICH = re.compile(r"\b(?:which|what|who|where|how|when|why|whatever|whichever|that|thing|things|something|anything|one|ones|if|let|help)\b", re.I)
_ONLY_LEAD = (r"^(?:(?:and|then|so|now|okay|ok|just|please|also|maybe|next|you|i|we|i'll|we'll|you'll|i'd|can|could|should|would|will|must|want|need|like|have|to|go|ahead|let's|lets|gonna|going)\s+)")
_ENDED_ON_TAP = re.compile(rf"{_ONLY_LEAD}+{_TAP}$", re.I)
_ENDED_ON_TAKE = re.compile(rf"(?:^|\s)(?:(?:can|could|would|will) you|(?:want|need|like) you to|go ahead and)(?: (?:just|please|also|then|now))* (?:open|type|say|write|add|put|move|use|drag)$", re.I)


def _needs_more(raw: str, text: str) -> bool:
    """Does it end on a verb with nothing to do it to?"""
    clause = clean(next((c for c in reversed(re.split(r"[.,;:!?…—]+", raw)) if clean(c)), ""))
    if raw.rstrip().endswith((".", "!", "?")):
        return bool(_ENDED_ON_TAP.match(clause) or _ENDED_ON_TAKE.search(clause))
    return bool(_BARE_VERB.search(text)) and not _WHICH.search(clause)


def unfinished(raw: str) -> bool:
    """Did they stop half way? Only ever asked about a sentence that isn't a complete command."""
    text = clean(raw)
    if not text or raw.rstrip().endswith(("?", "!")) and not re.search(r"\b(?:can|could|would|will) you$", text):
        return False
    if _WHOLE.search(text):
        return False
    return bool(_OPEN_END.search(text)) or raw.rstrip().endswith(("...", "…", "-", "—", ",")) or only_opener(raw) or _needs_more(raw, text)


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
         r"the (?:job|task|queue|painting|drawing|work)|(?:(?:all|any|every|everything|of|the|your|my|those|these|other) )*(?:(?:pending|remaining|queued|planned|next|current|open) )*(?:actions?|steps?|queues?|plans?|clicks?)|"
         r"(?:(?:all|any|everything|of|the|your|my|those|these|other) )*(?:pending|remaining|queued|planned) (?:jobs?|tasks?|work|stuff|things?)|(?:doing|working on|with) (?:it|that|this|everything|anything|what you're doing|what you are doing)|what you're doing|what you are doing|"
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


# "Cancel that, I'm going to drive": they take over, and nothing is left to do for anybody.
MINE = re.compile(r"^(?:(?:okay|ok|and|so|now|just|because|please|sorry|thanks|thank you)\s+)*(?:(?:i'm|i am|i'll|i will|i can|i'd|let me|i want to|i need to|i got to|i gotta|gonna|going to|i'm just)\s+)+(?:just |gonna |going to |rather )*"
                  r"(?:drive|driving|take over|taking over|take it|take the (?:wheel|mouse)|do (?:it|this|that|the rest)|doing (?:it|this|that)|handle (?:it|this|that)|finish (?:it|this|that))(?: (?:from here|myself|now|for a (?:bit|second|minute)|by hand))*$"
                  r"|^(?:it's |it is )?my turn$|^i(?:'ve)? (?:got|have) (?:it|this|the (?:mouse|wheel))(?: now| from here)?$", re.I)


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


# ---- not for you ---------------------------------------------------------------------------------------------

_NOT_YOU = re.compile(r"(?:(?:i'm|i am|i was|we were|we're|was|just|only|really|that was|it was|this is) )*(?:"
                      r"(?:talking|speaking|mumbling|muttering|chatting) (?:to|with) (?:myself|somebody else|someone else|somebody|someone|(?:my|the) \w+)|thinking out loud|"
                      r"(?:not|wasn't|isn't|i wasn't|i'm not) (?:talking|speaking) to you|(?:not|wasn't|isn't|that wasn't|this isn't|that's not|it wasn't) (?:meant )?for you)"
                      r"|(?:ignore|disregard|never ?mind|don't mind|forget) (?:me|what i (?:just )?(?:said|was saying)|(?:that )?last (?:thing|bit|one)(?: i said)?)", re.I)
_AROUND = re.compile(r"(?:u[hm]+|er+m?|oh|ah|no|nope|nah|sorry|i'm sorry|my bad|my fault|excuse me|okay|ok|yeah|yes|wait|well|just|please|hey|baton|claude|shit|fuck|fucking|damn|god|jesus|"
                     r"haha|lol|and|so|but|there|again|earlier|just now|right now|for a (?:second|sec|minute)|i|you|you're (?:good|fine|okay)|it's (?:fine|okay|all good)|all good|thanks|thank you|"
                     r"(?:you can |just |please )*(?:continue|carry on|keep going|go on|go ahead|resume|keep at it|keep (?:doing|on) (?:that|it|this|your thing)?)"
                     r"(?: (?:with |doing |from )?(?:what|where|whatever|that|it|this)(?: (?:we|you) (?:were|was|are|left)(?: (?:doing|at|on|off|working on|up to))*)?)?)", re.I)


def not_for_you(raw: str) -> Optional[str]:
    """"Sorry, I was talking to myself, keep going": None if they say nothing of the kind; else what is meant for Baton
    after all, mostly nothing (""). What came before it is taken back with it."""
    bits = [b.strip() for b in re.split(r"[.!?;…,]+|\s[-–—]+\s", raw) if clean(b)]
    rest, found = [], False
    for b in bits:
        t = clean(b)
        bare = re.sub(rf"^(?:{_AROUND.pattern}\s+)+|(?:\s+{_AROUND.pattern})+$", "", t, flags=re.I)
        if _NOT_YOU.fullmatch(t) or _NOT_YOU.fullmatch(bare):
            rest, found = [], True
        elif not re.fullmatch(rf"(?:{_AROUND.pattern})(?:\s+{_AROUND.pattern})*", t, re.I):
            rest.append(b)
    return ", ".join(rest) if found else None


# Things people say to themselves, or to somebody else, when the microphone happens to be open. (Whisper also
# hears "thank you" in a cough.)
CHATTER = re.compile(r"^(?:(?:u[mh]+|h+mm*|mm+|mhm|oh+|ah+|wow|whoa|nice|cool|sweet|great|awesome|perfect|sick|damn|huh|okay|ok|yeah|yep|"
                     r"yes|no|nope|right|alright|so|well|you|bye|haha|lol|thank you|thanks|very much|so much|for watching|good)\s*)+$")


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

    def before(self, words: str, seconds: float = 25.0) -> str:
        """What was said just before these words, if that was only a moment ago."""
        want, rows = " ".join(words.split())[:240], list(self._rows)
        i = next((i for i in reversed(range(len(rows))) if rows[i][1] == want), 0)
        return rows[i - 1][1] if i and time.monotonic() - rows[i - 1][0] < seconds else ""

    def brief(self, now_saying: str = "") -> str:
        """For the model: what it may have missed. Empty unless something was missed or thrown away."""
        rows = [r for r in self._rows if time.monotonic() - r[0] < self.seconds]
        if rows and rows[-1][1] == " ".join(now_saying.split())[:240]:
            rows = rows[:-1]
        if not any(r[2] for r in rows):
            return ""
        return "\n".join(f'- {time.monotonic() - at:.0f} s ago: "{words}"' + (f" ({fate})" if fate else "") for at, words, fate in rows[-8:])
