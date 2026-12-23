"""Run from baton with python -m voice."""
import argparse
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter


def wav(path, decoder, hints, verbose=False):
    import numpy as np
    import soundfile
    import soxr
    from .engine import FRAME, RATE, Stream

    data, rate = soundfile.read(path, dtype="float32", always_2d=True)
    samples = data.mean(axis=1)
    if rate != RATE:
        samples = soxr.resample(samples, rate, RATE)
    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2")
    start = perf_counter()
    stream = Stream(decoder, hints)
    last = ""
    for i in range(0, len(pcm), FRAME):
        text = stream.feed(pcm[i:i + FRAME].tobytes().ljust(FRAME * 2, b"\0"))
        if verbose and text and text != last:
            print(f"partial at {(i + FRAME) / RATE:.2f}s   {text}")
            last = text
    release = perf_counter()
    result = stream.finish() if stream.speech else ""
    end = perf_counter()
    return result, len(pcm) / RATE, (end - start) * 1000, (end - release) * 1000


COMMANDS = ["save", "cancel", "scroll down", "night light", "the second one",
            "skip that", "open the downloads folder", "move the third one to the top of the list",
            "please move the second file into the folder on the left and then stop",
            "open the downloads folder and select the second item in the list"]
HINTS = ["Save", "Cancel", "Scroll down", "Night light", "Downloads", "Skip that",
         "Open the", "Move the"]


def synth(folder):
    # Only fixed test strings go into this script. No file or microphone input.
    script = """
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $s.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::NotSet,
        [System.Speech.Synthesis.VoiceAge]::NotSet, 0, [cultureinfo]'en-US')
    $i = 0
    foreach ($text in @('""" + "','".join(COMMANDS) + """')) {
        $s.SetOutputToWaveFile([IO.Path]::Combine($PWD.Path,"$i.wav"))
        $s.Speak($text)
        $s.SetOutputToNull()
        $i++
    }
} finally { $s.Dispose() }
"""
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                   cwd=folder, check=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)


def files(args):
    from .engine import load
    from .match import best_match
    start = perf_counter()
    decoder = load()
    print(f"Zipformer CPU loaded and warmed in {(perf_counter()-start)*1000:.0f} ms")
    if args.wav:
        hints = [h.strip() for h in args.hints.split(",") if h.strip()]
        text, seconds, total, tail = wav(args.wav, decoder, hints, True)
        print(f"{seconds:.2f}s WAV, {total:.1f} ms total decode, {tail:.1f} ms flush")
        print(f"final   {text}" if text else "cancel   silence or unintelligible speech")
        if hints:
            print("match", best_match(text, hints))
        return int(not text)

    failures = 0
    with TemporaryDirectory(dir=Path(__file__).parent) as folder:
        synth(folder)
        for i, expected in enumerate(COMMANDS):
            text, seconds, total, tail = wav(Path(folder) / f"{i}.wav", decoder, HINTS)
            # The accurate model writes capitals and punctuation; compare the words.
            ok = " ".join("".join(c if c.isalnum() or c in "' " else " " for c in text.lower()).split()) == expected
            failures += not ok
            print(f"{'PASS' if ok else 'FAIL'}  {seconds:.2f}s {total:6.1f} ms decode "
                  f"{tail:5.1f} ms flush   {expected!r} -> {text!r}")
    print(f"{len(COMMANDS)-failures}/{len(COMMANDS)} exact transcripts")
    return int(bool(failures))


def live(key, hints):
    from . import Ear
    start = monotonic()

    def log(event, value=""):
        print(f"{monotonic()-start:7.3f}  {event:8s} {value}", flush=True)

    ear = Ear(hotkey=key, on_press=lambda: log("press"), on_tap=lambda: log("tap"),
              on_partial=lambda text: log("partial", text), on_cancel=lambda why: log("cancel", why),
              on_final=lambda u: log("final", f"{u.text}  held {u.t_release-u.t_press:.2f}s, "
                                     f"release to final {(u.t_final-u.t_release)*1000:.1f} ms"),
              get_hints=lambda: hints.split(","))
    try:
        ear.start()
        while not ear.ready:
            if ear.wait(0.05):
                return 1
        log("ready", f"Hold {key} to speak. Ctrl+C to exit.")
        while not ear.wait(0.25):
            pass
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        ear.stop()
        ear.wait(3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--wav", type=Path)
    mode.add_argument("--selftest", action="store_true")
    mode.add_argument("--waketest", nargs="?", const="", metavar="NAMES",
                      help="wake phrase tests on synthesized speech; NAMES (comma separated) picks scenes")
    mode.add_argument("--wakelive", type=float, nargs="?", const=30.0, metavar="SECONDS",
                      help="listen on the microphone; prints only wake events and timings")
    parser.add_argument("--slow-card", type=float, default=0.0, metavar="SECONDS",
                        help="with --waketest: every read on the graphics card takes this much longer")
    parser.add_argument("--hints", default="")
    parser.add_argument("--hotkey", default="right ctrl")
    args = parser.parse_args()
    try:
        if args.waketest is not None or args.wakelive:
            from . import waketest
            return waketest.run_tests(args.waketest, args.slow_card) if args.waketest is not None else waketest.run_live(args.wakelive)
        return files(args) if args.wav or args.selftest else live(args.hotkey, args.hints)
    except Exception as exc:
        print(f"voice: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
