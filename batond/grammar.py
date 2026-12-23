"""The local ear: what a spoken phrase means right now, decided on this PC with no model.

While a queue is playing, a handful of words steer it (go, stop, skip, wait). When nothing is
playing, everything `commands` understands is done on the spot. Anything else is handed up to the
calling session or the built-in brain; if the first half of the sentence was clear, that half is
already under way by the time the model has read it.
"""
from __future__ import annotations

import logging
import re
import threading
from concurrent.futures import Future
import time
from typing import Any, Callable, Optional

from rapidfuzz import fuzz

from . import phone, uia
from .commands import Act, Commands, Now, Understood, clean, pick_number, polite
from .executor import Executor
from .said import CHATTER, MINE, Heard, Stop, join, not_for_you, only_opener, stop_in, unfinished
from .stage import Stage
from .undo import take_back
from .wheel import Word

log = logging.getLogger("baton")

GO = ["go", "go ahead", "continue", "resume", "carry on", "keep going", "yes", "okay", "ok", "do it", "proceed",
      "confirm", "yes go", "go on"]
GO_ALL = ["go for all", "yes to all", "go for all of them", "approve all", "go all", "yes for all"]
STOP = ["stop", "cancel", "abort", "never mind", "nevermind", "stop it", "cancel that", "quit", "forget it",
        "stop that", "stop there"]
SKIP = ["skip", "skip that", "skip this", "skip it", "skip this one", "skip that one", "leave it", "leave that",
        "not that", "no"]
PAUSE = ["pause", "wait", "hold on", "hang on", "one second", "one sec", "wait a second", "hold it"]
STOP_LONG = re.compile(r"^((okay|ok|no|wait|whoa|hey|hang on|hold on|just|please) )*stop( it| that| this| there| everything| all (of )?(that|it)|"
                       r" doing (that|this|everything|anything))?( please| now)*$")
# "Undo that" is ctrl+z, as it always was. This is everything Baton did for the last request, whatever that was.
UNDO = re.compile(r"^(?:undo|reverse|revert|take back|put back) (?:what(?:ever)? (?:you|baton|claude) (?:just )?(?:did|changed|do)(?: just now| there)?|everything you (?:just )?did|"
                  r"your last (?:thing|action|step|change|job|move)s?|the last thing you did|all (?:of )?(?:that|it))$|^(?:put (?:it|that|everything) back (?:how|the way) it was|"
                  r"undo that all|take that back)$")
CLEAR = re.compile(r"^(?:clear|clear (?:the |my )?screen|clear that|hide that|go away|dismiss|get rid of that|(?:clear|hide|close|get rid of|dismiss|remove) "
                   r"(?:your|the|that|this) (?:thing|stuff|card|box|list|overlay|bubble|graphic|chart|table|help)s?)$")


# "Carry on", with nothing playing: the job that was left. What follows says which one, if it says anything.
_CARRY = re.compile(r"^(?P<verb>(?:carry|go) on|continue|resume|keep going|keep at it|pick up|pick (?:it|that|this) (?:back )?up|finish|complete|go back|get back)(?P<rest>(?: .+)?)$")
_LAST_ONE = re.compile(r"^(?:(?:with|to|from|on|doing)\s+)*(?:where (?:you|we|i) (?:left off|stopped|were)|what(?:ever)? (?:you|we) (?:were|was) (?:doing|working on)|what (?:you|we) (?:started|began)|"
                       r"it|that|this|(?:the|that|your|my|our)(?: last| previous| unfinished| old)? (?:job|task|work|one|thing)|working|(?:please|again|now|then))*(?: (?:please|again|now|then))*$")
WHERE = re.compile(r"^(?:(?:okay |so |wait )*where (?:was i|were we|did (?:we|i) (?:leave off|get to|stop))|what (?:was i|were (?:we|you)) (?:doing|working on|up to|in the middle of)|"
                   r"what(?:'s| is| have (?:we|i|you)| did (?:we|i|you)) (?:left|leave|still) (?:unfinished|open|to do|undone|to finish)|what(?:'s| is) unfinished|(?:show |list )(?:me )?(?:my |the |your |all )?(?:open |unfinished )?jobs)$")


CANCEL_BACK = re.compile(r"^(?:cancel|stop|end|kill|abort|drop) (?:(?:all|both|everything|the|that|my|of) )*(?:background (?:jobs?|tasks?|work|thing)|(?:in|doing in) the background|(?P<name>.+?) (?:job|task|search|research)|jobs?|tasks?)(?: in the background)?$")
ASK_BACK = re.compile(r"^(?:what(?:'s| is| are you)|is (?:anything|something)|anything) (?:running|going on|happening|doing|working)(?: right now)? (?:in the )?(?:background|back room)$|^(?:how(?:'s| is| are)) (?:the |my )?(?:background )?(?:jobs?|tasks?|research|search) (?:going|doing|coming along)$")


def carrying_on(text: str) -> Optional[str]:
    """None if these words don't ask to go on with something; else what it was ("" = the last thing)."""
    m = _CARRY.match(text)
    if not m:
        return None
    rest = m["rest"].strip()
    if not rest:
        return "" if m["verb"] not in ("finish", "complete", "go back", "get back", "pick up") else None
    if _LAST_ONE.match(rest):
        return ""
    return re.sub(r"^(?:(?:with|to|on|doing|working on|at)\s+)+", "", rest)


MIC_OFF = re.compile(r"^(?:(?:turn|switch) (?:off|the (?:mic|microphone) off|off the (?:mic|microphone))|(?:mic|mike|microphone) off|(?:close|mute) (?:the|my) (?:mic|microphone))$")
MIC_ON = re.compile(r"^(?:(?:turn|switch) (?:on the (?:mic|microphone)|the (?:mic|microphone) on)|(?:mic|mike|microphone) on|keep listening|stay on|leave the (?:mic|microphone) on)$")


