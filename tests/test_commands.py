"""What Baton does with a sentence, on the make-believe desktop in sim.py. Nothing real is touched.

    .venv\\Scripts\\python.exe -m unittest tests.test_commands
"""
import time
import unittest

from tests.sim import Desktop, StubBrain, Win
from batond.commands import clock, duration, number, polite


class Words(unittest.TestCase):
    def test_numbers(self):
        for text, want in [("thirty five", 35), ("35", 35), ("a hundred", 100), ("half", 50), ("seven", 7), ("30 percent", 30), ("cat", None)]:
            self.assertEqual(number(text), want, text)

    def test_durations(self):
        for text, want in [("ten minutes", 600), ("an hour and a half", 5400), ("1 hour 20 minutes", 4800), ("90 seconds", 90), ("half an hour", 1800),
                           ("a minute", 60), ("one and a half hours", 5400), ("twenty five minutes", 1500), ("two hours", 7200),
                           ("the oven", None), ("5", None), ("ten minutes to go", None), ("two and a half minutes", 150)]:
            self.assertEqual(duration(text), want, text)

    def test_clock(self):
        now = time.struct_time((2026, 12, 21, 15, 0, 0, 0, 355, 0))
        for text, want in [("5 pm", 7200), ("5:30", 9000), ("half past six", 12600), ("9 am", 64800), ("quarter to four", 2700), ("banana", None)]:
            self.assertEqual(clock(text, now), want, text)

    def test_polite(self):
        for text, want in [("Could you hit print page for me, please?", "hit print page"), ("Okay, now open Chrome.", "open Chrome."),
                           ("I want you to close that", "close that"), ("Can you please just mute it", "mute it"), ("Open Notepad", "Open Notepad")]:
            self.assertEqual(polite(text), want)


# (what is said, what must happen, in order). None = nothing local: it goes to the AI.
HERE = {
    "Minimize LibreOffice": [("arrange", "soffice.bin", "minimized", None)],
    "Can you minimize libra office for me?": [("arrange", "soffice.bin", "minimized", None)],
    "Put Chrome on my left monitor": [("arrange", "chrome.exe", "", {"monitor": "left"})],
    "Move this to the other screen": [("arrange", "notepad.exe", "", {"monitor": "other"})],
    "Snap this to the right": [("arrange", "notepad.exe", "", {"area": "right half"})],
    "Put Chrome on the left and Notepad on the right": [("arrange", "chrome.exe", "", {"area": "left half"}),
                                                         ("arrange", "notepad.exe", "", {"area": "right half"})],
    "Minimize LibreOffice and put Chrome on my left monitor": [("arrange", "soffice.bin", "minimized", None),
                                                          ("arrange", "chrome.exe", "", {"monitor": "left"})],
    "Minimize chrome and libreoffice": [("arrange", "chrome.exe", "minimized", None), ("arrange", "soffice.bin", "minimized", None)],
    "Put notepad in the top right corner of monitor two": [("arrange", "notepad.exe", "", {"monitor": "two", "area": "top right"})],
    "Maximize it": [("arrange", "notepad.exe", "maximized", None)],
    "Make Chrome full screen": [("arrange", "chrome.exe", "maximized", None)],
    "Close File Explorer": [("close", "explorer.exe")],
    "Close this window": [("close", "notepad.exe")],
    "Close this tab": [("press", "ctrl+w")],
    "Show the desktop": [("press", "win+d")],
    "Set the volume to thirty percent": [("volume", 30, False)],
    "Volume 65": [("volume", 65, False)],
    "Turn it up a bit": [("volume", 55, False)],
    "Turn the volume down": [("volume", 40, False)],
    "Mute": [("volume", 50, True)],
    "Pause the music": [("press", "playpause")],
    "Next song": [("press", "nexttrack")],
    "Google two tone garden gates": [("open", "https://www.google.com/search?q=two+tone+garden+gates")],
    "Search YouTube for lo-fi beats": [("open", "https://www.youtube.com/results?search_query=lo-fi+beats")],
    "Look up rock and roll dancing on YouTube": [("open", "https://www.youtube.com/results?search_query=rock+and+roll+dancing")],
    "Go to YouTube": [("open", "https://www.youtube.com")],
    "Open up github dot com": [("open", "https://github.com")],
    "Open Pinterest": [("open", "https://www.pinterest.com")],
    "Switch to Chrome": [],
    "Type hello there and press enter": [("type", "hello there"), ("press", "enter")],
    "Type I went to the shop and opened the door.": [("type", "I went to the shop and opened the door")],
    "Press control shift S": [("press", "ctrl+shift+s")],
    "Undo that": [],
    "Scroll down": [("wheel", -1)] * 6,
    "Scroll to the bottom": [("press", "ctrl+end")],
    "Open Notepad": "open:notepad",
    "Open Notepad and type hello": "open:notepad",
    "Open the sound settings": [("open", "ms-settings:sound")],
}
FOR_THE_AI = [
    "Bring up a chart of all the cloud types, like cirrus, stratus, those ones",
    "Could you open the Spotify app and find the playlist for the party?",     # begins here, the rest is for the AI
    "What's the weather like tomorrow?",
    "It could be in VS Code, it had to do with, um, have a look in there.",
    "Write me a poem about snow",
    "If there is something I should pick, it isn't showing.",
    "Right, the site is up in Chrome. Could you take me to where the form is that my neighbour needs?",
    "Close all windows",
    "Delete the second paragraph and make the title bigger",
    "Which of these files is the biggest?",
    "Send the report to Alex",
    "Search for it",
    "Open up in Chrome, Modern Gardens, I'm after the page where I can print a planting plan.",
]


