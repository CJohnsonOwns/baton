"""The talk key and the microphone. The hook never runs inference or user callbacks.

With `toggle`, the key is a switch: a tap opens the microphone until the next tap (see wake.py), and
holding it down while talking still works. Without it (or when no accurate model could load) the
key is plain hold-to-talk, handled here.
"""
import logging
from dataclasses import dataclass
from queue import Empty, SimpleQueue
from threading import Event, Thread, current_thread
from time import monotonic
from typing import Callable

from .hotkey import Hook, key_code

log = logging.getLogger(__name__)
TAP_SECONDS = 0.250
MAX_HOLD = 60.0
AHEAD = 0.2                  # this much quiet while the key is held: start the accurate reading now


@dataclass
class Utterance:
    text: str
    t_press: float
    t_release: float
    t_final: float
    confidence: float | None = None
    source: str = "key"          # "key" = held the talk key, "wake" = said the wake phrase


@dataclass
class _Hold:
    start: float
    release: float | None = None
    finished: bool = False


def _microphone(callback):
    import sounddevice as sd
    from .engine import RATE, FRAME

    # Prefer the Windows shared default endpoint, including hardware at 48 kHz.
    # MME accommodates drivers without a working WASAPI path.
    options = []
    for api in sd.query_hostapis():
        if api["name"] == "Windows WASAPI" and api["default_input_device"] >= 0:
            options.append(dict(device=api["default_input_device"],
                                extra_settings=sd.WasapiSettings(auto_convert=True)))
    options.append({})
    errors = []
    for option in options:
        try:
            mic = sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16",
                                    blocksize=FRAME, callback=callback, latency="low", **option)
            try:
                mic.start()
                return mic
            except Exception:
                mic.close()
                raise
        except Exception as exc:
            errors.append(str(exc))
    raise RuntimeError("Cannot open default microphone. Check device, Windows privacy "
                       "settings and exclusive use. " + " / ".join(errors))


def _call(fn, *args):
    if fn is not None:
        try:
            return fn(*args)
        except Exception:
            log.exception("Baton voice callback failed")


class Ear:
    def __init__(self, hotkey: str = "right ctrl",
                 on_press: Callable[[], None] | None = None,
                 on_tap: Callable[[], None] | None = None,
                 on_partial: Callable[[str], None] | None = None,
                 on_final: Callable[[Utterance], None] | None = None,
                 on_cancel: Callable[[str], None] | None = None,
                 get_hints: Callable[[], list[str]] | None = None,
                 wake_phrase: str | None = None,
                 on_wake: Callable[[], None] | None = None,
                 wake_silence: float = 0.8,
                 wake_max: float = 20.0,
                 judge: Callable[[str], str] | None = None,
                 on_draft: Callable[[str], None] | None = None,
                 on_undraft: Callable[[], None] | None = None,
                 toggle: bool = False,
                 on_mic: Callable[[bool], None] | None = None,
                 open_silence: float = 1.2,
                 on_level: Callable[[list[int]], None] | None = None,
                 on_unclear: Callable[[str], None] | None = None):
        self.hotkey = hotkey
        self._key = key_code(hotkey)
        self.on_press, self.on_tap, self.on_partial = on_press, on_tap, on_partial
        self.on_final, self.on_cancel, self.get_hints = on_final, on_cancel, get_hints
        # Wake phrase (see wake.py): None = hold-to-talk only, no extra work at all.
        self.wake_phrase = wake_phrase or None
        self.on_wake, self.wake_silence, self.wake_max = on_wake, wake_silence, wake_max
        # judge(words so far) says "done", "open" or "unsure". Hands-free, that sets how long a pause
        # ends the request. on_draft gets the words at a pause that may be the end (hands-free or with
        # the key still down); on_undraft takes them back when more is said.
        self.judge, self.on_draft, self.on_undraft = judge, on_draft, on_undraft
        # toggle: a tap latches the microphone open, on_mic(True/False) says when it opens and closes.
        self.toggle, self.on_mic, self.open_silence = toggle, on_mic, open_silence
        # on_level([loud, 12 bands]), 0 to 100, about fifty times a second while you talk to Baton: for
        # the icon to move with (glow.py). It comes from a thread of its own and must return at once.
        self.on_level = on_level
        # on_unclear(live guess): there was speech, but no reading of it can be trusted. Without it, on_cancel says so.
        self.on_unclear = on_unclear
        self._run = None

    @property
    def wake_stats(self) -> dict | None:
        """Counts and timings only (never words): checks, heard, finals, rejected, ..."""
        run = self._run
        return dict(run.wake.stats) if run and run.wake else None

    def floor(self, seconds: float) -> None:
        """For this long, the next thing said is meant for Baton: no key, no wake phrase. 0 = over."""
        run = self._run
        if run and run.wake:
            run.wake.floor(seconds)

    def mic(self, on: bool) -> None:
        """Latch the microphone open or closed, as a tap of the key does."""
        run = self._run
        if run and run.wake:
            run.wake.latch(on)

    @property
    def ready(self) -> bool:
        run = self._run
        return bool(run and run.installed.is_set() and not run.stopped.is_set())

    def start(self):
        if self._run and self._run.worker.is_alive():
            return
        self._run = _Run(self)
        self._run.worker.start()

    def stop(self):
        if self._run:
            self._run.stop()

    def wait(self, timeout: float | None = None) -> bool:
        """Optional join for teardown. Returns True when resources are released."""
        run = self._run
        if not run:
            return True
        if current_thread() in (run.worker, run.dispatch, run.listener):
            return False
        run.worker.join(timeout)
        return not run.worker.is_alive()


