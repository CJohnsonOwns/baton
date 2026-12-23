"""Paced SAPI replay through Ear. No mic, keyboard hook or desktop input."""
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
from unittest.mock import patch

import numpy as np
import soundfile
import soxr

from . import Ear, Utterance
from .__main__ import COMMANDS, HINTS, synth
from .engine import FRAME, RATE
from .hotkey import _Key


class Mic:
    active = True
    latency = 0.020

    def close(self):
        self.active = False


def main():
    press, results, partials = Queue(), Queue(), []
    ear = Ear(on_press=lambda: press.put(perf_counter()), on_partial=partials.append,
              on_cancel=results.put, on_final=results.put, get_hints=lambda: HINTS)
    errors = 0
    with (TemporaryDirectory(dir=Path(__file__).parent) as folder,
          patch("voice.ear._microphone", return_value=Mic()),
          patch("voice.ear.Hook.run", lambda self, stop, ready: (ready.set(), stop.wait()))):
        synth(folder)
        clips = []
        for i in range(len(COMMANDS)):
            samples, rate = soundfile.read(Path(folder) / f"{i}.wav", dtype="float32")
            samples = soxr.resample(samples, rate, RATE)
            # Vary key-up alignment, including immediate release on the last word.
            end = np.flatnonzero(np.abs(samples) > 0.008)[-1] + 1
            clips.append(samples[:end])
        ear.start()
        try:
            while not ear.ready:
                if ear.wait(.05):
                    raise RuntimeError(results.get_nowait())
            run = ear._run
            latencies, dispatch = [], []
            for i, text in enumerate(COMMANDS * 3):
                samples = clips[i % len(clips)]
                if i >= 2 * len(clips):
                    samples = np.pad(samples, (4 * RATE - len(samples), 0))
                elif i >= len(clips):
                    samples = np.pad(samples, (0, 4 * RATE - len(samples)))
                pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()
                start = perf_counter()
                run.hook._consume(_Key(vk=0xA3))
                for j in range(0, len(pcm), FRAME * 2):
                    sleep(max(0, start + (j / 2 + FRAME) / RATE - perf_counter()))
                    run._audio(pcm[j:j+FRAME*2].ljust(FRAME*2, b"\0"), FRAME, None, False)
                dispatch.append((press.get(timeout=.5) - start) * 1000)
                run.hook._consume(_Key(vk=0xA3, flags=0x80))
                for _ in range(6):
                    sleep(.02)
                    run._audio(bytes(FRAME*2), FRAME, None, False)
                result = results.get(timeout=2)
                if not isinstance(result, Utterance):
                    raise RuntimeError(result)
                latencies.append((result.t_final - result.t_release) * 1000)
                errors += text != result.text
                print(f"{i+1:2}  {dispatch[-1]:5.2f} ms press  {latencies[-1]:5.1f} ms final  "
                      f"{text!r} -> {result.text!r}", flush=True)
            for name, values in [("press", dispatch), ("final", latencies)]:
                print(f"{name} ms median / p95 / max", np.percentile(values, [50, 95, 100]))
            print(f"{len(partials)} partials, {errors} mismatches out of {len(latencies)}")
            return int(bool(errors) or np.percentile(dispatch, 95) >= 20 or np.percentile(latencies, 95) >= 500)
        finally:
            ear.stop()
            assert ear.wait(3)


if __name__ == "__main__":
    raise SystemExit(main())