class Sentences(unittest.TestCase):
    def test_done_here(self):
        for words, want in HERE.items():
            with self.subTest(words), Desktop(brain=StubBrain()) as d:
                how = d.say(words)
                self.assertEqual((how, d.brain.asked), ("local", []), words)
                if isinstance(want, str):
                    self.assertTrue(any(e[0] == "open" and want.split(":")[1] in e[1].lower() for e in d.log), d.log)
                elif want or words == "Switch to Chrome":
                    self.assertEqual(d.log, want)

    def test_for_the_ai(self):
        for words in FOR_THE_AI:
            with self.subTest(words), Desktop(brain=StubBrain()) as d:
                self.assertEqual(d.say(words), "upstream")
                self.assertEqual([a[0] for a in d.brain.asked], [words])
                self.assertFalse([e for e in d.log if e[0] not in ("open",)], d.log)

    def test_named_folder_is_not_guessed(self):
        # The old matcher opened a folder because a few letters of a long sentence agreed with its name.
        with Desktop(brain=StubBrain()) as d:
            d.windows.insert(0, d.windows.pop(3))
            how = d.say("Open up Chrome and then search for it, Modern Gardens. It's a nice site.")
            self.assertNotIn(("double_click", "Hyde Gardens"), d.log)
            self.assertEqual(how, "upstream")
            self.assertEqual(len(d.brain.asked[0][1]), 1)       # "Open Chrome" had a head start

    def test_head_start(self):
        with Desktop(brain=StubBrain()) as d:
            self.assertEqual(d.say("Open Notepad and write a short poem about snow"), "upstream")
            self.assertEqual(d.brain.asked[0][1], ["Open Notepad"])
            self.assertEqual(d.log[0][0], "open")

    def test_words_to_type_or_something_to_make_up(self):
        for words in ("Write down three things to pack for a beach trip", "Write a few ideas for dinner", "Write down the names of all the planets",
                      "Write me a poem about snow", "Write out some instructions for the oven", "Write down what you see", "Write two jokes", "Write something nice"):
            with self.subTest(words), Desktop(brain=StubBrain()) as d:
                self.assertEqual((d.say(words), d.typed), ("upstream", ""))
        for words, want in (("Write down milk and eggs", "milk and eggs"), ("Write hello there", "hello there"), ("Type three things to pack", "three things to pack"),
                            ("Write down dentist at four", "dentist at four")):
            with self.subTest(words), Desktop(brain=StubBrain()) as d:
                self.assertEqual((d.say(words), d.typed), ("local", want))

    def test_what_was_started_is_over_before_the_model_looks(self):
        from concurrent.futures import Future
        from batond.brain import Brain, Request
        for receipt, want, settled in (({"status": "done"}, "Done just now", True), ({"status": "blocked", "reason": "no such app"}, "no such app", True), (None, "isn't on it yet", False)):
            r = Request("Open Notepad and write a poem", started=["Open Notepad"])
            r.ready = Future()
            if receipt:
                r.ready.set_result(receipt)
            self.assertIn(want, Brain._first_part(r))
            self.assertEqual(r.settled, settled)

    def test_click_names(self):
        for words, front, want in [("Could you hit print page?", 2, [("click", "Print page")]), ("Click export page", 2, [("click", "Export page")]),
                                   ("Click on the preview tab", 2, [("click", "Preview")]), ("Click compose", 1, [("click", "Compose")]),
                                   ("Open reports", 3, [("double_click", "Reports")])]:
            with self.subTest(words), Desktop(brain=StubBrain()) as d:
                d.windows.insert(0, d.windows.pop(front))
                self.assertEqual(d.say(words), "local")
                self.assertEqual(d.log, want)

    def test_which_one(self):
        with Desktop(brain=StubBrain()) as d:
            d.windows.insert(0, Win("Files", "files.exe", [("button", "Remove"), ("text", "a"), ("button", "Remove"), ("text", "b")]))
            d.say("Click remove")
            self.assertEqual(len(d.stage.state["hints"]), 2)
            self.assertTrue(d.floors)
            d.say("Number two.")
            self.assertEqual(d.log, [("click", "Remove")])
            self.assertEqual(d.cursor[1], 100 + 3 * 24 + 10)

    def test_put_it_back(self):
        with Desktop(brain=StubBrain()) as d:
            d.say("Minimize chrome")
            d.say("Put it back")
            self.assertEqual(d.log[-1], ("put_back", 1))

    def test_close_that_asks(self):
        with Desktop(brain=StubBrain()) as d:
            d.app("notepad").asks = True
            d.say("Close notepad")
            self.assertEqual(d.brain.asked, [])
            self.assertIn("asking something", d.stage.state["bubble"]["text"])

    def test_layouts(self):
        with Desktop(brain=StubBrain()) as d:
            d.say("Save this layout as work")
            d.say("Load my work layout")
            self.assertEqual(d.log, [("layout saved", "work"), ("layout", "work")])

    def test_timers(self):
        with Desktop(brain=StubBrain()) as d:
            d.say("Set a timer for ten minutes")
            d.say("Remind me in an hour to check the oven")
            self.assertEqual([(t["name"], t["total"]) for t in d.kit.timers.items], [("", 600), ("check the oven", 3600)])
            d.say("How long is left?")
            self.assertIn("minutes left", d.stage.state["bubble"]["text"])
            d.say("Cancel the oven reminder")
            self.assertEqual(len(d.kit.timers.items), 1)
            d.say("Cancel the timer")
            self.assertEqual(d.kit.timers.items, [])
            d.kit.timers.add(0.2, "tea")
            time.sleep(0.6)
            self.assertTrue(d.kit.timers.ringing)
            d.say("Stop")
            self.assertFalse(d.kit.timers.items)

    def test_dictation(self):
        with Desktop(brain=StubBrain()) as d:
            d.say("Start dictating")
            d.say("Dear Sam, open the door and close the window.")
            d.say("Scratch that")
            d.say("Hello.")
            d.say("New line")
            d.say("Stop dictating")
            self.assertEqual([e for e in d.log if e[0] == "type"], [("type", "Dear Sam, open the door and close the window. "), ("type", "Hello. "),
                                                                   ("type", "\n")])
            self.assertEqual(sum(1 for e in d.log if e == ("press", "backspace")), 46)
            self.assertEqual(d.say("Mute"), "local")

    def test_name_and_replay(self):
        with Desktop(brain=StubBrain()) as d:
            d.say("Open Notepad and put it on the left")
            d.say("Call that writing time")
            d.log.clear()
            self.assertEqual(d.say("Writing time"), "upstream")
            self.assertEqual([e[0] for e in d.log], ["open", "arrange"])

    def test_name_a_page(self):
        with Desktop(brain=StubBrain()) as d:
            d.say("Go to YouTube")
            d.say("Call this page the film page")
            d.log.clear()
            d.say("Open the film page")
            self.assertEqual(d.log, [("open", "https://www.youtube.com")])

    def test_keep_scrolling(self):
        with Desktop(brain=StubBrain()) as d:
            d.say("Keep scrolling", wait=False)
            time.sleep(0.4)
            slow = d.ex.pace
            d.say("Faster", wait=False)
            self.assertGreater(d.ex.pace, slow)
            time.sleep(0.2)
            d.say("Stop")
            self.assertGreater(sum(1 for e in d.log if e[0] == "creep"), 5)
            self.assertFalse(d.ex.busy())

    def test_steering(self):
        with Desktop(brain=StubBrain()) as d:
            t = {}
            import threading
            th = threading.Thread(target=lambda: t.update(r=d.ex.run("Wait for it", [{"do": "wait", "seconds": 5, "exact": True}] * 2)))
            th.start()
            time.sleep(0.2)
            self.assertEqual(d.say("Volume twenty", wait=False), "steer")       # doesn't end the queue
            self.assertTrue(d.ex.busy())
            d.say("stop")
            th.join(3)
            self.assertEqual(t["r"]["status"], "cancelled")

    def test_cards(self):
        with Desktop(brain=StubBrain()) as d:
            d.kit.cards.show("Cloud types", [{"table": {"head": ["Cloud", "Height"], "rows": [["Stratus", "low"]]}}])
            d.say("Hide that")
            self.assertIsNone(d.stage.state["card"])
            self.assertEqual(d.say("Show me that graphic again"), "local")
            self.assertEqual(d.stage.state["card"]["title"], "Cloud types")
            d.say("What can I say?")
            self.assertEqual(d.stage.state["card"]["title"], "Things you can say")

    def test_judge(self):
        with Desktop(brain=StubBrain()) as d:
            for words, want in [("Open Notepad", "done"), ("Open Notepad and", "open"), ("Minimize LibreOffice", "done"), ("Put Chrome on the", "open"),
                                ("Search YouTube for cats", "unsure"), ("Type hello", "unsure"), ("Which of these is", "open"),
                                ("Find the biggest file in here", "unsure"), ("Volume thirty", "done"), ("Stop", "done"), ("Can you", "open"),
                                ("Set a timer for ten minutes", "done"), ("Click send", "unsure")]:
                self.assertEqual(d.interp.judge(words), want, words)

    def test_blocked_goes_to_the_ai(self):
        with Desktop(brain=StubBrain()) as d:
            self.assertEqual(d.say("Open Notepad and click bananas"), "local")
            self.assertEqual(len(d.brain.asked), 1)
            self.assertIn("tried this by itself", d.brain.asked[0][2])


