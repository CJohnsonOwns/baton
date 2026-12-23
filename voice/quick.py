"""The quick model: Parakeet, on the processor. Whatever the graphics card is busy with changes nothing for it.

It does two things. All day it listens for the wake phrase, which nothing else does. And it reads a request when the
graphics card is too slow or isn't there (see Pair).

Leaning. In a noisy room the wake phrase comes out as nearly anything. So while it listens for it, the search gets
a head start for exactly those words, the way you hear your own name across a loud room. The head start is small enough
that ordinary talk is not bent into it, and wake.py checks a hit with a second, neutral hearing.
"""
import logging
import re
import threading
from queue import SimpleQueue
from time import perf_counter

import numpy as np

from . import weights
from .reading import URGENT, Reading, loops, words

log = logging.getLogger("baton.voice")
RATE = 16000
THREADS = 4
LEAN = 2.0              # the head start, per word piece (tried 1 to 3: see voice/README.md)
# How sure it is of itself (average log-probability per word piece). A sentence it got right is nearly always above
# -0.1, one below -0.33 was always wrong. A word or two by themselves ("No.", "Undo.") score lower, right down to
# -0.55, and what it makes of a chair or a cough lower still. The scales put both next to Whisper's, for reading.UNSURE.
SHORT = 3               # words
SCALE = {True: 0.7, False: 3.0}         # short: yes, no
NONSENSE = {True: -0.6, False: -0.33}
SURE = -0.24            # on the common scale: a reading above this is right about as often as it gets
FILLER = {"uh", "um", "hm", "hmm", "mm", "mhm", "mmhmm", "mm-hmm", "huh", "ah", "er", "erm"}   # what hums and beeps turn into

HEAD = 0.6              # the card has this long before the quick model starts on the same clip
PER_SECOND = 0.02       # and this much more for every second of speech
NOTHING = 1.2           # if the quick model hears no words, the card may still say otherwise until this long after the start
ENOUGH = 2.5            # if it isn't sure of itself, until then
LAST = 5.0              # if it makes no sense, until then
                        # (and in each case not at all when the card's last read took longer than that)
AGAIN = 60.0            # seconds between two lines in the log about the same trouble


def level(pcm: bytes):
    """Samples from -1 to 1. A quiet or far-away microphone is brought up to full level."""
    audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    return audio * min(0.9 / peak, 40.0) if peak > 0.003 else audio


def go_first() -> None:
    """Let Baton's few moments of work go before what other programs do. With every core busy (a compile, a render) a
    wake check took 1.4 s, and 0.2 s with this. It costs the others next to nothing: Baton is idle nearly all the
    time, and the programs it starts don't inherit it."""
    try:
        import ctypes
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.SetPriorityClass(ctypes.c_void_p(k.GetCurrentProcess()), 0x8000)      # above normal, one step up of five
    except Exception:
        log.debug("could not go first", exc_info=True)


class Quick:
    name, where = "parakeet-tdt-0.6b-v2", "processor"
    ahead = True                # quick enough to begin before the key comes up

    def __init__(self, threads: int = THREADS):
        import sherpa_onnx
        weights.check(weights.QUICK_KIT)
        at = lambda name: str(weights.QUICK / name)
        self.model = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=at("encoder.int8.onnx"), decoder=at("decoder.int8.onnx"), joiner=at("joiner.int8.onnx"),
            tokens=at("tokens.txt"), num_threads=threads, model_type="nemo_transducer", provider="cpu",
            decoding_method="modified_beam_search", max_active_paths=4,
            modeling_unit="bpe", bpe_vocab=at("bpe.vocab"), hotwords_score=LEAN)
        self.read(np.zeros(RATE, dtype=np.float32), ["warm", "up"])

    def read(self, audio, lean=()) -> Reading:
        """The words in some samples; `lean` is a phrase to listen for. Any thread, also several at once."""
        s = self.model.create_stream(" ".join(w.capitalize() for w in lean)) if lean else self.model.create_stream()
        s.accept_waveform(RATE, audio)
        self.model.decode_stream(s)
        text, sure = s.result.text.strip(), list(s.result.ys_log_probs)
        raw = float(np.mean(sure)) if sure else 0.0
        short = len(words(text)) <= SHORT
        return Reading(text, sure=SCALE[short] * raw, clear=raw >= NONSENSE[short] and not loops(text))

    def transcribe(self, pcm: bytes, hints=()) -> Reading:
        """A whole request. It isn't given the names on screen, so they can't take over."""
        t = perf_counter()
        text = self.read(level(pcm))
        log.info("clip %.1f s, %s on the processor in %.0f ms", len(pcm) / 2 / RATE, self.name, 1000 * (perf_counter() - t))
        if set(text.lower().replace(",", " ").replace(".", " ").split()) <= FILLER:
            return Reading("")
        return text if text.clear else Reading("", text.sure, clear=False)

    def warm(self) -> None:
        pass


