"""Always-listening wake phrase ("Hey computer ...") with no key held.

How it decides, cheapest step first:
1. Every idle 20 ms frame goes through webrtcvad plus a loudness floor (microseconds of CPU).
2. Only speech that starts after a real pause (GAP) is a candidate; speech that merely continues
   is ignored until the next pause, so the phrase never counts in the middle of a sentence.
3. About 1.0 s into a candidate (or when it ends sooner) the quick model on the processor reads just
   that start, leaning towards the phrase (quick.py). It must begin with the phrase, and a second,
   neutral hearing must not say it was plainly something else ("Hey commuter", "Hi computer"). Otherwise
   the audio is dropped and nothing is logged but a count. The graphics card has no part in this.
4. Once confirmed, capture continues. At every short pause (DRAFT) the accurate model reads what there is
   so far, and `judge` says whether that is a whole request. A complete command ends right there; an
   unfinished sentence ("and then...") is given longer; anything else waits `silence` seconds. The
   text must still begin with the phrase.
5. When a command ended early, one that carries on ("... and type hello") is still taken, with no
   phrase, for TAIL seconds. `floor` does the same on request, for an answer to a question.
6. The talk key can latch the microphone open (`key`): then everything said is taken, phrase or not,
   until the key is tapped again. Held down while talking, it works like a walkie-talkie instead.

Nothing here writes audio to disk or logs words. All user callbacks are posted to the speech
thread through `emit`, stamped with a generation; a key press bumps the generation, so a
wake capture in flight is dropped.
"""
import logging
import re
from collections import deque
from queue import Empty, SimpleQueue
from time import monotonic, perf_counter

import numpy as np
import webrtcvad
from rapidfuzz import fuzz

from . import engine
from .engine import FRAME, RATE
from .ear import Utterance
from .quick import level as _float

log = logging.getLogger("baton.voice")

STEP = FRAME / RATE      # 20 ms
GAP = 0.6                # quiet before speech for it to count as a fresh start
END = 0.5                # quiet that ends a candidate early (the phrase said alone)
CHECKS = (1.0, 2.2)      # seconds after onset at which the start is read; second only if ambiguous
PREROLL = 0.3            # audio kept from before the onset was noticed
MIN_VOICED = 0.15        # shorter bursts (clicks, taps) are never read
SLOW = 0.8               # a check that takes this long gets a line in the log of its own
BLOCK = 25               # checks per summary line in the log
WORTH_SAYING = 0.5       # this much speech that can't be read is worth an "I didn't catch that"
AWAIT = 5.0              # how long to wait for a request after the phrase said alone
AFTER_HEY = 1.5          # how long "Hey" then a pause may wait for the rest of the phrase
DRAFT = 0.3              # a pause this long is worth a look at what was said so far
QUICK = 0.36             # quiet that ends a request which is already a complete command
PATIENT = 1.7            # quiet that ends one which clearly isn't finished
TAIL = 1.4               # after an early end: how long "... and also" may follow without the phrase
PUSH = 0.8               # the talk key held this long while talking: push-to-talk, so letting go ends it
LAST = 0.2               # after the key closes the microphone: sound still on its way from the sound card
JOINED = {"and", "then", "also", "no", "wait", "stop", "actually", "but", "plus", "or"}
LOUD = FRAME * 60 ** 2   # same loudness floor the hold-to-talk gate uses (about -55 dBFS RMS)