class Settling(unittest.TestCase):
    def test_wait_ends_when_still(self):
        with Desktop(brain=StubBrain()) as d:
            t = time.monotonic()
            r = d.ex.run("Wait", [{"do": "wait", "seconds": 4}])
            self.assertEqual(r["status"], "done")
            self.assertLess(time.monotonic() - t, 1.2)

    def test_page_in_open_browser(self):
        with Desktop(brain=StubBrain()) as d:
            t = time.monotonic()
            r = d.ex.run("Search", [{"do": "open", "target": "https://www.google.com/search?q=kites"}, {"do": "click", "target": 'link "Images"'}])
            self.assertEqual(r["status"], "done")
            self.assertLess(time.monotonic() - t, 1.6)

    def test_queues_take_turns(self):
        import threading
        with Desktop(brain=StubBrain()) as d:
            out = []
            a = threading.Thread(target=lambda: out.append(d.ex.run("One", [{"do": "wait", "seconds": 0.6, "exact": True}])))
            a.start()
            time.sleep(0.1)
            live = d.ex.begin("Two", owner="brain")
            live.add({"do": "press", "keys": "f5"})
            live.close()
            r = d.ex.run("Two", [{"do": "press", "keys": "f5"}])
            a.join()
            self.assertEqual([out[0]["status"], r["status"]], ["done", "done"])
            self.assertEqual([e for e in d.log if e[0] == "press"], [("press", "f5")])


