"""Wake phrase tests: python -m voice --waketest (synthesized speech) or --wakelive (30 s, microphone).

--waketest "early,narration" runs only the parts with those words in their names, so a few can run beside each other
(the parts: the names in SCENES, "narration tight", "narration loose", "idle").
Synthesized clips are played in real time through Ear's own microphone callback (the same code
path a real microphone uses), with a faint noise floor. No keyboard hook is installed and no
window is touched. --wakelive prints only "wake fired" and timings, never words.

--slow-card 3 makes every read on the graphics card take 3 s longer, as a game or a render does. With
BATON_SPEECH_MODEL=processor in the environment there is no card at all.
"""
import json
import shutil
import subprocess
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from .engine import FRAME, RATE

PHRASE = "hey computer"
HINTS = ["Save", "Cancel", "Downloads", "Notepad", "File Explorer"]
V = ["Microsoft David Desktop", "Microsoft Zira Desktop", "Microsoft Mark", "Microsoft Zira"]

# A narration with no wake phrase, read as separate sentences so the gaps can be set.
NARRATION = [
    "Hey everyone, and welcome back to the channel.",
    "Today we are looking at how computers learned to predict the weather in late summer.",
    "Warm air rises, cools, and the water vapour condenses into tiny droplets.",
    "Computer models draw the same storm again and again with slightly different numbers.",
    "The computer in the library is older than most of the people who use it.",
    "The forecast for tomorrow is mostly sunny with a light breeze from the west.",
    "Hey, before we go on, remember to like and subscribe.",
    "Hey, my computer took all night to finish this one.",
    "Compute time is cheap now, but backups still matter.",
    "In the next part, we will open the old notebook and read the first page.",
    "Honestly, it was the best sandwich I have had all year.",
    "The train leaves at seven, so we should get going soon.",
    "Hey guys, quick update on the build before the stream ends.",
    "Turn left at the second light and park behind the library.",
    "Anyway, thank you so much for watching, and I will see you next time.",
    "A commuter train rolled past while the truck crossed the field.",
]

# (name, voice index, parts, expectation, expected request text)
# parts: strings are spoken, numbers are pauses in seconds.
SCENES = [
    ("wake: open notepad (David)", 0, ["Hey computer, open notepad."], "wake", "open notepad"),
    ("wake: open notepad (Zira)", 1, ["Hey computer, open notepad."], "wake", "open notepad"),
    ("wake: open notepad (Mark)", 2, ["Hey computer, open notepad."], "wake", "open notepad"),
    ("wake: use my computer to ...", 0,
     ["Hey computer use my computer to open the downloads folder."], "wake", "open the downloads folder"),
    ("wake: use my computer to ... (Zira)", 3,
     ["Hey computer, use my computer to open the downloads folder."], "wake", "open the downloads folder"),
    ("wake: phrase, 1.5 s pause, request", 1, ["Hey computer.", 1.5, "Open notepad."], "wake", "open notepad"),
    ("wake: Hey, 0.5 s pause, computer ...", 2, ["Hey", 0.5, "computer, scroll down."], "wake", "scroll down"),
    ("wake: question", 0, ["Hey computer, what time is it?"], "wake", "what time is it"),
    ("wake: use my computer, pause, request", 3,
     ["Hey computer, use my computer.", 1.5, "Scroll down."], "wake", "scroll down"),
    ("alone: phrase only", 1, ["Hey computer."], "alone", None),
    ("alone: use my computer only", 0, ["Hey computer, use my computer."], "alone", None),
    ("none: ordinary sentence", 0, ["Open the downloads folder and select the second item."], "none", None),
    ("none: ordinary question", 1, ["What time is the meeting tomorrow?"], "none", None),
    ("none: phrase mid-sentence", 0, ["I told my friend hey computer open notepad and he laughed."], "none", None),
    ("none: phrase after 0.3 s gap", 2,
     ["So that is the plan for today.", 0.3, "Hey computer, open notepad."], "none", None),
    ("none: Hey commuter", 0, ["Hey commuter, open the door."], "none", None),
    ("none: Hey Peter", 1, ["Hey Peter, are you coming?"], "none", None),
    ("none: Hey competitor", 3, ["Hey competitor, open the window."], "none", None),
    ("none: Hey guys", 2, ["Hey guys, welcome back to the channel."], "none", None),
    ("none: The computer", 0, ["The computer is making a noise."], "none", None),
    ("none: Hey, my computer", 3, ["Hey, my computer is slow again."], "none", None),
    ("none: Okay computer", 1, ["Okay computer, open notepad."], "none", None),
    ("none: Hi computer", 0, ["Hi computer, open notepad."], "none", None),
    ("early: a whole command ends at once", 0, ["Hey computer, minimize Chrome."], "wake", "minimize chrome"),
    ("open: a dangling and is waited for", 1,
     ["Hey computer, open notepad and", 1.1, "put it on my left monitor."], "wake", "open notepad and put it on my left monitor"),
    ("unsure: waits, and the AI gets a draft", 0, ["Hey computer, find me a good recipe for banana bread."], "wake",
     "find me a good recipe for banana bread"),
    ("follow-on: no phrase needed for 'and ...'", 0,
     ["Hey computer, open notepad.", 0.95, "And put it on my left monitor."], "follow", "and put it on my left monitor"),
    ("follow-on: other talk is ignored", 1,
     ["Hey computer, open notepad.", 0.95, "The dinner was really good by the way."], "wake", "open notepad"),
    ("floor: an answer needs no phrase", 2, ["The second one please."], "floor", "the second one please"),
    ("mic: a tap, then two requests with no phrase", 0,
     ["Open notepad.", 2.0, "Find me a good recipe for banana bread."], "mic", "find me a good recipe for banana bread"),
    ("mic: tapped off on the last word", 1, ["Find me a good recipe for banana bread."], "micoff", "find me a good recipe for banana bread"),
    ("supersede: key pressed mid wake", 0,
     ["Hey computer, open the downloads folder and select the second item in the list."], "supersede", None),
    ("key: hold-to-talk still works", 1, ["Open the downloads folder."], "key", "open the downloads folder"),
]


