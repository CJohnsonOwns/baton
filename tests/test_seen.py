"""Things that have gone wrong before, one test for each, so they cannot quietly come back.
On the make-believe desktop in sim.py: nothing real is touched, and no model is asked.

    .venv\\Scripts\\python.exe -m unittest tests.test_seen
"""
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tests.sim import Desktop, StubBrain, Win
from batond import grammar, server, uia
from batond.mask import GONE, mask
from batond.said import Heard, join, not_for_you, stop_in, unfinished
from batond.sight import Sight

FAKE_KEY = "sk-ant-api03-" + "Xy9" * 12         # made up


def note(title="Notes - Notepad", text="", focused=True):
    return Win(title, "notepad.exe", [["document", "Text editor", text, None, focused], ["menuitem", "File"]])


def chat():
    return Win("Claude", "claude.exe", [["textbox", "Message", "", None, True], ["button", "Send"]])


def until(what, seconds=3.0):
    end = time.monotonic() + seconds
    while not what() and time.monotonic() < end:
        time.sleep(0.01)
    return what()


class HalfASentence(unittest.TestCase):
    """Half a request, broken off by a pause, must not reach the model as a finished one."""

    def test_which_ones_are_half(self):
        for words in ("Hey, can you...", "Okay, so. Can you...", "Can you", "I want you to", "Open the file and then", "Search for", "Could you please", "So"):
            self.assertTrue(unfinished(words), words)
        for words in ("What I want is", "Who is", "Find out what the", "My plan is"):
            self.assertTrue(unfinished(words), words)
        for words in ("Take me to where the map is", "Tell me what time it is", "Show me where the settings are", "Find out who the drummer was"):
            self.assertFalse(unfinished(words), words)
        for words in ("Add bread to the bottom of my list, and leave the rest as it is.", "Keep them the way they were", "Send it as is", "Leave the others as they are",
                      "Make it a bit bigger than it was", "Put everything back like it was."):
            self.assertFalse(unfinished(words), words)
        for words in ("As it is", "The reason is", "Tell them the price is", "Leave it as", "I think that is"):
            self.assertTrue(unfinished(words), words)
        for words in ("Can you hear me?", "Paint a boat", "What is that", "What are you looking for?", "Turn it off", "Where is it from?", "Do it", "Write me a poem"):
            self.assertFalse(unfinished(words), words)

    def test_the_halves_become_one_request(self):
        for first, then, want in (("Hey, can you...", "paint a boat in GIMP?", "Hey, can you paint a boat in GIMP?"),
                                  ("Okay, so. Can you...", "Can you move the tree to the left?", "Can you move the tree to the left?"),
                                  ("Make me a table of", "all the planets", "Make me a table of all the planets")):
            with self.subTest(first), Desktop(brain=StubBrain()) as d:
                self.assertEqual(d.say(first), "held")
                self.assertEqual(d.brain.asked, [])
                self.assertTrue(d.floors and d.floors[-1] >= 5)         # still listening, with no key and no phrase
                self.assertEqual(d.say(then), "upstream")
                self.assertEqual([a[0] for a in d.brain.asked], [want])

    def test_leaving_something_as_it_is_is_a_whole_request(self):
        said = "Add bread to the bottom of my list, and leave the rest as it is"
        with Desktop(brain=StubBrain()) as d:
            self.assertEqual(d.say(said), "upstream")
            self.assertEqual([a[0] for a in d.brain.asked], [said])

    def test_a_command_can_come_in_halves_too(self):
        with Desktop(brain=StubBrain()) as d:
            d.say("Can you...")
            self.assertEqual(d.say("minimize LibreOffice"), "local")
            self.assertEqual(d.log, [("arrange", "soffice.bin", "minimized", None)])

    def test_nobody_says_the_rest(self):
        with patch.object(grammar, "HOLD", 0.15), patch.object(grammar, "ASK_REST", 0.15), Desktop(brain=StubBrain()) as d:
            d.say("Hey, can you...")
            until(lambda: "What was the rest" in (d.stage.state["bubble"] or {}).get("text", ""))
            self.assertIn("What was the rest", d.stage.state["bubble"]["text"])
            until(lambda: d.interp.held is None)
            self.assertEqual(d.brain.asked, [])                         # there was nothing in it to ask
            d.say("Write a letter to my landlord about")
            until(lambda: d.brain.asked)
            self.assertIn("broke off", d.brain.asked[0][2])             # there is something in this one, and it is said to be half

    def test_speaking_again_stops_the_clock(self):
        with patch.object(grammar, "HOLD", 0.2), Desktop(brain=StubBrain()) as d:
            d.say("Can you...")
            d.interp.talking(True)
            time.sleep(0.4)
            self.assertEqual(d.say("draw me a boat"), "upstream")
            self.assertEqual(d.brain.asked[0][0], "Can you draw me a boat")

    def test_cut_off_before_the_last_word(self):
        """"The film is done processing, you can hit", and then a breath."""
        said = "The film is done processing, you can hit"
        for words in (said, "You can hit.", "Okay, then press", "And then you can just click", "Could you please type", "I want you to hit", "Scroll down and select"):
            self.assertTrue(unfinished(words), words)
        for words in ("Just make the post for me, I'll hit submit if you don't want to.", "You don't have to.", "Do it the way I used to.", "Tell me which button to press", "Make a big red button you can press.",
                      "Do a right click", "You choose.", "Show me something I can use", "Which one should I pick?", "Skip it if you have to."):
            self.assertFalse(unfinished(words), words)
        with Desktop(brain=StubBrain()) as d:
            self.assertEqual(d.interp.judge(said), "open")              # so the ear waits longer before it calls it a sentence
            self.assertEqual(d.say(said), "held")
            self.assertEqual(d.say("submit."), "upstream")
            self.assertEqual([a[0] for a in d.brain.asked], [said + " submit."])

    def test_whole_commands_that_end_oddly_still_run(self):
        with Desktop(brain=StubBrain()) as d:
            self.assertEqual(d.say("Open Notepad and"), "local")


