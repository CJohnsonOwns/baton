"""Who gets what you say while a session is working for you?
On the make-believe desktop in sim.py: nothing real is touched, and no model is asked.

    .venv\\Scripts\\python.exe -m unittest tests.test_said
"""
import time
import unittest
from unittest.mock import patch

from tests.sim import Desktop, PuppetBrain, Session, StubBrain, Win, rooms
from batond import grammar, server
from batond.thinking import Thinking

SCREEN = "And then there was a screen a couple back where I saw you put the shop name, but you can mention me just by name too."
SLOW = [{"do": "wait", "seconds": 0.6, "exact": True}]


def wins():
    return [Win("Form - Google Chrome", "chrome.exe", [("textbox", "Name", ""), ("button", "Next"), ("button", "Submit")], "https://form.example.com/"),
            Win("Notes - Notepad", "notepad.exe", [("document", "Text editor", "")])]


def click(name):
    return [{"do": "click", "target": name, "say": f"Click {name}"}]


def until(what, seconds=4.0):
    end = time.monotonic() + seconds
    while not what() and time.monotonic() < end:
        time.sleep(0.01)
    return what()


def clicks(d):
    return [e[1] for e in d.log if e[0] == "click"]


class WhileItPlays(unittest.TestCase):
    def during(self, d, words, sure=None, steps=None, before=()):
        """Say it in the middle of a session's queue; returns (what was done with it, the receipt)."""
        going = Session("a").start("run", "Fill in the form", steps or SLOW + click("Next"))
        self.assertTrue(until(d.ex.busy))
        for w in before:
            d.interp.handle(w, sure=-0.8)
        how = d.interp.handle(words, sure=sure)
        return how, going.answer()

    def test_words_nobody_can_make_out(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            how, got = self.during(d, "And it may not.", -0.76)
            self.assertEqual((how, clicks(d), d.brain.asked), ("steer", ["Next"], []))
            self.assertIn("status: done", got)
            self.assertIn('overheard: "And it may not."', got)              # it is told, so it can still ask

    def test_the_same_words_said_clearly(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            how, got = self.during(d, "And it may not.", -0.2)
            self.assertEqual((how, clicks(d)), ("upstream", []))
            self.assertIn('user_said: "And it may not."', got)

    def test_an_objection_counts_however_it_was_heard(self):
        for words in ("No, the other one", "Not that one", "Wait, that's wrong", "Don't send it"):
            with self.subTest(words), Desktop(windows=wins(), brain=StubBrain()) as d:
                _, got = self.during(d, words, -0.8)
                self.assertIn("status: user_said", got)
                self.assertEqual(clicks(d), [])
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            self.assertIn("status: user_said", self.during(d, "No.", -0.2)[1])

    def test_small_talk(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            how, got = self.during(d, "Oh wow, nice!", -0.2)
            self.assertEqual((how, clicks(d)), ("steer", ["Next"]))
            self.assertIn("status: done", got)

    def test_talking_to_themselves(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            how, got = self.during(d, "Uh, sorry, no, I, I, I was talking to myself, uh, continue, just keep going what we were doing, ignore me.", -0.25, before=["And it may not."])
            self.assertEqual((how, clicks(d), d.brain.asked), ("steer", ["Next"], []))
            self.assertIn("they were not talking to you", got)
            self.assertIn('That goes for "And it may not."', got)

    def test_the_answer_to_batons_own_question(self):
        """Its small helper had asked something; the answer stopped the session that happened to be playing."""
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            d.kit.asked = time.monotonic() + 9
            how, got = self.during(d, "Leave the link as it is, and add my name.")
            self.assertEqual((how, clicks(d), [a[0] for a in d.brain.asked]), ("steer", ["Next"], ["Leave the link as it is, and add my name."]))
            self.assertIn("status: done", got)

    def test_it_broke_off(self):
        said = "The film is done processing, you can hit"
        with patch.object(grammar, "HOLD", 0.2), Desktop(windows=wins(), brain=StubBrain()) as d:
            how, got = self.during(d, said, steps=[{"do": "wait", "seconds": 1.5, "exact": True}])
            self.assertEqual(how, "held")
            self.assertIn(f'user_said: "{said}"', got)
            self.assertIn("note: They broke off there", got)
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            going = Session("a").start("run", "Fill in the form", [{"do": "wait", "seconds": 1.5, "exact": True}])
            self.assertTrue(until(d.ex.busy))
            d.interp.handle(said)
            d.interp.handle("submit.")
            self.assertIn(f'user_said: "{said} submit."', going.answer())

    def test_the_desk_is_asked_first(self):
        for answer, status, played in (("IGNORE", "done", ["Next"]), ("CHANGE", "user_said", []), (None, "user_said", []), ("STOP", "cancelled", []), ("NEXT", "user_said", [])):
            with self.subTest(answer), Desktop(windows=wins(), brain=PuppetBrain()) as d:
                chat = rooms(d, table={"kettle": answer})
                _, got = self.during(d, "Did you put the kettle on already", -0.2)
                self.assertIn(f"status: {status}", got)
                self.assertEqual(clicks(d), played)
                self.assertIn("Claude Code, another AI session", chat.told[0])
                self.assertIn("Fill in the form", chat.told[0])

    def test_an_errand_isnt_called_off_for_a_noise(self):
        from types import SimpleNamespace
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            told = []
            d.kit.errands = SimpleNamespace(current=SimpleNamespace(here=1, who=None, goal="x"), user_said=lambda *a, **k: told.append(a) or True, close=lambda: None)
            self.assertEqual(d.interp.handle("And it may not.", sure=-0.76), "steer")
            self.assertEqual(told, [])
            self.assertEqual(d.interp.handle("Use the blue form for it", sure=-0.76), "upstream")       # plain direction
            self.assertEqual(len(told), 1)


class WhileItThinks(unittest.TestCase):
    """Between two queues of a session. What was meant for it went to Baton's own helper, and it never heard a word."""

    def test_it_hears_it_before_anything_else(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            a = Session("a")
            a.call("run", "First page", click("Next"))
            self.assertEqual(d.say(SCREEN), "upstream")
            self.assertEqual(d.brain.asked, [])
            self.assertIn("Passed on to Claude Code", d.stage.state["bubble"]["text"])
            got = a.call("run", "Send it", click("Submit"))
            self.assertIn("status: user_said", got)
            self.assertIn(SCREEN, got)
            self.assertIn("screen now:", got)
            self.assertEqual(clicks(d), ["Next"])
            self.assertIn("status: done", a.call("run", "Send it", click("Submit"), last=True))     # once is enough
            self.assertEqual((clicks(d), d.brain.asked), (["Next", "Submit"], []))

    def test_or_with_whatever_it_calls_next(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            for tool, k in (("look", {}), ("read", {}), ("checked_run", dict(goal="x", steps=click("Submit"), view="v1"))):
                a = Session(tool)
                a.call("run", "First page", click("Next"))
                d.say(SCREEN)
                self.assertIn(SCREEN, a.call(tool, **k), tool)
                self.assertNotIn(SCREEN, a.call("look"), tool)
                a.call("cancel")
            self.assertNotIn("Submit", clicks(d))
            self.assertEqual(d.brain.asked, [])

    def test_only_that_session_hears_it(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            a, b = Session("a"), Session("b", "codex-mcp-client")
            a.call("run", "First page", click("Next"))
            d.say(SCREEN)
            self.assertNotIn(SCREEN, b.call("look"))
            self.assertIn(SCREEN, a.call("look"))

    def test_something_else_is_done_as_always(self):
        for answer in ("NEXT", "BACKGROUND web | Weather | the weather", "QUESTION: Canberra."):
            with self.subTest(answer), Desktop(windows=wins(), brain=PuppetBrain()) as d:
                chat = rooms(d, table={"umbrella": answer, "mention": "CHANGE"})
                a = Session("a")
                a.call("run", "First page", click("Next"))
                d.say("Do I need an umbrella in Denver")
                self.assertTrue(until(lambda: d.brain.req is not None))
                self.assertIn("umbrella", d.brain.told())
                self.assertIn("First page", chat.told[0])
                d.brain.answers("\u2713 No")
                self.assertTrue(until(lambda: d.brain.state != "thinking"))
                d.say(SCREEN)
                self.assertIn(SCREEN, a.call("look"))

    def test_a_command_is_still_done_at_once(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            Session("a").call("run", "First page", click("Next"))
            self.assertEqual(d.say("Minimize notepad"), "local")

    def test_it_never_comes_back(self):
        with patch.object(grammar, "HANDED", 0.3), Desktop(windows=wins(), brain=StubBrain()) as d:
            a = Session("a")
            a.call("run", "First page", click("Next"))
            d.say(SCREEN)
            self.assertTrue(until(lambda: d.brain.asked))
            self.assertEqual(d.brain.asked[0][0], SCREEN)
            self.assertNotIn(SCREEN, a.call("look"))

    def test_a_session_that_is_done_is_left_alone(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            Session("a").call("run", "First page", click("Next"), last=True)
            d.say(SCREEN)
            self.assertEqual([a[0] for a in d.brain.asked], [SCREEN])

    def test_stray_words_that_were_already_passed_on(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            a = Session("a")
            a.call("run", "First page", click("Next"))
            d.say("Where did I put my coffee")
            d.say("Sorry, I was talking to myself, keep going")
            got = a.call("run", "Send it", click("Submit"))
            self.assertIn("status: done", got)
            self.assertIn('That goes for "Where did I put my coffee"', got)
            self.assertEqual((clicks(d), d.brain.asked), (["Next", "Submit"], []))

    def test_they_take_over(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            a = Session("a")
            a.call("run", "First page", click("Next"))
            self.assertEqual(d.say("Cancel all the pending actions, I'm going to drive."), "local")
            self.assertIn("the user said stop", a.call("run", "Send it", click("Submit")))
            self.assertEqual((clicks(d), d.brain.asked), (["Next"], []))


class SomebodyIsThinking(unittest.TestCase):
    """The spark around the icon: on while anybody works out what to do next, and only then."""

    def test_a_session(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            t = Thinking(d.stage, d.ex, d.kit, d.interp)
            self.assertEqual(t.who(), "")
            a = Session("a")
            going = a.start("run", "First page", SLOW)
            self.assertTrue(until(lambda: d.ex.busy() and d.ex.cur.steps[0].status == "active"))
            self.assertEqual(t.who(), "")                                   # the hands are at work
            going.answer()
            self.assertEqual(t.who(), "Claude Code")
            with patch("batond.thinking.LINGER", 0.0):
                self.assertEqual(t.who(), "")                               # it may just as well be done
            a.call("run", "Send it", click("Submit"), last=True)
            self.assertEqual(t.who(), "")

    def test_baton_itself(self):
        with Desktop(windows=wins(), brain=PuppetBrain()) as d:
            t = Thinking(d.stage, d.ex, d.kit, d.interp)
            d.say("Tidy up my notes", wait=False)
            self.assertTrue(until(lambda: d.brain.req is not None))
            t.tell()
            self.assertEqual(d.stage.state["thinking"], "Baton")
            live = d.ex.begin("Tidying", owner="brain", **d.brain.terms())
            live.add({"do": "wait", "seconds": 0.3, "exact": True})
            self.assertTrue(until(lambda: d.ex.busy() and d.ex.cur.steps and d.ex.cur.steps[0].status == "active"))
            self.assertEqual(t.who(), "")
            self.assertTrue(until(lambda: d.ex.cur.steps[0].status == "done"))
            self.assertEqual(t.who(), "Baton")                              # its plan is still being written
            live.close()
            live.done.wait(3)
            d.brain.answers("\u2713 Tidied")
            self.assertTrue(until(lambda: d.brain.state != "thinking"))
            t.tell()
            self.assertEqual(d.stage.state["thinking"], "")

    def test_a_bigger_model_by_name(self):
        with Desktop(windows=wins(), brain=PuppetBrain()) as d:
            d.say("Get Opus to tidy up my notes", wait=False)
            self.assertTrue(until(lambda: d.brain.req is not None))
            self.assertIn("Opus", Thinking(d.stage, d.ex, d.kit, d.interp).who())
            d.brain.answers("\u2713 Tidied")


if __name__ == "__main__":
    unittest.main()