def synth(folder: Path, jobs):
    """jobs: list of (voice, text). Fixed test strings only; writes i.wav into folder."""
    (folder / "jobs.json").write_text(json.dumps([{"voice": v, "text": t} for v, t in jobs]))
    script = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$jobs = Get-Content jobs.json -Raw | ConvertFrom-Json
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$have = $s.GetInstalledVoices() | % { $_.VoiceInfo.Name }
try {
    $i = 0
    foreach ($j in $jobs) {
        if ($have -contains $j.voice) { $s.SelectVoice($j.voice) } else { $s.SelectVoice($have[0]) }
        $s.SetOutputToWaveFile([IO.Path]::Combine($PWD.Path, "$i.wav"))
        $s.Speak($j.text)
        $s.SetOutputToNull()
        $i++
    }
} finally { $s.Dispose() }
"""
    shell = shutil.which("pwsh") or "powershell.exe"   # pwsh sees the OneCore voices too
    subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script], cwd=folder, check=True,
                   timeout=300, creationflags=subprocess.CREATE_NO_WINDOW)


def _load(path):
    import soundfile
    import soxr
    data, rate = soundfile.read(path, dtype="float32", always_2d=True)
    x = data.mean(axis=1)
    if rate != RATE:
        x = soxr.resample(x, rate, RATE)
    loud = np.flatnonzero(np.abs(x) > 0.01 * np.abs(x).max())
    return x[loud[0]:loud[-1] + 1] if loud.size else x[:0]


class Feed:
    """A fake microphone: paced 20 ms frames into Ear's callback; faint noise between clips."""
    active = True
    latency = 0.020

    def __init__(self, noise_dbfs=-62.0, speed=1.0):
        self.cb = None
        self.pending = []
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.on_frame = None          # optional hook(frame_index_in_clip) for key simulation
        self.rng = np.random.default_rng(7)
        self.noise = 32768 * 10 ** (noise_dbfs / 20)
        self.speed = speed
        self.started = None

    def attach(self, callback):
        self.cb = callback
        threading.Thread(target=self._pump, daemon=True, name="test mic").start()
        return self

    def close(self):
        self.active = False

    def play(self, pcm: np.ndarray, on_frame=None) -> float:
        """Queue int16 samples; returns when playback starts (monotonic)."""
        with self.lock:
            self.pending = [pcm[i:i + FRAME] for i in range(0, len(pcm), FRAME)]
            self.on_frame = on_frame
            self.started = None
            self.done.clear()
        while self.started is None:
            time.sleep(0.005)
        return self.started

    def _pump(self):
        t0 = time.perf_counter()
        k = 0
        index = 0
        while self.active:
            k += 1
            time.sleep(max(0.0, t0 + k * FRAME / RATE / self.speed - time.perf_counter()))
            noise = self.rng.normal(0, self.noise, FRAME)
            hook = None
            with self.lock:
                if self.pending:
                    if self.started is None:
                        self.started, index = time.monotonic(), 0
                    frame = self.pending.pop(0)
                    hook, index = self.on_frame, index + 1
                    if not self.pending:
                        self.done.set()
                else:
                    frame = np.zeros(0)
            x = noise
            x[:len(frame)] += frame
            data = np.clip(x, -32768, 32767).astype("<i2").tobytes()
            if hook:
                hook(index)
            self.cb(data, FRAME, None, None)