class Stopping(unittest.TestCase):
    """A stop in any wording stops at once, and no model is asked what it meant."""
    SAID = ("Stop", "Are you there? Could you full stop, please?", "Okay, could you, um, stop again?", "Stop stop stop", "Claude, stop what you're doing",
            "Please stop drawing", "No no no, stop it")

    def _busy(self, d, words):
        """Say it while the built-in brain's plan is typing something long."""
        d.on_key = lambda ch: time.sleep(0.004)
        live = d.ex.begin("Painting", owner="brain")
        live.add({"do": "type", "text": "x" * 2000})
        live.close()
        until(lambda: d.typed or d.landed)
        t = time.monotonic()
        how = d.interp.handle(words)
        until(lambda: not d.ex.busy())
        return how, time.monotonic() - t, live

    def test_at_once_and_without_a_model(self):
        for words in self.SAID:
            with self.subTest(words), Desktop(brain=StubBrain()) as d:
                how, took, live = self._busy(d, words)
                live.done.wait(3)
                self.assertEqual((how, d.brain.asked), ("steer", []), words)
                self.assertEqual(live.result["status"], "cancelled")
                self.assertGreaterEqual(d.brain.interrupts, 1)
                self.assertLess(took, 0.5)
                self.assertLess(len(d.typed), 2000)

    def test_the_rest_of_the_sentence_is_not_lost(self):
        with Desktop(brain=StubBrain()) as d:
            self._busy(d, "Stop, the tree is in the wrong place")
            self.assertEqual(d.brain.asked[0][0], "the tree is in the wrong place")
            self.assertIn("already stopped", d.brain.asked[0][2])
        with Desktop(brain=StubBrain()) as d:
            how, _, _ = self._busy(d, "Stop drawing and minimize LibreOffice")
            d.idle()
            self.assertEqual((how, d.brain.asked), ("local", []))
            self.assertIn(("arrange", "soffice.bin", "minimized", None), d.log)

    def test_they_take_over(self):
        """No model is needed to understand that. And nobody has to be told that they are going to drive."""
        with Desktop(brain=StubBrain()) as d:
            how, took, live = self._busy(d, "Cancel all the pending actions, I'm going to drive.")
            live.done.wait(3)
            self.assertEqual((how, live.result["status"], d.brain.asked), ("steer", "cancelled", []))
            self.assertLess(took, 0.5)

    def test_things_that_only_sound_like_it(self):
        for words in ("Cancel my order", "Cancel all my plans for tonight", "Stop the music", "Don't stop", "Stop when it's done", "Is there a bus stop near here?", "Tell me when to stop"):
            self.assertIsNone(stop_in(words), words)

    def test_wait_stands_still_and_go_on_goes_on(self):
        with Desktop(brain=StubBrain()) as d:
            d.on_key = lambda ch: time.sleep(0.002)
            live = d.ex.begin("Typing", owner="brain")
            live.add({"do": "type", "text": "abcdefghij" * 30})
            live.close()
            until(lambda: d.landed)
            self.assertEqual(d.interp.handle("Wait, let me look at that"), "steer")
            time.sleep(0.1)
            seen = sum(map(len, d.landed.values()))
            time.sleep(0.2)
            self.assertEqual(sum(map(len, d.landed.values())), seen)
            self.assertEqual((d.ex.paused, d.brain.asked), ("voice", []))
            d.interp.handle("go on")
            live.done.wait(5)
            self.assertEqual(live.result["status"], "done")
            self.assertEqual(d.typed, "abcdefghij" * 30)            # and not a letter twice or missing

    def test_a_new_plan_does_not_start_while_they_are_talking(self):
        with Desktop(brain=StubBrain()) as d:
            d.ex.hush(True)
            live = d.ex.begin("Painting", owner="brain")
            live.add({"do": "type", "text": "hello"})
            live.close()
            time.sleep(0.3)
            self.assertEqual(d.typed, "")
            self.assertEqual(d.interp.handle("Okay, stop"), "steer")
            d.ex.hush(False)
            live.done.wait(3)
            self.assertEqual((live.result["status"], d.typed), ("cancelled", ""))

    def test_a_noise_does_not_end_a_painting(self):
        with Desktop(brain=StubBrain()) as d:
            d.on_key = lambda ch: time.sleep(0.002)
            live = d.ex.begin("Painting", owner="brain")
            live.add({"do": "type", "text": "y" * 200})
            live.close()
            until(lambda: d.landed)
            self.assertEqual(d.interp.handle("Clip.", sure=-0.9), "steer")
            live.done.wait(5)
            self.assertEqual((live.result["status"], d.brain.asked), ("done", []))