class _Job:
    def __init__(self, pcm, hints):
        self.pcm, self.hints = pcm, hints
        self.done = threading.Event()
        self.text = self.error = None
        self.wanted = True


class Pair:
    """Whole requests: the large model on the graphics card, with the quick one behind it.

    The card reads first, because its reading is the best one. If it keeps you waiting, the quick model reads the
    same clip: a reading it is sure of is used at once, one it isn't sure of gives the card a while longer. A card
    that was slow a moment ago gets no head start: both begin together. Every request still goes to the card, so the
    first one it reads in good time puts it back in front."""
    where, ahead = "graphics card", True

    def __init__(self, card, quick):
        self.card, self.quick = card, quick
        self.name = card.name
        self.late = False               # the card's last read was slow, or failed
        self.took = 0.0                 # how long it lasted
        self.since = self.warming = None        # when the read, and the warm-up, it is on now began
        self.said = -AGAIN              # when the log last said so
        self.jobs = SimpleQueue()
        self.stats = dict(card=0, quick=0)
        threading.Thread(target=self._work, name="baton-card", daemon=True).start()

    def _work(self) -> None:
        while True:
            job = self.jobs.get()
            if not job.wanted:          # someone else's reading was used while this one stood in line
                continue
            self.since = t = perf_counter()
            try:
                job.text = self.card.transcribe(job.pcm, job.hints)
            except Exception as exc:
                job.error = exc
            finally:
                self.since = None
                self._note(perf_counter() - t, self._patience(job.pcm), job.error)
                job.done.set()

    @staticmethod
    def _patience(pcm) -> float:
        return HEAD + PER_SECOND * len(pcm) / 2 / RATE

    def _note(self, took: float, fair: float, error=None) -> None:
        """How the card is doing, and a line in the log when that changes or keeps being bad."""
        late = error is not None or took > fair
        if late and (not self.late or perf_counter() - self.said > AGAIN):
            self.said = perf_counter()
            log.warning("the graphics card %s; the processor helps out",
                        f"could not read speech ({error})" if error is not None else f"is slow: {took:.1f} s for one read")
        elif self.late and not late:
            log.info("the graphics card is quick again (%.0f ms)", 1000 * took)
        self.late, self.took = late, took

    @property
    def stuck(self) -> bool:
        now = perf_counter()
        return self.late or any(since is not None and now - since > HEAD for since in (self.since, self.warming))

    def warm(self) -> None:
        """Keep the card awake while someone is about to speak, and learn on the way whether it is busy."""
        if self.since is not None or self.warming is not None:
            return
        self.warming = t = perf_counter()
        try:
            if self.card.warm():
                self._note(perf_counter() - t, HEAD)
        finally:
            self.warming = None

    def transcribe(self, pcm: bytes, hints) -> Reading:
        t = perf_counter()
        gone = lambda: perf_counter() - t
        job = _Job(pcm, hints)
        behind = self.stuck
        self.jobs.put(job)
        try:
            if not behind:
                job.done.wait(self._patience(pcm))
            if job.text is not None:
                self.stats["card"] += 1
                return job.text
            text = self.quick.transcribe(pcm, hints)
            said = set(words(text))
            until = LAST if not text.clear else NOTHING if not said else ENOUGH if text.sure < SURE and not said <= URGENT else 0
            if job.text is None and until > gone() and until > self.took:
                job.done.wait(until - gone())
            if job.text is not None:
                self.stats["card"] += 1
                return job.text
            self.stats["quick"] += 1
            log.info("used the processor's reading after %.1f s (%.2f sure): the graphics card was not done", gone(), text.sure)
            return text
        finally:
            job.wanted = False