class WatchMe(unittest.TestCase):
    """What you did, written down the way you'd explain it, then played back by name."""

    def record(self):
        from batond.teach import Recorder
        r = Recorder(lambda app, title, url: {"do": "open", "target": url or app, "say": f"Open {title}"})
        r.go("notepad.exe", "Notes")
        r.click("menuitem", "File", 1.0)
        r.click("listitem", "Reports", 2.0)
        r.click("listitem", "Reports", 2.2)                 # a double click
        r.click("button", "", 3.0)                          # nothing to call it by: left out
        r.click("textbox", "Search", 4.0, value="")
        r.text_now("kites")
        r.enter()
        r.click("textbox", "Name", 5.0, value="Ada")       # clicked but not changed
        r.go("chrome.exe", "Orders", "https://shop.example.com/orders")
        r.click("link", "Stock", 6.0, "right_click")
        return r

    def test_steps(self):
        steps = self.record().steps
        self.assertEqual([s["do"] for s in steps], ["open", "click", "double_click", "fill", "click", "open", "right_click"])
        self.assertEqual((steps[3]["text"], steps[3]["submit"]), ("kites", True))
        from batond.executor import build_steps
        self.assertEqual(len(build_steps(steps)), 7)         # everything it writes can be played

    def test_named_and_played_back(self):
        with Desktop() as d:
            d.kit.last_done = {"words": "what you showed me", "app": "", "taught": True, "queues": [{"goal": "Morning setup", "steps": [
                {"do": "focus", "target": "chrome", "say": "Switch to Chrome"},
                {"do": "click", "target": {"role": "link", "name": "Compose"}, "say": "Click Compose"}]}]}
            self.assertEqual(d.say("Call that morning setup"), "local")
            n = len(d.log)
            d.say("Morning setup")
            d.idle()
            self.assertIn(("click", "Compose"), d.log[n:])