def _norm(text):
    return " ".join("".join(c if c.isalnum() or c in "' " else " " for c in text.lower()).split())


def _ear(feed, record):
    from . import Ear
    ear = Ear(on_press=lambda: record("press"), on_tap=lambda: record("tap"),
              on_partial=lambda t: record("partial", t), on_final=lambda u: record("final", u),
              on_cancel=lambda r: record("cancel", r), get_hints=lambda: HINTS,
              wake_phrase=PHRASE, on_wake=lambda: record("wake"), judge=_judge(),
              on_draft=lambda t: record("draft", t), on_undraft=lambda: record("undraft"))
    return ear


def _judge():
    """Baton's own sense of when a sentence is finished, over the make-believe desktop."""
    try:
        from tests.sim import Desktop
    except ImportError:
        return None
    desk = Desktop()
    desk.__enter__()
    return desk.interp.judge


def _slow(engine, seconds):
    """A card that is busy with something else: the same readings, only late."""
    card = getattr(engine.FINAL, "card", engine.FINAL)
    for name in ("transcribe", "_run"):
        real = getattr(card, name)

        def late(*a, real=real, **k):
            if not getattr(card, "_late", False):       # transcribe calls _run: late once
                time.sleep(seconds)
            card._late = True
            try:
                return real(*a, **k)
            finally:
                card._late = False
        setattr(card, name, late)
    card.warm = lambda: False


