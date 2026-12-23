"""The same streaming decoder and speech gate serve microphone and WAV input.

Three models share the work. A small streaming one guesses words live while you talk, for the bubble.
The whole clip then goes to a large Whisper model on the graphics card, and that is the transcript
everything acts on. The quick one on the processor (quick.py) listens for the wake phrase, and reads the
clip itself when the card is too slow or missing. MODELS.md says where each comes from.
"""
import glob
import logging
import os
import re
import site
import threading
import time
from collections import deque

import numpy as np
import sherpa_onnx
import webrtcvad

from . import weights
from .quick import Pair, Quick, go_first
from .reading import Reading, better, muddled, tidy, words

log = logging.getLogger("baton.voice")
RATE = 16000
FRAME = 320  # 20 ms
FINAL = None  # what turns a whole clip into words: the card with the quick model behind it, or whichever loaded
QUICK = None  # the quick model on the processor, when it is installed
_decoder = None  # the small live one, kept so a microphone that comes back is heard again at once


class NotInstalled(RuntimeError):
    pass


class Final:
    """Whisper on the whole clip. With `card` it has to be on the graphics card (True) or the processor (False)."""

    def __init__(self, name: str, card: bool | None = None):
        self.lock = threading.Lock()            # one model, used by the speech and wake threads
        if name != LARGE:
            raise RuntimeError(f"there is no speech model called {name!r}")
        if not (weights.LARGE / "model.bin").is_file():
            raise NotInstalled("it is optional; see requirements-nvidia.txt")
        for sp in site.getsitepackages():       # the CUDA libraries pip installed
            for d in glob.glob(os.path.join(sp, "nvidia", "*", "bin")):
                os.add_dll_directory(d)
                os.environ["PATH"] = d + os.pathsep + os.environ["PATH"]
        from faster_whisper import WhisperModel
        folder = str(weights.LARGE)
        try:
            if card is False:
                raise RuntimeError("told to leave it alone")
            self.model = WhisperModel(folder, device="cuda", compute_type="float16", local_files_only=True)
            self.where = "graphics card"
            self._run(np.zeros(RATE, dtype=np.float32), "")
        except Exception as exc:
            if card:
                raise
            log.warning("speech model could not use the graphics card (%s); using the processor", exc)
            self.model = WhisperModel(folder, device="cpu", compute_type="int8", cpu_threads=8, local_files_only=True)
            self.where = "processor"
            self._run(np.zeros(RATE, dtype=np.float32), "")
        self.name = name

    def _run(self, audio, hotwords, beam=5, most=None) -> Reading:
        """`most` caps the number of word pieces: enough when only the first words matter."""
        with self.lock:
            segments, _ = self.model.transcribe(
                audio, language="en", beam_size=beam, without_timestamps=True, condition_on_previous_text=False,
                vad_filter=False, temperature=0.0, max_new_tokens=most,
                # Names on screen go in as a glossary. (Whisper's "hotwords" option made it swallow the
                # first words of a sentence whenever they matched a hint.)
                initial_prompt=f"Glossary: {hotwords}." if hotwords else None)
            # Whisper invents words ("you", "thank you") for clips with nobody talking; it also says so.
            # (segments is a generator: decoding happens here, so this stays under the lock.)
            kept = [s for s in segments if s.no_speech_prob < 0.6]
            size = sum(len(s.tokens) for s in kept) or 1
            return Reading(" ".join(s.text.strip() for s in kept).strip(),
                           sure=sum(s.avg_logprob * len(s.tokens) for s in kept) / size,
                           squash=max((s.compression_ratio for s in kept), default=1.0))

    def warm(self) -> bool:
        """Keep the graphics card awake. Left alone for about two seconds it drops its clocks, and
        the next read takes three times as long. A tiny read now and then while the talk key is
        held avoids that. Skipped (False) when the model is busy, so real speech never queues behind it."""
        if self.where != "graphics card" or not self.lock.acquire(blocking=False):
            return False
        try:
            segments, _ = self.model.transcribe(
                np.zeros(RATE // 2, dtype=np.float32), language="en", beam_size=1, without_timestamps=True,
                condition_on_previous_text=False, vad_filter=False, temperature=0.0, max_new_tokens=1)
            for _ in segments:
                pass
            return True
        except Exception:
            log.debug("warm-up read failed", exc_info=True)
            return False
        finally:
            self.lock.release()

    def transcribe(self, pcm: bytes, hints) -> Reading:
        """The words in a clip. The names on screen help with spelling, and now and then they take over: a
        Notepad with thirty tabs once turned a whole request into "Modified. Modified. Modified." So a reading
        that looks like an echo of the names is checked by reading again without them, and one that still
        makes no sense comes back empty with `clear` False, never as words."""
        audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        peak = float(np.max(np.abs(audio))) if audio.size else 0.0
        if peak > 0.003:                         # a quiet or far-away microphone: bring it up to full level
            audio = audio * min(0.9 / peak, 40.0)
        names = tidy(hints)
        t = time.perf_counter()
        text = self._run(audio, ", ".join(names))
        if muddled(text, names):
            plain = self._run(audio, "")
            log.info("that reading looked like the names on screen (%.2f sure, repeats %.1f); read it again without them", text.sure, text.squash)
            text = better(text, plain)
        elif not words(text):
            text = Reading("", text.sure)       # only full stops: nobody spoke
        log.info("clip %.1f s, loudest %.0f dBFS, %s in %.0f ms", audio.size / RATE,
                 20 * np.log10(max(peak, 1e-5)), self.name, 1000 * (time.perf_counter() - t))
        return text


def hotwords(hints):
    # Sherpa uses / between phrases and : for custom weights. Never pass
    # control names directly into that syntax.
    phrases = {}
    for hint in hints:
        phrase = " ".join(re.findall(r"[A-Z]+(?:'[A-Z]+)?", str(hint).upper()))
        if 2 <= len(phrase) <= 60 and len(phrase.split()) <= 6:
            phrases[phrase] = None
        if len(phrases) >= 64:
            break
    return "/".join(phrases) or None


def load():
    global _decoder
    if _decoder is not None:
        return _decoder
    weights.check()
    paths = {key: str(weights.ROOT / (key + weights.SUFFIX))
             for key in ("encoder", "decoder", "joiner")}
    decoder = sherpa_onnx.OnlineRecognizer.from_transducer(
        **paths, tokens=str(weights.ROOT / "tokens.txt"), num_threads=2,
        decoding_method="modified_beam_search", max_active_paths=6,
        modeling_unit="bpe", bpe_vocab=str(weights.ROOT / "bpe.vocab"),
        hotwords_score=1.35, provider="cpu",
    )
    Stream(decoder, ["warm up"]).finish()
    if FINAL is None:
        _accurate(os.environ.get("BATON_SPEECH_MODEL", LARGE))
    _decoder = decoder
    return decoder


LARGE = "large-v3-turbo"


def _accurate(name: str) -> None:
    """The models whose words are acted on. `name` is the large one; "processor" leaves the graphics card alone;
    "off" loads neither."""
    global FINAL, QUICK
    if name in ("", "off"):
        return
    t = time.perf_counter()
    try:
        QUICK = Quick()
        go_first()
        log.info("quick speech model %s ready on the processor (%.1f s)", QUICK.name, time.perf_counter() - t)
    except Exception as exc:
        log.warning("quick speech model unavailable (%s); listening for the wake phrase needs the large one now", exc)
    card = None
    if name != "processor" or QUICK is None:
        t = time.perf_counter()
        try:
            card = Final(LARGE if name == "processor" else name,
                         card=False if name == "processor" else True if QUICK is not None else None)
            log.info("speech model %s ready on the %s (%.1f s)", card.name, card.where, time.perf_counter() - t)
        except NotInstalled:
            log.log(logging.INFO if QUICK is not None else logging.WARNING, "the large speech model is not installed; using the %s",
                    "small live one only" if QUICK is None else "quick one on the processor for everything")
        except Exception as exc:
            log.warning("large speech model unavailable (%s); using the %s", exc,
                        "small live one only" if QUICK is None else "quick one on the processor for everything")
    FINAL = Pair(card, QUICK) if card is not None and QUICK is not None else card or QUICK


class Ahead:
    """The accurate model's reading of a clip up to some frame, begun before the key came up."""

    def __init__(self, upto: int):
        self.upto = upto
        self.text = None                        # None until read (or if reading failed)
        self.done = threading.Event()


class Stream:
    def __init__(self, decoder, hints):
        self.decoder = decoder
        self.stream = decoder.create_stream(hotwords(hints))
        # Keep the caller's own list: Baton refreshes it in place while the key is held, and it is
        # only read when the key comes up.
        self.hints = hints if isinstance(hints, list) else list(hints)
        self.pcm = []                           # the whole clip, for the accurate model at release
        self.vad = webrtcvad.Vad(2)
        self.voiced = 0
        self.energetic = 0
        self.text = ""
        self.lead = deque(maxlen=12)
        self.quiet = deque(maxlen=25)
        self.last_loud = 0                      # how many frames there were when speech was last heard
        self.ahead = None

    def feed(self, pcm: bytes):
        """One 20 ms frame of mono signed 16-bit PCM."""
        frame = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
        self.pcm.append(pcm)
        if self.vad.is_speech(pcm, RATE):
            self.voiced += 1
            if np.dot(frame, frame) > FRAME * 60**2:
                self.energetic += 1
                self.last_loud = len(self.pcm)
        # Feeding seconds of leading silence to a transducer can create
        # spurious first words. Retain 240 ms around the first voiced frames.
        if self.lead is not None:
            self.lead.append(frame)
            if not self.speech:
                return ""
            frame = np.concatenate(self.lead)
            self.lead = None
            # Give the encoder consistent left context even for immediate speech.
            onset = np.flatnonzero(np.abs(frame) > 96)
            if onset.size:
                offset = int(onset[0]) - RATE // 10
                frame = np.pad(frame[max(0, offset):], (max(0, -offset), 0))
        elif np.max(np.abs(frame)) < 96:
            # Defer silence. Feed a pause back only if the user continues.
            self.quiet.append(frame)
            return self.text
        elif self.quiet:
            frame = np.concatenate([*self.quiet, frame])
            self.quiet.clear()
        return self._accept(frame / 32768.0)

    def _accept(self, samples, final=False):
        self.stream.accept_waveform(RATE, samples)
        if final:
            self.stream.input_finished()
        changed = False
        while self.decoder.is_ready(self.stream):
            self.decoder.decode_stream(self.stream)
            changed = True
        if changed:
            self.text = self.decoder.get_result(self.stream).lower().strip()
        return self.text

    @property
    def speech(self):
        return self.voiced >= 4 and self.energetic >= 2

    # -- reading ahead: people stop talking a moment before they let go of the key. The accurate
    # model starts at that pause, so its answer is ready (or nearly) when the key comes up. If they
    # carry on instead, that reading is simply not used.
    @property
    def pause(self) -> float:
        """Seconds of quiet since the last speech; 0 before any."""
        return (len(self.pcm) - self.last_loud) * FRAME / RATE if self.speech else 0.0

    @property
    def settled(self):
        """The reading ahead that still covers everything said, if there is one (it may not be done yet)."""
        a = self.ahead
        return a if a is not None and self.last_loud <= a.upto else None

    def read_ahead(self, tell=None) -> bool:
        """Start one in the background unless it would be pointless. tell(ahead) is called when it is done."""
        a = self.ahead
        if FINAL is None or not getattr(FINAL, "ahead", FINAL.where != "processor") or self.settled \
                or (a is not None and not a.done.is_set()):
            return False
        a = self.ahead = Ahead(len(self.pcm))
        clip = b"".join(self.pcm)

        def work():
            try:
                a.text = FINAL.transcribe(clip, self.hints)
            except Exception:
                log.exception("reading ahead failed")
            finally:
                a.done.set()
                if tell is not None:
                    tell(a)
        threading.Thread(target=work, name="baton-read-ahead", daemon=True).start()
        return True

    def finish(self):
        a = self.settled
        if a is not None and a.done.wait(8.0) and a.text is not None:
            return a.text
        if FINAL is not None and self.pcm:
            try:
                text = FINAL.transcribe(b"".join(self.pcm), self.hints)
                if text != self.text:
                    log.info("live guess was %r", self.text)
                return text
            except Exception:
                log.exception("accurate speech model failed; using the live guess")
        # Flush right context and the incomplete final encoder chunk.
        return self._accept(np.zeros(int(RATE * .72), dtype=np.float32), final=True)