class NotForBaton(unittest.TestCase):
    """"Sorry, I was talking to myself, just keep going" stopped what it asked to go on with."""

    def test_what_takes_it_back(self):
        for words, rest in (("Uh, sorry, no, I, I, I was talking to myself, uh, continue, just keep going what we were doing, ignore me.", ""), ("Damn, I just, oh sorry, I'm not talking to you.", ""),
                            ("Ignore me.", ""), ("That wasn't for you, keep going.", ""), ("Never mind me", ""), ("Sorry, I was talking to myself. Can you open Notepad?", "Can you open Notepad"),
                            ("Ignore what I just said, make it blue", "make it blue"), ("Write a story about a man talking to myself", None), ("Send it to the guy I was talking to", None),
                            ("Ignore that error and continue", None), ("Keep going", None), ("Never mind", None)):
            self.assertEqual(not_for_you(words), rest, words)

    def test_it_goes_on(self):
        with Desktop(brain=StubBrain()) as d:
            d.on_key = lambda ch: time.sleep(0.002)
            live = d.ex.begin("Painting", owner="brain")
            live.add({"do": "type", "text": "y" * 200})
            live.close()
            until(lambda: d.landed)
            self.assertEqual(d.interp.handle("Sorry, I was talking to myself, keep going"), "steer")
            live.done.wait(5)
            self.assertEqual((live.result["status"], d.brain.asked), ("done", []))
            self.assertIn("not talking to you", live.result["amendments"][0])

    def test_the_real_request_in_it_is_done(self):
        with Desktop(brain=StubBrain()) as d:
            self.assertEqual(d.say("Sorry, I was talking to my neighbour. Minimize LibreOffice"), "local")
            self.assertEqual(d.log, [("arrange", "soffice.bin", "minimized", None)])

    def test_it_was_already_at_work_on_it(self):
        with Desktop(brain=StubBrain()) as d:
            d.say("Where did I put that thing")
            d.brain.req = SimpleNamespace(words="Where did I put that thing", dropped=False)
            self.assertEqual(d.say("Oh, I was talking to myself"), "upstream")
            self.assertIn("not meant for you", d.brain.asked[-1][2])


class WhatWasHeard(unittest.TestCase):
    """The recogniser once recited the tabs on screen ("Modified. Unmodified.") instead of what was said."""

    def test_state_words_are_no_hints_and_the_plain_reading_wins(self):
        from voice.reading import Reading, better, muddled, tidy
        tabs = [f"{n}. {'Modified' if i % 2 else 'Unmodified'}." for i, n in enumerate(["Untitled", "shopping", "ideas", "Untitled", "todo", "recipes"])]
        hints = tidy(tabs)
        self.assertFalse([h for h in hints if "odified" in h], hints)
        self.assertLessEqual(len(tidy([f"name number {i}" for i in range(80)])), 24)
        echo = Reading("Modified. Modified. Modified. Unmodified. Modified.", sure=-0.6, squash=3.1)
        self.assertTrue(muddled(echo, tabs))
        got = better(echo, Reading("Can you write a shopping list?", sure=-0.2, squash=1.0))
        self.assertEqual(str(got), "Can you write a shopping list?")
        lost = better(echo, Reading("Modified.", sure=-1.4, squash=1.0))
        self.assertEqual((str(lost), lost.clear), ("", False))

    def test_a_noise_that_came_out_as_words(self):
        """An open microphone in a noisy room: what each of these really was, nobody knows."""
        from voice.reading import Reading, better, loops, muddled
        for text, sure in (("Clip Clip Clip Clip Clip", -1.09), ("Clip Clip Clip Clip", -1.22), ("And it was in the other one then", -1.3)):
            heard = Reading(text, sure=sure)
            self.assertTrue(muddled(heard, []), text)
            self.assertEqual((str(better(heard, heard)), better(heard, heard).clear), ("", False), text)
        for text, sure in (("No no no no", -0.6), ("Go go go go", -0.5), ("Can you open the second one", -0.48), ("ha ha ha ha", -0.2)):
            self.assertFalse(loops(Reading(text, sure=sure)), text)

    def test_hints_from_a_window_full_of_tabs(self):
        w = Win("Untitled - Notepad", "notepad.exe", [["tab", f"note {i}. Modified."] for i in range(30)] + [["button", "Libra profile"]])
        with Desktop(windows=[w], brain=StubBrain()) as d:
            words = d.interp.hint_words()
            self.assertFalse([x for x in words if "odified" in x], words)
            self.assertIn("Libra profile", words)

    def _wire(self, d):
        from batond.__main__ import EarWire
        return EarWire({"talk_key": "right ctrl"})

    def test_unclear_speech_says_so_and_is_kept(self):
        with Desktop(brain=StubBrain()) as d:
            wire = self._wire(d)
            wire.on_press()
            wire.on_unclear("something about a list")
            self.assertIn("didn't catch that", d.stage.state["bubble"]["text"])
            self.assertIn("something about a list", d.kit.heard.brief("Did you hear me?"))
            self.assertFalse(d.ex.hushed)

    def test_the_brain_is_told_what_was_missed(self):
        from batond.brain import Brain, Request
        heard = Heard()
        heard.add("something about a list", "could not be made out")
        heard.add("Did you hear me?", "")
        b = Brain.__new__(Brain)
        b.kit, b.sight = SimpleNamespace(heard=heard, mic_open=True, atlas=None), Sight()
        with Desktop() as d:
            d.windows[0].title = f"{FAKE_KEY} - Notepad"
            text = b._compose(Request("Did you hear me?"))
        self.assertIn("something about a list", text)
        self.assertIn("could not be made out", text)
        self.assertNotIn(FAKE_KEY[:20], text)

    def test_nothing_is_said_about_it_when_nothing_was_missed(self):
        heard = Heard()
        heard.add("Open Notepad", "")
        heard.add("Paint a boat", "")
        self.assertEqual(heard.brief("Paint a boat"), "")