def run_tests(only="", slow=0.0):
    from . import engine
    events, lock = [], threading.Lock()
    scenes = [s for s in SCENES if not only or any(o in s[0] for o in only.split(","))]
    quick = bool(only) and "idle" not in only           # what it costs while nobody speaks: with everything, or by name
    tales = [(f"narration {how} {v.split()[1]}", v, gap) for how, gap in (("tight", 0.3), ("loose", 1.0)) for v in V[:2]]
    tales = [t for t in tales if not only or any(o in t[0] for o in only.split(","))]

    def record(kind, value=None):
        with lock:
            events.append((time.monotonic(), kind, value))

    with TemporaryDirectory(dir=Path(__file__).parent) as tmp:
        folder = Path(tmp)
        jobs = []
        for _, voice, parts, _, _ in scenes:
            jobs += [(V[voice], p) for p in parts if isinstance(p, str)]
        jobs += [(v, s) for _, v, _ in tales for s in NARRATION]
        print(f"synthesizing {len(jobs)} clips ...", flush=True)
        synth(folder, jobs)
        clips = [_load(folder / f"{i}.wav") for i in range(len(jobs))]
    level = 0.1                                       # -20 dBFS peaks, like a webcam's microphone
    clips = [c * (level / max(1e-6, np.abs(c).max())) for c in clips]

    from . import Ear
    hookless = patch("voice.ear.Hook.run", lambda self, stop, ready: (ready.set(), stop.wait()))
    base = Feed()
    plain = Ear(on_cancel=lambda r: record("cancel", r))
    with patch("voice.ear._microphone", side_effect=base.attach), hookless:
        plain.start()
        while not plain.ready:
            if plain.wait(0.05):
                raise RuntimeError(f"Ear failed to start: {events}")
        time.sleep(1.0)
        cpu0, wall0 = time.process_time(), time.perf_counter()
        time.sleep(2 if quick else 20)
        base_cpu = (time.process_time() - cpu0) / (time.perf_counter() - wall0) * 100
        plain.stop()
        plain.wait(3)
    print(f"idle, wake off (noise floor only): {base_cpu:.2f}% of one core", flush=True)

    feed = Feed()
    ear = _ear(feed, record)
    with (patch("voice.ear._microphone", side_effect=feed.attach),
          patch("voice.ear.Hook.run", lambda self, stop, ready: (ready.set(), stop.wait()))):
        t = time.perf_counter()
        ear.start()
        while not ear.ready:
            if ear.wait(0.05):
                raise RuntimeError(f"Ear failed to start: {events}")
        listens = engine.QUICK or engine.FINAL
        print(f"models loaded in {time.perf_counter() - t:.1f} s; {listens.name} on the {listens.where} listens for the phrase, "
              f"{engine.FINAL.name} on the {engine.FINAL.where} reads the requests" + (f", {slow:.1f} s late" if slow else ""))
        if slow:
            _slow(engine, slow)
        run = ear._run
        time.sleep(1.0)

        # Idle CPU: 30 s of noise floor only, wake on.
        cpu0, wall0, stats0 = time.process_time(), time.perf_counter(), ear.wake_stats
        time.sleep(2 if quick else 30)
        idle_cpu = (time.process_time() - cpu0) / (time.perf_counter() - wall0) * 100
        idle_checks = ear.wake_stats["checks"] - stats0["checks"]

        rows, fails, j = [], 0, 0
        for name, voice, parts, expect, want in scenes:
            pieces, onset_s = [np.zeros(int(0.8 * RATE))], 0.8
            for p in parts:
                if isinstance(p, str):
                    pieces.append(clips[j])
                    j += 1
                else:
                    pieces.append(np.zeros(int(p * RATE)))
            speech_end = sum(len(p) for p in pieces) / RATE
            pieces.append(np.zeros(int(0.2 * RATE)))
            pcm = (np.concatenate(pieces) * 32767).astype(np.float32)
            press = {}
            hook = None
            if expect == "key":
                n = len(pcm) // FRAME

                def hook(i, n=n, press=press):
                    if i == 1:
                        run._edge(True, time.monotonic())
                    elif i == n - 3:
                        run._edge(False, time.monotonic())
            elif expect == "supersede":
                def hook(i, press=press):
                    # press 0.5 s after the wake bubble lit, release 1.5 s later
                    if "at" not in press and any(k == "wake" for _, k, _ in events[mark:]):
                        press["at"] = i + 25
                    if press.get("at") == i:
                        run._edge(True, time.monotonic())
                    elif press.get("at") and i == press["at"] + 75:
                        run._edge(False, time.monotonic())
            with lock:
                mark = len(events)
            s0 = dict(ear.wake_stats)
            if expect == "floor":
                ear.floor(9.0)
            if expect in ("mic", "micoff"):
                ear.mic(True)
            t0 = feed.play(pcm, hook)
            feed.done.wait()
            if expect == "micoff":
                ear.mic(False)
            time.sleep(7.0 if expect == "alone" else 3.0)
            ear.mic(False)
            with lock:
                got = events[mark:]
            s1 = ear.wake_stats
            calls = s1["checks"] - s0["checks"] + (s1["finals"] - s0["finals"]) + (s1["unconfirmed"] - s0["unconfirmed"])
            kinds = [k for _, k, _ in got]
            finals = [v for _, k, v in got if k == "final"]
            cancels = [v for _, k, v in got if k == "cancel"]
            wake_t = next((tt for tt, k, _ in got if k == "wake"), None)
            final_t = next((tt for tt, k, _ in got if k == "final"), None)
            detail = ""
            if expect == "wake":
                ok = (kinds.count("wake") == 1 and len(finals) == 1 and finals[0].source == "wake"
                      and _norm(finals[0].text) == want and not cancels)
                detail = repr(finals[0].text) if finals else f"cancels={cancels}"
            elif expect == "alone":
                ok = kinds.count("wake") == 1 and not finals and cancels == ["Nothing after the wake phrase"]
                detail = f"cancel {(next(tt for tt, k, _ in got if k == 'cancel') - t0 - speech_end):.1f} s after speech" if cancels else str(kinds)
            elif expect == "follow":
                ok = len(finals) == 2 and _norm(finals[1].text) == want and not cancels
                detail = str([v.text for v in finals])
            elif expect == "floor":
                ok = kinds.count("wake") == 1 and len(finals) == 1 and _norm(finals[0].text) == want
                detail = repr(finals[0].text) if finals else str(kinds)
            elif expect in ("mic", "micoff"):
                ok = len(finals) == (2 if expect == "mic" else 1) and _norm(finals[-1].text) == want and not cancels
                detail = str([v.text for v in finals])
            elif expect == "none":
                ok = not got
                detail = str(kinds) if got else "nothing fired"
            elif expect == "supersede":
                ok = (kinds.count("wake") == 1 and "press" in kinds
                      and not any(v.source == "wake" for v in finals)
                      and len(finals) == 1 and finals[0].source == "key")
                detail = f"after press: {[k for k in kinds[kinds.index('press'):] if k != 'partial']}" if "press" in kinds else str(kinds)
            else:  # key
                ok = (kinds.count("wake") == 0 and len(finals) == 1 and finals[0].source == "key"
                      and _norm(finals[0].text) == want)
                detail = repr(finals[0].text) if finals else str(kinds)
            fails += not ok
            w = f"{wake_t - t0 - onset_s:4.2f}s" if wake_t else "  -  "
            f = f"{(final_t - t0 - speech_end) * 1000:5.0f}ms" if final_t else "   -   "
            if finals:
                detail += f"  (words {1000 * (finals[0].t_final - finals[0].t_release):.0f} ms after end decision)"
            if "draft" in kinds:
                first = next(tt for tt, k, _ in got if k == "draft")
                detail += f"  [draft +{(first - t0 - speech_end) * 1000:.0f} ms{', taken back' if 'undraft' in kinds else ''}]"
            line = f"{'PASS' if ok else 'FAIL'}  {name:38s} reads {calls}  wake@{w}  final+{f}  {detail}"
            print(line, flush=True)
            rows.append(line)

        # Long continuous speech with no wake phrase: count the checks per minute.
        for label, _, gap in tales:
            pieces = [np.zeros(int(0.8 * RATE))]
            for c in clips[j:j + len(NARRATION)]:
                pieces += [c, np.zeros(int(gap * RATE))]
            j += len(NARRATION)
            pcm = (np.concatenate(pieces) * 32767).astype(np.float32)
            with lock:
                mark = len(events)
            s0, g0 = dict(ear.wake_stats), time.process_time()
            t0 = feed.play(pcm)
            feed.done.wait()
            wall = time.monotonic() - t0
            time.sleep(2.0)
            s1 = ear.wake_stats
            with lock:
                got = [k for _, k, _ in events[mark:]]
            minutes = len(pcm) / RATE / 60
            checks = s1["checks"] - s0["checks"]
            avg = (s1["check_ms"] - s0["check_ms"]) / max(1, checks)
            ok = not got
            fails += not ok
            line = (f"{'PASS' if ok else 'FAIL'}  {label}, {gap} s gaps: {len(pcm)/RATE:.0f} s, {checks} checks on the {listens.where} = "
                    f"{checks/minutes:.1f}/min, {avg:.0f} ms each ({checks*avg/1000/(len(pcm)/RATE)*100:.1f}% of the time), "
                    f"process CPU {(time.process_time()-g0)/wall*100:.1f}% of one core, events {got or 'none'}")
            print(line, flush=True)

        print(f"idle (noise floor only, wake on): {idle_cpu:.2f}% of one core, {idle_checks} checks in 30 s")
        if hasattr(engine.FINAL, "stats"):
            print("requests read by:", engine.FINAL.stats)
        print("totals:", {k: (round(v) if isinstance(v, float) else v) for k, v in ear.wake_stats.items()})
        ear.stop()
        ear.wait(3)
    print(f"{fails} failure(s)")
    return int(bool(fails))