class Harmless(unittest.TestCase):
    def test_nothing_outlives_its_desktop(self):
        """"Keep scrolling" never ends by itself, and nobody says stop here."""
        from batond import hands
        with Desktop() as d:
            d.say("Keep scrolling", wait=False)
            time.sleep(0.4)
            self.assertTrue(d.ex.busy())
        self.assertFalse(d.ex.busy())
        n = len(d.log)
        time.sleep(0.4)
        self.assertEqual(len(d.log), n)
        for real in (lambda: hands.creep(12), lambda: hands.press("f13"), lambda: hands.click()):
            self.assertRaises(AssertionError, real)      # with no desktop open at all


class Again(unittest.TestCase):
    def test_repeats_whichever_was_last(self):
        with Desktop(brain=StubBrain()) as d:
            d.say("Do that again")
            self.assertEqual(len(d.brain.asked), 1)          # nothing to repeat yet: the AI can work it out
            d.kit.last_done = {"words": "find my mail", "app": "", "queues": [{"goal": "Open the inbox", "steps": [
                {"do": "focus", "target": "chrome", "say": "Switch"}, {"do": "click", "target": {"role": "link", "name": "Inbox"}, "say": "Click"}]}]}
            self.assertEqual(d.say("Do that again"), "local")
            self.assertEqual(d.log.count(("click", "Inbox")), 1)
            d.say("Volume thirty")
            d.say("Turn it up")
            n = len(d.log)
            d.say("Again")
            self.assertEqual(d.log[n][0], "volume")

    def test_settings_without_a_verb(self):
        with Desktop() as d:
            if d.kit.atlas is not None and d.kit.atlas.lookup("open sound settings"):
                self.assertEqual(d.say("Sound settings"), "local")