class TheRightWindow(unittest.TestCase):
    """Keys go to the window they were meant for, whatever has come to the front since."""

    def _steal(self, d, thief, after):
        """Another window jumps to the front once this many keys have gone down."""
        seen = []

        def on_key(ch):
            seen.append(ch)
            if len(seen) == after:
                d.windows.insert(0, thief)
        d.on_key = on_key

    def test_focus_stolen_half_way_through_typing(self):
        with Desktop(windows=[note()]) as d:
            self._steal(d, chat(), 7)
            r = d.ex.run("Write", [{"do": "type", "text": "The quick brown fox"}])
            self.assertEqual(r["status"], "blocked")
            self.assertEqual(d.landed, {"Notes - Notepad": "The qui"})
            for bit in ("Claude", "after 7 of 19 characters", "Nothing went to the other window"):
                self.assertIn(bit, r["reason"])

    def test_focus_stolen_between_presses(self):
        with Desktop(windows=[note()]) as d:
            self._steal(d, chat(), 3)
            r = d.ex.run("Brush size", [{"do": "press", "keys": "]", "times": 11}])
            self.assertEqual((r["status"], d.landed), ("blocked", {"Notes - Notepad": "<]><]><]>"}))
            self.assertIn("after 3 of 11", r["reason"])

    def test_stolen_between_steps_goes_back_and_says_so(self):
        with Desktop(windows=[note()]) as d:
            thief = chat()
            self._steal(d, thief, 1)
            r = d.ex.run("Write", [{"do": "press", "keys": "a"}, {"do": "press", "keys": "b"}])
            self.assertEqual((r["status"], d.landed), ("done", {"Notes - Notepad": "<a><b>"}))
            self.assertIn("Claude", " ".join(r["amendments"]))

    def test_a_plan_written_for_another_window_does_not_start(self):
        paint, sight = Win("boat.xcf - GIMP", "gimp.exe", [["button", "Brush"]]), Sight()
        with Desktop(windows=[paint]) as d:
            sight.show(d.snapshot())
            d.windows.insert(0, chat())
            for step in ({"do": "type", "text": "25"}, {"do": "press", "keys": "2", "times": 2}, {"do": "click", "target": "Send"}):
                r = d.ex.run("Opacity", [step], sight=sight)
                self.assertEqual((r["status"], d.landed, d.log), ("blocked", {}, []))
                self.assertIn("boat.xcf", r["reason"])
            r = d.ex.run("Opacity", [{"do": "focus", "target": "gimp"}, {"do": "type", "text": "25"}], sight=sight)
            self.assertEqual((r["status"], d.landed), ("done", {"boat.xcf - GIMP": "25"}))

    def test_a_chat_that_pops_up_after_a_click_is_not_followed(self):
        with Desktop(windows=[note()]) as d:
            click = d.click

            def popped(button="left", count=1):
                click(button, count)
                d.windows.insert(0, chat())
            with patch("batond.hands.click", popped):
                r = d.ex.run("Write", [{"do": "click", "target": "File"}, {"do": "type", "text": "hello"}])
            self.assertEqual((r["status"], d.landed), ("done", {"Notes - Notepad": "hello"}))

    def test_enter_in_a_chat_only_when_it_is_named(self):
        with Desktop(windows=[chat(), note()]) as d:
            for steps in ([{"do": "press", "keys": "enter"}], [{"do": "fill", "target": "Message", "text": "25", "submit": True}], [{"do": "type", "text": "25\n"}]):
                r = d.ex.run("Go on", steps)
                self.assertEqual((r["status"], d.landed), ("blocked", {}))
                self.assertIn("window", r["reason"])
            r = d.ex.run("Say hi", [{"do": "press", "keys": "enter", "window": "Claude"}])
            self.assertEqual((r["status"], d.landed), ("done", {"Claude": "<enter>"}))
            self.assertEqual(d.say("Press enter"), "local")                 # their own words need no second opinion
            self.assertEqual(d.landed["Claude"], "<enter><enter>")

    def test_a_new_page_that_never_came(self):
        steps = [{"do": "press", "keys": "ctrl+n"}, {"do": "type", "text": "Soft snow"}]
        for deaf, title, text, want in ((True, "Quarterly plan - Notepad", "Sales are up", "blocked"), (True, "Quarterly plan - Notepad", "", "blocked"),
                                        (False, "Quarterly plan - Notepad", "Sales are up", "done"), (True, "Untitled - Notepad", "", "done")):
            with self.subTest(deaf=deaf, title=title, text=text):
                w = Win(title, "notepad.exe", [["document", "Text editor", text]])
                w.deaf = deaf
                with Desktop(windows=[w]) as d:
                    r = d.ex.run("Write a poem", steps)
                    self.assertEqual((r["status"], d.typed), (want, "Soft snow" if want == "done" else ""))
                    if want == "blocked":
                        self.assertIn("no new page", r["reason"])

    def test_two_windows_with_one_name(self):
        one, two = note("Untitled - Notepad"), note("Untitled - Notepad")
        with Desktop(windows=[one, two]) as d:
            d.names[one.hwnd], d.names[two.hwnd] = "one", "two"
            r = d.ex.run("Write", [{"do": "focus", "target": f"#{two.hwnd}"}, {"do": "type", "text": "hi"}])
            two.title = "*hi - Notepad"                                     # its title changes with what is typed
            r = d.ex.run("Write", [{"do": "type", "text": "!", "window": f"#{two.hwnd}"}])
            self.assertEqual((r["status"], d.landed), ("done", {"two": "hi!"}))
            r = d.ex.run("Write", [{"do": "focus", "target": "notepad"}])
            self.assertEqual(r["status"], "done")
            self.assertIn(f"#{one.hwnd}", server._screen(None, 40) + server.uia.listing(server.uia.top_windows()))

    def test_a_number_stays_with_its_control(self):
        w = Win("Files", "explorer.exe", [["button", "Open"], ["button", "Delete"]])
        with Desktop(windows=[w]) as d:
            sight = Sight()
            snap = d.snapshot()
            sight.show(snap, 110)
            n = next(e.num for e in snap.els if e.name == "Open")
            w.els.insert(0, ["button", "New"])                              # everything has moved one place down
            r = d.ex.run("Open it", [{"do": "click", "target": n}], sight=sight)
            self.assertEqual((r["status"], d.log), ("done", [("click", "Open")]))
            text = server._receipt(r, sight)
            self.assertIn('"New"', text)
            self.assertNotIn('"Delete"', text)                              # only what is different
            self.assertIn("unchanged", text)

    def test_talking_in_the_middle_of_typing_loses_nothing(self):
        with Desktop(windows=[note()], brain=StubBrain()) as d:
            def on_key(ch):
                if len(d.landed["Notes - Notepad"]) == 5:
                    d.ex.hush(True)
                    d.on_key = None
            d.on_key = on_key
            live = d.ex.begin("Write", owner="brain")
            live.add({"do": "type", "text": "Dear neighbour"})
            live.close()
            until(lambda: d.ex.paused)
            d.ex.hush(False)
            d.ex.resume()
            live.done.wait(3)
            self.assertEqual((live.result["status"], d.landed), ("done", {"Notes - Notepad": "Dear neighbour"}))

    def test_a_nudge_of_the_mouse_in_the_middle_of_a_word(self):
        """The card says it carries on when the hand is still. It gave up instead, with half a word in the box."""
        for clicked, want in ((False, ("done", "Dear neighbour")), (True, ("blocked", "Dear "))):
            with self.subTest(clicked=clicked), Desktop(windows=[note()]) as d:
                d.ex.auto_resume_s = 0.2

                def on_key(ch):
                    if len(d.landed["Notes - Notepad"]) == 5:
                        d.on_key = None
                        if clicked:
                            d.ex.hand.last_press = time.perf_counter()
                        d.ex._on_grab(600, 400)
                d.on_key = on_key
                r = d.ex.run("Write", [{"do": "type", "text": "Dear neighbour"}])
                self.assertEqual((r["status"], d.landed["Notes - Notepad"]), want, r)