def run_live(seconds=30.0):
    """Real microphone, no keyboard hook. Prints only events and timings, never words."""
    from . import Ear
    start = time.monotonic()

    def say(event, extra=""):
        print(f"{time.monotonic() - start:7.2f}  {event} {extra}", flush=True)

    ear = Ear(on_partial=lambda t: None,
              on_final=lambda u: say("final", f"({u.source}, {len(u.text.split())} words, "
                                              f"{(u.t_final - u.t_release) * 1000:.0f} ms after end)"),
              on_cancel=lambda r: say("cancel", "(nothing after phrase)" if r.startswith("Nothing") else "(other)"),
              wake_phrase=PHRASE, on_wake=lambda: say("wake fired"))
    with patch("voice.ear.Hook.run", lambda self, stop, ready: (ready.set(), stop.wait())):
        ear.start()
        while not ear.ready:
            if ear.wait(0.05):
                print("ear failed to start")
                return 1
        say("listening", f"for {seconds:.0f} s")
        cpu0, wall0 = time.process_time(), time.perf_counter()
        time.sleep(seconds)
        cpu = (time.process_time() - cpu0) / (time.perf_counter() - wall0) * 100
        st = ear.wake_stats
        say("done", f"process CPU {cpu:.2f}% of one core; speech onsets {st['onsets']}, "
                    f"checks {st['checks']} ({st['check_ms'] / max(1, st['checks']):.0f} ms avg), "
                    f"heard {st['heard']}")
        ear.stop()
        ear.wait(3)
    return 0
