"""Getting a smarter model on the line.

A small fast model drives by default. Say a bigger one's name ("get Sonnet to do it", "ask Terra why",
"use Opus for this") and the job is handed to that model outright, with everything tried so far. It
stays on the line for follow-ups until you say "hang up" or go quiet for a few minutes.

This file only knows names: which models each connection has, who was asked for, and which model that is. `brain.py`
makes the call.
"""
from __future__ import annotations

import re
from typing import NamedTuple, Optional

EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")
FIRST, BEST = "first", "best"       # "a smarter model" and "the smartest model", with no name given


class Team(NamedTuple):
    """The models of one connection, unless config.toml says otherwise. Each: its id, then how hard it thinks."""
    quick: str              # drives
    adviser: str = ""       # is asked when the quick one is stuck, and looks drawings over
    worker: str = ""        # works in the background
    crew: dict = {}         # can be phoned by name
    first: str = ""         # who comes for "a smarter model"
    best: str = ""          # and for "the smartest model"


TEAMS = {
    "anthropic": Team("claude-haiku-5-5 low", "claude-sonnet-5-6 medium", "claude-sonnet-5-6 medium",
                      {"sonnet": "claude-sonnet-5-6 high", "opus": "claude-opus-5-6 high", "fable": "claude-fable-5-2 high"}, "sonnet", "fable"),
    "openai": Team("gpt-6-luna low", "gpt-6.2-sol medium", "gpt-6.2-sol medium",
                   {"terra": "gpt-6.1-terra high", "sol": "gpt-6.2-sol high", "astra": "gpt-6.3-astra high"}, "sol", "astra"),
}
TEAMS["chatgpt"] = TEAMS["openai"]


def team(kind: str, model: str = "") -> Team:
    """`model`: the one a program on this PC was connected with. It is alone there, and gets no say on how hard to think."""
    return TEAMS.get(kind) or Team(model, "", model)


class Line(NamedTuple):
    """One model at the other end."""
    name: str
    model: str
    effort: str

    @property
    def nice(self) -> str:
        m = re.match(r"claude-([a-z]+)-(\d+)(?:-(\d))?$", self.model)
        if m:
            return f"{m[1].capitalize()} {m[2]}" + (f".{m[3]}" if m[3] else "")
        m = re.match(r"gpt-([\d.]+)-([a-z]+)$", self.model)
        return f"GPT-{m[1]} {m[2].capitalize()}" if m else self.model


def line(said: str, name: str = "", effort: str = "") -> Line:
    """From "model id, how hard it thinks"."""
    model, _, hard = said.strip().partition(" ")
    hard = effort or hard.strip()
    return Line(name, model, hard if hard in EFFORTS else "")


class Wanted(NamedTuple):
    name: str
    version: str = ""       # "5.5" if they said "Opus 5.5"
    effort: str = ""        # if they said "on max"


# How the names come out of speech recognition.
SOUNDS = {"sonnet": r"son+[ei]t+s?|sonic", "opus": r"op+us|opis", "fable": r"fables?",
          "mythos": r"m[iy]th?[ou]s|methos", "haiku": r"haiku", "luna": r"luna", "terra": r"terr?a", "sol": r"sol|saul", "astra": r"astra"}
NAME = ("(?:" + "|".join(f"(?P<{k}>{v})" for k, v in SOUNDS.items()) + r")\b(?!\s+\d\d)"
        r"(?:\s+(?P<version>\d\.\d))?(?:\s+(?:(?:on|at|with)\s+)?(?P<effort>low|medium|extra high|x ?high|high|max(?:imum)?)\b)?")
IT = r"(?:\s+(?:it|this|that|them|these|the job|the task|everything|me))?"
STRONG = (r"(?:get|ask|use|try|call(?: up)?|phone(?: up)?|ring(?: up)?|dial|summon|bring in|tag(?: in)?|let|have|make|want|need|"
          r"i'd like|i would like|talk to|speak to|consult|"
          r"(?:switch|change|swap)(?: over| back)?(?: from \w+(?: \d\.\d)?)? to|upgrade" + IT + " to|"
          r"(?:hand|give|pass|send|escalate|kick)" + IT + r"(?: over| off| up| on)? to|can|could|would|will|should)")
WEAK = r"(?:with|using|via|through|by)"
NOT = r"(?<!don't )(?<!do not )(?<!not )(?<!never )(?<!how to )"
FIRM = r"(?:(?:claude|gpt)\s+)?"
_STRONG = re.compile(rf"\b{NOT}{STRONG}\s+{FIRM}{NAME}")
_WEAK = re.compile(rf"\b{WEAK}\s+{FIRM}{NAME}")
_HELLO = re.compile(rf"^{FIRM}{NAME}\s+(?:can|could|would|will|please|you|take|do|help|finish|fix|draw|make|try|write|look|tell|what|why|how)\b")
_SOMEONE = re.compile(rf"\b{NOT}{STRONG}\s+(?:me\s+)?(?:(?:a|an|the|your)\s+)?(?:much\s+|way\s+|far\s+)?"
                      r"(?:(?P<more>smarter|bigger|better|stronger|cleverer|senior|more powerful|more capable)\s+(?:model|brain|ai)"
                      r"|(?P<most>smartest|biggest|best|strongest|most powerful|most capable)\s+(?:model|brain|ai)"
                      r"|(?P<some>some(?:one|body|thing)\s+(?:smarter|better|cleverer)|(?:(?<=phone )|(?<=call ))a friend(?! of)))\b")
_LEAD = re.compile(r"^(?:(?:hey|ok|okay|alright|right|so|um|uh|well|please|baton|computer|now|then|can you|could you|would you|will you)\s+)+")
# Said about a name on the screen, or as words to be typed: none of our business.
_ABOUT = re.compile(r"^(?:type|dictate|note|make a note|add|remind|say|click|double click|right click|select|choose|pick|press|tap|play|"
                    r"scroll|close|minimi[sz]e|maximi[sz]e)\b")