class _Run:
    def __init__(self, ear):
        self.ear = ear
        self.installed = Event()
        self.stopped = Event()
        self.events = SimpleQueue()
        self.presses = SimpleQueue()
        self.hook = Hook(ear._key, self._edge)
        self.worker = Thread(target=self._work, daemon=True, name="Baton speech")
        self.dispatch = Thread(target=self._presses, daemon=True, name="Baton pause")
        self.listener = Thread(target=self._listen, daemon=True, name="Baton hotkey")
        self.hold = None
        self.last_frame = monotonic()
        self.wake = None              # wake.Wake when a wake phrase is set
        self.waker = Thread(target=lambda: self.wake.run(self.stopped), daemon=True, name="Baton wake")
        self.glow = None              # glow.Glow when someone wants to see the voice
        self.shining = False
        self.glower = Thread(target=lambda: self.glow.run(), daemon=True, name="Baton glow")

    def stop(self):
        self.stopped.set()
        self.presses.put(None)
        self.events.put(("stop", None))
        if self.wake:
            self.wake.close()
        if self.glow:
            self.glow.close()
        self.hook.wake()

    def _listen(self):
        try:
            self.hook.run(self.stopped, self.installed)
            if not self.stopped.is_set():
                raise RuntimeError("keyboard hook ended unexpectedly")
        except Exception as exc:
            self.events.put(("error", f"Cannot watch {self.ear.hotkey}: {exc}"))

    def _edge(self, down, stamp):
        if self.stopped.is_set():
            return
        if self.ear.toggle and self.wake is not None:
            self.wake.key(down, stamp)
            return
        if down:
            if self.wake:
                self.wake.reset()         # a key press supersedes a wake capture
            hold = _Hold(stamp)
            self.presses.put(stamp)
            self.events.put(("down", hold))
            self.hold = hold
        elif self.hold:
            self.hold.release = stamp

    def _presses(self):
        while self.presses.get() is not None:
            if not self.stopped.is_set():
                _call(self.ear.on_press)

    def _audio(self, data, frames, timing, status):
        self.last_frame = monotonic()
        hold = self.hold
        if self.glow is not None:
            self._shine(hold, data)
        if not hold or hold.finished or self.stopped.is_set():
            if self.wake is not None and not self.stopped.is_set():
                self.wake.put(self.last_frame, bytes(data))   # memory only, never disk
            return
        if status:
            hold.finished = True
            self.events.put(("overflow", hold))
            return
        # Queue the end marker behind all buffered frames, even if get_hints
        # or inference was slow. Idle audio is never copied out of PortAudio.
        self.events.put(("audio", (hold, bytes(data))))
        if hold.release is not None and self.last_frame >= hold.release + self.tail:
            hold.finished = True
            self.events.put(("end", hold))

    def _shine(self, hold, data):
        """Only what is meant for Baton moves the icon: a key held down, an open microphone, a request being heard."""
        ours = bool(hold and not hold.finished and hold.release is None or self.wake is not None and self.wake.ours)
        if ours:
            self.glow.put(bytes(data))
        elif self.shining:
            self.glow.hush()
        self.shining = ours

    def _work(self):
        mic = None
        try:
            from . import engine
            decoder = engine.load()
            if self.stopped.is_set():
                return
            if self.ear.wake_phrase or self.ear.toggle:
                if engine.FINAL is None:
                    log.warning("wake phrase and open microphone off: they need an accurate speech model. Hold the key to talk")
                else:
                    from .wake import Wake
                    self.wake = Wake(self.ear.wake_phrase, self._post, self.ear.get_hints, decoder,
                                     self.ear.wake_silence, self.ear.wake_max, judge=self.ear.judge,
                                     open_silence=self.ear.open_silence)
            if self.ear.on_level is not None:
                from .glow import Glow
                self.glow = Glow(self.ear.on_level)
                self.glower.start()
            mic = _microphone(self._audio)
            self.tail = min(0.20, max(0.060, mic.latency + 0.030))
            self.last_frame = monotonic()
            if self.stopped.is_set():
                return
            self.dispatch.start()
            self.listener.start()
            if self.wake:
                self.waker.start()
            self._decode(mic, decoder, engine.Stream)
        except Exception as exc:
            if not self.stopped.is_set():
                self.stop()
                _call(self.ear.on_cancel, f"Voice unavailable: {exc}")
        finally:
            self.stop()
            if mic is not None:
                mic.close()
            for thread in (self.listener, self.dispatch, self.waker, self.glower):
                if thread.ident is not None:
                    thread.join()

    def _post(self, gen, name, *args):
        self.events.put(("wake", (gen, name, args)))

    def _decode(self, mic, decoder, stream_factory):
        ear = self.ear
        stream = hold = None
        last = ""
        drafted = False
        while not self.stopped.is_set():
            now = monotonic()
            if now - self.last_frame > 1.5 or not mic.active:
                raise RuntimeError("Microphone stopped delivering audio. Check the default input.")
            if stream is not None and now - hold.start > MAX_HOLD:
                hold.finished = True
                stream = None
                _call(ear.on_cancel, "Hold exceeded 60 seconds. Release and try again.")
            try:
                kind, value = self.events.get(timeout=0.20)
            except Empty:
                continue
            if kind == "stop":
                break
            if kind == "error":
                raise RuntimeError(value)
            if kind == "wake":
                # From the wake thread; dropped if a key press came after it.
                gen, name, args = value
                if self.wake and self.wake.current(gen) and (hold is None or hold.finished):
                    _call(getattr(ear, name), *args)
                continue
            try:
                if kind == "down":
                    # A fresh press supersedes an unfinished release.
                    hold, last, drafted = value, "", False
                    stream = stream_factory(decoder, _call(ear.get_hints) or [])
                elif stream is not None and self.hold is hold:
                    if kind == "end" and value is hold:
                        self._finish(stream, hold)
                        stream = None
                    elif kind == "ahead" and value[0] is stream:
                        text = value[1].text
                        if text and stream.settled is value[1] and hold.release is None and ear.on_draft is not None \
                                and _call(ear.judge, text) == "unsure":
                            drafted = True
                            _call(ear.on_draft, text)
                    elif kind == "overflow" and value is hold:
                        raise RuntimeError("Microphone dropped audio. Please repeat.")
                    elif kind == "audio" and value[0] is hold:
                        text = stream.feed(value[1])
                        if drafted and stream.pause == 0:
                            drafted = False
                            _call(ear.on_undraft)           # there was more to come
                        ahead = stream.settled
                        if hold.release is not None:
                            if ahead is not None and ahead.done.is_set() and stream.pause >= AHEAD:
                                hold.finished = True        # it is all in and already read: no need for the tail
                                self._finish(stream, hold)
                                stream = None
                                continue
                        elif ahead is None and stream.pause >= AHEAD:
                            stream.read_ahead(lambda a, s=stream: self.events.put(("ahead", (s, a))))
                        if (text and text != last and hold.release is None and self.hold is hold
                                and not self.stopped.is_set()):
                            _call(ear.on_partial, text)
                            last = text
            except Exception as exc:
                stream = None
                hold.finished = True
                _call(ear.on_cancel, f"Speech engine error: {exc}")

    def _finish(self, stream, hold):
        ear = self.ear
        held = hold.release - hold.start
        if not stream.speech:
            if held < TAP_SECONDS:
                _call(ear.on_tap)
            else:
                _call(ear.on_cancel, "No speech detected")
            return
        text = stream.finish()
        if self.stopped.is_set() or self.hold is not hold:
            return
        if text:
            _call(ear.on_final, Utterance(text, hold.start, hold.release, monotonic(), getattr(text, "sure", None)))
        elif not getattr(text, "clear", True) and ear.on_unclear is not None:
            _call(ear.on_unclear, stream.text)
        else:
            _call(ear.on_cancel, "Speech too short or unclear")