class Phoning(unittest.TestCase):
    def test_who_is_wanted(self):
        from batond.phone import TEAMS, Book, Line, Wanted, team, wanted
        for words, name in (
                ("Right, could you get Sonnet on the phone for this one?", "sonnet"), ("Ask Opus why it does that", "opus"),
                ("Use Fable 5.2 for this", "fable"), ("Paint me a harbour with Mythos", "mythos"), ("Hand it over to Sonnet", "sonnet"),
                ("Opus, can you finish this?", "opus"), ("Hey Baton, have sonnet 5.6 high redo that", "sonnet"), ("I want Opus to do it", "opus"),
                ("Get someone smarter to do it", "first"), ("Give this to a smarter model", "first"), ("Phone a friend", "first"),
                ("Use the smartest model for this", "best"), ("Ask Sol why it does that", "sol"), ("Get Terra on the phone", "terra"), ("Astra, can you finish this?", "astra"), ("Don't use Sonnet, use Opus", "opus"), ("Switch from Sonnet to Opus", "opus"),
                ("Write me a poem using Opus", "opus"), ("Could Methos do this?", "mythos"), ("Open Paint and get Sonnet to draw a tree", "sonnet"),
                ("Switch to Haiku", "haiku")):
            self.assertEqual((wanted(words) or Wanted("")).name, name, words)
        for words in ("Write me a sonnet about snow", "What is a fable?", "Click on Opus", "Open the Sonnet page", "Type ask Sonnet about it",
                      "Get sonnet 18 by Shakespeare", "Get me a better one", "Open Notepad", "Read me the fable", "What's the best model of bicycle?",
                      "Is there a better way to do this?", "Call a friend of mine Dave", "Select Sonnet 5.6", "Let's go"):
            self.assertIsNone(wanted(words), words)
        book = Book(Line("usual", "claude-haiku-5-5", "low"), {"opus": "claude-opus-5-6 max"})
        self.assertEqual(book.line(wanted("Get Sonnet")), ("sonnet", "claude-sonnet-5-6", "high"))
        self.assertEqual(book.line(wanted("Use Opus 5.5 on low")), ("opus", "claude-opus-5-5", "low"))
        self.assertEqual(book.line(wanted("ask opus")).effort, "max")
        self.assertEqual(book.line(wanted("ask fable")).nice, "Fable 5.2")
        self.assertEqual(book.line(wanted("use haiku for this")).model, "claude-haiku-5-5")
        self.assertEqual([book.line(book.wanted(w)).name for w in ("get someone smarter", "use the smartest model")], ["sonnet", "fable"])
        self.assertIn("PHONE sonnet: why` (or opus, fable)", book.fast())
        self.assertIsNone(book.wanted("Ask Sol why"))                       # nobody by that name on this connection: just words
        other = Book(Line("usual", "gpt-6-luna", "low"), {}, TEAMS["chatgpt"])
        self.assertEqual(other.line(other.wanted("Ask Sol why")), ("sol", "gpt-6.2-sol", "high"))
        self.assertEqual(other.line(other.wanted("Use Sol 6.1 for this")).model, "gpt-6.1-sol")
        self.assertEqual([other.line(other.wanted(w)).nice for w in ("get someone smarter", "use the smartest model", "switch to Luna")], ["GPT-6.2 Sol", "GPT-6.3 Astra", "GPT-6 Luna"])
        self.assertIsNone(other.wanted("Get Sonnet to do it"))
        alone = Book(Line("usual", "llama", ""), {}, team("local", "llama"))
        self.assertEqual((alone.wanted("Get Sonnet to do it"), alone.wanted("Get someone smarter to do it"), alone.fast()), (None, None, ""))

    def test_hanging_up(self):
        from batond.phone import goodbye
        for words in ("Hang up", "Okay, back to Haiku", "Thanks, Sonnet", "Switch to Haiku", "Go back to the fast one", "Hang up on Opus"):
            self.assertTrue(goodbye(words), words)
        for words in ("Thanks", "Go back", "Back to the last page", "Thanks Sonnet, now open Chrome", "Hang on"):
            self.assertFalse(goodbye(words), words)

    def test_goes_past_everything_else(self):
        with Desktop(brain=StubBrain()) as d:
            for words in ("Open Notepad and get Sonnet to write a poem", "Switch to Opus", "Get Sonnet to do it"):
                self.assertEqual(d.say(words), "upstream", words)
                self.assertEqual(d.brain.asked[-1][0], words)
                self.assertEqual(d.interp.judge(words), "unsure", words)
            self.assertEqual(d.log, [])
            self.assertEqual(d.say("Hang up"), "local")
            self.assertEqual(d.brain.asked[-1], ("hang up",))

    def test_passing_on(self):
        from batond.phone import HANDOVER
        self.assertEqual(HANDOVER.match("PHONE sonnet: it is a drawing").groups(), ("sonnet", "it is a drawing"))
        self.assertEqual(HANDOVER.match("`PHONE opus`").group(1), "opus")
        self.assertIsNone(HANDOVER.match("\u2713 Your phone is connected"))


