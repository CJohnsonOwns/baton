"""Errands: a session hands over a job and gets one report, which has to be true. On the make-believe desktop, with the
test speaking for the quick model.

    .venv\\Scripts\\python.exe -m unittest tests.test_errand
"""
import json
import threading
import time
import unittest
from unittest.mock import patch

from tests.sim import Ctx, Desktop, Puppet, PuppetBrain, Session, StubBrain, Win, rooms
from batond import errand, server, wheel


def wins():
    return [Win("New order - Google Chrome", "chrome.exe", [("textbox", "Name", ""), ("textbox", "Date", ""), ("button", "Save"), ("button", "Send"), ("button", "Help")],
                "https://shop.example.com/new"),
            Win("Notes - Notepad", "notepad.exe", [("document", "Text editor", "buy milk"), ("button", "Print")])]


def saves(w, name):
    """What the page does: Save brings up a message, if there is a name."""
    if name == "Save" and w.app == "chrome.exe":
        ok = next(e for e in w.els if e[1] == "Name")[2]
        w.els = [e for e in w.els if e[0] != "text"] + [["text", "Order 4711 saved" if ok else "Name is missing"]]


FILL = [{"do": "fill", "target": 'textbox "Name"', "text": "Ada Kent", "say": "Fill in the name"}, {"do": "click", "target": "Save", "say": "Save it"}]
SAVED = "\u2713 The order for Ada Kent is saved, number 4711.\nSEEN: Order 4711 saved"


def until(what, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.01)
    return False


class World(Desktop):
    def __init__(self, brain=None, windows=None, open_all=False):
        super().__init__(windows=windows or wins(), brain=brain or StubBrain())
        self.on_click, self.open_all = saves, open_all

    def __enter__(self):
        super().__enter__()
        if self.open_all:
            rooms(self)
        self.p = Puppet(self)
        return self

    def clicked(self):
        return [e[1] for e in self.log if e[0] == "click"]


ASK = dict(goal="Make an order for Ada Kent and save it", details={"Name": "Ada Kent"}, where="New order")