SMALL = ("volume", "timer", "ask", "card")      # done on the side, whatever else is going on
HOLD = 5.0              # a sentence that broke off waits this long for its other half
ASK_REST = 8.0          # and this much longer once they have been asked for it
UNSURE = -0.35          # the ear's own doubt (average log-probability): below this a single short word is probably a noise
MURKY = -0.6            # and below this anything is. (Of 22 real sentences the least certain request had -0.48, the surest stray one -0.49)
HANDED = 20.0           # a session that is only thinking has this long to come for what was said to it
AGAIN = re.compile(r"^(?:no|actually|wait|scratch that|never ?mind that|forget that)\b", re.I)
# After "wait": what they are about to do themselves, rather than something for Baton to do.
THEIRS = re.compile(r"^(?:let me|i(?:'m| am|'ll| will| need| have| want| got| gotta|'ve)\b|my\b|someone|somebody|there's|hold|just)", re.I)
BROKE_OFF = ("They broke off there, so this may be only half of what they wanted. If it is clear enough, do it; if not, ask in a few words "
             "what the rest was.")
TO_THEMSELVES = ("The last thing before this was not meant for you: they were talking to themselves or to somebody else. If you were in the middle of a job, "
                 "go on with it as if it had not been said. If not, do nothing and reply with only IGNORE.")


class Held:
    """A sentence that isn't finished, waiting for its other half."""

    def __init__(self, words: str, pointing: str, point):
        self.words, self.pointing, self.point = words, pointing, point
        self.asked = False
        self.timer: Optional[threading.Timer] = None

    def wait(self, seconds: float, then: Callable[["Held"], None]) -> None:
        self.rest()
        self.timer = threading.Timer(seconds, then, (self,))
        self.timer.daemon = True
        self.timer.start()

    def rest(self) -> None:
        if self.timer is not None:
            self.timer.cancel()


def is_one_of(text: str, phrases: list[str]) -> bool:
    if text in phrases:
        return True
    return len(text) >= 4 and max(fuzz.ratio(text, p) for p in phrases) >= 90


def is_stop(text: str) -> bool:
    return is_one_of(text, STOP) or STOP_LONG.match(text) is not None