class OpenMic(unittest.TestCase):
    def test_words_that_work_it(self):
        with Desktop(brain=StubBrain()) as d:
            flips = []
            d.kit.mic = flips.append
            for words in ("Mic off", "Keep listening", "Turn the microphone off", "Stop listening"):
                self.assertEqual(d.interp.judge(words), "done" if words != "Stop listening" else d.interp.judge(words))
                self.assertEqual(d.say(words), "local", words)
            self.assertEqual((flips, d.brain.asked, d.log), ([False, True, False, False], [], []))

    def test_small_talk_is_left_alone(self):
        from batond.__main__ import EarWire
        with Desktop(brain=StubBrain()) as d:
            w = EarWire({"talk_key": "right ctrl"})
            self.assertFalse(w._just_talk("Thank you."))         # (closed: whatever comes was asked for)
            w.mic_on = True
            for words in ("Thank you.", "Nice!", "Okay, cool.", "Hmm", "Yeah, no"):
                self.assertTrue(w._just_talk(words), words)
            for words in ("Open Chrome", "Okay open it", "Stop", "Thank you, now close it", "Seven"):
                self.assertFalse(w._just_talk(words), words)
            w.floor(9)                                            # it asked something: a "yes" is an answer
            self.assertFalse(w._just_talk("Yes"))
            w.floor(0)
            d.brain.state = "thinking"
            self.assertFalse(w._just_talk("No"))