class Reports(unittest.TestCase):
    """Is what it says true?"""

    def test_done(self):
        with World() as d:
            a = Session("a")
            got = a.start("errand", **ASK, done_when="it says the order is saved", limits="do not send")
            told = d.p.told()
            for words in ("Make an order for Ada Kent", "- Name: Ada Kent", "Where: New order", "finished when: it says the order is saved", "Limits: do not send", 'textbox "Name"', "Other windows:"):
                self.assertIn(words, told)
            self.assertEqual(d.stage.state["errand"]["who"], "Claude Code")
            seen = []
            d.ex.on_step = lambda *x: seen.append(d.stage.state["queue"]["who"]) if d.stage.state["queue"] else None
            receipt = d.p.plays("Fill in the order", FILL)
            self.assertIn("Order 4711 saved", receipt)
            d.p.answers(SAVED)
            got = got.answer()
            for words in ("status: done", "answer: The order for Ada Kent is saved, number 4711.", "seen on screen: Order 4711 saved", "what was carried out:",
                          'Fill in the order: \u2713 Fill in the name "Ada Kent"; \u2713 Save it', "screen now:", 'text "Order 4711 saved"'):
                self.assertIn(words, got)
            self.assertNotIn("not confirmed", got)
            self.assertNotIn("left:", got)
            self.assertIsNone(d.stage.state["errand"])
            self.assertTrue(set(seen) <= {"Errand for Claude Code"} and seen, seen)
            # It goes on from there with the numbers it was just shown.
            n = int(got.split('button "Send"')[0].rsplit("[", 1)[1].split("]")[0])
            self.assertIn("status: done", a.call("run", "Send it", [{"do": "click", "target": n}]))
            self.assertEqual(d.clicked(), ["Name", "Save", "Send"])

    def test_words_that_are_not_there(self):
        with World() as d:
            got = Session("a").start("errand", **ASK)
            d.p.plays("Fill in the order", FILL[:1])
            d.p.answers("\u2713 Saved.\nSEEN: Order 9 is stored")
            self.assertTrue(until(lambda: d.p.e.sent_back))
            self.assertIn("Order 9 is stored", d.p.told())
            d.p.answers("\u2713 Saved, really.\nSEEN: Order 9 is stored")
            got = got.answer()
            self.assertIn("status: unconfirmed", got)
            self.assertIn("not confirmed: what you say is on the screen isn't there", got)
            self.assertIn("Judge from the screen below", got)

    def test_sent_back_and_then_really_done(self):
        with World() as d:
            got = Session("a").start("errand", **ASK)
            d.p.plays("Fill in the order", FILL[:1])
            d.p.answers("\u2713 Saved.\nSEEN: Order 4711 saved")
            self.assertTrue(until(lambda: d.p.e.sent_back and len(d.p.lines[0].told) == 2))
            d.p.plays("Save it", FILL[1:])
            d.p.answers(SAVED)
            self.assertIn("status: done", got.answer())

    def test_what_was_there_already_shows_nothing(self):
        with World() as d:
            got = Session("a").start("errand", **ASK)
            d.p.plays("Fill in the order", FILL[:1])
            for _ in range(2):
                d.p.answers("\u2713 Done.\nSEEN: New order | Save")
                until(lambda: len(d.p.lines[0].told) == 2)
            got = got.answer()
            self.assertIn("status: unconfirmed", got)
            self.assertIn("before you did anything", got)

    def test_a_question_needs_no_clicks(self):
        with World() as d:
            got = Session("a").start("errand", goal="What is on my shopping list?", where="Notes")
            self.assertIn("That window is not in front", d.p.told())
            self.assertIn("buy milk", d.p.told())
            d.p.answers("\u2713 One thing: buy milk.\nSEEN: buy milk")
            got = got.answer()
            self.assertIn("status: done", got)
            self.assertIn("nothing was clicked or typed", got)

    def test_the_sessions_own_check(self):
        with World() as d:
            a = Session("a")
            for typed, status in ((FILL[1:], "not_done"), (FILL, "done")):
                got = a.start("errand", goal="Save the order", done_when={"text": "Order 4711 saved"})
                self.assertTrue(until(lambda: len(d.p.lines) == (1 if status == "not_done" else 2)))
                d.p.plays("Save", typed)
                d.p.answers("\u2713 Saved.\nSEEN: Name is missing")
                if status == "not_done":
                    self.assertTrue(until(lambda: d.p.e.sent_back))
                    d.p.answers("\u2713 Saved.\nSEEN: Name is missing")
                got = got.answer(12)
                self.assertIn(f"status: {status}", got)
                if status == "not_done":
                    self.assertIn("reason: the check for it fails", got)
                    self.assertIn("Name is missing", got.split("screen now:")[1])

    def test_blocked(self):
        with World() as d:
            got = Session("a").start("errand", **ASK)
            d.p.plays("Fill in the order", FILL[:1] + [{"do": "click", "target": "Approve", "say": "Approve it", "timeout": 0.2}, {"do": "click", "target": "Send", "say": "Send it"}])
            d.p.answers("\u2717 There is no way to approve it on this page.\nLEFT: approving and sending; there is no Approve button")
            got = got.answer()
            for words in ("status: not_done", "answer: There is no way to approve it", "\u2717 Approve it (could not find", "left: approving and sending; there is no Approve button",
                          "these steps did not run: Send it", "Go on from there yourself with run"):
                self.assertIn(words, got)
            self.assertNotIn("status: done", got)

    def test_done_right_after_a_stop(self):
        with World() as d:
            got = Session("a").start("errand", **ASK)
            d.p.plays("Fill in the order", FILL + [{"do": "click", "target": "Approve", "timeout": 0.2}])
            for n in (2, 3):
                d.p.answers(SAVED)
                until(lambda: len(d.p.lines[0].told) >= n)
            got = got.answer()
            self.assertIn("status: unconfirmed", got)
            self.assertIn('your last queue ("Fill in the order") was stopped', got)

    def test_a_detail_that_went_nowhere(self):
        with World() as d:
            got = Session("a").start("errand", goal="Make an order", details={"Name": "Ada Kent", "Date": "12 March", "Paid": True})
            d.p.plays("Fill in the order", FILL)
            for n in (2, 3):
                d.p.answers(SAVED)
                until(lambda: len(d.p.lines[0].told) >= n)
            got = got.answer()
            self.assertIn("status: unconfirmed", got)
            self.assertIn("these details never went in anywhere: Date", got)

    def test_a_report_without_a_mark(self):
        with World() as d:
            got = Session("a").start("errand", **ASK)
            d.p.answers("I think so.")
            self.assertTrue(until(lambda: d.p.e.sent_back))
            d.p.answers("Hard to say.")
            self.assertIn("status: not_done", got.answer())

    def test_stuck(self):
        with World() as d:
            got = Session("a").start("errand", **ASK)
            no = [{"do": "click", "target": "Approve", "timeout": 0.05}]
            said = [d.p.plays("Try", no) for _ in range(errand.STUCK + 2)]
            self.assertNotIn("Don't try again", said[1])
            self.assertIn("Don't try again: report where it stands", said[errand.STUCK - 1])
            self.assertTrue(said[-1].endswith(errand.OVER))
            got = got.answer()
            self.assertIn("status: not_done", got)
            self.assertIn("times in a row", got)

    def test_too_long_and_gone(self):
        with World() as d:
            a = Session("a")
            got = a.start("errand", **ASK)
            d.p.told()
            d.p.e.longest = 0.1
            self.assertIn("reason: it took longer than", got.answer())
            got = a.start("errand", **ASK)
            self.assertTrue(until(lambda: len(d.p.lines) == 2))
            d.p.told()
            d.p.lines[-1].out.put(None)
            self.assertIn("stopped unexpectedly", got.answer())
            got = a.start("errand", **ASK)
            self.assertTrue(until(lambda: len(d.p.lines) == 3))
            d.p.told()
            d.p.lines[-1].out.put({"type": "result", "result": "usage limit reached", "is_error": True})
            got = got.answer()
            self.assertIn("status: not_done", got)
            self.assertIn("Baton's driver could not go on: usage limit reached", got)

    def test_limits_hold_whatever_the_driver_does(self):
        with World() as d:
            got = Session("a").start("errand", **ASK, limits="Do not send it, just save")
            self.assertIn("status: blocked", d.p.plays("Send", [{"do": "click", "target": "Send"}]))
            self.assertEqual(d.clicked(), [])
            d.p.answers("\u2717 Not sent.\nLEFT: sending")
            self.assertIn("status: not_done", got.answer())

    def test_limits_in_words(self):
        for words, want in (("do not send", ["send"]), ("don't delete or buy anything", ["delete", "buy"]), ("send it to Bob", []), ("never pay; just fill it in", ["buy"]),
                            ("no posting", ["send"]), ("only the first page", []), ("leave it as a draft, without submitting", ["send"]), ("", [])):
            self.assertEqual(errand.limits_in(words)[1].get("never", []), want, words)
        self.assertEqual(errand.limits_in({"only": "notepad"})[1], {"only": ["notepad"]})
        with self.assertRaises(ValueError):
            errand.limits_in({"never": ["dance"]})
        self.assertIn("status: rejected", Session("a").call("errand", goal=" ") if self.on() else "")

    def on(self):
        d = World()
        d.__enter__()
        self.addCleanup(d.__exit__)
        return True