class TakingItBack(unittest.TestCase):
    """Undo covers everything that was done, not only window moves."""

    def test_undo_what_you_just_did(self):
        w = note(text="old words")
        w.els.append(["checkbox", "Word wrap", None, "off"])
        with Desktop(windows=[w]) as d:
            r = d.ex.run("Change it", [{"do": "fill", "target": "Text editor", "text": "new"}, {"do": "click", "target": "Word wrap"},
                                       {"do": "volume", "level": 80}])
            self.assertEqual(r["status"], "done")
            self.assertEqual((w.els[2][3], d.level), ("on", 80))
            self.assertEqual(d.say("Undo what you just did"), "local")
            self.assertEqual((w.els[0][2], w.els[2][3], d.level), ("old words", "off", 50))
            d.say("Undo what you just did")
            self.assertIn("nothing recent", d.stage.state["bubble"]["text"])

    def test_what_was_sent_stays_sent(self):
        with Desktop(windows=[chat()]) as d:
            d.ex.run("Say hi", [{"do": "press", "keys": "enter", "window": "Claude"}])
            d.say("Undo what you did")
            self.assertIn("can't take that back", d.stage.state["bubble"]["text"])

    def test_undo_on_its_own_puts_moved_files_back(self):
        """"Say undo to put it all back", said a card about seventeen sorted files. It pressed ctrl+z in Explorer, which knew nothing about them."""
        for front, focused, theirs in ((Win("Downloads - File Explorer", "explorer.exe", [("listitem", "Pictures")]), "files", ["back"]), (note(text="my own words"), "a text box", [])):
            with self.subTest(focused), Desktop(windows=[front]) as d:
                put = []
                d.ex.ledger.add("a", "Moved 17 files", call=lambda: put.append("back"))
                d.say("Undo")
                until(lambda: put, 1.0)
                self.assertEqual(put, theirs)
                self.assertEqual(any("ctrl+z" in str(x) for x in d.log), not theirs, d.log)

