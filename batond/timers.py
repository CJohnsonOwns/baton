"""Timers and reminders. They survive a restart, count down in the overlay, and ring until answered.

Nothing polls: one thread sleeps until the next one is due, and there is no thread at all while
there is nothing to wait for.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

from rapidfuzz import fuzz

from .stage import Stage

log = logging.getLogger("baton.timers")
RING_FOR = 60.0


def _chime(path: Path) -> None:
    """Two soft bell notes, written once."""
    import wave

    import numpy as np
    rate = 44100
    t = np.arange(int(rate * 1.6)) / rate
    out = np.zeros_like(t)
    for start, hz in ((0.0, 880.0), (0.22, 1318.5)):
        x = np.clip(t - start, 0, None)
        env = np.where(t >= start, np.exp(-x * 3.6) * np.minimum(1, x * 200), 0)
        out += env * (np.sin(2 * np.pi * hz * x) + 0.35 * np.sin(2 * np.pi * hz * 2.76 * x) * np.exp(-x * 5))
    pcm = (out / np.max(np.abs(out)) * 0.5 * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())


class Timers:
    def __init__(self, path: Path, stage: Stage, sound: bool = True):
        self.path, self.stage, self.sound = path, stage, sound
        self._cv = threading.Condition()
        self._thread: threading.Thread | None = None
        self._n = 0
        self.items: list[dict] = []
        try:
            now = time.time()
            for it in json.loads(path.read_text("utf-8")):
                if it["ends"] > now - 3600:         # rang while Baton was off: still worth hearing about
                    it["ringing"] = False
                    self.items.append(it)
            self._n = max((it["id"] for it in self.items), default=0)
        except FileNotFoundError:
            pass
        except Exception:
            log.exception("could not read %s", path)
        if self.items:
            self._changed()

    def chime(self) -> None:
        """Once, for something that isn't a timer."""
        self._play()

    @property
    def ringing(self) -> bool:
        return any(it["ringing"] for it in self.items)

    def _changed(self) -> None:
        """Call with or without the lock: saves, redraws, and makes sure someone is waiting."""
        with self._cv:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.items), "utf-8")
                tmp.replace(self.path)
            except Exception:
                log.exception("could not save timers")
            self.stage.set(timers=[dict(it, ends=int(it["ends"] * 1000)) for it in self.items])
            if self.items and (self._thread is None or not self._thread.is_alive()):
                self._thread = threading.Thread(target=self._wait, name="baton-timers", daemon=True)
                self._thread.start()
            self._cv.notify_all()

    def _wait(self) -> None:
        last_sound = 0.0
        while True:
            with self._cv:
                if not self.items:
                    self._thread = None
                    return
                now = time.time()
                due = [it for it in self.items if not it["ringing"] and it["ends"] <= now]
                over = [it for it in self.items if it["ringing"] and now - max(it["ends"], it.get("rang", 0)) > RING_FOR]
                for it in due:
                    it["ringing"], it["rang"] = True, now
                    log.info("timer done: %s", it["name"] or it["total"])
                for it in over:
                    self.items.remove(it)
                if due or over:
                    self._changed()
                if due:
                    it = due[-1]
                    self.stage.bubble(it["name"][:1].upper() + it["name"][1:] if it["name"] else "Time's up", "ring", ttl=RING_FOR)
                if self.ringing and now - last_sound > 3.6:
                    last_sound = now
                    self._play()
                left = 0.5 if self.ringing else min((it["ends"] - now for it in self.items), default=1.0)
                self._cv.wait(max(0.05, min(left, 3600)))

    def _play(self) -> None:
        if not self.sound:
            return
        try:
            import winsound
            wav = self.path.with_name("chime.wav")
            if not wav.exists():
                _chime(wav)
            winsound.PlaySound(str(wav), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        except Exception:
            log.debug("could not play the chime", exc_info=True)

    # -- what the voice can ask for (each returns what to show) --------------------------------------
    def add(self, seconds: int, name: str = ""):
        from .commands import spell
        with self._cv:
            self._n += 1
            self.items.append({"id": self._n, "name": name.strip()[:80], "ends": time.time() + seconds, "total": seconds,
                               "ringing": False})
            self.items.sort(key=lambda it: it["ends"])
            self._changed()
        at = time.strftime("%I:%M %p", time.localtime(time.time() + seconds)).lstrip("0")
        what = f"“{name.strip()}” " if name.strip() else ""
        return "say", f"{what}in {spell(seconds)}, at {at}" if what else f"{spell(seconds)[:1].upper()}{spell(seconds)[1:]}, until {at}"

    def _pick(self, name: str) -> list[dict]:
        name = (name or "").strip()
        if not name or name in ("all", "both", "the", "my"):
            return list(self.items) if name in ("all", "both") else self.items[:1]
        from .commands import duration
        d = duration(name)
        if d:
            return [it for it in self.items if it["total"] == d][:1]
        hits = [it for it in self.items if fuzz.partial_ratio(name.lower(), it["name"].lower()) >= 80]
        return hits[:1]

    def cancel(self, name: str = ""):
        with self._cv:
            gone = [it for it in self.items if it["ringing"]] or self._pick(name)
            for it in gone:
                self.items.remove(it)
            self._changed()
        return ("say", "Timer cancelled" if len(gone) == 1 else f"{len(gone)} timers cancelled") if gone else ("warn", "No timer to cancel")

    def dismiss(self):
        with self._cv:
            self.items = [it for it in self.items if not it["ringing"]]
            self._changed()
        self.stage.bubble(None)
        try:
            import winsound
            winsound.PlaySound(None, 0)
        except Exception:
            pass

    def left(self):
        from .commands import spell
        now = time.time()
        if not self.items:
            return "say", "No timers running"
        return "say", ", ".join((f"{it['name']}: " if it["name"] else "") + spell(max(1, it["ends"] - now)) + " left"
                                for it in self.items[:4])

    def extend(self, seconds: int):
        from .commands import spell
        with self._cv:
            if not self.items:
                return "warn", "No timer running"
            it = next((i for i in self.items if i["ringing"]), self.items[0])
            it["ends"] = max(it["ends"], time.time()) + seconds
            it["total"] += seconds
            it["ringing"] = False
            self.items.sort(key=lambda i: i["ends"])
            self._changed()
            return "say", spell(max(1, it["ends"] - time.time())) + " left"