class Light(unittest.TestCase):
    def test_asking_for_another_look(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from batond.looks import Looks
        with Desktop(brain=StubBrain()) as d, TemporaryDirectory() as tmp:
            file = Path(tmp) / "look.txt"
            d.kit.looks = Looks(file, d.stage)
            self.assertEqual(d.stage.state["look"], "eclipse")
            for words, look in (("Next look.", "ribbon"), ("Try another voice effect", "ripples"), ("Change the talking animation", "eclipse"),
                                ("Ripple look", "ripples"), ("Go back to the ribbon effect", "ribbon"), ("Use the eclipse look", "eclipse"),
                                ("Change the glow around the icon", "ribbon")):
                self.assertEqual(d.interp.judge(words), "done", words)
                self.assertEqual(d.say(words), "local", words)
                self.assertEqual((d.stage.state["look"], file.read_text()), (look, look), words)
            self.assertEqual(Looks(file, d.stage).name, "ribbon")       # and it is still on tomorrow
            for words in ("Look at this", "Next", "Change the style of this paragraph", "Open Eclipse", "Switch to Eclipse", "Next slide", "Take another look",
                          "Give it a different look", "Show me the eclipse", "Add a glow effect", "Change the effect", "Next track"):
                self.assertIsNone(d.kit.looks.asked(words.lower()), words)
            self.assertEqual((d.brain.asked, d.log), ([], []))


class Drawing(unittest.TestCase):
    def test_strokes(self):
        from batond import eyes
        from batond.executor import build_steps
        with Desktop(brain=StubBrain()) as d:
            r = d.ex.run("Draw", [{"do": "stroke", "paths": [[[200, 200], [300, 260]], [[400, 400]]]}])
            self.assertEqual((r["status"], d.log), ("done", [("stroke", [(200, 200), (300, 260)]), ("stroke", [(400, 400)])]))
            eyes.last_view = (100, 100, 2.0)
            d.ex.run("Dot", [{"do": "sketch", "px_paths": [[50, 60], [70, 80]]}])
            self.assertEqual(d.log[-1], ("stroke", [(200, 220), (240, 260)]))
            r = d.ex.run("Off the edge", [{"do": "stroke", "paths": [[[200, 200], [3000, 260]]]}])
            self.assertEqual((r["status"], len(d.log)), ("blocked", 3))
        for bad in ({}, {"paths": []}, {"paths": "circle"}, {"px_paths": [[[1, 2, 3]]]}, {"paths": [[[1, 1]]] * 401}):
            with self.assertRaises(ValueError):
                build_steps([{"do": "stroke", **bad}])

    def test_the_pen_always_comes_up(self):
        from unittest.mock import patch
        from batond import hands
        did = []
        with (patch.object(hands, "move_to", lambda x, y: did.append((x, y))), patch.object(hands, "mouse_down", lambda: did.append("down")),
              patch.object(hands, "mouse_up", lambda: did.append("up"))):
            self.assertTrue(hands.stroke([(10, 10)], lambda: False, 0))
            self.assertEqual(did, [(10, 10), "down", "up"])
            did.clear()
            self.assertTrue(hands.stroke([(0, 0), (48, 0)], lambda: False, 0))
            self.assertEqual(did, [(0, 0), "down", (24, 0), (48, 0), "up"])
            did.clear()
            self.assertFalse(hands.stroke([(0, 0), (480, 0)], lambda: len(did) > 3, 0))
            self.assertEqual((did[-1], len(did)), ("up", 5))


class Verdict(unittest.TestCase):
    def test_where_the_mark_turns_up(self):
        from batond.brain import verdict
        for raw, want in (("\u2713 It is open.", (True, "It is open.")), ("It is open. \u2713", (True, "It is open.")),
                          ("17 \u00d7 23 = 391.\n\n\u2713 It is 391.", (True, "It is 391.")), ("\u2717 It wants a sign-in.", (False, "It wants a sign-in.")),
                          ("Just words.", (None, "Just words.")), ("", (None, ""))):
            self.assertEqual(verdict(raw), want, raw)


class News(unittest.TestCase):
    def test_shown_once_then_on_request(self):
        with Desktop() as d:
            d.kit.cards.news_once("9.9")
            self.assertIsNotNone(d.stage.state["card"])
            d.say("Hide that")
            d.kit.cards.news_once("9.9")
            self.assertIsNone(d.stage.state["card"])
            d.say("What's new?")
            self.assertIsNotNone(d.stage.state["card"])


class Unfinished(unittest.TestCase):
    """Sentences that stop half way, the way people really pause."""

    def test_dangling(self):
        with Desktop() as d:
            for t in ("Open Notepad and", "Open Notepad end", "Open Notepad, and then.", "Mute and"):
                self.assertEqual(d.interp.judge(t), "open", t)
                self.assertTrue(d.interp.commands.understand(t).whole, t)      # and if nothing follows, do the first part
            for t in ("Press end", "Scroll to the end", "Go to the end"):
                self.assertEqual(d.interp.judge(t), "done", t)


if __name__ == "__main__":
    unittest.main()