class Interpreter:
    def __init__(self, ex: Executor, stage: Stage, upstream: Callable[..., None], kit: Any = None):
        self.ex, self.stage, self.upstream = ex, stage, upstream
        self.kit = kit if kit is not None else type("Kit", (), {})()
        self.commands = Commands(self.kit)
        self.numbered: list = []            # controls currently labelled with numbers
        self.verb = "click"                 # what to do with the one that gets picked
        self.dictating = False
        self._typed: list[str] = []         # what dictation typed, so "scratch that" can take it back
        self._now: Optional[Now] = None     # the screen as read a moment ago, while deciding if you were done
        self.held: Optional[Held] = None    # half a sentence
        self._held_lock = threading.Lock()
        if getattr(self.kit, "heard", None) is None:
            self.kit.heard = Heard()        # the last minute of speech and what became of it
        self.last: Optional[Understood] = None
        self._mark = None               # kit.last_done as it was when `last` happened: tells which of the two is newer
        self.sorting = 0                # sentences the desk is thinking about right now
        self.answering = False          # they began to speak right after a question of Baton's own
        self.kit.repeat = self._repeat
        self.kit.name_last = self._name_last
        if not hasattr(self.kit, "last_done"):
            self.kit.last_done = None

    def _brain(self):
        return getattr(self.kit, "brain", None)

    def _errand(self):
        """The errand a session has given Baton and that is being done now, if there is one."""
        errands = getattr(self.kit, "errands", None)
        return errands.current if errands is not None else None

    def _look(self, text: str):
        looks = getattr(self.kit, "looks", None)
        return looks.asked(text) if looks else None

    # -- half a sentence -----------------------------------------------------------------------
    def _hold(self, raw: str, pointing: str, point) -> str:
        """"Hey, can you..." is not a request yet. Keep it, keep listening, and join it to what comes next."""
        self._let_go()
        self.held = Held(raw, pointing, point)
        self.held.wait(HOLD, self._rest_never_came)
        self.kit.heard.fate("broke off here")
        self.stage.bubble(f"“{raw.rstrip(' .…-')} …”", "hear", ttl=HOLD + 1)
        self._floor(HOLD + 1)
        log.info("unfinished: %r; waiting for the rest", raw)
        return "held"

    def _let_go(self) -> Optional[Held]:
        with self._held_lock:
            held, self.held = self.held, None
        if held is not None:
            held.rest()
        return held

    def talking(self, on: bool) -> None:
        """They have started speaking again (or it was only a noise): the wait for the rest stands still meanwhile."""
        held = self.held
        if held is not None:
            held.rest() if on else held.wait(ASK_REST if held.asked else HOLD, self._rest_never_came)

    def _rest_never_came(self, held: Held) -> None:
        with self._held_lock:
            if self.held is not held:
                return                              # it has just been joined to something
            empty = only_opener(held.words)         # there is nothing in it to act on
            if not empty or held.asked:
                self.held = None
        if empty:
            if self.ex.paused == "listening":
                self.ex.resume()
            if held.asked:
                return
            held.asked = True
            held.wait(ASK_REST, self._rest_never_came)
            self.stage.bubble(f"I only caught “{held.words.rstrip(' .…-')}”. What was the rest?", "wait", ttl=ASK_REST)
            self._floor(ASK_REST)
            return
        try:
            turn = self.ex.wheel.between() if not self._working() else None
            if turn is not None:
                self._whose(turn, held.words, held.pointing, None, BROKE_OFF)
            else:
                self._pass_up(held.words, held.pointing, BROKE_OFF)
        except Exception:
            log.exception("could not pass on half a sentence")

    def _pass_up(self, raw: str, pointing: str, note: str = "") -> str:
        """To whoever thinks about it: the session that is playing or listening, else the built-in brain."""
        if not note and self._theirs() and getattr(self.kit, "desk", None) is not None:
            threading.Thread(target=self._for_them, args=(raw, pointing), name="baton-desk-ask", daemon=True).start()
            return "upstream"
        return self._deliver(raw, pointing, note)

    def _theirs(self) -> bool:
        """Is what is going on a session's, rather than the user's own?"""
        cur = self.ex.cur
        return self._errand() is not None or self.ex.busy() and cur is not None and cur.owner != "brain" and cur.tag is not None

    def _deliver(self, raw: str, pointing: str, note: str = "") -> str:
        brain, ex = self._brain(), self.ex
        if self._errand() is not None:
            if self.kit.errands.user_said(raw + (" … (they broke off there)" if note == BROKE_OFF else ""), pointing):
                return "upstream"                   # the session it is for gets the words, with where it stands
            end = time.monotonic() + 1.0
            while ex.busy() and time.monotonic() < end:
                time.sleep(0.02)
        if ex.busy() and not (ex.cur is not None and ex.cur.owner == "brain" and brain is not None):
            ex.hand_back(raw, pointing, note)
        elif not note and getattr(self.kit, "desk", None) is not None and brain is not None and self._working() and not ex.listeners_waiting:
            threading.Thread(target=self._at_the_desk, args=(raw, pointing), name="baton-desk-ask", daemon=True).start()
        elif brain is not None and not ex.listeners_waiting:
            if ex.busy():
                ex.cancel("the user said something else")
            brain.ask(raw, pointing, note=note)
        else:
            self.upstream(raw, pointing)
        return "upstream"

    # -- while a job is going on: where do these words belong? ---------------------------------------
    def _at_the_desk(self, raw: str, pointing: str) -> None:
        """The hands stand still while this is decided (they stopped when the first word was spoken), and go on unless
        the words are about what they are doing."""
        ex, brain, heard = self.ex, self._brain(), self.kit.heard
        got = self._sorted(raw, brain.at_work)
        if got.what == "stop":
            self._stop(Stop("stop", ""), raw, pointing, None)
            return
        if got.what == "background":
            back = getattr(self.kit, "back", None)
            good, words = back.start(got.text, got.kind, got.title, raw) if back is not None else (False, "")
            if good:
                self.stage.bubble(words, "ok", ttl=4)
                heard.fate("started in the background", raw)
            else:
                got = got._replace(what="next")
        if got.what == "next" and self._working():
            brain.later(raw, pointing)
            self.stage.bubble(f"Next: {raw.strip(' .')[:90]}", "ok", ttl=4)
            heard.fate("waits its turn", raw)
        elif got.what in ("change", "next"):
            if ex.busy():
                ex.cancel("the user said something else")
            brain.ask(raw, pointing)
            return
        elif got.what == "question":
            if len(got.text) > 130 and getattr(self.kit, "cards", None) is not None:
                self.kit.cards.show(raw.strip(" .?")[:80], [{"text": got.text}])
            else:
                self._show(("say", got.text))
            heard.fate("answered", raw)
        elif got.what == "ignore":
            heard.fate("taken as not meant for you", raw)
        self._go_on()

    def _sorted(self, raw: str, job: Callable[[], str]):
        self.sorting += 1
        try:
            return self.kit.desk.sort(raw, job())
        except Exception:
            log.exception("the desk failed")
            from .desk import Sorted
            return Sorted("change")
        finally:
            self.sorting -= 1

    def _go_on(self) -> None:
        if self.ex.paused == "listening" and not self.ex.hushed:
            self.ex.resume()

    # -- while a session is at the wheel: was that for it, for somebody else, or for nobody? -----------------
    def _their_job(self, who: str, key: str, doing: str) -> str:
        """What a session is doing, for the desk."""
        ex, cur = self.ex, self.ex.cur
        done = [m.goal for m in list(ex.moves.rows) if m.who.key == key][-6:]
        out = [f"{who}, another AI session the user has open, is working on the screen for them. Whatever is about its job must reach it (CHANGE)."]
        if done:
            out.append("It has done: " + "; ".join(done))
        if ex.busy() and cur is not None:
            mark = {"done": "✓", "active": "→ now", "blocked": "✗"}
            out.append(f"Playing right now: {cur.goal}\n" + "\n".join(f"  {mark.get(s.status, '·')} {s.caption()}" for s in cur.steps[-14:]))
        else:
            out.append(f"It is thinking about its next step. The last one was: {doing}")
        out.append(f"In the window: {uia.window_title(uia.foreground())[:80]}")
        return "\n".join(out)

    def _for_them(self, raw: str, pointing: str) -> None:
        """Something was said while a session's queue or errand is going on. Its hands stand still while this is decided.
        They go on only if the words were plainly for nobody here."""
        errand, cur = self._errand(), self.ex.cur
        who = errand.who if errand is not None else cur.who
        got = self._sorted(raw, lambda: self._their_job(who.name, who.key, errand.goal if errand is not None else cur.goal))
        if got.what == "stop":
            self._stop(Stop("stop", ""), raw, pointing, None)
        elif got.what == "ignore":
            self._let_pass(raw, "It did not seem to be meant for you")
            self._go_on()
        else:
            turn = self.ex.wheel.between() if not self._working() else None
            if turn is not None and turn.who.key == who.key:
                self._keep_for(turn.who, raw, pointing)     # its queue has ended in the meantime
            else:
                self._deliver(raw, pointing)

    def _let_pass(self, raw: str, why: str) -> None:
        """Nothing to drop everything for. Whoever made the plan reads it in the receipt, so it isn't lost either."""
        log.info("let it pass: %r (%s)", raw, why)
        self.ex.tell(f'overheard: "{raw}". {why}, so the queue went on')

    def _stray(self, text: str, raw: str, sure: Optional[float]) -> str:
        """Why these words are no reason to stop what is going on, or ""."""
        if self.ex.cur is not None and self.ex.cur.status == "waiting_go" or re.search(r"\b(?:no|nope)\b", text):
            return ""
        if CHATTER.match(text):
            return "Only small talk"
        if sure is None or sure >= MURKY or not self._theirs():
            return ""
        from .desk import plainly
        got = plainly(raw)
        return "" if got is not None and got.what == "change" else "It was too unclear to act on"

    def _whose(self, turn, raw: str, pointing: str, u: Optional[Understood], note: str = "") -> None:
        """A session has the wheel and is thinking. Words about its job wait for it; anything else is done as always."""
        def work() -> None:
            what = "change"
            if getattr(self.kit, "desk", None) is not None:
                what = self._sorted(raw, lambda: self._their_job(turn.who.name, turn.who.key, turn.doing)).what
            if what == "change":
                self._keep_for(turn.who, raw, pointing, note)
            elif what == "stop":
                self.ex.wheel.stop()
                self.stage.bubble("Stopped", "warn", ttl=2.5)
            elif what == "ignore":
                self.kit.heard.fate("taken as not meant for you", raw)
                self.ex.wheel.keep(turn.who.key, Word(f'overheard: "{raw}". It did not seem to be meant for you', aside=True))
            elif note:
                self._deliver(raw, pointing, note)
            else:
                self._onward(u, raw, pointing)
        threading.Thread(target=work, name="baton-desk-ask", daemon=True).start()

    def _keep_for(self, who, raw: str, pointing: str, note: str = "") -> None:
        ex, word = self.ex, Word(raw, pointing, note)
        if ex.busy() and ex.cur is not None and ex.cur.who.key == who.key:
            ex.hand_back(raw, pointing, note)       # its next queue has just begun
            return
        ex.wheel.keep(who.key, word)
        self.stage.bubble(f"Passed on to {who.name}", "ok", ttl=3.5)
        self.kit.heard.fate(f"passed on to {who.name}", raw)
        log.info("kept for %s: %r", who.name, raw)

        def nobody_came() -> None:
            if ex.wheel.take_back(who.key, word):
                log.info("%s never came for it: %r", who.name, raw)
                self._deliver(raw, pointing, note)
        t = threading.Timer(HANDED, nobody_came)
        t.daemon = True
        t.start()

    # -- "sorry, I was talking to myself" --------------------------------------------------------------------
    def _not_meant(self, rest: str, raw: str, pointing: str, point, sure: Optional[float]) -> str:
        heard, brain, ex = self.kit.heard, self._brain(), self.ex
        before = heard.before(raw)
        heard.fate("they said it was not meant for you")
        if rest:
            return self.handle(rest, pointing, point, sure)
        r = getattr(brain, "req", None)
        if before and r is not None and not r.dropped and " ".join(r.words.split())[:240] == before:
            brain.ask(raw, pointing, note=TO_THEMSELVES)        # it is already at work on what was never meant for it
            return "upstream"
        note = "the user said they were not talking to you" + (f'. That goes for "{before}" as well' if before else "")
        turn = ex.wheel.between()
        if not ex.tell(note) and turn is not None:
            for w in ex.wheel.hear(turn.who.key):
                if w.aside or " ".join(w.said.split())[:240] != before:
                    ex.wheel.keep(turn.who.key, w)
            ex.wheel.keep(turn.who.key, Word(note, aside=True))
        self.stage.bubble("All right", "ok", ttl=1.5)
        return "steer"

    # -- stop ------------------------------------------------------------------------------------
    def _working(self) -> bool:
        return self.ex.busy() or self._brain() is not None and self._brain().state == "thinking" or self._errand() is not None

    def _stop(self, stop, raw: str, pointing: str, point) -> str:
        """A stop anywhere in what they said takes effect here and now; no model is asked. Whatever else was in the
        sentence is dealt with once everything stands still."""
        ex, brain, rest = self.ex, self._brain(), stop.rest
        if stop.how == "wait":
            if rest and not THEIRS.match(clean(rest)):
                return ""                           # "wait, the left one": new words, not a pause
            if not ex.pause("voice"):
                ex.wait_next = True                 # nothing is moving yet: what comes next begins paused
            self.stage.bubble("Paused. Say “go on” when you're ready", "wait", ttl=5)
            self.kit.heard.fate("paused for it")
            return "steer"
        errand = self._errand()
        theirs = errand is not None and errand.here > 0 or errand is None and ex.busy() and ex.cur is not None and ex.cur.tag is not None and ex.cur.owner != "brain"     # another session's
        ex.wait_next = False
        ex.wheel.stop()                             # and nobody who was waiting starts after it
        if errand is not None:
            self.kit.errands.stop_for(rest)
        ex.cancel("the user said stop" + (f'. They also said: "{rest}"' if rest and theirs else ""))
        if brain is not None:
            brain.interrupt()
            if hasattr(brain, "drop_later"):
                brain.drop_later()
        self.stage.bubble("Stopped", "warn", ttl=2.5)
        self.kit.heard.fate("stopped for it")
        if not rest or theirs or MINE.match(clean(rest)):
            return "steer"
        end = time.monotonic() + 1.0
        while ex.busy() and time.monotonic() < end:
            time.sleep(0.02)
        u = self.commands.understand(rest, self._take_now(point))
        if u.whole:
            self._do(u, rest, pointing)
            return "local"
        return self._pass_up(rest, pointing, f'Their exact words were: "{raw}". Baton has already stopped everything. Don\'t carry on with the old job '
                                             "unless these words ask for it.")

    # -- entry points --------------------------------------------------------------------------
    def handle(self, raw: str, pointing: str = "", point: Optional[tuple[int, int]] = None, sure: Optional[float] = None) -> str:
        """Returns what was done with the words: 'local', 'steer', 'upstream', or 'held' if they are only half a
        sentence. `sure` is how well the ear thinks it heard."""
        text = clean(raw)
        if not text:
            return "local"
        self.kit.heard.add(raw, "")
        held = self._let_go()
        if held is not None:
            if stop_in(raw) and not self._working():
                self.stage.bubble("All right", "ok", ttl=1.5)
                return "local"
            if not AGAIN.match(raw):                # the other half
                raw, pointing, point = join(held.words, raw), held.pointing or pointing, held.point or point
                text = clean(raw)
                self.kit.heard.joined(raw)
                log.info("joined: %r", raw)
        if self._working() and not self.dictating:
            stop = stop_in(raw)
            how = self._stop(stop, raw, pointing, point) if stop else ""
            if how:
                return how
        elif not self.dictating and not is_stop(text) and self.ex.wheel.between() is not None:
            stop = stop_in(raw)                     # a session in the middle of its job, only thinking just now
            if stop and stop.how == "stop":
                self.ex.wheel.stop()
                self.stage.bubble("Stopped", "warn", ttl=2.5)
                if not stop.rest or MINE.match(clean(stop.rest)):
                    return "local"
                raw = stop.rest
                text = clean(raw)
        answer, self.answering = self.answering or time.monotonic() < getattr(self.kit, "asked", 0.0), False
        rest = not_for_you(raw) if not self.dictating else None
        if rest is not None:
            return self._not_meant(rest, raw, pointing, point, sure)
        if answer and self.ex.busy() and self._theirs() and self._errand() is None and self._brain() is not None:
            self._brain().ask(raw, pointing)        # it answers Baton's own question; what a session is playing goes on meanwhile
            return "steer"
        if self.ex.wait_next:
            self.ex.wait_next = False
            if is_one_of(text, GO):
                return "steer"
        if is_one_of(text, GO) and self._working() and not self.ex.busy():
            return "steer"                          # it is thinking: "go on" is what it is doing
        if getattr(self.kit, "mic", None) and (MIC_OFF.match(text) or MIC_ON.match(text)):
            self.kit.mic(bool(MIC_ON.match(text)))
            return "local"
        if self._look(text) and not self.dictating:
            self._show(self.kit.looks.wear(self._look(text)))
            return "local"
        if self.ex.busy():
            how = self._steer(text, raw, pointing, point, sure)
            if how:
                return how
        if self.dictating:
            return self._dictate(text, raw)
        if self._simple(text, raw):
            return "local"
        if self._brain() is not None and phone.wanted(raw):
            if unfinished(raw):
                return self._hold(raw, pointing, point)
            self._brain().ask(raw, pointing)        # they asked for someone by name: nobody else gets to guess at it
            return "upstream"
        now = self._take_now(point)
        named = self.kit.memory.named(raw) if getattr(self.kit, "memory", None) else None
        u = Understood([], raw, raw) if named else self.commands.understand(raw, now)
        if u.whole:
            self._do(u, raw, pointing)
            return "local"
        if named is None and unfinished(raw):
            return self._hold(raw, pointing, point)
        brain = self._brain()
        if self._errand() is not None:
            why = self._stray(text, raw, sure)
            if why:                                 # its driver is thinking: no reason to call it off
                self.kit.heard.fate("let pass: " + why.lower())
                return "steer"
            return self._pass_up(raw, pointing)
        if getattr(self.kit, "desk", None) is not None and brain is not None and self._working() and not self.ex.listeners_waiting:
            return self._pass_up(raw, pointing)     # it is in the middle of something: is this part of it, or apart from it?
        turn = self.ex.wheel.between() if not (named or answer or self.ex.listeners_waiting or self._working()) else None
        if turn is not None and not (getattr(self.kit, "known", None) and self.kit.known(raw)):
            self._whose(turn, raw, pointing, u)
            return "upstream"
        return self._onward(u, raw, pointing)

    def _onward(self, u: Understood, raw: str, pointing: str) -> str:
        """A request for whoever thinks: a session that listens, or the built-in brain."""
        brain = self._brain()
        if (u.acts and self._sure(u) and brain is not None and not self.ex.listeners_waiting
                and not (getattr(self.kit, "known", None) and self.kit.known(raw))):
            self._head_start(u, raw, pointing)
            return "upstream"
        self.upstream(raw, pointing)
        return "upstream"

    def judge(self, raw: str) -> str:
        """While someone is still talking: is what they've said so far a whole request?
        "done", "open" (clearly not) or "unsure"."""
        try:
            if self.held is not None and not AGAIN.match(raw):
                raw = join(self.held.words, raw)
            text = clean(raw)
            if self.dictating:
                return "unsure"
            if self._working():
                stop = stop_in(raw)
                if stop and not unfinished(raw) or is_stop(text) or is_one_of(text, SKIP + PAUSE + GO):
                    return "done"
            if self.numbered and pick_number(text) is not None:
                return "done"
            if is_stop(text):
                return "done"
            self._now = Now()
            if phone.goodbye(raw) or MIC_OFF.match(text) or MIC_ON.match(text) or self._look(text) or WHERE.match(text) or carrying_on(text) == "":
                return "done"
            if phone.wanted(raw):
                return "unsure"
            if getattr(self.kit, "memory", None) and self.kit.memory.named(raw):
                return "done"
            how = self.commands.judge(raw)
            if how == "unsure" and getattr(self.kit, "known", None) and self.kit.known(raw):
                return "done"
            return "open" if how == "unsure" and unfinished(raw) else how
        except Exception:
            log.exception("could not judge the sentence")
            return "unsure"

    @staticmethod
    def _sure(u: Understood) -> bool:
        """Is the first part safe to do before the rest has been understood? Not if the rest may be
        about which one ("... the same page as before")."""
        return (all(a.safe and a.steps for a in u.acts)
                and not re.search(r"\b(same|before|earlier|last time|previous|instead|not the|but not|actually)\b", u.rest, re.I))

    def draft(self, raw: str, pointing: str = "") -> None:
        """They have paused after words this PC can't handle alone: let the brain start on them."""
        brain = self._brain()
        if brain is None or self.dictating or self.ex.busy() or self._errand() is not None or self.ex.listeners_waiting or self._now is None:
            return
        if self.ex.wheel.between() is not None or not_for_you(raw) is not None:
            return                                  # it may well be for the session that is thinking
        if self.held is not None and not AGAIN.match(raw):
            raw = join(self.held.words, raw)
        text = clean(raw)
        if is_stop(text) or CLEAR.match(text) or phone.goodbye(raw) or unfinished(raw):
            return
        if phone.wanted(raw):
            brain.draft(raw, pointing)
            return
        if self.kit.known(raw):
            return
        u = self.commands.understand(raw, self._now)
        if u.whole:
            return
        started = [a.goal for a in u.acts] if u.acts and self._sure(u) else []
        brain.draft(raw, pointing, started)

    def _take_now(self, point) -> Now:
        """Reuse what was read while deciding the sentence was over, if that was just now."""
        now, self._now = self._now, None
        if now is None or time.monotonic() - now.at > 1.2:
            now = Now()
        now.point = point
        return now

    # -- while a queue is playing --------------------------------------------------------------
    def _steer(self, text: str, raw: str, pointing: str, point=None, sure: Optional[float] = None) -> str:
        ex = self.ex
        waiting = bool(ex.cur and ex.cur.status == "waiting_go")
        rolling = bool(ex.cur and ex.cur.steps and ex.cur.steps[-1].keep)
        if rolling and re.match(r"^(?:a (?:bit|little) |much |go )?(faster|quicker|slower|slow down|speed up)(?: please)?$", text):
            up = bool(re.search(r"faster|quicker|speed", text))
            ex.pace = max(0.3, min(6.0, ex.pace * (1.6 if up else 0.62)))
            ex.resume()
            return "steer"
        if is_one_of(text, GO_ALL):
            ex.go_all()
        elif is_one_of(text, GO):
            ex.resume()
        elif is_stop(text) or (rolling and text in ("okay", "enough", "there", "right there", "that's good")):
            ex.cancel("the user said stop")
            if self._brain() is not None:
                self._brain().interrupt()
        elif phone.goodbye(raw) and self._brain() is not None:
            ex.cancel("the user ended the call")
            self._show(("say", self._brain().hang_up()))
        elif is_one_of(text, SKIP) and (text != "no" or waiting):
            ex.skip()
        elif is_one_of(text, PAUSE):
            ex.pause("voice")
            self.stage.bubble("Paused", "wait", ttl=3)
        elif sure is not None and sure < UNSURE and len(text.split()) <= 2:
            log.info("a noise, probably (%.2f): %r", sure, raw)
            self.kit.heard.fate("too unclear to act on")        # a chair, a cough: no reason to drop what is going on
        elif rolling:
            ex.cancel("the user asked for something else")
            end = time.monotonic() + 1.0
            while ex.busy() and time.monotonic() < end:
                time.sleep(0.02)
            return ""                           # carry on and treat it as a fresh request
        elif self._aside(raw):
            pass                                # the sound, a timer, the time: none of the queue's business
        elif why := self._stray(text, raw, sure):
            self._let_pass(raw, why)
            self.kit.heard.fate("let pass: " + why.lower())
        elif unfinished(raw):
            return self._hold(raw, pointing, point)             # the queue stands still until the rest is known
        else:
            # The brain's own plan: it gets the new words straight away instead of by way of a receipt.
            return self._pass_up(raw, pointing)
        return "steer"

    def _aside(self, raw: str) -> bool:
        """Something small enough to do while a queue is playing, without disturbing it."""
        u = self.commands.understand(raw)
        if not u.whole or any(a.kind not in SMALL for a in u.acts):
            return False
        from . import winman
        for a in u.acts:
            if a.call is not None:
                self._show(a.call())
            for s in a.steps:
                level, muted = winman.set_volume(s.get("level"), int(s.get("by", 0)), s.get("mute"))
                self._show(("say", "Muted" if muted else f"Volume {level}%"))
        self.ex.resume()
        return True

    # -- the few that belong to the overlay itself -----------------------------------------------
    def _simple(self, text: str, raw: str) -> bool:
        brain = self._brain()
        timers = getattr(self.kit, "timers", None)
        teach = getattr(self.kit, "teach", None)
        if is_stop(text) or is_one_of(text, PAUSE) or text in ("no", "okay stop"):
            if timers is not None and timers.ringing and is_stop(text):
                timers.dismiss()
            elif teach is not None and teach.on:
                self._show(teach.finish())
            elif brain is not None and brain.state == "thinking":       # "no": the rest of these never get this far
                brain.interrupt()
                self.stage.bubble("Stopped", "warn", ttl=2.5)
            elif is_stop(text) and self.ex.wheel.stop():        # a session in the middle of its job, only thinking just now
                self.stage.bubble("Stopped", "warn", ttl=2.5)
            else:
                self._wipe()
            return True
        if brain is not None and phone.goodbye(raw):
            self._show(("say", brain.hang_up()))
            return True
        if text in ("stop listening", "go to sleep", "that's all for now") and getattr(self.kit, "mic", None):
            self.kit.mic(False)
            return True
        if text in ("show numbers", "numbers", "show hints", "number everything", "show the numbers", "show me numbers", "show me the numbers"):
            self.show_numbers()
            return True
        if text in ("hide numbers", "hide hints", "clear numbers", "numbers off", "hide the numbers"):
            self.hide_numbers()
            return True
        if CLEAR.match(text):
            self._wipe()
            return True
        if text in ("forget that", "forget that one", "don't remember that", "do not remember that", "don't do that from memory"):
            if getattr(self, "on_forget", None):
                self.on_forget()
            return True
        if UNDO.match(text) or text in ("undo", "undo that", "undo it", "undo this") and self._files_were_last():
            if self._errand() is not None:
                self.kit.errands.user_said(raw, did="it is being undone")
            threading.Thread(target=self._undo, name="baton-direct", daemon=True).start()
            return True
        if self._carry_on(text, raw) or self._back_room(text):
            return True
        if text in ("clear notes", "clear the notes", "clear my notes", "clear my list"):
            self.stage.set(notes=[])
            return True
        m = re.match(r"^(?:make a |add a |add |take a )?note(?: down)?(?: that)?[:,]?\s+(.+)$", polite(raw, tail=False), re.I)
        if m:
            words = m.group(1).strip().rstrip(".")
            self.stage.set(notes=(self.stage.state["notes"] + [{"text": words[:1].upper() + words[1:160], "done": False}])[-12:])
            return True
        if re.match(r"^(?:start dictat(?:ing|ion)|dictation(?: mode)?(?: on)?|take dictation|dictate|start typing what i say|type what i say)$", text):
            self._dictation(True)
            return True
        if self.numbered:
            n = pick_number(text)
            if n is not None and 1 <= n <= len(self.numbered):
                el = self.numbered[n - 1]
                do = self.verb
                self.hide_numbers()
                act = Act(f"Click {n}: {el.name or el.role}"[:60], [{"do": do, "target": {"x": el.center[0], "y": el.center[1]}}], kind="click")
                self._do(Understood([act], "", raw), raw, "")
                return True
        return False

    def _carry_on(self, text: str, raw: str) -> bool:
        """An unfinished job, picked up where it was left; or a look at which ones there are."""
        work, brain = getattr(self.kit, "work", None), self._brain()
        if work is None:
            return False
        if WHERE.match(text):
            card = work.card()
            if card is None:
                self._show(("say", "Nothing was left unfinished"))
                return True
            self.kit.cards.show(*card)
            here = {h: a for h, _, a in uia.top_windows()}
            back = [w for w in work.unfinished()[0]["windows"][-3:] if here.get(w["hwnd"]) == w["app"]]
            if back:                                # and the windows it was in, back in front
                act = Act("Where you were", [{"do": "focus", "target": f"#{w['hwnd']}", "say": w["title"][:50]} for w in back], kind="window")
                self._do(Understood([act], "", raw), raw, "")
            return True
        about = carrying_on(text)
        job = work.find(about) if about is not None and brain is not None else None
        if job is None:
            return False
        brain.carry_on(job, raw)
        return True

    def _back_room(self, text: str) -> bool:
        """ "Cancel the background job", "what's running in the background": no model needed for that."""
        back = getattr(self.kit, "back", None)
        if back is None:
            return False
        m = CANCEL_BACK.match(text)
        if m:
            name = (m["name"] or "").strip()
            said = back.cancel(name, every=bool(re.search(r"\b(?:jobs|all|everything|both)\b", text)))
            if not said and not re.search(r"background|job", text):
                return False
            self._show(("warn" if said else "say", said or "Nothing like that is running in the background"))
            return True
        if ASK_BACK.match(text):
            rows = back.working()
            self._show(("say", "; ".join(f"“{j.title}”" + (f": {j.doing}" if j.doing else "") for j in rows)[:240] if rows else "Nothing is running in the background"))
            return True
        return False

    def _files_were_last(self) -> bool:
        """A bare "undo" is ctrl+z. But when the last thing Baton did was to files, without a window, no program's ctrl+z knows
        about it. Somebody whose keyboard is in a text box means their text."""
        rows = self.ex.ledger.last(whole=False)
        return bool(rows) and rows[0].call is not None and self.ex._in_the_box(uia.snapshot()) is None

    def _undo(self) -> None:
        with self.ex.wheel:
            good, words = take_back(self.ex.ledger, self.ex)
        self._show(("say" if good else "warn", words))

    def _wipe(self) -> None:
        """Clear everything Baton has drawn (the notes list stays; "clear notes" removes that)."""
        self.numbered = []
        self.stage.unmark()
        self.stage.set(queue=None, bubble=None, hints=[], layers=[], card=None)

    # -- doing what was understood ------------------------------------------------------------------
    def _show(self, out: Any) -> None:
        """What a job done right here has to say for itself."""
        if out is None:
            return
        tone, words = out if isinstance(out, tuple) else ("say", str(out))
        if words:
            self.stage.bubble(words, {"say": "ok", "warn": "warn"}.get(tone, tone), ttl=min(12.0, 3.5 + len(words) / 14))

    def _do(self, u: Understood, raw: str, pointing: str, on_done: Optional[Callable[[dict], None]] = None) -> None:
        if len(u.acts) == 1 and u.acts[0].choices:
            self._choose(u.acts[0])
            return
        self.hide_numbers(redraw=False)
        if self._errand() is not None and any(a.kind not in SMALL for a in u.acts):
            self.kit.errands.user_said(raw, pointing, did="; ".join(a.goal for a in u.acts))
        self.last, self._mark = u, self.kit.last_done
        threading.Thread(target=self._play, args=(u, raw, pointing, on_done), name="baton-direct", daemon=True).start()

    def _play(self, u: Understood, raw: str, pointing: str, on_done=None) -> None:
        with self.ex.wheel:                         # no session comes in between
            self._play_it(u, raw, pointing, on_done)

    def _play_it(self, u: Understood, raw: str, pointing: str, on_done=None) -> None:
        try:
            i = 0
            result = {"status": "done", "steps": []}
            while i < len(u.acts):
                if u.acts[i].call is not None:
                    self._show(u.acts[i].call())
                    i += 1
                    continue
                run = [u.acts[i]]
                while i + len(run) < len(u.acts) and u.acts[i + len(run)].call is None:
                    run.append(u.acts[i + len(run)])
                i += len(run)
                steps = [s for a in run for s in a.steps]
                for a in run:
                    a.steps[0].setdefault("say", a.goal)
                goal = run[0].goal if len(run) == 1 else run[0].goal + " and " + run[1].goal[:1].lower() + run[1].goal[1:] \
                    if len(run) == 2 else (raw[:1].upper() + raw[1:]).rstrip(".")[:80]
                quiet = len(steps) == 1 or all(a.kind in ("window", "volume", "key", "media", "scroll", "type") for a in run)
                result = self.ex.run(goal, steps, quiet=quiet, trusted=True)
                if result["status"] != "done":
                    self._stuck(result, raw, pointing, on_done is None)
                    break
            else:
                self._note_done(u, raw)
            if on_done is not None:
                on_done(result)
        except Exception:
            log.exception("a local command failed")
            self.stage.bubble("Something went wrong there. See the log", "warn", ttl=5)

    def _stuck(self, r: dict, raw: str, pointing: str, ask: bool) -> None:
        """A command that made sense here but hit a surprise on screen: let the model have a go."""
        brain = self._brain()
        if r["status"] == "user_said" and brain is not None:
            brain.ask(r.get("user_said", ""), r.get("pointing", ""))
        elif r["status"] == "blocked" and ask and brain is not None and not r.get("final"):
            done = [s["say"] for s in r["steps"] if s["status"] == "done"]
            brain.ask(raw, pointing, note=f"Baton tried this by itself first and stopped: {r['reason'][:300]}"
                                          + (f". Already done: {'; '.join(done)}." if done else ". Nothing was done."))

    def _note_done(self, u: Understood, raw: str) -> None:
        steps = [s for a in u.acts for s in a.steps]
        kinds = {a.kind for a in u.acts}
        if steps and not kinds & {"scroll", "volume", "media", "key", "type"} and self._nameable(steps):
            self.kit.last_done = self._mark = {"words": raw, "app": "", "queues": [{"goal": u.acts[0].goal, "steps": steps}]}
        journal = getattr(self.kit, "journal", None)
        if journal is not None and not kinds <= {"scroll", "volume", "media", "key", "type", "ask", "card", "click", "teach"}:
            said = re.sub(r"\btype\b.*", "type …", raw, flags=re.I) if "type" in kinds else raw
            page = None
            for s in steps:
                if s["do"] == "open" and str(s.get("target", "")).startswith("http"):
                    page = {"name": u.acts[0].goal, "url": s["target"]}
            journal.add(said, did=[a.goal for a in u.acts], page=page)

    @staticmethod
    def _nameable(steps: list[dict]) -> bool:
        return not any(isinstance(s.get("target"), dict) and "x" in s["target"] for s in steps)

    def _head_start(self, u: Understood, raw: str, pointing: str) -> None:
        """The sentence began with something certain ("Open Chrome and ..."). Do that now; the model
        reads the whole sentence meanwhile and is told what is already under way."""
        goals = [a.goal for a in u.acts]
        log.info("head start: %s; the rest goes to the model: %r", "; ".join(goals), u.rest)
        ready: Future = Future()
        self._brain().ask(raw, pointing, started=goals, ready=ready)
        part = Understood(u.acts, "", raw)
        threading.Thread(target=self._play, args=(part, raw, pointing, ready.set_result), name="baton-head-start", daemon=True).start()

    def _repeat(self) -> Optional[Act]:
        u, done = self.last, self.kit.last_done
        if done and done is not self._mark and done.get("queues"):      # a model (or "watch me") did something since
            steps = [dict(s) for q in done["queues"] for s in q["steps"]]
            return Act(done["queues"][0]["goal"], steps, kind="again", moves=True) if len(steps) <= 24 else None
        if u is None or len(u.acts) != 1:
            return None
        return u.acts[0]

    def _name_last(self, name: str):
        """"Call that morning setup": the last thing that worked, or was shown, gets a name."""
        last, memory = self.kit.last_done, getattr(self.kit, "memory", None)
        if memory is None or not last or not last.get("queues"):
            return "warn", "There's nothing recent I could repeat"
        if not memory.name(name, last.get("app", ""), last["queues"]):
            return "warn", "I couldn't save that"
        return "say", f"Saved. Say “{name}” any time"

    # -- dictation ------------------------------------------------------------------------------------
    def _dictation(self, on: bool) -> None:
        self.dictating, self._typed = on, []
        self.stage.set(mode="dictating" if on else "")
        self.stage.bubble("Everything you say is typed. “Scratch that”, “new line”, “stop dictating”" if on else "Dictation off",
                          "ok", ttl=6 if on else 2)
        self._keep_floor()

    def _keep_floor(self) -> None:
        """While dictating, keep listening between phrases with no key and no wake phrase."""
        floor = getattr(self.kit, "floor", None)
        if floor is not None:
            floor(45.0 if self.dictating else 0.0)

    def _dictate(self, text: str, raw: str) -> str:
        if re.match(r"^(?:(?:okay |ok )?(?:stop|end|finish|quit|turn off)(?: the)?(?: dictat(?:ing|ion)| typing| listening)?|dictation off|that's all|done dictating|i'm done)$", text):
            self._dictation(False)
            return "local"
        steps: list[dict]
        if re.match(r"^(?:scratch|delete|undo|erase|remove) (?:that|this|it|the last bit|the last part)$", text):
            if not self._typed:
                return "local"
            steps = [{"do": "press", "keys": "backspace", "times": len(self._typed.pop())}]
        elif text in ("new line", "next line", "newline"):
            steps = [{"do": "type", "text": "\n"}]
        elif text in ("new paragraph", "next paragraph"):
            steps = [{"do": "type", "text": "\n\n"}]
        elif text in ("press enter", "hit enter", "enter", "send it", "send"):
            steps, self._typed = [{"do": "press", "keys": "enter"}], []
        elif text in ("select all", "undo", "redo", "press tab", "press backspace"):
            steps = [{"do": "press", "keys": {"select all": "ctrl+a", "undo": "ctrl+z", "redo": "ctrl+y"}.get(text, text.split()[-1])}]
        else:
            chunk = raw.strip() + " "
            steps = [{"do": "type", "text": chunk}]
            self._typed.append(chunk)
            del self._typed[:-30]

        def work():
            self.ex.run("Dictating", steps, quiet=True, trusted=True)
            self._keep_floor()
        threading.Thread(target=work, name="baton-dictate", daemon=True).start()
        return "local"

    # -- numbers -----------------------------------------------------------------------------------------
    def _choose(self, act: Act) -> None:
        self.numbered = act.choices[:9]
        self.verb = "click"
        self.stage.hints([{"n": i, "rect": list(e.rect), "big": True} for i, e in enumerate(self.numbered, 1)])
        self.stage.bubble(f"{len(self.numbered)} of those. Say a number", "wait", ttl=12)
        self._floor(8.0)

    def _floor(self, seconds: float) -> None:
        floor = getattr(self.kit, "floor", None)
        if floor is not None:
            floor(seconds)

    def show_numbers(self) -> None:
        snap = uia.snapshot()
        els = [e for e in snap.els if e.interactive and not e.offscreen and e.enabled
               and e.rect[2] - e.rect[0] > 6 and e.rect[3] - e.rect[1] > 6 and e.role != "document"][:150]
        self.numbered, self.verb = els, "click"
        self.stage.hints([{"n": i, "rect": list(e.rect)} for i, e in enumerate(els, 1)])
        self.stage.bubble("Say a number" if els else "Nothing here to number", "wait", ttl=6)
        self._floor(8.0)

    def hide_numbers(self, redraw: bool = True) -> None:
        if self.numbered or self.stage.state["hints"]:
            self.numbered = []
            if redraw:
                self.stage.hints([])
            else:
                self.stage.state["hints"] = []

    def hint_words(self) -> list[str]:
        """Words worth biasing the recogniser toward right now: names it would otherwise spell its own way. A few
        useful ones. A long list, or one full of "Modified" and "Unmodified", makes it hear those instead of you."""
        base = ["show numbers", "dictating"]
        for part, attr in (("journal", "places"), ("layouts", "items")):
            base += list(getattr(getattr(self.kit, part, None), attr, {}) or {})[:8]
        memory = getattr(self.kit, "memory", None)
        if memory is not None:
            base += [it["words"] for it in memory.items if it.get("named")][:8]
        try:
            wins = uia.top_windows()
            apps = [t.split(" - ")[-1] for _, t, _ in wins[:10]]
            snap = uia.snapshot()
            names = [e.name for e in snap.els if e.role in ("button", "menuitem", "link", "treeitem", "listitem") and e.name and not e.offscreen
                     and 3 < len(e.name) < 30 and len(e.name.split()) <= 4 and not re.search(r"\d{3}|[\\/]", e.name)]
            tabs = [e.name for e in snap.els if e.role == "tab" and e.name and len(e.name) < 40]
            return list(dict.fromkeys(base + apps + (tabs if len(tabs) <= 6 else []) + names[:14]))[:40]
        except Exception:
            return base
