"""No microphone or injected keys. Run from baton with python -m unittest voice.test_voice."""
import threading
import time
import unittest
from dataclasses import replace
from queue import Queue
from unittest.mock import Mock, patch

import numpy as np

from . import Ear, Utterance, best_match
from . import engine, quick
from .hotkey import Hook, _Key, key_code
from .reading import Reading


class Resolver(unittest.TestCase):
    def test_short_phrases(self):
        labels = ["Save", "Night light", "Cancel", "Downloads"]
        for text, index in [("SAFE!", 0), ("night lite", 1), ("the second one", 1),
                            ("number two", 1), ("2", 1), ("4th", 3), ("download", 3)]:
            match, score = best_match(text, labels)
            self.assertEqual(match, index)
            self.assertTrue(.84 <= score <= 1)
        for text in ("no", "do not save", "number eighteen", "0", "", "cat"):
            self.assertIsNone(best_match(text, labels))
        self.assertIsNone(best_match("open", ["Open", "Open"]))
        self.assertIsNone(best_match("file 11", ["File 12"]))
        self.assertIsNone(best_match("night lite", ["Night Light", "Knight Light"]))

    def test_hotwords(self):
        self.assertEqual(engine.hotwords(["a/b:40\n", "Save", "save", "🚲"]), "A B/SAVE")

    def test_hook(self):
        events = []
        hook = Hook(key_code("right ctrl"), lambda down, stamp: events.append(down))
        for vk, flags, expected in [(0xA2, 0, False), (0xA3, 16, False), (0xA3, 128, False),
                                    (0xA3, 0, True), (0xA3, 0, True), (0xA3, 128, True)]:
            self.assertEqual(hook._consume(_Key(vk=vk, flags=flags)), expected)
        self.assertEqual(events, [True, False])

    def test_missing_mic(self):
        error = Mock()
        with patch.object(engine, "load"), patch("voice.ear._microphone", side_effect=OSError("mic busy")):
            ear = Ear(on_cancel=error)
            ear.start()
            self.assertTrue(ear.wait(2))
            self.assertFalse(ear.ready)
            self.assertIn("mic busy", error.call_args.args[0])

    def test_failed_start(self):
        error = Mock()
        with patch.object(engine, "load", side_effect=RuntimeError("bad model")):
            ear = Ear(on_cancel=error)
            ear.start()
            self.assertTrue(ear.wait(2))
            self.assertFalse(ear.ready)
            self.assertIn("bad model", error.call_args.args[0])


