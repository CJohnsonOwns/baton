"""How the voice sounds this instant, so the icon can move with it.

While what is said is meant for Baton (never otherwise), each 20 ms of sound becomes thirteen numbers
from 0 to 100: how loud, then how much there is in twelve bands from the chest of the voice (90 Hz) to
its hiss (7 kHz). They are measured against this microphone's own quiet and this voice's own loud, so a
soft voice on a faint microphone fills the picture as well as a loud one. Only a voice counts: typing
or a fan leaves it still. Nothing is kept, written down or logged.

It has its own small thread, so it keeps moving while the speech model is busy reading.
"""
import logging
from queue import SimpleQueue

import numpy as np
import webrtcvad

from .engine import RATE

log = logging.getLogger("baton.voice")

EDGES = (90, 160, 240, 340, 470, 630, 840, 1100, 1450, 1950, 2700, 3900, 7000)      # Hz
SIZE = 512                        # samples looked at together: 32 ms
QUIET = -60.0                     # dB: below this nothing counts, however silent the room
SPAN = 26.0                       # dB between "quiet" and "loud" at the very least
HUSH = [0] * len(EDGES)


class Glow:
    def __init__(self, tell):
        self.tell = tell          # tell([loud, band 1 .. band 12])
        self.q = SimpleQueue()
        self.vad = webrtcvad.Vad(3)
        self.window = np.hanning(SIZE).astype(np.float32)
        self.starts = np.round(np.array(EDGES) * SIZE / RATE).astype(int)
        self.sound = np.zeros(SIZE, np.float32)
        self.floor = np.full(len(EDGES), -90.0)       # this room's quiet, and this voice's loud, per band
        self.peak = np.full(len(EDGES), -90.0)
        self.crest = 0.1          # how high this voice's waves have been lately
        self.gate = 0.0
        self.unvoiced = 0
        self.live = False         # something other than silence was the last thing told

    # From the microphone's thread: returns at once.
    def put(self, pcm: bytes):
        self.q.put(pcm)

    def hush(self):
        self.q.put(b"")

    def close(self):
        self.q.put(None)

    def run(self):
        while (pcm := self.q.get()) is not None:
            try:
                levels = self.read(pcm) if pcm else self._still()
                if self.q.qsize() > 2:            # behind: only the newest is worth showing
                    continue
                if any(levels) or self.live:
                    self.live = any(levels)
                    self.tell(levels)
            except Exception:
                log.exception("voice levels")

    def _still(self):
        self.gate, self.unvoiced = 0.0, 0
        self.sound[:] = 0
        return HUSH

    def _clear(self, x) -> bytes:
        """The voice detector is deaf to a soft voice on a faint microphone, so it hears it turned up (12 times at most)."""
        return (np.clip(x * max(1.0, 0.25 / self.crest), -1, 1) * 32767).astype(np.int16).tobytes()

    def read(self, pcm: bytes) -> list[int]:
        x = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0
        self.sound = np.concatenate((self.sound[len(x):], x))
        power = np.abs(np.fft.rfft(self.sound * self.window)) ** 2
        bands = np.add.reduceat(power, self.starts)[:-1] / SIZE ** 2 * 8
        db = 10 * np.log10(np.concatenate(([np.dot(x, x) / len(x)], bands)) + 1e-10)
        self.crest = max(float(np.abs(x).max()), self.crest * 0.995, 0.02)
        if db[0] > QUIET and self.vad.is_speech(self._clear(x), RATE):
            self.unvoiced = 0
            self.gate = min(1.0, self.gate + 0.4)
            self.peak = np.maximum(db, self.peak - 0.012)         # forgets a shout at 0.6 dB a second
        else:
            self.unvoiced += 1
            self.gate = max(0.0, self.gate - 0.12)                # and lets a word ring out
            if self.unvoiced > 10:
                self.floor += (db - self.floor) * 0.06
        low = np.maximum(self.floor, QUIET - 15) + 6
        high = np.maximum(self.peak, low + SPAN)
        return [int(v) for v in np.round(100 * self.gate * np.clip((db - low) / (high - low), 0, 1))]