_BYE = re.compile(r"^(?:(?:ok|okay|alright|right|thanks|thank you|great|please|now)\s+)*(?:"
                  r"hang up(?: the phone| on (?:him|her|them|it|\w+))?|end (?:the|that) call|"
                  r"(?:(?:go|switch|change|swap)\s+)?back to (?:haiku|luna|normal|the (?:fast|quick|normal|regular|usual|small|other) (?:one|model|brain))|"
                  r"(?:switch|change|swap)(?: over)? to (?:haiku|luna)|use (?:haiku|luna)(?: again)?|"
                  r"(?:that's all|that is all|that'll be all|goodbye|bye|thanks|thank you) (?:" + "|".join(SOUNDS.values()) + r"))$")


def _plain(words: str) -> str:
    t = re.sub(r"\.(?!\d)", " ", words.lower().replace("\u2019", "'"))
    t = re.sub(r"\b(\d) point (\d)\b", r"\1.\2", t)
    return " ".join(re.sub(r"[^\w.' ]+", " ", t).split())


def _made(m: re.Match) -> Wanted:
    g = m.groupdict()
    effort = (g.get("effort") or "").replace("extra high", "xhigh").replace("x high", "xhigh").replace("maximum", "max")
    return Wanted(next(k for k in SOUNDS if g.get(k)), g.get("version") or "", effort)


def wanted(words: str) -> Optional[Wanted]:
    """Which model these words ask for, if any. Being wrong now and then is cheap: the model that gets
    the job is also given the exact words, so a stray match only means a slower answer."""
    whole = _plain(words)
    t = _LEAD.sub("", whole)
    if _ABOUT.match(t):
        return None
    m = _STRONG.search(whole) or _HELLO.match(t)
    if m:
        return _made(m)
    m = _SOMEONE.search(whole)
    if m:
        return Wanted(BEST if m["most"] else FIRST)
    m = _WEAK.search(whole)
    return _made(m) if m else None


def goodbye(words: str) -> bool:
    """ "Hang up", "back to the fast one", "thanks, Sonnet": and nothing else in the sentence."""
    return bool(_BYE.match(_plain(words)))


class Book:
    """The numbers: names to models, from the connection and config.toml."""

    def __init__(self, usual: Line, crew: Optional[dict] = None, team: Team = TEAMS["anthropic"]):
        self.usual, self.team = usual, team
        self.crew = {**team.crew, **{k.lower(): str(v) for k, v in (crew or {}).items() if v}}

    def wanted(self, words: str) -> Optional[Wanted]:
        """Who of the ones that can be had here is asked for."""
        who = wanted(words)
        if who is None or who.name in self.crew or who.name in (FIRST, BEST) and self.crew:
            return who
        return who if who.name in self.usual.model else None

    def line(self, who: Wanted) -> Line:
        name = {FIRST: self.team.first, BEST: self.team.best}.get(who.name, who.name)
        if name not in self.crew and who.name in (FIRST, BEST) and self.crew:
            name = next(iter(self.crew))
        if name not in self.crew:
            return self.usual
        got = line(self.crew[name], name, who.effort)
        if who.version:
            got = got._replace(model=f"gpt-{who.version}-{name}" if got.model.startswith("gpt-") else f"claude-{name}-{who.version.replace('.', '-')}")
        return got if got.effort else got._replace(effort="high")

    def fast(self) -> str:
        """What the quick one is told about the others. Nothing, when it is alone."""
        if not self.crew:
            return ""
        first = self.line(Wanted(FIRST)).name
        others = [n for n in self.crew if n != first]
        return FAST.format(first=first, others=f" (or {', '.join(others)})" if others else "")


# The fast model's way of passing a job on: its whole answer is this word and a name.
HANDOVER = re.compile(r"^\W*PHONE\b[\s:*]*(\w+)?[\s*]*(?:[:.,\u2013\u2014-]+\s*(.*))?", re.S)

FAST = """

You are the quick one of a team. Smarter models are a phone call away, and the call is made by your answer: reply with only `PHONE {first}: why`{others} and that model takes the whole job over at once, with everything you tried. The user can't see that reply. Never tell the user you can't reach another model, and never leave a job undone or half done because it is hard. Phone instead when:
- they ask for another model, or for someone smarter;
- the job needs real skill or care more than speed: drawing or designing something good, long or careful writing, working out a hard problem, many steps that depend on each other. Phone straight away, before doing any of it;
- you tried and it didn't work, or the result is poorer than what they asked for.
Don't phone for things a smarter model couldn't change either: a sign-in only the user can do, or something that simply isn't there."""

SENIOR = """

You are {nice}, and this is not the usual quick job. A small fast model normally drives; you were phoned because the user asked for you by name or because it handed the job over. The job is now yours until it is properly done, so quality comes before speed:
- Start moving soon, then take as many `run` calls as it needs, each a handful of steps, so the user sees progress.
- When how it looks matters, check with `see` as you go and put right what is wrong before you finish. Judge it as the user would.
- If their words only fetch you ("get Sonnet to do it"), the job is the last thing they asked for that was not done well: do that, without asking which. If nothing was left undone, say in a few words that you are here and ask what they need.
- To draw, use `stroke` steps on the canvas: take a picture with `see` first, plan the composition in its pixels, then build it up in layers over several queues (big shapes, then shading, then fine detail). Curves need many close points. A single point is a dot, and hundreds of dots are fine. You may use the app's own brushes and sizes.
- You stay on the line for what they ask next. Your name is already shown beside your answers, so don't introduce yourself."""