# Mishearings accepted per word of the phrase, for the phrases people are likely to choose; any other word has to be
# read as it is written. Kept tight on purpose: each one was either produced by a model for the spoken phrase in
# testing, or is a near-homophone that never starts real sentences. "Hi"/"High" and "Okay" are not "Hey".
VARIANTS = {
    "hey": {"hey", "hay", "hei", "heh"},
    "computer": {"computer", "computer's", "computers"},        # "computer, scroll down" can sound like "computers"
    "baton": {"baton", "batten", "baden", "betton", "battan", "bataan"},
    "claude": {"claude", "claude's", "claud", "clod", "cloud", "clawed", "klaud", "klod"},
}
# What a neutral hearing makes of someone calling something else. Leaning towards the phrase bends these into it, so
# one of them in the first two words overrules a hit. (In noise a real call is heard as nearly anything, so this lists
# what is somebody else, not what is allowed. "Okay" isn't here: noise turns a real "Hey" into it. "My" is for "Hey, my
# computer is slow again".)
OTHERS = {
    "hey": re.compile(r"hi|high|h\w*[ck]l[iy]de?"),
    "computer": re.compile(r"my|your|our|the|comm?ut\w*|comp[ae]t\w*|compos\w*|compan\w*"),
    "claude": re.compile(r"cl[iy]\w*|lied|lyde|claudi\w*|claudy|cloudy|clown\w*|chloe|khloe|carl|close|call|could"),
}
_WORD = re.compile(r"[^\w']*([\w']+)")
_LEAD = re.compile(r"""^\s*
    (?:(?:can|could|would|will)\s+you\s+(?:please\s+)?|please\s+)?
    (?:use|using|take\s+over|control)\s+(?:my|the|this)\s+(?:computer|pc|machine|desktop|screen)\b
    [\s,.:;!?-]*
    (?:(?:and\s+then|and|then|to)\b[\s,]*)?
    (?:please\b[\s,]*)?""", re.I | re.X)
_TRIM = " \t,.!?;:-\u2014\u2013\u2026"


def words(text: str) -> list[str]:
    return [w.strip("'").lower() for w in re.findall(r"[\w']+", text)]


def after_phrase(text: str, phrase: list[str]) -> str | None:
    """The text after the phrase if `text` begins with it (first words only), else None."""
    pos = 0
    for token in phrase:
        m = _WORD.match(text, pos)
        if not m or m.group(1).strip("'").lower() not in VARIANTS.get(token, {token}):
            return None
        pos = m.end()
    return text[pos:].strip(_TRIM + " ")


def request(rest: str) -> str:
    """Drop a lead-in such as "use my computer to" and tidy the start."""
    rest = _LEAD.sub("", rest, count=1).strip(_TRIM)
    return rest[:1].upper() + rest[1:] if rest else ""


def other(text: str, phrase: list[str]) -> bool:
    """Does it plainly begin with something that only sounds like the phrase?"""
    got = words(text)
    return any(t in OTHERS and OTHERS[t].fullmatch(w) for w, t in zip(got, phrase))


def tail(text: str, rest: str) -> str | None:
    """The words of `text` that say what `rest` says. For when the better transcript has everything right but the
    call itself: "Take cloud, open Notepad" and "open notepad" give "open Notepad". None if they don't agree."""
    ws, want = text.split(), " ".join(words(rest))
    cuts = [" ".join(ws[k:]) for k in range(min(len(ws), 5) + 1)]
    like = [fuzz.ratio(" ".join(words(c)), want) for c in cuts] if want else [100.0 * (len(words(c)) == 0) for c in cuts]
    best = max(range(len(cuts)), key=like.__getitem__)
    return cuts[best].strip(_TRIM) if like[best] >= 75 else None


def ambiguous(text: str, phrase: list[str]) -> bool:
    """Only a beginning of the phrase so far ("", "Hey"): worth one more look."""
    got = words(text)
    return len(got) < len(phrase) and all(
        w in VARIANTS.get(t, {t}) for w, t in zip(got, phrase))


def _frames(seconds):
    return max(1, round(seconds / STEP))


IDLE, CAND, WAKE, WAIT = range(4)