class Whose(unittest.TestCase):
    """The user first, then the session it is for; and nothing of it stays behind."""

    def test_stop(self):
        with World() as d:
            a, b = Session("a"), Session("b", "codex-mcp-client")
            for playing in (True, False):
                got = a.start("errand", **ASK)
                self.assertTrue(until(lambda: len(d.p.lines) == (1 if playing else 2)))
                d.p.told()
                if playing:
                    import threading
                    threading.Thread(target=lambda: d.p.plays("Wait", [{"do": "wait", "seconds": 6, "exact": True}] + FILL), daemon=True).start()
                    self.assertTrue(until(d.ex.busy))
                waiting = b.start("run", "B", [{"do": "click", "target": "Help"}])
                self.assertTrue(until(lambda: d.ex.wheel.waiting()))
                t = time.monotonic()
                d.say("Stop, that's the wrong one", wait=False)
                got = got.answer(2)
                self.assertLess(time.monotonic() - t, 1.5)
                self.assertIn("status: stopped", got)
                self.assertIn("reason: the user said stop", got)
                self.assertIn("Don't start it again", got)
                self.assertIn("nothing starts by itself", waiting.answer(2))
                self.assertEqual(d.clicked(), [])
                self.assertEqual(d.p.calls("run", "More", FILL), errand.OVER)
                self.assertEqual(d.brain.asked, [])
                self.assertEqual(d.clicked(), [])
            self.assertIn("that's the wrong one", got)

    def test_other_words_go_to_the_session(self):
        with World(brain=PuppetBrain(), open_all=True) as d:
            got = Session("a").start("errand", **ASK)
            d.p.plays("Fill in the order", FILL[:1])
            self.assertEqual(d.say("Actually make that one for my sister instead"), "upstream")
            got = got.answer(3)
            self.assertIn("status: user_said", got)
            self.assertIn('user_said: "Actually make that one for my sister instead"', got)
            self.assertIn("Their words come first", got)
            self.assertIsNone(d.brain.req)
            self.assertEqual(d.p.calls("look"), "This errand is over. Do nothing more, and reply with only: over")

    def test_nobody_on_the_line(self):
        """The session has got its "still going" and is not listening just now: then the user's words go where they always go."""
        with World() as d, patch.object(server, "_patience", lambda me: -9.8):
            a = Session("a")
            got = a.call("errand", **ASK)
            self.assertIn("status: still_going", got)
            self.assertIn('call errand(id="e1")', got)
            d.p.told()
            d.say("Find me a recipe for onion soup")
            self.assertEqual([x[0] for x in d.brain.asked], ["Find me a recipe for onion soup"])
            got = a.call("errand", id="e1")
            self.assertIn("status: user_said", got)
            self.assertIn("onion soup", got)

    def test_stop_and_more_with_nobody_on_the_line(self):
        with World() as d, patch.object(server, "_patience", lambda me: -9.8):
            Session("a").call("errand", **ASK)
            d.p.told()
            d.say("Stop. Find me a recipe for onion soup")
            self.assertEqual(d.p.e.state, "stopped")
            self.assertEqual([x[0] for x in d.brain.asked], ["Find me a recipe for onion soup"])

    def test_small_things_on_the_side(self):
        with World() as d:
            got = Session("a").start("errand", **ASK)
            d.p.told()
            d.say("Volume thirty")
            self.assertEqual(d.level, 30)
            self.assertTrue(got.going())
            d.p.plays("Fill in the order", FILL)
            d.p.answers(SAVED)
            self.assertIn("status: done", got.answer())

    def test_a_command_of_the_users_ends_it(self):
        with World() as d:
            got = Session("a").start("errand", **ASK)
            d.p.plays("Fill in the order", FILL[:1])
            d.say("Minimize chrome")
            got = got.answer(3)
            self.assertIn("status: user_said", got)
            self.assertIn("done about it already", got)
            self.assertIn("Notes - Notepad", got.split("screen now:")[1])
            self.assertEqual(d.app("chrome").state, "minimized")

    def test_the_mouse_taken(self):
        with World() as d:
            got = Session("a").start("errand", **ASK)
            d.p.told()
            d.kit.errands.after(d.p.e, {"status": "taken_over"})
            self.assertIn("status: taken_over", got.answer())

    def test_cancel_hang_up_and_a_cancelled_call(self):
        for how in ("cancel", "hang_up", "cancel_call", "ended"):
            with World() as d:
                a = Session("a")
                got = a.start("errand", **ASK)
                d.p.told()
                self.assertIn("busy", a.call("run", "Me too", FILL) if how == "cancel" else "busy")
                if how == "cancel":
                    self.assertIn("ancel", Session("a").call("cancel"))
                elif how == "ended":
                    d.ex.wheel.leave("a")
                else:
                    getattr(a, how)()
                got.answer(3)
                self.assertTrue(until(lambda: d.p.e.over.is_set(), 2), how)
                self.assertEqual(d.p.e.state, "cancelled", how)
                self.assertEqual(d.p.calls("run", "More", FILL), errand.OVER)
                self.assertEqual(d.clicked(), [])
                self.assertTrue(until(lambda: not d.p.lines[0].alive))
                self.assertEqual(list(d.docs.parent.glob("mcp-*.json")), [])           # its key is gone too

    def test_called_off_in_the_moment_it_begins(self):
        """Letting go of the wheel must not happen while its own lock is held: whoever is calling it off at that moment has
        the wheel's lock and wants this one, and then nobody would get the screen again."""
        with World() as d:
            w, free = d.ex.wheel, []
            take, errand_over = w.take, w.errand_over

            def taken(*a, errand=None, **k):
                no = take(*a, errand=errand, **k)
                errand.over.set()
                return no

            def let_go(e, soon=False):
                def other():
                    free.append(e.lock.acquire(timeout=0.5))
                    if free[-1]:
                        e.lock.release()
                t = threading.Thread(target=other)
                t.start()
                t.join()
                errand_over(e, soon)
            with patch.object(w, "take", taken), patch.object(w, "errand_over", let_go):
                Session("a").start("errand", **ASK).answer()
                self.assertTrue(until(lambda: free))
            self.assertEqual(free, [True])
            self.assertTrue(until(lambda: w.turn is None or w.turn.errand is None))
            self.assertEqual(d.p.lines, [])

    def test_nobody_comes_back(self):
        with World() as d, patch.object(server, "_patience", lambda me: -9.8), patch.object(errand, "ALONE", 0.3):
            self.assertIn("still_going", Session("a").call("errand", **ASK))
            self.assertTrue(until(lambda: d.p.e.over.is_set(), 4))
            self.assertEqual(d.p.e.why, "nobody came back for it")
            self.assertIn("You have no errand", Session("b").call("errand", id="e1"))      # and it isn't anybody else's

    def test_it_holds_the_wheel_from_end_to_end(self):
        with World() as d, patch.object(wheel, "IDLE", 0.3), patch.object(wheel, "AFTER", 0.1):
            a, b = Session("a"), Session("b", "codex-mcp-client")
            got = a.start("errand", **ASK)
            d.p.plays("Fill in the order", FILL[:1])
            waiting = b.start("run", "B", [{"do": "click", "target": "Help"}])
            self.assertTrue(until(lambda: d.stage.state["line"] == ["Codex"]))
            time.sleep(0.8)                                         # longer than a session may be quiet
            d.p.plays("Save it", FILL[1:])
            self.assertEqual(d.clicked(), ["Name", "Save"])
            self.assertIn("own errand is still going", a.call("run", "Me too", FILL))
            self.assertIn("still going", Session("a").call("errand", goal="Another one"))
            d.p.answers(SAVED)
            self.assertIn("status: done", got.answer())
            self.assertIn("status: done", waiting.answer())
            self.assertEqual(d.clicked(), ["Name", "Save", "Help"])

    def test_it_waits_for_its_turn(self):
        with World() as d, patch.object(server, "_patience", lambda me: -9.7):
            b = Session("b", "codex-mcp-client")
            b.call("run", "Help", [{"do": "click", "target": "Help"}])
            got = Session("a").call("errand", **ASK)
            self.assertIn("waiting for its turn: Codex has the screen", got)
            self.assertEqual(d.p.lines, [])
            self.assertIsNone(d.kit.errands.current)
            d.say("Find me a recipe for onion soup")                 # that has nothing to do with something that hasn't begun
            self.assertFalse(d.p.e.over.is_set())
            d.ex.wheel.leave("b")
            self.assertTrue(until(lambda: d.p.lines))

    def test_who_can_not_send_one(self):
        with World(brain=PuppetBrain(), open_all=True) as d:
            got = Session("a").start("errand", **ASK)
            d.p.told()
            for tool, k in (("errand", dict(goal="Another one")), ("undo", {}), ("say", None), ("file", dict(action="list", path="Documents")), ("command", {}), ("note", dict(action="add", text="x"))):
                if k is not None:
                    self.assertIn("not available to an errand", d.p.calls(tool, **k), tool)
            talk = d.p.lines[0]
            self.assertEqual((talk.model, talk.effort), ("a-quick-model", "low"))
            self.assertEqual((tuple(talk.more["tools"]), talk.more.get("web", False)), (("run", "look", "read", "see"), False))
            d.p.answers("\u2717 No.")
            got.answer()
            d.kit.desk.chat.table["Harlow"] = "NEXT"        # not about what that session is doing
            d.say("Put the Harlow bakery in my notes and tidy them up")
            self.assertTrue(until(lambda: d.brain.req is not None))
            import asyncio
            self.assertIn("not for you", asyncio.run(server.errand(ctx=Ctx(d.brain), goal="Do it for me")))
            job = d.kit.back.start("web", "Look something up", "x")
            job = getattr(job, "token", None) and job or d.kit.back.jobs[-1] if hasattr(d.kit.back, "jobs") else job
            if hasattr(job, "token"):
                self.assertIn("no screen", asyncio.run(server.errand(ctx=Ctx(job=job), goal="Do it for me")))

    def test_nothing_of_it_stays_with_the_users_own_requests(self):
        with World(brain=PuppetBrain(), open_all=True) as d:
            d.say("Put the Harlow bakery in my notes and tidy them up")
            self.assertTrue(until(lambda: d.brain.req is not None))
            d.brain.answers("\u2713 It is in there")
            self.assertTrue(until(lambda: d.brain.state != "thinking"))
            before = (json.dumps([d.kit.journal.entries, d.kit.journal.places], default=str), json.dumps(d.kit.memory.items, default=str), json.dumps(d.kit.work.items, default=str), d.kit.last_done, d.brain.messages())
            seen = dict(vars(d.brain.sight))
            got = Session("a").start("errand", **ASK)
            told = d.p.told()
            for theirs in ("Harlow", "bakery", "It is in there"):
                self.assertNotIn(theirs, told)
            d.p.plays("Fill in the order", FILL)
            d.p.answers(SAVED)
            self.assertIn("status: done", got.answer())
            self.assertEqual(before, (json.dumps([d.kit.journal.entries, d.kit.journal.places], default=str), json.dumps(d.kit.memory.items, default=str), json.dumps(d.kit.work.items, default=str), d.kit.last_done, d.brain.messages()))
            self.assertEqual(seen, dict(vars(d.brain.sight)))
            d.say("Open that page again and read me the prices on it")
            self.assertTrue(until(lambda: d.brain.messages() > before[-1]))
            self.assertNotIn("Ada Kent", d.brain.told().split("Screen now")[0])

    def test_its_plan_plays_as_it_is_written_and_only_once(self):
        with World() as d:
            got = Session("a").start("errand", **ASK)
            d.p.writes("Fill in the order", FILL)
            self.assertTrue(until(lambda: d.clicked() == ["Name", "Save"]))
            self.assertIn("status: done", d.p.plays("Fill in the order", FILL))
            self.assertEqual(d.clicked(), ["Name", "Save"])
            d.say("Stop")
            self.assertIn("status: stopped", got.answer())
            d.p.writes("More", [{"do": "click", "target": "Help"}])
            time.sleep(0.3)
            self.assertEqual(d.clicked(), ["Name", "Save"])

    def test_a_request_of_the_users_that_was_waiting(self):
        with World(brain=PuppetBrain(), open_all=True) as d:
            got = Session("a").start("errand", **ASK)
            d.p.told()
            d.brain.later("Tell me the time in Oslo")
            time.sleep(0.2)
            self.assertIsNone(d.brain.req)
            d.p.answers("\u2717 No.")
            got.answer()
            self.assertTrue(until(lambda: d.brain.req is not None))


if __name__ == "__main__":
    unittest.main()