class Secrets(unittest.TestCase):
    """A window can be named after its first line, and that line can be a key."""

    def test_nothing_on_its_way_out_carries_a_key(self):
        w = note(f"{FAKE_KEY} - Notepad", f"my key is {FAKE_KEY}")
        w.els.append(["tab", f"{FAKE_KEY[:24]}. Modified."])
        with Desktop(windows=[w]) as d:
            r = d.ex.run("Look", [{"do": "wait", "seconds": 0.01}])
            for text in (server._receipt(r, Sight()), server._receipt(r)):
                self.assertIn(GONE, text)
                self.assertNotIn(FAKE_KEY[:20], text)

    def test_ordinary_words_are_left_alone(self):
        for text in ("Quarterly plan - Notepad", r"C:\Users\someone\Documents\Report.docx", "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                     "Password is required", "3f2504e0-4f89-11d3-9a0c-0305e82c3301", "the token economy: a primer"):
            self.assertEqual(mask(text), text)
        self.assertNotIn("hunter22", mask("password: hunter22"))


class LongDocuments(unittest.TestCase):
    """Words further down in a long document count, not only the part that is in view."""
    STORY = "\n".join(f"Line {i}: nothing of note happened on this day, and the weather was fair." for i in range(400))

    def test_text_near_the_end_of_a_long_document(self):
        with Desktop(windows=[note(text=self.STORY)]) as d:
            r = d.ex.run("Finish the story", [{"do": "type", "text": " And then the lighthouse keeper finally went home. The end.",
                                               "expect": {"text": "the lighthouse keeper finally went home"}, "timeout": 0.5}])
            self.assertEqual((r["status"], r["reason"]), ("done", ""))
            r = d.ex.run("Check", [{"do": "wait", "expect": {"text": "the dragon ate him"}, "timeout": 0.3}])
            self.assertEqual(r["status"], "blocked")

    def test_a_few_hundred_characters_were_enough_to_break_it(self):
        text = "Dear Sam, " + "it was a long week. " * 20 + "See you on Friday. " + "Take care of the plants. " * 10
        with Desktop(windows=[note(text=text)]) as d:
            self.assertEqual(d.ex.run("Check", [{"do": "wait", "expect": {"text": "See you on Friday"}, "timeout": 0.3}])["status"], "done")
            self.assertEqual(d.ex.run("Check", [{"do": "wait", "expect": {"value": ["Text editor", "See you on Friday"]}, "timeout": 0.3}])["status"], "done")


class LineBreaks(unittest.TestCase):
    def test_they_can_be_seen(self):
        """A two-line poem was shown as one line, so it was taken for a mistake and typed again."""
        w = note(text="Soft snow falls\r\nall night\nlong")
        with Desktop(windows=[w]) as d:
            self.assertIn('"Soft snow falls ↵ all night ↵ long"', d.snapshot().text())
            w.els[0][2] = "word " * 200
            self.assertIn("(1000 characters)", d.snapshot().text())


class Hiccups(unittest.TestCase):
    """A dialog that can be foreseen is dealt with in the plan itself."""

    def test_a_fallback_and_then_on(self):
        w = note()
        ask = Win("Confirm Save As", "notepad.exe", [["button", "Replace"], ["button", "No"]])
        with Desktop(windows=[ask, w]) as d:
            click = d.click

            def clicked(button="left", count=1):
                click(button, count)
                if d.windows[0] is ask:
                    d.windows.remove(ask)
            with patch("batond.hands.click", clicked):
                r = d.ex.run("Save", [{"do": "wait", "expect": {"window": "Notes"}, "timeout": 1,
                                       "fallback": {"when": {"visible": "Replace"}, "do": [{"do": "click", "target": "Replace"}]}}])
            self.assertEqual((r["status"], d.log), ("done", [("click", "Replace")]))
            self.assertIn("fallback", " ".join(r["amendments"]))


class Written(unittest.TestCase):
    def test_selected_and_on_are_the_same(self):
        with Desktop(windows=[Win("Form - Notepad", "notepad.exe", [("radio", "Large"), ("radio", "Small"), ("switch", "Dark", None, "off"), ("button", "Go")])]) as d:
            r = d.ex.run("Pick", [{"do": "click", "target": ["radio", "Large"], "expect": {"state": [["radio", "Large"], "on"]}, "timeout": 0.3},
                                  {"do": "focus", "target": f"#{d.win().hwnd}"}])
            self.assertEqual((r["status"], r["steps"][1]["say"]), ("done", "Switch to Form"))
            r = d.ex.run("Press", [{"do": "click", "target": "Go", "expect": {"state": ["Go", "off"]}, "timeout": 0.3}])
            self.assertEqual(r["status"], "blocked")        # nothing says it is off, so it isn't "already off"
            self.assertEqual([e[1] for e in d.log if e[0] == "click"], ["Large", "Go"])

    def test_a_check_means_what_it_says(self):
        """The button "Save" once counted as the message "Saved"."""
        from batond.locate import says
        for want, have, ok in (("Saved", "Save", False), ("Order 4711 saved", "Save", False), ("Order saved", "Your order has been saved", True), ("Order saved", "Your order has not been saved", False),
                               ("Order saved", "Your order couldn't be saved", False), ("not saved", "It was not saved", True), ("Order 4711 saved", "Order 4712 saved", False),
                               ("received", "receive", False), ("Sent", "Message sent", True), ("Settings - Display", "Display", False), ("Saved", "Unsaved changes", False),
                               ("on", "Bluetooth on", True), ("12%", "volume 12%", True), ("47", "order 4711", False), ("Saved", "No errors. Saved.", True), ("unsaved", "Unsaved changes", True),
                               ("Appointment confirmed", "Your appointmemt is confirmed", True)):
            self.assertEqual(says(want, have), ok, (want, have))

class TheStartMenuMakesWay(unittest.TestCase):
    """Start and its search lie over every window. An app opened meanwhile came up behind them, and was called open."""

    def bring(self, *front, drawn=True):
        from batond import hands
        order, keys = list(front), []
        panel = lambda: order[0] in ("SearchHost.exe", "StartMenuExperienceHost.exe")

        def press(combo):
            keys.append(combo)
            if panel() and combo == ("esc" if drawn else "win+b"):
                order.pop(0)

        def set_front(h):
            if not panel():
                order[0] = "mspaint.exe"
        with patch.object(hands, "_key", lambda *a, **k: None), patch.object(hands, "press", press), patch.object(uia, "foreground", lambda: order[0]), \
                patch.object(uia, "window_pid", lambda h: h), patch.object(uia, "app_name", lambda p: p), patch.object(uia, "ghost", lambda h: not drawn), \
                patch.object(uia, "user32", SimpleNamespace(IsIconic=lambda h: 0, SetForegroundWindow=set_front)), patch.object(uia.time, "sleep", lambda s: None):
            return uia.focus_window("mspaint.exe"), keys

    def test_start_is_closed_first(self):
        self.assertEqual(self.bring("SearchHost.exe", "explorer.exe"), (True, ["esc"]))

    def test_a_search_panel_nobody_can_see(self):
        self.assertEqual(self.bring("SearchHost.exe", "explorer.exe", drawn=False), (True, ["win+b"]))

    def test_nothing_else_gets_a_key(self):
        self.assertEqual(self.bring("winword.exe"), (True, []))

class TheLabelOnAMark(unittest.TestCase):
    def test_it_says_what_to_do_and_never_stops_inside_a_word(self):
        from batond.executor import _tag
        self.assertEqual(_tag("Click Personalization: it holds everything about how Windows looks"), "Click Personalization")
        self.assertEqual(_tag("Click the button that opens the list of everything you have installed"), "Click the button that opens the list of…")
        self.assertEqual(_tag("Settings is still on Home. Click Personalization in the list on the left"), "Click Personalization in the list on…")
        self.assertEqual(_tag(""), "Click here")

class SomethingLikeItIsNotIt(unittest.TestCase):
    """"Click Background" on a page that was still loading rang the Back button."""

    def test_a_piece_of_a_word_is_another_name(self):
        from batond.locate import name_score
        for want, have in (("Background", "Back"), ("Notepad", "Note"), ("Printing", "Print"), ("Background image", "Back")):
            self.assertEqual(name_score(want, have), 0.0, (want, have))
        for want, have in (("Personalisation", "Personalization"), ("Save button", "Save"), ("Setings", "Settings"), ("WiFi settings", "Wi-Fi settings"),
                           ("Sett", "Settings"), ("Save", "Save changes"), ("the Downlods folder", "Downloads")):
            self.assertGreater(name_score(want, have), 0.6, (want, have))

    def page(self, first, later):
        d = Desktop(windows=[Win("Settings - Google Chrome", "chrome.exe", [["button", n] for n in first], "https://settings.example.com/")], brain=None)
        t = threading.Timer(0.35, lambda: d.windows[0].els.extend(["button", n] for n in later))
        with d:
            t.start()
            r = d.ex.run("Change it", [{"do": "click", "target": "Background" if "Background" in later else "Colour"}])
            t.join()
        return r["status"], [x[1] for x in d.log if x[0] == "click"]

    def test_the_page_is_still_loading(self):
        self.assertEqual(self.page(["Home"], ["Background"]), ("done", ["Background"]))

    def test_the_real_one_beats_the_likely_one(self):
        self.assertEqual(self.page(["Colours and fonts"], ["Colour"]), ("done", ["Colour"]))

    def test_the_likely_one_will_do_when_nothing_better_comes(self):
        self.assertEqual(self.page(["Colours and fonts"], ["Sounds"]), ("done", ["Colours and fonts"]))

class ThePageIsStillMoving(unittest.TestCase):
    """Windows slides a new page into place. The ring for Background was drawn round Themes, where Background had been a moment before."""

    def settings(self):
        return Desktop(windows=[Win("Settings - Google Chrome", "chrome.exe", [["button", n] for n in ("Background", "Colors", "Themes", "Taskbar")], "https://settings.example.com/")], brain=None)

    def sliding(self, moves):
        """Two rows too low for the first few times it is asked, then where it belongs."""
        self.asked = 0

        def live(el):
            self.asked += 1
            l, t, r, b = el.rect
            return (l, t + 48, r, b + 48) if self.asked <= moves else (l, t, r, b)
        return live

    def test_a_click_goes_after_it(self):
        with self.settings() as d, patch.object(uia, "live_rect", self.sliding(1)):
            r = d.ex.run("Change it", [{"do": "click", "target": "Background"}])
        self.assertEqual((r["status"], [x[1] for x in d.log if x[0] == "click"]), ("done", ["Background"]))

    def test_the_ring_goes_along(self):
        with self.settings() as d, patch.object(uia, "live_rect", self.sliding(3)):
            t = threading.Thread(target=lambda: d.ex.run("Show it", [{"do": "guide", "target": "Background", "say": "Click Background"}]), daemon=True)
            t.start()
            right = next(e.rect for e in d.snapshot().els if e.name == "Background")
            ring = lambda: next((m["rect"] for m in d.stage.state["marks"] if m["kind"] == "commit"), None)
            self.assertTrue(until(lambda: ring() == list(right)), ring())
            self.assertEqual(tuple(d.ex._commit_rect), tuple(right))        # and that is where their click counts
            d.ex.cancel()
            t.join(3)

    def test_they_clicked_something_else(self):
        """The ring once stayed up around nothing until it gave up after two minutes."""
        with self.settings() as d:
            got = []
            t = threading.Thread(target=lambda: got.append(d.ex.run("Show it", [{"do": "guide", "target": "Background", "say": "Click Background"}])), daemon=True)
            t.start()
            self.assertTrue(until(lambda: d.stage.state["marks"]))
            time.sleep(1.0)
            self.assertEqual(got, [])                                       # redrawn, but still there: go on waiting
            d.windows[0].els[:] = [["button", "Save"], ["button", "Browse themes"]]
            t.join(4)
        self.assertEqual(got[0]["status"], "blocked", got)
        self.assertIn("no longer there", str(got[0]))

class WhatLandedIsReadBack(unittest.TestCase):
    """The new Notepad reads letters late: "The sun burns" came out as "The uun nnnns", and Baton called it typed."""
    LINE = "The sun burns in rings"

    def notepad(self, text="", late=0.0, app="notepad.exe", title="Untitled - Notepad"):
        d = Desktop(windows=[Win(title, app, [("document", "Text editor", text, None, True)])], brain=None)
        real, self.paces = d.type_text, []

        def type_text(text, abort, per_char=0):
            self.paces.append(per_char)
            return real(text if per_char >= late else text.replace("sun", "uun").replace("burns", "nnnns"), abort)
        d.type_text = type_text
        return d

    def play(self, d, *steps):
        with d:
            r = d.ex.run("Write", list(steps))
            return r, uia.full_text(next(e for e in uia.snapshot().els if e.role == "document"))

    def test_right_the_first_time(self):
        r, said = self.play(self.notepad(), {"do": "fill", "target": "Text editor", "text": self.LINE})
        self.assertEqual((r["status"], said, len(self.paces)), ("done", self.LINE, 1))

    def test_garbled_is_typed_again_slowly(self):
        r, said = self.play(self.notepad("old words", late=0.02), {"do": "fill", "target": "Text editor", "text": self.LINE})
        self.assertEqual((r["status"], said, len(self.paces)), ("done", self.LINE, 2))
        self.assertIn("typed again", str(r))

    def test_never_over_the_users_own_words(self):
        r, said = self.play(self.notepad("Dear Ann, ", late=0.02), {"do": "click", "target": "Text editor"}, {"do": "type", "text": self.LINE})
        self.assertIn("Dear Ann", said)
        self.assertEqual(len(self.paces), 1)
        self.assertIn("the text box reads", str(r))

    def test_a_chat_is_never_typed_into_twice(self):
        self.play(self.notepad(late=0.02, app="slack.exe", title="Ann - Slack"), {"do": "fill", "target": "Text editor", "text": self.LINE})
        self.assertEqual(len(self.paces), 1)




if __name__ == "__main__":
    unittest.main()