class SlowReader:
    """Stands in for the accurate model: takes 0.25 s, and says how many frames it was given."""
    where, name = "graphics card", "fake"

    def __init__(self):
        self.reads = []

    def transcribe(self, pcm, hints):
        time.sleep(.25)
        self.reads.append(len(pcm) // 640)
        return f"heard {len(pcm) // 640}"


class ReadAhead(unittest.TestCase):
    """The accurate reading starts at the pause before the key comes up."""

    def setUp(self):
        self.events, self.drafts = Queue(), []
        self.reader = SlowReader()
        decoder = engine.load()
        loud = Mock(is_speech=lambda pcm, rate: max(pcm) > 0)
        self.enterContext(patch.object(engine, "FINAL", self.reader))
        self.enterContext(patch.object(engine, "load", return_value=decoder))
        self.enterContext(patch.object(engine.webrtcvad, "Vad", return_value=loud))
        self.enterContext(patch("voice.ear.Hook.run", lambda hook, stop, ready: (ready.set(), stop.wait())))
        self.enterContext(patch("voice.ear._microphone", return_value=Mock(active=True, latency=.17)))
        self.verdict = "unsure"
        self.ear = Ear(on_final=self.events.put, on_cancel=self.events.put, judge=lambda t: self.verdict,
                       on_draft=lambda t: self.drafts.append(t), on_undraft=lambda: self.drafts.append(None))
        self.ear.start()
        self.run_state = self.ear._run
        self.assertTrue(self.run_state.installed.wait(2))
        self.addCleanup(lambda: (self.ear.stop(), self.ear.wait(2)))

    def play(self, *parts):
        """(seconds, loud) pairs, in real time, with the key held; then lets go and keeps the mic running."""
        self.run_state._edge(True, time.monotonic())
        t = time.monotonic()
        for seconds, loud in parts:
            for _ in range(round(seconds / .02)):
                self.run_state._audio((b"\x00\x10" if loud else bytes(2)) * 320, 320, None, False)
                t += .02
                time.sleep(max(0, t - time.monotonic()))
        released = time.monotonic()
        self.run_state._edge(False, released)
        while self.events.empty() and time.monotonic() - released < 3:
            self.run_state._audio(bytes(640), 320, None, False)
            time.sleep(.02)
        return self.events.get(timeout=1), time.monotonic() - released

    def test_words_are_ready_when_the_key_comes_up(self):
        u, took = self.play((.6, True), (.55, False))
        self.assertEqual(len(self.reader.reads), 1)
        self.assertLess(took, .12)
        self.assertEqual(self.drafts, [u.text])         # and the model had already begun

    def test_letting_go_straight_away(self):
        u, took = self.play((.6, True), (.04, False))
        self.assertGreater(took, .25)
        self.assertEqual(len(self.drafts), 0)

    def test_carrying_on_after_a_pause(self):
        u, _ = self.play((.5, True), (.6, False), (.5, True), (.04, False))
        self.assertEqual(len(self.reader.reads), 2)
        self.assertGreater(self.reader.reads[-1], 80)   # the whole clip was read, not the first half
        self.assertEqual(u.text, f"heard {self.reader.reads[-1]}")
        self.assertEqual([d is None for d in self.drafts], [False, True])

    def test_a_command_is_not_drafted(self):
        self.verdict = "done"
        self.play((.5, True), (.6, False))
        self.assertEqual(self.drafts, [])


def buzz(seconds, pitch=120, level=.2):
    """Something a voice detector takes for a vowel: a pulse train through two resonances."""
    n = np.arange(int(seconds * 16000))
    x = sum(np.sin(2 * np.pi * pitch * k * n / 16000) / k * (1 + 4 * np.exp(-((pitch * k - 600) / 150) ** 2) + 3 * np.exp(-((pitch * k - 1300) / 200) ** 2)) for k in range(1, 30))
    return x / np.abs(x).max() * level * (.6 + .4 * np.sin(2 * np.pi * 4 * n / 16000))


class Shine(unittest.TestCase):
    """The numbers the icon moves with."""

    def levels(self, *parts):
        from voice.glow import Glow
        x = np.concatenate(parts) + np.random.default_rng(1).normal(0, .0006, sum(map(len, parts)))
        pcm, g = (np.clip(x, -1, 1) * 32767).astype("<i2"), Glow(None)
        return np.array([g.read(pcm[i:i + 320].tobytes()) for i in range(0, len(pcm) - 319, 320)])

    def test_a_voice_moves_it_and_a_quiet_room_does_not(self):
        a = self.levels(np.zeros(16000), buzz(1), np.zeros(16000))
        self.assertEqual((a.shape[1], a[:48].max(), a[-30:].max()), (13, 0, 0))
        self.assertGreater(a[55:95, 0].mean(), 50)
        self.assertGreater(a[55:95, 1:9].mean(), a[55:95, 12].mean() + 20)      # a vowel is not a hiss
        self.assertTrue(((a >= 0) & (a <= 100)).all())

    def test_a_soft_voice_fills_it_too(self):
        soft, loud = (self.levels(np.zeros(16000), buzz(2, level=lv))[100:, 0].mean() for lv in (.02, .4))
        self.assertGreater(soft, .45 * loud)             # a twentieth of the sound, half of the picture

    def test_typing_hardly_shows(self):
        rng, x = np.random.default_rng(2), np.zeros(64000)
        for at in range(8000, 60000, 2300):
            x[at:at + 260] += rng.normal(0, .15, 260) * np.exp(-np.arange(260) / 50)
        self.assertLess(self.levels(x)[:, 0].mean(), 10)

    def test_thread_says_when_it_is_over_and_then_nothing(self):
        from voice.glow import Glow
        told = []
        g = Glow(told.append)
        t = threading.Thread(target=g.run)
        t.start()
        for pcm in np.split((buzz(.4) * 32767).astype("<i2"), 20):
            g.put(pcm.tobytes())
            time.sleep(.003)
        g.hush()
        g.hush()
        time.sleep(.05)
        g.close()
        t.join(1)
        self.assertFalse(t.is_alive())
        self.assertGreater(len(told), 5)
        self.assertEqual([any(x) for x in told[-2:]], [True, False])


class Switch(unittest.TestCase):
    """The talk key as a switch: tap on, tap off, or hold like a walkie-talkie."""

    def setUp(self):
        self.finals, self.mic, self.cancels, self.shine = [], [], [], []
        decoder = engine.load()
        loud = Mock(is_speech=lambda pcm, rate: max(pcm) > 0)
        self.enterContext(patch.object(engine, "FINAL", SlowReader()))
        self.enterContext(patch.object(engine, "load", return_value=decoder))
        self.enterContext(patch.object(engine.webrtcvad, "Vad", return_value=loud))
        self.enterContext(patch("voice.ear.Hook.run", lambda hook, stop, ready: (ready.set(), stop.wait())))
        self.enterContext(patch("voice.ear._microphone", return_value=Mock(active=True, latency=.02)))
        self.verdict = "unsure"
        self.ear = Ear(on_final=lambda u: self.finals.append((time.monotonic(), u.text)), on_cancel=self.cancels.append,
                       judge=lambda t: self.verdict, toggle=True, on_mic=self.mic.append,
                       on_level=lambda v: self.shine.append(v[0]))
        self.ear.start()
        self.run_state = self.ear._run
        self.assertTrue(self.run_state.installed.wait(2))
        self.addCleanup(lambda: (self.ear.stop(), self.ear.wait(2)))

    def key(self, down):
        self.run_state._edge(down, time.monotonic())

    def test_the_icon_moves_only_for_what_is_meant_for_it(self):
        self.hear((.8, False), (.6, True), (.8, False))
        self.assertEqual(self.shine, [])                 # talk in the room, the mic is off
        self.tap()
        self.hear((.3, False), (.6, True), (.5, False))
        self.assertGreater(max(self.shine), 40)
        self.assertEqual(self.shine[-1], 0)
        self.tap()
        self.hear((.4, False))
        n = len(self.shine)
        self.hear((.6, True), (.3, False))
        self.assertEqual(len(self.shine), n)

    def tap(self, held=.1):
        self.key(True)
        self.hear((held, False))
        self.key(False)

    def hear(self, *parts):
        t = time.monotonic()
        for seconds, loud in parts:
            for _ in range(round(seconds / .02)):
                self.run_state._audio((b"\x00\x10" if loud else bytes(2)) * 320, 320, None, False)
                t += .02
                time.sleep(max(0, t - time.monotonic()))

    def test_stays_on_until_tapped_again(self):
        self.hear((.8, False), (.6, True), (.8, False))
        self.assertEqual((self.mic, self.finals), ([], []))             # off: not listening
        self.tap()
        self.hear((.3, False), (.6, True), (1.7, False), (.6, True), (1.7, False))
        self.assertEqual((self.mic, len(self.finals)), ([True], 2))     # two requests, one tap
        self.tap()
        self.hear((.8, False), (.6, True), (1.7, False))
        self.assertEqual((self.mic, len(self.finals)), ([True, False], 2))

    def test_switching_off_keeps_what_was_just_said(self):
        self.tap()
        self.hear((.3, False), (.8, True))
        self.key(True)
        t = time.monotonic()
        self.hear((.1, False))
        self.key(False)
        self.hear((.7, False))
        self.assertEqual((self.mic, len(self.finals)), ([True, False], 1))
        self.assertLess(self.finals[0][0] - t, .65)                     # and does not wait for the usual quiet

    def test_a_slow_press_is_still_a_tap(self):
        self.tap(1.0)
        self.hear((.3, False), (.6, True), (1.7, False))
        self.assertEqual((self.mic, len(self.finals)), ([True], 1))

    def test_held_down_to_talk(self):
        self.key(True)
        self.hear((.2, False), (.6, True), (1.6, False), (.6, True))    # a long think in the middle doesn't end it
        self.assertEqual(self.finals, [])
        self.key(False)
        self.hear((.8, False))
        self.assertEqual((self.mic, len(self.finals)), ([True, False], 1))

    def test_a_whole_command_ends_at_once(self):
        self.verdict = "done"
        self.tap()
        self.hear((.3, False), (.6, True), (.75, False))
        self.assertEqual(len(self.finals), 1)

    def test_from_a_program(self):
        self.ear.mic(True)
        self.ear.mic(True)
        self.hear((.3, False), (.6, True), (1.7, False))
        self.ear.mic(False)
        self.hear((.3, False))
        self.assertEqual((self.mic, len(self.finals)), ([True, False], 1))


class Card:
    """Stands in for the large model on the graphics card. `takes` is how long a read lasts."""
    name, where = "large", "graphics card"

    def __init__(self, takes=0.0, error=None):
        self.takes, self.error, self.reads, self.free = takes, error, 0, threading.Event()

    def transcribe(self, pcm, hints):
        self.reads += 1
        self.free.wait(self.takes)
        if self.error:
            raise self.error
        return Reading("the large one", -.1)

    def warm(self):
        self.free.wait(self.takes)
        return True


class Helper:
    """Stands in for the quick model on the processor."""
    name, where, ahead = "quick", "processor", True

    def __init__(self, sure=-.1, clear=True, text="the quick one"):
        self.sure, self.clear, self.text, self.reads = sure, clear, text, 0

    def transcribe(self, pcm, hints):
        self.reads += 1
        time.sleep(.02)
        return Reading(self.text if self.clear else "", self.sure, clear=self.clear)


class BusyCard(unittest.TestCase):
    """Whole requests while a game, a render or another model has the graphics card."""
    CLIP = bytes(32000)                                 # one second

    def setUp(self):
        for name, value in (("HEAD", .1), ("PER_SECOND", 0), ("NOTHING", .25), ("ENOUGH", .5), ("LAST", .8)):
            self.enterContext(patch.object(quick, name, value))

    def ask(self, pair):
        t = time.monotonic()
        text = pair.transcribe(self.CLIP, [])
        return text, time.monotonic() - t

    def test_a_free_card_does_it_alone(self):
        helper = Helper()
        text, took = self.ask(quick.Pair(Card(.03), helper))
        self.assertEqual((text, helper.reads), ("the large one", 0))
        self.assertLess(took, .1)

    def test_a_slow_card_is_not_waited_for(self):
        pair = quick.Pair(Card(5), Helper())
        with self.assertLogs("baton.voice", "INFO"):
            text, took = self.ask(pair)
            self.assertEqual(text, "the quick one")
            self.assertLess(took, .3)
            text, took = self.ask(pair)                 # known to be slow: no head start for the card this time
        self.assertEqual(text, "the quick one")
        self.assertLess(took, .08)
        pair.card.free.set()

    def test_an_unsure_reading_waits_a_little_for_the_better_one(self):
        self.assertEqual(self.ask(quick.Pair(Card(.3), Helper(-.5)))[0], "the large one")
        text, took = self.ask(quick.Pair(Card(5), Helper(-.5)))
        self.assertEqual(text, "the quick one")         # but not for ever
        self.assertTrue(.45 < took < .7, took)

    def test_a_card_known_to_need_longer_is_not_waited_for_at_all(self):
        pair = quick.Pair(Card(.7), Helper(-.5))
        self.assertGreater(self.ask(pair)[1], .45)      # the first time nobody knows
        time.sleep(.3)
        text, took = self.ask(pair)
        self.assertEqual(text, "the quick one")
        self.assertLess(took, .1)

    def test_nonsense_is_never_passed_on_as_words(self):
        text, took = self.ask(quick.Pair(Card(5), Helper(-2, clear=False)))
        self.assertEqual((text, text.clear), ("", False))
        self.assertTrue(.75 < took < 1.1, took)
        self.assertEqual(self.ask(quick.Pair(Card(.65), Helper(-2, clear=False)))[0], "the large one")

    def test_stop_is_never_kept_waiting(self):
        text, took = self.ask(quick.Pair(Card(5), Helper(-.5, text="Stop.")))
        self.assertEqual(text, "Stop.")
        self.assertLess(took, .2)

    def test_no_words_at_all_is_checked_with_the_card_but_not_for_long(self):
        self.assertEqual(self.ask(quick.Pair(Card(.18), Helper(0, text="")))[0], "the large one")
        text, took = self.ask(quick.Pair(Card(5), Helper(0, text="")))
        self.assertEqual((text, text.clear), ("", True))
        self.assertLess(took, .4)

    def test_what_the_quick_model_makes_of_itself(self):
        def heard(text, raw):
            q = quick.Quick.__new__(quick.Quick)
            q.model = Mock()
            q.model.create_stream.return_value.result = Mock(text=text, ys_log_probs=[raw, raw])
            r = q.transcribe(self.CLIP)
            return str(r), r.clear, r.sure > quick.SURE
        self.assertEqual(heard("No.", -.3), ("No.", True, True))            # a word by itself scores low and is right
        self.assertEqual(heard("Undo.", -.5), ("Undo.", True, False))
        self.assertEqual(heard("Boom.", -.7), ("", False, False))           # a chair
        self.assertEqual(heard("Mm-hmm.", -.1)[:2], ("", True))             # a hum is not a word
        self.assertEqual(heard("Open the downloads folder.", -.05), ("Open the downloads folder.", True, True))
        self.assertEqual(heard("Finely, I could recipe for bread.", -.17), ("Finely, I could recipe for bread.", True, False))
        self.assertEqual(heard("Place of inquiet and so on.", -.36), ("", False, False))

    def test_a_card_that_fails_costs_nothing(self):
        pair = quick.Pair(Card(0, RuntimeError("out of memory")), Helper())
        with self.assertLogs("baton.voice", "WARNING") as logs:
            for _ in range(3):
                text, took = self.ask(pair)
                self.assertEqual(text, "the quick one")
                self.assertLess(took, .1)
        self.assertEqual(len(logs.output), 1)           # said once, not three times
        self.assertIn("out of memory", logs.output[0])

    def test_a_hanging_card_gets_no_queue(self):
        pair = quick.Pair(Card(60), Helper())
        for _ in range(4):
            self.assertEqual(self.ask(pair)[0], "the quick one")
        self.assertEqual(pair.card.reads, 1)
        pair.card.takes = 0
        pair.card.free.set()                            # it comes back: the old requests are skipped
        time.sleep(.05)
        self.assertEqual(pair.card.reads, 1)
        with self.assertLogs("baton.voice", "INFO") as logs:
            self.ask(pair)
            time.sleep(.05)
            self.assertEqual(self.ask(pair)[0], "the large one")
        self.assertIn("quick again", " ".join(logs.output))

    def test_warming_up_shows_a_busy_card_in_time(self):
        pair = quick.Pair(Card(.2), Helper())
        pair.warm()                                     # while the key is held
        text, took = self.ask(pair)
        self.assertEqual(text, "the quick one")
        self.assertLess(took, .08)
        pair = quick.Pair(Card(60), Helper())
        threading.Thread(target=pair.warm, daemon=True).start()     # and one that never comes back
        time.sleep(.15)
        self.assertLess(self.ask(pair)[1], .08)


class Models(unittest.TestCase):
    """Which models end up doing what. None of them is really loaded here."""

    def load(self, name, card=True, processor=True):
        def large(size, card_=None, **k):
            asked.append(k.get("card", card_))
            if not card and k.get("card", card_) is not False and k.get("card", card_) is not None:
                raise RuntimeError("no CUDA")
            m = Card()
            m.where = "graphics card" if card and k.get("card", card_) is not False else "processor"
            return m
        asked = []
        helper = Helper()
        with patch.object(engine, "FINAL", None), patch.object(engine, "QUICK", None), \
                patch.object(engine, "Final", large), patch.object(engine, "go_first"), \
                patch.object(engine, "Quick", Mock(return_value=helper, side_effect=None if processor else RuntimeError("Missing encoder. Run python -m voice.weights"))), \
                self.assertLogs("baton.voice", "INFO") as logs:
            engine.log.info("-")
            engine._accurate(name)
            return engine.FINAL, engine.QUICK, asked, " ".join(logs.output)

    def test_with_a_card(self):
        final, small, asked, _ = self.load("large-v3-turbo")
        self.assertIsInstance(final, quick.Pair)
        self.assertIs(final.quick, small)

    def test_without_one(self):
        final, small, asked, said = self.load("large-v3-turbo", card=False)
        self.assertIs(final, small)                     # and the large one is not run on the processor
        self.assertEqual(asked, [True])
        self.assertIn("for everything", said)

    def test_told_to_leave_the_card_alone(self):
        final, small, asked, _ = self.load("processor")
        self.assertIs(final, small)
        self.assertEqual(asked, [])

    def test_not_installed_yet(self):
        final, small, asked, said = self.load("large-v3-turbo", processor=False)
        self.assertEqual((final.name, small), ("large", None))      # as before 0.5
        self.assertIn("python -m voice.weights", said)

    def test_off(self):
        self.assertEqual(self.load("off")[:3], (None, None, []))

    def test_nothing_is_fetched_by_itself(self):
        from pathlib import Path
        from . import weights
        nowhere = replace(weights.QUICK_KIT, root=Path("no such folder"))
        with patch("urllib.request.urlopen", side_effect=AssertionError("went online")), \
                self.assertRaisesRegex(RuntimeError, "python -m voice.weights"):
            weights.check(nowhere)

    def test_windows_checks_who_the_models_come_from(self):
        """A new PC lacks the issuer in the list Python reads; only Windows' own check fetches it. Without this the install stopped there."""
        import truststore
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from . import weights
        with TemporaryDirectory() as t, patch("urllib.request.urlopen", side_effect=OSError("enough")) as get:
            with self.assertRaises(OSError):
                weights.install(replace(weights.QUICK_KIT, root=Path(t) / "model"))
        self.assertIsInstance(get.call_args.kwargs["context"], truststore.SSLContext)


class Listener:
    """Stands in for the quick model at the wake check: what it hears when it leans, and when it doesn't."""
    name, where = "quick", "processor"

    def __init__(self, leaning, plain=None, takes=0.0):
        self.leaning, self.plain, self.takes, self.asked = leaning, plain or leaning, takes, []

    def read(self, audio, lean=()):
        time.sleep(self.takes)
        self.asked.append(bool(lean))
        return Reading(self.leaning if lean else self.plain, -.1)


class Calling(unittest.TestCase):
    """The wake phrase, frame by frame, with made-up models."""

    def say(self, listener, whole="Hey computer, open notepad.", before=None):
        """Someone says something for 1.6 s; `whole` is what the accurate model makes of all of it."""
        from . import wake
        loud = Mock(is_speech=lambda pcm, rate: max(pcm) > 0)
        events, self.large = [], Mock(name="large", where="graphics card")
        self.large.transcribe.side_effect = lambda pcm, hints: Reading(whole, -.1)
        self.large._run.side_effect = AssertionError("the wake check went to the graphics card")
        with patch.object(engine, "QUICK", listener), patch.object(engine, "FINAL", self.large), \
                patch.object(wake.webrtcvad, "Vad", return_value=loud):
            w = wake.Wake("hey computer", lambda gen, name, *a: events.append((name, *a)), lambda: ["Save"])
            if before:
                before(w)
            for seconds, on in ((.8, False), (1.6, True), (1.2, False)):
                for _ in range(round(seconds / .02)):
                    w._frame(0.0, (b"\x00\x10" if on else bytes(2)) * 320)
        self.stats = w.stats
        return [e[1].text if e[0] == "on_final" else e[0] for e in events]

    def test_heard_without_the_card(self):
        self.assertEqual(self.say(Listener("Hey computer, open")), ["on_wake", "Open notepad"])
        self.assertEqual(self.large.transcribe.call_count, 1)       # the request itself, not the check

    def test_noise_bends_the_call_but_not_this(self):
        for plain in ("Take pewter open note", "Okay cuter, open note", "Okay computer, open note"):     # leaning never makes a hit of a real "Okay computer"
            ear = Listener("Hey computer open note", plain)
            self.assertEqual(self.say(ear), ["on_wake", "Open notepad"], plain)
            self.assertEqual(ear.asked, [True, False])

    def test_someone_else_is_called(self):
        for plain in ("Hey commuter, open the", "Hi computer, open note", "Hey competitor, open", "Hey, commuting again", "Hey composers stop", "High company open", "Hey commuters.", "Hey, my computer is"):
            self.assertEqual(self.say(Listener("Hey computer, open the", plain)), [], plain)
            self.assertEqual(self.large.transcribe.call_count, 0)

    def test_called_again_right_after_a_request(self):
        def just_done(w):                               # a whole command ended early: "and ..." needs no phrase now
            w.floor_until, w.floor_kind = time.monotonic() + 60, "joined"
        ear = Listener("Hey computer, open")
        self.assertEqual(self.say(ear, before=just_done), ["on_wake", "Open notepad"])
        self.assertEqual(self.say(ear, "Hey computer.", just_done), ["on_wake"])       # and now it waits for the request
        self.assertEqual(self.say(ear, "And hello there.", just_done), ["on_wake", "And hello there."])
        self.assertEqual(self.say(ear, "The dinner was good.", just_done), [])

    def test_ordinary_talk_costs_one_look(self):
        ear = Listener("The train leaves at")
        self.assertEqual((self.say(ear), ear.asked), ([], [True]))

    def test_the_card_mishears_only_the_call(self):
        self.assertEqual(self.say(Listener("Hey computer, open note pat", "Hey pewter, open note pat"), "Take cuter, open Notepad."), ["on_wake", "Open Notepad"])

    def test_the_card_hears_someone_elses_name(self):
        self.assertEqual(self.say(Listener("Hey computer, open the door", "Hey pewter, open the door"), "Hey commuter, open the door."), ["on_wake", "on_cancel"])

    def test_the_names_on_screen_took_over(self):
        ear = Listener("Hey computer, open note pat")
        self.assertEqual(self.say(ear, "Save. Save."), ["on_wake", "Open note pat"])

    def test_slow_checks_show_in_the_log(self):
        from . import wake
        with patch.object(wake, "SLOW", .01), patch.object(wake, "BLOCK", 1), self.assertLogs("baton.voice", "INFO") as logs:
            self.say(Listener("The train leaves", takes=.03))
        said = " ".join(logs.output)
        self.assertIn("WARNING:baton.voice:wake: SLOW check on the processor", said)
        self.assertIn("the last 1 took", said)
        self.assertEqual(self.stats["slow"], 1)

    def test_tail(self):
        from .wake import tail
        self.assertEqual(tail("Take cuter, open Notepad.", "open notepad"), "open Notepad")
        self.assertEqual(tail("Hey, pewter.", ""), "")
        self.assertIsNone(tail("Modified. Modified.", "open notepad"))
        self.assertIsNone(tail("", "open notepad"))


class WakeWords(unittest.TestCase):
    def test_phrase_at_start_only(self):
        from .wake import after_phrase, ambiguous, request, words
        p = words("Hey computer")
        for text, rest in [("Hey computer, open notepad.", "Open notepad"), ("Hey, computer's! Scroll down", "Scroll down"),
                           ("Hey computer use my computer to open the downloads folder.", "Open the downloads folder"),
                           ("Hey computer, can you use my computer and save", "Save"), ("Hey computer.", ""),
                           ("Hey computer, use my computer.", "")]:
            self.assertEqual(request(after_phrase(text, p)), rest)
        for text in ("Hey commuter, open the door", "The computer is on", "I said hey computer open notepad", "Hey, my computer is slow",
                     "Okay computer, open notepad", "High computer open notepad", "Hey competitor", "Hey guys"):
            self.assertIsNone(after_phrase(text, p))
        self.assertTrue(ambiguous("Hey.", p) and ambiguous("", p))
        self.assertFalse(ambiguous("Hey guys", p))

    def test_any_other_phrase(self):
        from .wake import after_phrase, other, words
        for phrase, text, rest in (("hey claude", "Hey, Cloud! Scroll down", "Scroll down"), ("hey baton", "Hey batten, scroll down.", "scroll down"),
                                   ("hello kitchen", "Hello kitchen, scroll down.", "scroll down"), ("hello kitchen", "Hello chicken, scroll down.", None),
                                   ("hey baton", "Hey computer, scroll down.", None)):
            self.assertEqual(after_phrase(text, words(phrase)), rest, text)
        self.assertTrue(other("Hey Clyde, open the door", words("hey claude")))


class Audio(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = engine.load()

    def setUp(self):
        self.events = Queue()
        self.presses = Queue()
        self.ear = Ear(on_final=self.events.put, on_cancel=self.events.put,
                       on_press=lambda: self.presses.put(True),
                       on_tap=lambda: self.events.put("tap"))
        self.enterContext(patch.object(engine, "load", return_value=self.model))
        self.enterContext(patch("voice.ear.Hook.run", lambda hook, stop, ready: (ready.set(), stop.wait())))
        self.mic = Mock(active=True, latency=.01)
        self.enterContext(patch("voice.ear._microphone", return_value=self.mic))
        self.ear.start()
        self.run_state = self.ear._run
        self.assertTrue(self.run_state.installed.wait(1))
        self.assertTrue(self.ear.ready)

    def tearDown(self):
        self.ear.stop()
        self.assertTrue(self.ear.wait(2))
        self.mic.close.assert_called_once()
        self.assertFalse(self.ear.ready)

    def silence(self, duration):
        now = time.monotonic()
        self.run_state._edge(True, now - duration - .1)
        self.run_state._edge(False, now - .1)
        self.run_state._audio(bytes(640), 320, None, False)
        self.assertTrue(self.presses.get(timeout=1))

    def test_silent_tap_and_hold(self):
        self.silence(.1)
        self.assertEqual(self.events.get(timeout=1), "tap")
        self.silence(.5)
        self.assertIn("No speech", self.events.get(timeout=1))

    def test_superseded_release(self):
        self.run_state._edge(True, time.monotonic() - 1)
        self.run_state._edge(False, time.monotonic())
        self.silence(.1)
        self.assertEqual(self.events.get(timeout=1), "tap")
        self.assertTrue(self.events.empty())

    def test_loss(self):
        self.run_state._edge(True, time.monotonic())
        self.run_state._audio(bytes(640), 320, None, True)
        self.assertIn("dropped audio", self.events.get(timeout=1))

    def test_disconnect(self):
        self.mic.active = False
        self.assertIn("Microphone stopped", self.events.get(timeout=1))
        self.assertFalse(self.ear.ready)