class Wake:
    def __init__(self, phrase: str, emit, get_hints, decoder=None, silence: float = 0.8,
                 max_len: float = 20.0, judge=None, open_silence: float = 1.2, open_max: float = 60.0):
        self.phrase = words(phrase or "")   # none: only the talk key and an open floor count
        self.emit = emit                  # emit(generation, callback_name, *args)
        self.get_hints = get_hints
        self.decoder = decoder            # the small live model, for partial words only
        self.judge = judge                # judge(words) -> "done" | "open" | "unsure"
        self.open = False                 # latched on by the talk key: everything said is meant for us
        self.pressed = None               # when the key that opened it went down, until it comes up
        self.spoke = False                # something was taken since then
        self.last_call = None             # frames left before a closed microphone hands in what it has
        self._silence, self._open_silence = _frames(silence), _frames(open_silence)
        self._max, self._open_max = _frames(max_len), _frames(open_max)
        self.q = SimpleQueue()
        self.gen = 0                      # bumped by reset() from the hook thread
        self.vad = webrtcvad.Vad(3)
        self.stats = dict(onsets=0, checks=0, check_ms=0.0, heard=0, finals=0, rejected=0,
                          unconfirmed=0, nothing=0, drafts=0, early=0, slow=0)
        self.block = []                   # how long the checks since the last summary took, in ms
        self.warned = None                # when a slow one was last logged by itself
        self.floor_until = 0.0            # until then the phrase isn't needed
        self.floor_kind = ""              # "any" = an answer is expected, "joined" = only "and ..."
        self.cap_gen = 0
        self.win = deque(maxlen=10)
        self.pre = deque(maxlen=_frames(PREROLL) + 10)
        self.i = 0
        self.quiet = 0
        self.armed_at = None
        self._idle()

    # Called from other threads -------------------------------------------------------------
    def put(self, stamp: float, pcm: bytes):
        self.q.put((stamp, pcm))

    def reset(self):
        """A key press: drop any capture and wait for a fresh pause."""
        self.gen += 1
        self.q.put(("reset", None))

    def close(self):
        self.q.put(None)

    def floor(self, seconds: float):
        self.q.put(("floor", seconds))

    def key(self, down: bool, stamp: float):
        """The talk key, when it works as a switch. From the keyboard hook: returns at once."""
        self.q.put(("key", (down, stamp)))

    def latch(self, on: bool):
        self.q.put(("latch", on))

    def current(self, gen) -> bool:
        return gen == self.gen

    @property
    def silence_f(self):
        """With the microphone latched open you think out loud, so a pause has to be a little longer to count."""
        return self._open_silence if self.open else self._silence

    @property
    def max_f(self):
        return self._open_max if self.open or self.last_call is not None else self._max

    @property
    def ours(self) -> bool:
        """Is what is being said right now meant for Baton, as far as anyone can know yet? (any thread)"""
        return (self.open or self.state in (WAKE, WAIT) and self.free != "joined"
                or self.floor_kind == "any" and monotonic() < self.floor_until)

    # Wake thread -----------------------------------------------------------------------------
    def run(self, stopped):
        while not stopped.is_set():
            try:
                item = self.q.get(timeout=0.25)
            except Empty:
                continue
            if item is None:
                return
            try:
                if item[0] == "reset":
                    self._idle()
                    self.win.clear()
                    self.quiet, self.armed_at, self.floor_until = 0, None, 0.0
                elif item[0] == "floor":
                    self.floor_until, self.floor_kind = monotonic() + item[1], "any"
                elif item[0] == "key":
                    self._key(*item[1])
                elif item[0] == "latch":
                    self._latch(item[1])
                else:
                    self._frame(*item)
            except Exception:
                log.exception("wake watcher error; starting over")
                self._idle()

    def _key(self, down, stamp):
        if down and self.open:
            self.pressed = None
            self._latch(False)
        elif down:
            self.pressed, self.spoke = stamp, False
            self._latch(True)
        elif self.pressed is not None:
            held, self.pressed = stamp - self.pressed, None
            if held >= PUSH and (self.state == WAKE or self.spoke):
                self._latch(False)        # they held it down to talk

    def _latch(self, on):
        if on == self.open:
            return
        self.open, self.last_call = on, None
        self.emit(self.gen, "on_mic", on)
        if on and self.state == CAND:         # already talking when the key went down
            self.free, self.state = "any", WAKE
            self._send("on_wake")
            self._start_live()
        elif not on:
            self.floor_until = 0.0
            if self.state == WAKE:            # switching off means "that was all", never "forget what I said"
                if self.draft is not None:
                    self._final()
                else:
                    self.last_call = _frames(LAST)

    def _idle(self):
        self.state = IDLE
        self.last_call = None
        self.buf = []
        self.live = None
        self.free = ""                    # this capture needs no phrase ("any" or "joined")
        self.draft = None                 # (words, frames captured) as read at the last pause
        self.drafted = False              # someone has been told about it
        self.need = self.silence_f        # the quiet that ends this capture, as judged
        self.sure, self.clear = None, True    # how the last reading went
        self.pre.clear()

    def _send(self, name, *args):
        if self.cap_gen == self.gen:
            self.emit(self.cap_gen, name, *args)

    def _frame(self, stamp, pcm):
        self.i += 1
        x = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
        voiced = float(np.dot(x, x)) > LOUD and self.vad.is_speech(pcm, RATE)
        self.win.append(voiced)
        n = sum(self.win)
        if voiced and n >= 3:
            if self.quiet >= _frames(GAP):
                self.armed_at = self.i    # a long enough pause just ended
            self.quiet = 0
        else:
            self.quiet += 1
        onset = voiced and n >= 6

        if self.state == IDLE:
            self.pre.append((pcm, voiced, stamp))
            if onset:
                if self.open or monotonic() < self.floor_until:
                    self._free()
                elif self.phrase and self.armed_at is not None and self.i - self.armed_at <= 25:
                    self._candidate()
                self.armed_at = None      # used up: the next candidate needs a new pause
            return

        self.buf.append((pcm, voiced, stamp))
        self.since += 1
        if self.state == CAND:
            self.voiced_n += voiced
            if self.quiet == _frames(END):    # once per pause
                if self.voiced_n >= _frames(MIN_VOICED):
                    self._check(complete=True)
                else:
                    self._idle()          # a click or a cough
            elif self.next_check is None:     # "Hey" so far, then a pause: wait briefly for the rest
                if onset:
                    self.next_check = self.since + _frames(CHECKS[0])
                elif self.quiet >= _frames(AFTER_HEY):
                    self.stats["rejected"] += 1
                    self._idle()
            elif self.since >= self.next_check:
                self._check(complete=False)
        elif self.state == WAKE:
            self._partial(pcm)
            if self.draft is not None and self.quiet == 0:
                self._undraft()                   # they weren't done after all
            if self.last_call is not None:
                self.last_call -= 1
                if self.last_call <= 0:
                    self._final()
                return
            talking = self.pressed is not None and monotonic() - self.pressed > PUSH     # the key is still down
            if self.quiet == _frames(DRAFT) and self.judge is not None:
                self._look()
            elif self.quiet >= self.need and not talking or self.since >= self.max_f:
                self._final()
        elif self.state == WAIT:
            self._partial(pcm)
            self.wait_left -= 1
            if onset:
                self.state = WAKE         # the request has started
            elif self.wait_left <= 0:
                self.stats["nothing"] += 1
                log.info("wake: nothing after the phrase")
                self._send("on_cancel", "Nothing after the wake phrase")
                self._idle()

    def _candidate(self):
        self.stats["onsets"] += 1
        self.state = CAND
        self.cap_gen = self.gen
        self.buf = list(self.pre)
        self.pre.clear()
        self.since = 0
        self.voiced_n = sum(v for _, v, _ in self.buf)
        self.checks = 0
        self.next_check = _frames(CHECKS[0])
        first = next((s for _, v, s in self.buf if v), self.buf[-1][2])
        self.t_onset = first

    def _free(self):
        """Speech while the floor is open: straight to capturing, no phrase needed."""
        self.free, self.floor_until = "any" if self.open else self.floor_kind or "any", 0.0
        free = self.free
        self.cap_gen = self.gen
        buf = list(self.pre)
        self._idle()
        self.free, self.buf, self.state, self.since = free, buf, WAKE, 0
        self.t_onset = next((s for _, v, s in buf if v), buf[-1][2])
        if free == "any":
            self._send("on_wake")
            self._start_live()

    def _start_live(self):
        if self.decoder is not None:
            try:
                self.live, self.last = engine.Stream(self.decoder, []), ""
                for pcm, _, _ in self.buf:
                    self._partial(pcm, quiet=True)
                self._partial(None)
            except Exception:
                self.live = None

    def _read(self):
        """What has been said so far, without the phrase; None if it was never meant for us."""
        pcm = self._pcm(compress=True)
        hints = []
        try:
            hints = list(self.get_hints() or []) if self.get_hints else []
        except Exception:
            pass
        text = engine.FINAL.transcribe(pcm, hints)
        self.sure, self.clear = getattr(text, "sure", None), getattr(text, "clear", True)
        rest = after_phrase(text, self.phrase)
        if self.free:
            if rest is not None and self.free == "joined":    # called by name, straight after the last request
                self.free = ""                # so this is an ordinary call from here on
                self._send("on_wake")
                self._start_live()
                return request(rest)
            text = text if rest is None else rest
            first = (words(text) or [""])[0]
            return text.strip() if self.free == "any" or first in JOINED else None
        if rest is None:
            rest = self._again(pcm, text, hints)
        return None if rest is None else request(rest)

    def _again(self, pcm, text, hints):
        """The start was the phrase, but this reading of the whole of it doesn't begin with it. The model that heard
        the phrase listens once more: if it is there, the request is taken in the better model's words if they agree
        on them (it only misheard the call), else in a reading without the names on screen, else in its own."""
        if other(text, self.phrase):
            return None
        if engine.QUICK is None:
            return after_phrase(engine.FINAL._run(_float(pcm), ""), self.phrase) if hints else None
        heard = engine.QUICK.read(_float(pcm), self.phrase)
        rest = after_phrase(heard, self.phrase)
        if rest is None:
            return None
        said = tail(text, rest)
        if said is None and hints and engine.FINAL is not engine.QUICK:     # the names can pull it off the phrase
            text = engine.FINAL.transcribe(pcm, [])
            said = after_phrase(text, self.phrase)
            said = tail(text, rest) if said is None else said
        if said is None:
            said, text = rest, heard
        self.sure, self.clear = getattr(text, "sure", None), True
        return said

    def _look(self):
        """A pause. Read it, and decide how long to wait for more."""
        if self.cap_gen != self.gen:
            return self._idle()
        self.stats["drafts"] += 1
        n = len(self.buf)
        rest = self._read()
        if self.cap_gen != self.gen:
            return self._idle()
        if not rest:
            self.need = self.silence_f        # the phrase alone so far, or not for us: the normal path decides
            return
        how = "unsure"
        try:
            how = self.judge(rest)
        except Exception:
            log.exception("judge failed")
        self.draft = rest, n
        self.need = {"done": _frames(QUICK), "open": _frames(PATIENT)}.get(how, self.silence_f)
        self.early = how == "done"
        if how == "unsure":
            self.drafted = True
            self._send("on_draft", rest)

    def _undraft(self):
        self.draft, self.need = None, self.silence_f
        if self.drafted:
            self.drafted = False
            self._send("on_undraft")

    def _pcm(self, compress=False):
        if not compress:
            return b"".join(p for p, _, _ in self.buf)
        # Long pauses (e.g. while waiting for the request) shrink to 0.4 s; a model can invent
        # words in long silence.
        out, run = [], []
        for item in self.buf:
            if item[1]:
                out.extend(run if len(run) <= 20 else run[:10] + run[-10:])
                run = []
                out.append(item[0])
            else:
                run.append(item[0])
        out.extend(run[:10])
        return b"".join(out)

    def _hear(self, pcm):
        """What the start of a candidate says. The quick model on the processor does this. (Without it, on a PC where
        python -m voice.weights hasn't been run again, the large model does, as it did before 0.5.)"""
        audio = _float(pcm)
        if engine.QUICK is None:
            return engine.FINAL._run(audio, "", 2, 14)        # only the first two words matter
        text = engine.QUICK.read(audio, self.phrase)
        if after_phrase(text, self.phrase) is not None:
            plain = engine.QUICK.read(audio)
            if other(plain, self.phrase):
                return plain
        return text

    def _timed(self, ms):
        """Keep count of how long the checks take, and say so in the log: a summary per block, and slow ones at once."""
        s = self.stats
        s["checks"] += 1
        s["check_ms"] += ms
        self.block.append(ms)
        where = "processor" if engine.QUICK is not None else engine.FINAL.where
        if ms >= 1000 * SLOW:
            s["slow"] += 1
            now = monotonic()
            if self.warned is None or now - self.warned > 60:
                self.warned = now
                log.warning("wake: SLOW check on the %s, %.1f s (%d of %d so far were slow)", where, ms / 1000, s["slow"], s["checks"])
        if len(self.block) >= BLOCK:
            b, self.block = sorted(self.block), []
            log.info("wake: %d checks so far, %d heard the phrase; the last %d took %.0f ms on the %s (slowest %.0f)",
                     s["checks"], s["heard"], len(b), b[len(b) // 2], where, b[-1])

    def _check(self, complete):
        if self.cap_gen != self.gen:
            return self._idle()
        self.checks += 1
        t = perf_counter()
        text = self._hear(self._pcm())
        ms = 1000 * (perf_counter() - t)
        self._timed(ms)
        rest = after_phrase(text, self.phrase)
        if rest is None:
            # A lone clipped "Hey" can be read as almost anything ("Okay."). If one short word is all there is so
            # far, wait for what follows; the whole of it still has to begin with the phrase.
            blip = complete and len(words(text)) <= 1 and self.voiced_n < _frames(0.6)
            if self.checks < len(CHECKS) and (blip or ambiguous(text, self.phrase)):
                self.next_check = None if complete else _frames(CHECKS[self.checks])
                return
            self.stats["rejected"] += 1
            log.debug("wake: not the phrase (%.1f s read in %.0f ms)", len(self.buf) * STEP, ms)
            return self._idle()       # the audio and the words are dropped here
        if self.cap_gen != self.gen:
            return self._idle()
        self.stats["heard"] += 1
        log.info("wake phrase heard (%.1f s after speech began, check %.0f ms)",
                 monotonic() - self.t_onset, ms)
        self._send("on_wake")
        self.state = WAKE
        self._start_live()
        if complete and not request(rest):
            self._wait()

    def _partial(self, pcm, quiet=False):
        if self.live is None:
            return
        try:
            text = self.live.feed(pcm) if pcm is not None else self.live.text
        except Exception:
            self.live = None
            return
        if not quiet and text and text != self.last:
            self.last = text
            self._send("on_partial", text)

    def _wait(self):
        self.state = WAIT
        self.wait_left = max(1, _frames(AWAIT) - self.quiet)

    def _final(self):
        if self.cap_gen != self.gen:
            return self._idle()
        t_end = monotonic()
        early = False
        if self.draft is not None:            # nothing was said since the last look: no need to read it again
            rest, early = self.draft[0], self.early
        else:
            rest = self._read()
        if self.cap_gen != self.gen:
            return self._idle()
        if rest is None:
            if not self.free:
                self.stats["unconfirmed"] += 1
                log.info("wake: the full capture did not start with the phrase; dropped")
            if self.free != "joined":
                self._send("on_cancel", "No speech (the wake phrase was not confirmed)")
            return self._idle()
        if not rest and not self.clear and self.free != "joined" and sum(v for _, v, _ in self.buf) >= _frames(WORTH_SAYING):
            self.stats["nothing"] += 1
            log.info("wake: %.1f s of speech that could not be read", len(self.buf) * STEP)
            self._send("on_unclear", self.last if self.live is not None else "")
            return self._idle()
        if not rest:
            if self.since < self.max_f and not self.free:   # "Hey computer, use my ..." then a pause
                return self._wait()
            self.stats["nothing"] += 1
            self._send("on_cancel", "Nothing after the wake phrase")
            return self._idle()
        self.stats["finals"] += 1
        self.spoke = True
        self.stats["early"] += early
        log.info("wake request captured (%.1f s%s)", len(self.buf) * STEP, ", ended early: it was complete" if early else "")
        if self.free == "joined":
            self._send("on_wake")
        self._send("on_final", Utterance(rest, self.t_onset, t_end, monotonic(), self.sure, source="wake"))
        self._idle()
        if early and not self.open and monotonic() >= self.floor_until:
            self.floor_until, self.floor_kind = monotonic() + TAIL, "joined"
