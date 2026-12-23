"""What a sentence means, worked out on this PC in a few milliseconds with no model.

`Commands.understand(words)` turns speech into a list of acts, each a short queue for the executor
or a small job done right here (a timer, a card). It never does anything itself, so it can also be
asked about a half-finished sentence: that is how Baton knows you are done talking.

A sentence may hold several commands ("minimize Paint and put Chrome on my left monitor"). If only
its beginning is understood, that part can start at once while the model works out the rest.

The rule everywhere: a wrong guess costs more than a two-second wait for the model. A name has to
really fit; a long sentence never matches a short button because three letters happen to agree.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional
from urllib.parse import quote_plus

from rapidfuzz import fuzz

from . import hands, uia, winman
from .locate import _norm as plain
from .locate import find, parse

log = logging.getLogger("baton.commands")

# ---- words ----------------------------------------------------------------------------------------

UNITS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen".split())}
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
            "ninth": 9, "tenth": 10}
SPOKEN_KEYS = {"control": "ctrl", "escape": "esc", "return": "enter", "windows": "win", "page down": "pagedown",
               "page up": "pageup", "space bar": "space", "spacebar": "space", "back space": "backspace",
               "arrow down": "down", "arrow up": "up", "arrow left": "left", "arrow right": "right",
               "down arrow": "down", "up arrow": "up", "left arrow": "left", "right arrow": "right"}
SHORTCUTS = {"undo": "ctrl+z", "undo that": "ctrl+z", "undo it": "ctrl+z", "redo": "ctrl+y", "copy": "ctrl+c", "copy that": "ctrl+c", "copy this": "ctrl+c",
             "paste": "ctrl+v", "paste that": "ctrl+v", "paste it": "ctrl+v", "cut": "ctrl+x", "cut that": "ctrl+x",
             "select all": "ctrl+a", "select everything": "ctrl+a", "go back": "alt+left", "back": "alt+left",
             "go back a page": "alt+left", "go forward": "alt+right", "new tab": "ctrl+t", "open a new tab": "ctrl+t",
             "close tab": "ctrl+w", "close the tab": "ctrl+w", "close this tab": "ctrl+w", "close that tab": "ctrl+w",
             "reopen tab": "ctrl+shift+t", "reopen the tab": "ctrl+shift+t", "reopen that tab": "ctrl+shift+t",
             "reopen the last tab": "ctrl+shift+t", "refresh": "f5", "reload": "f5", "refresh the page": "f5",
             "reload the page": "f5", "refresh this page": "f5", "page down": "pagedown", "page up": "pageup",
             "save": "ctrl+s", "save it": "ctrl+s", "save that": "ctrl+s", "save this": "ctrl+s", "find": "ctrl+f",
             "zoom in": "ctrl+plus", "zoom out": "ctrl+minus", "reset zoom": "ctrl+0", "next tab": "ctrl+tab",
             "previous tab": "ctrl+shift+tab", "last tab": "ctrl+shift+tab", "enter": "enter", "escape": "esc", "tab": "tab",
             "take a screenshot": "win+shift+s", "screenshot": "win+shift+s", "screenshot this": "win+shift+s",
             "lock the computer": "win+l", "lock my computer": "win+l", "lock the pc": "win+l",
             "show desktop": "win+d", "show the desktop": "win+d", "show me the desktop": "win+d",
             "show my desktop": "win+d", "minimize everything": "win+d", "minimize all windows": "win+d",
             "minimize all the windows": "win+d", "hide everything": "win+d", "task view": "win+tab",
             "clipboard history": "win+v"}

HEAD = re.compile(
    r"^(?:(?:(?:hey|hi|okay|ok)[\s,]+computer|computer(?=\s*,)|hey|hi|hello|okay|ok|so|um+|uh+|erm|er|alright|all right|now|right|and|then|also|please|just|quickly|"
    r"claude|baton|yeah|yes|well|oh|actually|go ahead and|let's|lets|try to|"
    r"(?:can|could|would|will) you(?: please| just| quickly| maybe)?|would you mind|"
    r"i(?:'d| would)? (?:want|need|like)(?: you)? to|i(?:'m| am) gonna need you to|i wanna)\b[\s,.]*)+", re.I)
TAIL = re.compile(r"[\s,]*\b(?:please|for me|right now|now|thanks|thank you|real quick|quickly|if you can|if you could|"
                  r"when you get a chance)[\s.!?]*$", re.I)
PRONOUN = {"", "it", "this", "that", "them", "here", "there", "this one", "that one", "these", "those", "something",
           "everything", "stuff", "the thing", "this thing", "that thing", "him", "her", "us", "me"}
# After "and", one of these means a new command has begun rather than more of the text before it.
VERBS = ("open|close|click|press|hit|play|pause|minimi[sz]e|maximi[sz]e|move|put|send|scroll|go to|switch to|turn|set|"
         "show|select|choose|pick|add|play|find|download|type|search|read|tell|make|then|start|stop|copy|paste|save")
JOIN = re.compile(r"\s*(?:[,;.]\s+(?:and\s+)?(?:then\s+)?|\s+and\s+then\s+|\s+and\s+|\s+then\s+)", re.I)
# "Open Notepad and ..." then a pause. Said on its own at the end, "and" is often heard as "end".
TRAILING = re.compile(r"[\s,]+(?:(?:and|then|and then)|(?<!\bthe )(?<!\bto )(?<!press )(?<!hit )(?<!push )end)[\s.,…-]*$", re.I)
DANGLING = re.compile(
    r"(?:^|\s)(?:and|then|or|but|to|the|a|an|my|your|on|in|into|onto|for|from|with|of|at|by|about|called|named|if|so|"
    r"because|that|which|is|are|was|open|click|press|type|search|search for|look up|go to|switch to|set|turn|put|move|"
    r"close|find|show me|show|play|also|like|um|uh|google|remind me|remind me to|remind me in|please|can you|could you|"
    r"i want|i want you|i need|let's|minimi[sz]e|maximi[sz]e|scroll|how|what|where|when|who|why)$", re.I)


# "Write a poem" asks for something to be made up; "write down milk and eggs" are the words themselves.
TO_COMPOSE = re.compile(r"^(?:me|us|down|up|in|it|an?|some|about|that|this|out)\b.*\b(?:poem|story|email|letter|note|summary|list|reply|response|message|"
                        r"essay|paragraph|sentence|script|joke|haiku|song|description|post|this|that|it)s?\b", re.I | re.S)
SO_MANY = re.compile(r"^(?:(?:me|us|down|out|up)\s+)*(?:(?:some|several|another|an?|the|my|your|a few|a couple(?: of)?|a dozen|\d+|one|two|three|four|five|six|seven|eight|nine|ten|"
                     r"twelve|twenty)\b(?:\s+\S+){0,4}?\s+(?:things?|ideas?|reasons?|tips?|steps?|ways?|facts?|names?|examples?|lines?|words|sentences|questions?|"
                     r"rules|instructions|directions|recipe|plan|bio|caption|headline|title|review|speech|toast|invitation|outline|schedule|table|poems?|stor(?:y|ies)|"
                     r"jokes?|haikus?|lyrics|verses?|summary|planets|countries|states|days|months|steps)\b"
                     r"|(?:what|everything) (?:you|i|we|it says|that says|is on)\b|something\b|how to\b|instructions\b|directions\b)", re.I)


def clean(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s+'%.:/]|(?<!\w)[.:/]|[.:/](?!\w)", " ", text.lower()).split())


def polite(raw: str, tail: bool = True) -> str:
    """"Could you hit print page for me, please?" -> "hit print page". Keeps capitals."""
    t = " ".join(raw.split())
    t2 = HEAD.sub("", t, count=1)
    t = t2 or t
    if tail:
        for _ in range(3):
            t2 = TAIL.sub("", t)
            if t2 == t or not t2:
                break
            t = t2
    return t.strip(" ,")


def number(text: str) -> Optional[int]:
    """"thirty five", "35", "thirty-five percent", "a hundred" -> 35, 100."""
    t = re.sub(r"\b(percent|per cent|and)\b|%", " ", text.lower().replace("-", " ")).split()
    if len(t) == 1 and t[0].isdigit():
        return int(t[0])
    if t in (["a", "hundred"], ["one", "hundred"], ["hundred"]):
        return 100
    if t in (["half"], ["halfway"], ["half", "way"]):
        return 50
    if len(t) == 1:
        return UNITS.get(t[0], TENS.get(t[0]))
    if len(t) == 2 and t[0] in TENS and 0 < UNITS.get(t[1], 0) < 10:
        return TENS[t[0]] + UNITS[t[1]]
    return None


def pick_number(text: str) -> Optional[int]:
    """A choice between numbered things: "four", "number 4", "the second one", "click twelve"."""
    t = re.sub(r"^(?:click|choose|pick|select|option|open|press|hit|tap)\s+(?:on\s+)?", "", text.strip())
    t = re.sub(r"^(?:the\s+)?(?:number\s+)?", "", t)
    if t.split()[:1] and t.split()[0] in ORDINALS:
        t2 = re.sub(r"\s+(?:one|1)$", "", t)
        return ORDINALS.get(t2)
    return number(t)


_DUR = re.compile(r"(half an|half a|an?|\d+(?:\.\d+)?|[a-z]+(?:[ -][a-z]+)?)\s+(?:and a half\s+)?(hours?|hrs?|minutes?|mins?|seconds?|secs?)"
                  r"(\s+and a half)?")


def duration(text: str) -> Optional[int]:
    """Seconds in "ten minutes", "an hour and a half", "1 hour 20 minutes", "90 seconds". None unless
    the whole text is a duration."""
    t = " ".join(text.lower().replace("-", " ").split())
    t = re.sub(r"\bone and a half (hours|minutes)\b", lambda m: f"1 {m.group(1)[:-1]} and a half", t)
    total, pos = 0.0, 0
    for m in _DUR.finditer(t):
        if t[pos:m.start()].strip() not in ("", "and"):
            return None
        q, unit = m.group(1), m.group(2)
        n = 0.5 if q.startswith("half") else 1.0 if q in ("a", "an") else float(q) if q[0].isdigit() else number(q)
        if n is None:
            return None
        size = 3600 if unit.startswith("h") else 60 if unit.startswith("m") else 1
        total += (n + (0.5 if "and a half" in m.group(0) else 0)) * size
        pos = m.end()
    if not total or t[pos:].strip():
        return None
    return int(round(total))


def clock(text: str, now: Optional[time.struct_time] = None) -> Optional[int]:
    """Seconds from now until "5 pm", "5:30", "half past six", "noon"."""
    now = now or time.localtime()
    t = " ".join(text.lower().replace("o'clock", "").replace("a.m", "am").replace("p.m", "pm").replace(".", " ").split())
    if t in ("noon", "midday"):
        h, m, half = 12, 0, "pm"
    elif t == "midnight":
        h, m, half = 12, 0, "am"
    else:
        x = re.fullmatch(r"(half past |quarter past |quarter to )?(\d{1,2}|[a-z]+)(?:[: ](\d{2}|(?!am\b|pm\b|in\b|tonight)[a-z]+(?: (?!am\b|pm\b|in\b)[a-z]+)?))?\s*(am|pm)?"
                         r"(?: in the (morning|afternoon|evening)| tonight)?", t)
        if not x:
            return None
        h = int(x.group(2)) if x.group(2).isdigit() else UNITS.get(x.group(2))
        m = 0 if not x.group(3) else number(x.group(3))
        if h is None or m is None or h > 23 or m > 59 or (h == 0 and not x.group(3)):
            return None
        m = {"half past ": 30, "quarter past ": 15}.get(x.group(1) or "", m)
        if x.group(1) == "quarter to ":
            h, m = (h - 1) or 12, 45
        half = x.group(4) or ({"morning": "am"}.get(x.group(5), "pm") if x.group(5) else "pm" if "tonight" in t else "")
    here = now.tm_hour * 60 + now.tm_min
    if half and h <= 12:
        options = [(h % 12) + (12 if half == "pm" else 0)]
    else:
        options = [h] if h > 12 else [h % 12, h % 12 + 12]
    ahead = min(((o * 60 + m) - here) % 1440 or 1440 for o in options)
    return ahead * 60 - now.tm_sec


def spell(seconds: float) -> str:
    s = int(round(seconds))
    if s < 60:
        return f"{s} second" + ("s" if s != 1 else "")
    h, m = divmod(int(round(s / 60)), 60) if s >= 600 else divmod(s // 60, 60)
    bits = [f"{h} hour" + ("s" if h != 1 else "")] if h else []
    if m:
        bits.append(f"{m} minute" + ("s" if m != 1 else ""))
    if s < 600 and s % 60:
        bits.append(f"{s % 60} seconds")
    return " ".join(bits)


# ---- places on the web -----------------------------------------------------------------------------

SITES = {
    "youtube": "https://www.youtube.com", "gmail": "https://mail.google.com", "google": "https://www.google.com",
    "google maps": "https://www.google.com/maps", "maps": "https://www.google.com/maps", "google drive": "https://drive.google.com",
    "google docs": "https://docs.google.com", "google sheets": "https://sheets.google.com", "google calendar": "https://calendar.google.com",
    "google photos": "https://photos.google.com", "google images": "https://images.google.com", "google translate": "https://translate.google.com",
    "github": "https://github.com", "reddit": "https://www.reddit.com", "amazon": "https://www.amazon.com",
    "ebay": "https://www.ebay.com", "netflix": "https://www.netflix.com", "twitch": "https://www.twitch.tv",
    "wikipedia": "https://www.wikipedia.org", "facebook": "https://www.facebook.com", "instagram": "https://www.instagram.com",
    "twitter": "https://x.com", "linkedin": "https://www.linkedin.com", "tiktok": "https://www.tiktok.com",
    "hacker news": "https://news.ycombinator.com", "stack overflow": "https://stackoverflow.com",
    "hugging face": "https://huggingface.co", "claude ai": "https://claude.ai",
    "disney plus": "https://www.disneyplus.com", "hulu": "https://www.hulu.com", "prime video": "https://www.primevideo.com",
    "paypal": "https://www.paypal.com", "speed test": "https://www.speedtest.net", "speedtest": "https://www.speedtest.net",
    "pinterest": "https://www.pinterest.com", "etsy": "https://www.etsy.com", "home depot": "https://www.homedepot.com",
    "walmart": "https://www.walmart.com", "best buy": "https://www.bestbuy.com", "imdb": "https://www.imdb.com",
}
SEARCH = {
    "google": "https://www.google.com/search?q={}", "the web": "https://www.google.com/search?q={}",
    "the internet": "https://www.google.com/search?q={}", "online": "https://www.google.com/search?q={}",
    "youtube": "https://www.youtube.com/results?search_query={}", "amazon": "https://www.amazon.com/s?k={}",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search={}", "reddit": "https://www.reddit.com/search/?q={}",
    "github": "https://github.com/search?q={}", "ebay": "https://www.ebay.com/sch/i.html?_nkw={}",
    "google maps": "https://www.google.com/maps/search/{}", "maps": "https://www.google.com/maps/search/{}",
    "google images": "https://www.google.com/search?udm=2&q={}", "images": "https://www.google.com/search?udm=2&q={}",
    "gmail": "https://mail.google.com/mail/u/0/#search/{}", "netflix": "https://www.netflix.com/search?q={}",
    "etsy": "https://www.etsy.com/search?q={}", "home depot": "https://www.homedepot.com/s/{}", "imdb": "https://www.imdb.com/find/?q={}",
    "stack overflow": "https://stackoverflow.com/search?q={}", "google scholar": "https://scholar.google.com/scholar?q={}",
}
HOSTS = {"youtube.com": "youtube", "amazon.": "amazon", "wikipedia.org": "wikipedia", "reddit.com": "reddit", "github.com": "github",
         "ebay.": "ebay", "google.com/maps": "google maps",
         "netflix.com": "netflix", "etsy.com": "etsy", "homedepot.com": "home depot"}
_SITE_ALT = "|".join(sorted(map(re.escape, SEARCH), key=len, reverse=True))


def web_address(text: str) -> Optional[str]:
    """"github dot com slash trending", "example.com" -> an address, or None."""
    t = re.sub(r"\s+dot\s+", ".", text.strip().lower())
    t = re.sub(r"\s+slash\s+", "/", t)
    if re.fullmatch(r"(?:https?://)?(?:[\w-]+\.)+(?:com|org|net|io|dev|ai|gov|edu|co|uk|app|tv|me|info|ca|de)(?:/\S*)?", t):
        return t if "://" in t else "https://" + t
    return None


# ---- the result ------------------------------------------------------------------------------------

@dataclass
class Act:
    goal: str
    steps: list[dict] = field(default_factory=list)
    call: Optional[Callable[[], Any]] = None    # done right here instead of a queue
    kind: str = ""
    safe: bool = False          # harmless and certain enough to start before the rest is understood
    moves: bool = False         # changes the window in front, so later names can't be checked yet
    free: bool = False          # ends in the user's own words: more of them may still be coming
    choices: list = field(default_factory=list)     # several controls fit: ask which


@dataclass
class Understood:
    acts: list[Act]
    rest: str = ""              # what is left for the model
    words: str = ""

    @property
    def whole(self) -> bool:
        return bool(self.acts) and not self.rest


class Now:
    """The screen at this moment, read at most once and only if a command needs it."""

    def __init__(self, point=None):
        self.point = point
        self._snap = None
        self._wins = None
        self.at = time.monotonic()

    @property
    def snap(self):
        if self._snap is None:
            self._snap = uia.snapshot()
        return self._snap

    @property
    def windows(self):
        if self._wins is None:
            self._wins = uia.top_windows()
        return self._wins

    @property
    def app(self) -> str:
        if self._snap is not None:
            return self._snap.app.lower()
        try:
            return uia.app_name(uia.window_pid(uia.foreground())).lower()
        except Exception:
            return ""

    def window(self, name: str) -> int:
        return max((winman.score(name, t, a) for _, t, a in self.windows), default=0)


class Commands:
    """Everything Baton can do without asking a model. `kit` holds the parts it may use, any of which
    can be missing: atlas, memory, layouts, timers, cards, journal, teach."""

    def __init__(self, kit: Any):
        self.kit = kit

    def _part(self, name: str):
        return getattr(self.kit, name, None)

    # -- whole sentences ------------------------------------------------------------------------
    def understand(self, raw: str, now: Optional[Now] = None) -> Understood:
        now = now or Now()
        raw = " ".join((raw or "").split())
        if not raw:
            return Understood([], "", raw)
        act = self._one(raw, now, False)
        if act:
            return Understood([act], "", raw)
        if TRAILING.search(raw):                    # they meant to add something and never did
            u = self.understand(TRAILING.sub("", raw), now)
            if u.whole:
                return u
        pieces = self._split(raw)
        if len(pieces) < 2:
            return Understood([], raw, raw)
        acts: list[Act] = []
        moved, verb, i = False, "", 0
        while i < len(pieces):
            text = pieces[i][0]
            act = self._one(text, now, moved)
            if act is None and verb and i:
                # "put Chrome on the left and Notepad on the right": the verb is said once
                act = self._one(f"{verb} {polite(text)}", now, moved)
            if act is None or act.choices:
                break
            v = re.match(r"^(put|move|snap|send|open|launch|close|minimi[sz]e|maximi[sz]e)\b", clean(polite(text)))
            verb = v.group(1) if v else (verb if act.kind == "window" else "")
            moved = moved or act.moves
            acts.append(act)
            i += 1
        return Understood(acts, raw[pieces[i][1]:].strip() if i < len(pieces) else "", raw)

    @staticmethod
    def _split(raw: str) -> list[tuple[str, int]]:
        out, pos = [], 0
        for m in JOIN.finditer(raw):
            if m.start() > pos:
                out.append((raw[pos:m.start()], pos))
            pos = m.end()
        if pos < len(raw):
            out.append((raw[pos:], pos))
        # "10.5" and "dot com" never split (the pattern needs a space after); single words like "so," do
        return [(t, p) for t, p in out if re.sub(r"\W", "", t)]

    def judge(self, raw: str) -> str:
        """Is this sentence finished? "done": a complete command. "open": it clearly isn't.
        "unsure": wait the normal time."""
        text = clean(raw)
        if not text or DANGLING.search(text) or TRAILING.search(raw) or raw.rstrip().endswith((",", "-", "…")):
            return "open"
        u = self.understand(raw)
        if u.whole and not any(a.free for a in u.acts) and not (len(u.acts) == 1 and u.acts[0].choices):
            return "done"
        return "unsure"

    # -- one command ----------------------------------------------------------------------------
    def _one(self, raw: str, now: Now, moved: bool) -> Optional[Act]:
        said = polite(raw)
        t = clean(said)
        if not t or len(t) > 400:
            return None
        for part in (self._words, self._timers, self._asks, self._cards, self._windows, self._volume, self._typing,
                     self._keys, self._scroll, self._search, self._open, self._click):
            act = part(t, said, raw, now, moved)
            if act is not None:
                return act
        return None

    # keys and shortcuts
    def _keys(self, t, said, raw, now, moved):
        if t in SHORTCUTS:
            return Act(said[:1].upper() + said[1:].rstrip("."), [{"do": "press", "keys": SHORTCUTS[t]}], kind="key",
                       moves=SHORTCUTS[t].startswith("win"))
        m = re.match(r"^(?:press|hit|push)\s+(.+?)(?:\s+(twice|once|three times|\w+ times))?$", t)
        if m:
            combo = spoken_combo(m.group(1))
            if combo:
                n = {"twice": 2, "once": 1, None: 1}.get(m.group(2)) or number((m.group(2) or "").replace(" times", "")) or 1
                return Act(f"Press {combo}", [{"do": "press", "keys": combo, "times": min(n, 50)}], kind="key")
        return None

    # typing
    def _typing(self, t, said, raw, now, moved):
        m = re.match(r"^(?:type out|type|write down|write|enter the text|enter text)[\s:,]+(.+)$", polite(raw, tail=False), re.I | re.S)
        if not m:
            return None
        text = m.group(1).strip()
        after = []
        x = re.search(r"[\s,]+(?:and\s+)?(?:then\s+)?(?:press|hit)\s+(enter|return|tab|send)[.!]?$", text, re.I)
        if x:
            text = text[:x.start()]
            after = [{"do": "press", "keys": "tab" if x.group(1).lower() == "tab" else "enter"}]
        if re.match(r"^write\b", t) and (TO_COMPOSE.match(text) or SO_MANY.match(text)):
            return None                     # "write me a poem" is a job for a model, not words to type
        if text.endswith(".") and not text.endswith(".."):
            text = text[:-1]                # the recogniser ends every phrase with a full stop
        if len(text) > 1 and text[0] in "\"“'" and text[-1] in "\"”'":
            text = text[1:-1]
        return Act("Type that", [{"do": "type", "text": text}] + after, kind="type", free=not after) if text else None

    # scrolling
    def _scroll(self, t, said, raw, now, moved):
        m = re.match(r"^(?:keep scrolling|auto ?scroll|scroll (?:slowly|continuously|by itself)|keep going down|start scrolling)(?: (up|down))?(?: slowly)?$", t)
        if m:
            return Act("Scrolling. Say faster, slower or stop",
                       [{"do": "scroll", "direction": m.group(1) or "down", "keep": True}], kind="scroll")
        m = re.match(r"^(?:go|jump|scroll)(?: all the way)?(?: back)? to the (top|bottom|end|start|beginning)()(?: of (?:the |this )?page)?$", t) \
            or re.match(r"^scroll(?: (?:all the way |back )?(?:to the |the )?(up|down|left|right|top|bottom))?(?: (?:of|on) (?:the |this )?page)?(?: (.*))?$", t) \
            or re.match(r"^(?:go )?(up|down)(?: (a lot|a bit|a little|more))?$", t)
        if not m:
            return None
        where, how = m.group(1) or "down", (m.group(2) or "").strip()
        where = {"end": "bottom", "start": "top", "beginning": "top"}.get(where, where)
        if where in ("top", "bottom"):
            return Act(f"Scroll to the {where}", [{"do": "press", "keys": "ctrl+home" if where == "top" else "ctrl+end"}], kind="scroll")
        n = number(how.replace("times", "").strip()) if how else None
        if how and n is None and not re.fullmatch(r"(?:a |way |some )?(?:lot|bit|little|little bit|more|down|up|again|some)?(?: more)?", how):
            return None
        amount = n * 3 if n else (14 if "lot" in how or "way" in how else 2 if "bit" in how or "little" in how else 6)
        return Act(f"Scroll {where}", [{"do": "scroll", "direction": where, "amount": min(amount, 60)}], kind="scroll")

    # windows and layouts
    def _windows(self, t, said, raw, now, moved):
        lay = self._part("layouts")
        if lay is not None:
            m = re.match(r"^(?:save|remember|store|call|name) (?:this|the|my|these)?\s*(?:current )?(?:window |screen )?"
                         r"(?:layout|arrangement|setup|windows)(?: of (?:my )?windows)? (?:as |called |under )?(?:my |the )?(.+?)(?: layout| setup)?$", t)
            if m:
                return Act(f"Save the {m.group(1)} layout", [{"do": "layout", "target": m.group(1), "state": "save"}], kind="window")
            m = re.match(r"^(?:load|restore|use|switch to|go to|open|apply|set up|bring up|bring back|give me|put (?:it|everything) (?:back )?(?:in|to))?\s*"
                         r"(?:my |the )?(.+?) (?:layout|arrangement|setup)$", t)
            if m and lay.find(m.group(1)):
                return Act(f"{m.group(1).capitalize()} layout", [{"do": "layout", "target": m.group(1)}], kind="window", moves=True, safe=True)
        if re.match(r"^(?:(?:put|move|send) (?:it|that|them|this|everything) back(?: where (?:it|they) (?:was|were))?(?: please)?|undo that move|move back)$", t) \
                or (t in ("undo", "undo that") and time.monotonic() - winman.last_move < 45 and winman.last_move):
            return Act("Put it back", [{"do": "window", "state": "back"}], kind="window")
        m = re.match(r"^(minimi[sz]e|maximi[sz]e|restore|close|quit|exit|shut|hide|fullscreen|full screen)(?:\s+(?:out of\s+)?(.+))?$", t)
        if m:
            state = {"m": "", "r": "restored", "h": "minimized", "f": "maximized"}.get(m.group(1)[0], "closed")
            state = state or ("minimized" if m.group(1).startswith("min") else "maximized")
            return self._window_act(state, m.group(2) or "", "", now, moved)
        m = re.match(r"^make (.+?) (?:full ?screen|maximi[sz]ed|as big as possible|fill the screen)$", t)
        if m:
            return self._window_act("maximized", m.group(1), "", now, moved)
        m = re.match(r"^(?:put|move|send|throw|shift|snap|bring|place|dock|drag|stick)\s+(.+)$", t)
        if m:
            ws = m.group(1).split()
            for i in range(1, len(ws)):
                place = " ".join(ws[i:])
                obj = " ".join(ws[:i])
                full = re.search(r"\s*(?:and )?(?:make it |in )?(?:full ?screen|maximi[sz]ed?)$", place)
                where = place[:full.start()] if full else place
                if re.match(r"^(?:on|to|onto|in|into|over|at|up|down|left|right|top|bottom|center|the|my|other|next|monitor|screen)\b", where) \
                        and winman.parse_place(where):
                    if re.fullmatch(r"(?:up|down)", where):
                        continue
                    return self._window_act("maximized" if full else "", obj, _tidy_place(where), now, moved)
        return None

    def _window_act(self, state: str, obj: str, place: str, now: Now, moved: bool) -> Optional[Act]:
        obj = re.sub(r"^(?:up|out|down)\s+", "", obj.strip())
        every = bool(re.match(r"^(?:all|every|both)\b", obj)) or bool(re.search(r"\w windows$", obj))
        slim = re.sub(r"^(?:all|every|both)(?: of)?(?: the| my)?\s+|^(?:the|my)\s+|\s+(?:window|windows|app)$", "", obj)
        if slim in ("window", "windows", "") or obj in PRONOUN or obj in ("this window", "the window", "that window", "current window", "the current window"):
            if every:
                return None                 # "close all windows": too big to do on a guess
            slim = ""
        elif re.search(r"\btab$", slim):
            return None
        elif not moved and now.window(slim) < (85 if state == "closed" else 72):
            return None
        verb = {"minimized": "Minimize", "maximized": "Maximize", "restored": "Restore", "closed": "Close"}.get(state, "Move")
        name = (("all " if every else "") + pretty(slim) + (" windows" if every else "")) if slim else "this window"
        step = {"do": "window", "target": slim, "state": state}
        if place:
            step["place"] = place
        if every:
            step["all"] = True
        return Act(f"{verb} {name}" + (f" to the {place}" if place else ""), [step], kind="window",
                   safe=state != "closed", moves=True)

    # sound
    def _volume(self, t, said, raw, now, moved):
        def act(goal, **step):
            return Act(goal, [{"do": "volume", **step}], kind="volume", safe=True)
        if t in ("mute", "mute it", "mute the sound", "mute the volume", "mute the audio", "mute my computer", "silence", "sound off", "turn off the sound"):
            return act("Mute", mute=True)
        if t in ("unmute", "unmute it", "unmute the sound", "unmute the audio", "sound on", "turn on the sound", "turn the sound back on"):
            return act("Unmute", mute=False)
        m = re.match(r"^(?:set |turn |put |change |bring )?(?:the |my )?(?:volume|sound)(?: level)?(?: (?:up|down))? (?:to |at )?(.+)$", t)
        n = number(m.group(1)) if m else None
        if n is not None and 0 <= n <= 100:
            return act(f"Volume {n}%", level=n)
        if re.match(r"^(?:max(?:imum)?|full) volume$|^(?:turn |set )?(?:the )?volume (?:to |all the way )?(?:up )?(?:max|maximum|full|all the way up)$", t):
            return act("Full volume", level=100)
        m = (re.match(r"^(?:turn |bring )?(?:the |my )?(?:volume|sound|music|audio) (up|down)(?: (.+))?$", t)
             or re.match(r"^turn (?:it|that|the (?:volume|sound|music|audio)) (up|down)(?: (.+))?$", t)
             or re.match(r"^turn (up|down) (?:the |my )?(?:volume|sound|music|audio)(?: (.+))?$", t)
             or re.match(r"^(?:make it |a bit |a little |much )?(louder|quieter|softer)()$", t))
        if m:
            up = m.group(1) in ("up", "louder")
            how = m.group(2) or t
            n = number(re.sub(r"^by ", "", m.group(2) or ""))
            size = n or (25 if re.search(r"\b(lot|much|way)\b", how) else 5 if re.search(r"\b(bit|little|touch)\b", how) else 10)
            return act("Volume up" if up else "Volume down", by=size if up else -size)
        what = r"(?: (?:the |my |this )?(?:music|song|track|video|playback|media|spotify|podcast|youtube|audio|movie))"
        m = re.match(rf"^(play|pause|resume|unpause|stop){what}$", t) or re.match(r"^(play) ?/? ?pause$", t)
        if m:
            return Act(m.group(1).capitalize(), [{"do": "press", "keys": "playpause"}], kind="media")
        if re.match(r"^(?:next|skip)(?: (?:this |the |to the next )?(?:song|track))$|^skip this (?:song|track|one)$", t):
            return Act("Next song", [{"do": "press", "keys": "nexttrack"}], kind="media")
        if re.match(r"^(?:previous|last|play the last|go back a) (?:song|track)$", t):
            return Act("Previous song", [{"do": "press", "keys": "prevtrack"}], kind="media")
        return None

    # finding things on the web
    def _search(self, t, said, raw, now, moved):
        s = said.rstrip(" .?!")
        s = re.sub(r"\s+(?:in|on|using|with) (?:google )?(?:chrome|my browser|the browser)$", "", s, flags=re.I)
        site = q = None
        for rx in (rf"^(?:search|look on|look in|go on|check)\s+(?P<s>{_SITE_ALT})\s+for\s+(?P<q>.+)$",
                   rf"^(?:do a |run a )(?P<s>{_SITE_ALT})\s+search\s+(?:for|on)\s+(?P<q>.+)$",
                   rf"^(?:search for|search|look up|look for|find|find me|look|show me|play)\s+(?P<q>.+?)\s+on\s+(?P<s>{_SITE_ALT})$",
                   r"^(?P<s>google|youtube)\s+(?P<q>.+)$",
                   r"^(?:look up|search up|do a search for|web search|search online for)\s+(?P<q>.+)$",
                   r"^(?P<here>search|search for)\s+(?P<q>.+)$"):
            m = re.match(rx, s, re.I)
            if m:
                g = m.groupdict()
                q = g["q"].strip()
                site = (g.get("s") or "").lower() or ("" if g.get("here") else "google")
                break
        if not q or clean(q) in PRONOUN or re.match(r"^(?:it|this|that|for it|for|on|in|the web|online)\b[\s,]*$", clean(q)):
            return None
        if re.search(r",|\b(?:it|this|that)\b", q) and len(q.split()) <= 3:
            return None
        cut = re.search(rf"[\s,]+(?:and|then)\s+(?:then\s+)?(?:{VERBS})\b", q, re.I)
        if cut:
            return None                     # "... and play the first one": the sentence holds more than a search
        if site == "google" and re.match(r"^(?:chrome|maps|docs|drive|sheets|calendar|photos|images|translate)$", q, re.I):
            return None
        if not site:
            # Plain "search for X" means the page in front if it can be searched, else the web.
            if moved:
                site = "google"
            elif now.app in uia.BROWSERS:
                url = now.snap.url()
                site = next((v for k, v in HOSTS.items() if k in url), "google")
            else:
                return None
        name = {"the web": "the web", "the internet": "the web", "online": "the web"}.get(site, pretty(site))
        return Act(f"Search {name} for {q}", [{"do": "open", "target": SEARCH[site].format(quote_plus(q)),
                                               "say": f"Search {name} for “{q}”"}],
                   kind="search", moves=True, free=True, safe=True)

    # opening and switching
    def _open(self, t, said, raw, now, moved):
        m = re.match(r"^(open up|open|launch|start up|start|fire up|pull up|bring up|go to|take me to|navigate to|switch to|switch over to|"
                     r"switch back to|go back to|jump to|focus on|focus|show me|show|bring back|get)\s+(.+)$", t)
        if not m and re.match(r"^(?:[\w-]+ ){1,3}settings$", t):       # "sound settings", said on its own
            m = re.match(r"^(open)\s+(.+)$", f"open {t}")
        if not m:
            return None
        verb, obj = m.group(1), m.group(2).strip()
        url = web_address(re.sub(r"^(?:the )?(?:site |website |page )", "", obj))
        if url:
            return Act(f"Open {url.split('://')[1]}", [{"do": "open", "target": url}], kind="open", safe=True, moves=True)
        obj2 = re.sub(r"^(?:the|my|a|an)\s+|\s+(?:app|application|website|web ?site|site|page|homepage|window|again|in chrome|on chrome|in my browser|"
                      r"in the browser|in a new tab|program)$", "", obj)
        obj2 = re.sub(r"^(?:the|my|a|an)\s+|\s+(?:app|application|website|site|page|window|again)$", "", obj2)
        if obj2 in PRONOUN or len(obj2.split()) > 6:
            return None
        switching = verb.startswith(("switch", "focus", "go back to", "bring back", "jump"))
        places = self._part("journal")
        page = places.place(obj2) if places is not None else None
        fit = now.window(obj2)
        if switching or (verb in ("go to", "show me", "show", "bring up", "pull up", "get") and fit >= 85 and not page):
            if fit >= 72:
                return Act(f"Switch to {pretty(obj2)}", [{"do": "focus", "target": obj2}], kind="open", safe=True, moves=True)
        if page:
            return Act(f"Open {page['name']}", [{"do": "open", "target": page["url"]}], kind="open", safe=True, moves=True)
        atlas = self._part("atlas")
        hit = None
        if atlas is not None:
            hit = atlas.lookup(f"{'open' if switching or verb == 'get' else verb} {obj}")
            if hit and float(hit.get("confidence", 0)) < 0.88:
                hit = None
        # Something on this very screen with exactly that name comes before an app elsewhere.
        if not moved and not switching and len(obj2) > 1:
            exact = self._exact(now, obj2)
            if exact is not None and not (hit and hit["kind"] == "app" and now.app in uia.BROWSERS):
                do = "double_click" if exact.role in ("listitem", "treeitem", "row") and verb != "show" else "click"
                return Act(f"Open “{exact.name[:50]}”", [{"do": do, "target": pin(now.snap, exact)}], kind="click", moves=True)
        if hit:
            return Act(hit["goal"], hit["steps"], kind="open", safe=True, moves=True)
        if obj2 in SITES:
            return Act(f"Open {pretty(obj2)}", [{"do": "open", "target": SITES[obj2]}], kind="open", safe=True, moves=True)
        if fit >= 97:
            return Act(f"Switch to {pretty(obj2)}", [{"do": "focus", "target": obj2}], kind="open", safe=True, moves=True)
        return None

    # clicking what is on screen
    def _click(self, t, said, raw, now, moved):
        m = re.match(r"^(double[- ]click|right[- ]click|left[- ]click|click on|click|tap on|tap|select|choose|pick|press|hit|push|check|tick|"
                     r"uncheck|untick|toggle)(?:\s+(?:on\s+)?(?:the\s+)?(.+))?$", t)
        if not m:
            return None
        verb, what = m.group(1).replace("-", " "), (m.group(2) or "").strip()
        do = "double_click" if verb.startswith("double") else "right_click" if verb.startswith("right") else "click"
        if what in PRONOUN:
            if now.point and not moved and what not in ("them", "everything", "something"):
                goal = {"click": "Click here", "double_click": "Double-click here", "right_click": "Right-click here"}[do]
                return Act(goal, [{"do": do, "target": {"x": now.point[0], "y": now.point[1]}}], kind="click", moves=True)
            return None
        role = None
        x = re.search(r"\s+(button|link|tab|option|checkbox|check box|icon|menu|item|switch|toggle|box|field)$", what)
        if x:
            role, what = x.group(1), what[:x.start()]
        if len(what.split()) > 7:
            return None
        if moved:                           # the screen will have changed by then: let the step find it
            return Act(f"{verb.capitalize()} “{what}”", [{"do": do, "target": what}], kind="click", moves=True) if len(what.split()) <= 4 else None
        found = find(now.snap, parse(what))
        if found.ok and fits(what, found.el.name) and not found.el.offscreen:
            el = found.el
            step = {"do": do, "target": pin(now.snap, el)}
            if verb in ("check", "tick", "uncheck", "untick") and el.role in ("checkbox", "switch"):
                step["expect"] = {"state": [step["target"], "off" if verb.startswith("un") else "on"]}
            return Act(f"{verb.capitalize()} “{el.name[:50]}”", [step], kind="click", moves=True)
        twins = [e for e in found.twins if fits(what, e.name) and not e.offscreen]
        if len(twins) == 1:
            return Act(f"{verb.capitalize()} “{twins[0].name[:50]}”", [{"do": do, "target": pin(now.snap, twins[0])}], kind="click", moves=True)
        if len(twins) > 1:
            return Act(f"{verb.capitalize()} {what}", kind="choose", choices=twins)
        return None

    @staticmethod
    def _exact(now: Now, name: str):
        want = plain(name)
        same = [e for e in now.snap.els if e.interactive and not e.offscreen and e.enabled and plain(e.name) == want
                and e.rect[2] > e.rect[0] and e.role not in ("document", "textbox")]
        return same[0] if len(same) == 1 else None

    # timers and reminders
    def _timers(self, t, said, raw, now, moved):
        timers = self._part("timers")
        if timers is None:
            return None
        if timers.ringing and re.match(r"^(?:stop|okay|ok|dismiss|got it|thanks|thank you|stop (?:the |that |it|ringing).*|turn (?:it|that) off|enough|shut up|quiet|silence)$", t):
            return Act("Timer dismissed", call=timers.dismiss, kind="timer")
        m = re.match(r"^(?:stop|cancel|delete|clear|remove|turn off|kill) (?:the |my |that |all (?:the |my )?)?(.*?)\s*(?:timers?|alarms?|reminders?|countdowns?)$", t)
        if m:
            return Act("Cancel the timer", call=lambda n=m.group(1): timers.cancel(n), kind="timer")
        if re.match(r"^(?:how (?:long|much time|much longer)(?: is| do i have)?(?: left| remaining)?(?: (?:on|in|for|is left on) (?:the |my )?(?:timer|alarm))?|"
                    r"time left|what's left on (?:the |my )?timer|(?:check|show)(?: me)? (?:the |my )?timers?)$", t) and timers.items:
            return Act("Time left", call=timers.left, kind="timer")
        m = re.match(r"^add (.+?)(?: to (?:the |my )?(?:timer|alarm))?$", t)
        if m and timers.items and duration(re.sub(r"\s+more$", "", m.group(1))):
            return Act("More time", call=lambda s=duration(re.sub(r"\s+more$", "", m.group(1))): timers.extend(s), kind="timer")
        s = said.rstrip(" .?!")
        m = (re.match(r"^remind me (?:in |after )(?P<d>.+?) (?:to|that|about) (?P<w>.+)$", s, re.I)
             or re.match(r"^remind me (?:to|that|about) (?P<w>.+) in (?P<d>.+?)$", s, re.I)
             or re.match(r"^in (?P<d>.+?),? remind me (?:to|that|about) (?P<w>.+)$", s, re.I))
        if m and duration(m.group("d")):
            return self._timer(timers, duration(m.group("d")), m.group("w"), said_last=m.re.pattern.endswith("(?P<w>.+)$"))
        m = (re.match(r"^remind me at (?P<c>.+?) (?:to|that|about) (?P<w>.+)$", s, re.I)
             or re.match(r"^remind me (?:to|that|about) (?P<w>.+) at (?P<c>.+?)$", s, re.I))
        if m and clock(m.group("c")):
            return self._timer(timers, clock(m.group("c")), m.group("w"), said_last=False)
        lead = r"^(?:(?:set|start|make|create|give me|begin|run|put on)\s+)?(?:me\s+)?(?:a|an|the|another)?\s*"
        m = (re.match(lead + r"(?:timer|countdown)\s*(?:for|of|to|at)?\s+(?P<d>.+?)(?:\s+(?:called|named|for|labelled|to)\s+(?P<w>.+))?$", s, re.I)
             or re.match(lead + r"(?P<d>.+?)\s+(?:timer|countdown)(?:\s+(?:called|named|for|labelled|to)\s+(?P<w>.+))?$", s, re.I))
        if m and duration(m.group("d")):
            return self._timer(timers, duration(m.group("d")), m.group("w") or "", said_last=False)
        m = re.match(lead + r"(?P<w>.*?)\s*(?:alarm)\s*(?:for|at)\s+(?P<c>.+)$", s, re.I)
        if m and (clock(m.group("c")) or duration(m.group("c"))):
            return self._timer(timers, clock(m.group("c")) or duration(m.group("c")), m.group("w"), said_last=False)
        return None

    @staticmethod
    def _timer(timers, seconds: int, what: str, said_last: bool) -> Act:
        what = re.sub(r"^(?:the|a|an)\s+", "", (what or "").strip())
        return Act(f"Timer: {spell(seconds)}", call=lambda: timers.add(seconds, what), kind="timer", free=said_last)

    # small questions with an answer right here
    def _asks(self, t, said, raw, now, moved):
        if re.match(r"^(?:what(?:'s| is)? (?:the )?(?:current )?time(?: is it)?(?: now)?|what time is it|time|do you have the time|tell me the time)$", t):
            return Act("The time", call=lambda: ("say", time.strftime("%I:%M %p").lstrip("0")), kind="ask")
        if re.match(r"^(?:what(?:'s| is) (?:the |today's )?(?:date|day)(?: today| is it)?|what day is (?:it|today)|what(?:'s| is) today)$", t):
            return Act("The date", call=lambda: ("say", time.strftime("%A, %B ") + str(time.localtime().tm_mday)), kind="ask")
        if re.match(r"^(?:what(?:'s| is) (?:the )?volume(?: at)?|how loud is it)$", t):
            return Act("The volume", call=_volume_words, kind="ask")
        return None

    # things drawn on screen
    def _cards(self, t, said, raw, now, moved):
        cards = self._part("cards")
        if cards is None:
            return None
        if t in ("what can i say", "what can you do", "help", "help me", "show help", "show me what i can say", "what are the commands",
                 "show commands", "list commands", "what do you know"):
            return Act("What you can say", call=cards.help, kind="card")
        if re.match(r"^what(?:'s|s| is) new(?: in baton| with you)?$", t):
            return Act("What's new", call=cards.news, kind="card")
        noun = r"(?:graphic|card|chart|table|graph|diagram|visual|drawing|breakdown)"
        lead = r"^(?:show|open up|open|bring up|bring back|pull up|put up|give me)(?: me)?(?: back)?"
        m = re.match(rf"{lead} (?:that|the|my|your)(?: last| same| previous)? {noun}(?: (?:again|back up|back))?(?: (?:that shows|which shows|showing|with|of|about|for) (.+?))?(?: again)?$", t)
        if (m or re.match(rf"^(?:show me |bring back |bring up |open )?the last {noun}$", t)) and cards.items:
            about = re.sub(r"\b(?:all|the|my|those)\b", " ", (m and m.group(1)) or "").strip()
            if not about or cards.find(about):
                return Act("Show it again", call=lambda n=about: cards.again(n), kind="card")
        m = re.match(rf"^(?:show|open|bring up|bring back|pull up)(?: me)? (?:the |my |that )?(.+?) {noun}(?: again)?$", t)
        if m and cards.find(m.group(1)):
            return Act("Show it again", call=lambda n=m.group(1): cards.again(n), kind="card")
        if re.match(r"^(?:what (?:do|have) you (?:remember|remembered|learned)|show (?:me )?(?:your|the) memory|what did you learn)$", t) and self._part("memory"):
            return Act("What I remember", call=lambda: cards.remembered(self._part("memory")), kind="card")
        if re.match(r"^(?:what (?:did|have) (?:you|we|i) (?:do|done|did|ask|asked)(?: you)?(?: (?:today|so far|just now))?|show (?:me )?(?:the |my |your )?history)$", t) \
                and self._part("journal"):
            return Act("What we did", call=lambda: cards.history(self._part("journal")), kind="card")
        return None

    # naming, teaching, repeating
    def _words(self, t, said, raw, now, moved):
        name = r"(?P<n>[\w' .-]{2,60}?)"
        journal, memory, teach = self._part("journal"), self._part("memory"), self._part("teach")
        if journal is not None:
            m = re.match(rf"^(?:call|name|save|remember|bookmark) (?:this|that|the) (?:page|site|website|tab)(?: as| under)? (?:my |the )?{name}$", t)
            if m:
                return Act("Remember this page", call=lambda n=m.group("n"): journal.name_page(n), kind="name")
        if memory is not None:
            m = (re.match(rf"^(?:call|name) (?:that|this|it) (?:my |the )?{name}$", t)
                 or re.match(rf"^(?:remember|save) (?:that|this|it) as (?:my |the )?{name}$", t)
                 or re.match(rf"^when i say {name},? do (?:that|this|it)$", t)
                 or re.match(rf"^next time i say {name},? do (?:that|this|it)$", t))
            if m and getattr(self.kit, "name_last", None):
                return Act(f"Call it “{m.group('n')}”", call=lambda n=m.group("n"): self.kit.name_last(n), kind="name")
        if teach is not None:
            if teach.on:
                if re.match(r"^(?:stop watching|stop|done|i'm done|that's it|that's all|finished|okay done|end|stop recording|that is it|got it)$", t):
                    return Act("Stop watching", call=teach.finish, kind="teach")
            else:
                m = re.match(rf"^(?:watch me(?: do (?:this|it|that))?|watch this|let me show you(?: how)?|learn this|watch what i do|record this)"
                             rf"(?:[ ,]+(?:it's|it is|this is|and)?\s*(?:called|call it)\s+{name})?$", t)
                if m:
                    return Act("Watching", call=lambda n=m.group("n") or "": teach.start(n), kind="teach")
        if getattr(self.kit, "repeat", None) and re.match(
                r"^(?:again|do (?:that|it) again|repeat that|same again|one more time|once more|do the same(?: thing)?(?: again)?)$", t):
            act = self.kit.repeat()
            return act
        return None


# ---- helpers -----------------------------------------------------------------------------------------

def _volume_words():
    level, muted = winman.volume()
    return "say", f"Volume {level}%" + (", muted" if muted else "")


def _tidy_place(where: str) -> str:
    where = re.sub(r"^(?:(?:on|to|onto|in|into|over|at|up|the|my|of)\s+)+", "", where)
    return re.sub(r"\b(?:the|my) ", "", where)


def pretty(name: str) -> str:
    fix = {"youtube": "YouTube", "github": "GitHub", "vs code": "VS Code", "ebay": "eBay", "imdb": "IMDb",
           "libreoffice": "LibreOffice", "chatgpt": "ChatGPT", "linkedin": "LinkedIn", "paypal": "PayPal"}
    return fix.get(name.lower(), " ".join(w[:1].upper() + w[1:] for w in name.split()))


def fits(said: str, name: str) -> bool:
    """Is this really the thing they named? Whole words, or one close spelling; never a fragment."""
    w, h = plain(said), plain(name)
    if not w or not h:
        return False
    if w == h or w.replace(" ", "") == h.replace(" ", ""):
        return True
    if re.search(rf"\b{re.escape(w)}\b", h):
        # "save" for "Save As" is fine; "it" for a paragraph that happens to contain it is not
        return len(w) >= 3 and len(h.split()) <= len(w.split()) * 4 + 3
    return len(w) >= 4 and fuzz.ratio(w, h) >= 84


def pin(snap, el) -> dict:
    """A target that still means the same control when the window is read again."""
    same = [e for e in snap.els if e.role == el.role and e.name == el.name and not e.offscreen]
    if el.name and len(same) == 1:
        return {"role": el.role, "name": el.name, "exact": True}
    return {"x": el.center[0], "y": el.center[1]}


def spoken_combo(text: str) -> Optional[str]:
    """'control shift s' -> 'ctrl+shift+s', if every word is a key."""
    t = text
    for k, v in SPOKEN_KEYS.items():
        t = re.sub(rf"\b{k}\b", v, t)
    parts = [p for p in re.split(r"[\s+]+", t) if p and p not in ("and", "plus", "key", "the")]
    if not parts or len(parts) > 4:
        return None
    combo = "+".join(parts)
    try:
        hands.parse_combo(combo)
    except ValueError:
        return None
    if len(parts) == 1 and len(parts[0]) == 1:
        return None                         # a single letter is more likely a mishearing than a key
    return combo
