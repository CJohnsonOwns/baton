"""Jobs that survive a stop, a restart and a change of model; and the things Baton does without the mouse.
On the make-believe desktop in sim.py, with the test speaking for the model.

    .venv\\Scripts\\python.exe -m unittest tests.test_jobs
"""
import asyncio
import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tests.sim import Ctx, Desktop, PuppetBrain, Win
from batond import eyes, server
from batond.grammar import carrying_on


def painting():
    return [Win("Untitled - Paint", "mspaint.exe", [("button", "Pencil"), ("button", "Fill"), ("button", "Blue"), ("button", "Green")]),
            Win("Inbox - Google Chrome", "chrome.exe", [("link", "Inbox"), ("link", "Compose")], "https://mail.example.com/inbox")]


def click(*names):
    return [{"do": "click", "target": n, "say": f"Pick {n}"} for n in names]


def tool(d, name, *a, **k):
    out = asyncio.run(getattr(server, name)(*a, ctx=Ctx(d.brain), **k))
    return out if isinstance(out, str) else out[0]


class CarryingOn(unittest.TestCase):
    """C1, C2. Two paintings were left unfinished, and all that was left of them was a line each."""

    def setUp(self):
        self.tmp = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)

    def desk(self, **k):
        return Desktop(windows=painting(), brain=PuppetBrain(), data=self.data, **k)

    def asked(self, d, n):
        end = time.monotonic() + 5
        while d.brain.messages() < n and time.monotonic() < end:
            time.sleep(0.01)
        self.assertGreaterEqual(d.brain.messages(), n)
        while d.brain.req is None and time.monotonic() < end:
            time.sleep(0.01)

    def half_done(self, d):
        """A painting with a plan of three stages, stopped in the middle of the second."""
        d.say("Paint me a cat in the snow, in blue and green")
        self.asked(d, 1)
        tool(d, "job", "plan", steps=["Draw the outline of the cat", "Colour it blue", "Add green grass"], title="Cat in the snow", done_when="a blue cat stands on green grass")
        d.brain.plays("Draw the outline", click("Pencil"))
        tool(d, "job", "done", step="1")
        real = d.click

        def stop_here(button="left", count=1):
            real(button, count)
            d.interp.handle("Stop", "", None)
        with patch("batond.hands.click", stop_here):
            r = d.brain.plays("Colour it", click("Fill", "Blue"))
        self.assertEqual(r["status"], "cancelled")
        self.assertEqual(d.brain.state, "idle")

    def test_stop_restart_carry_on(self):
        with self.desk() as d:
            self.half_done(d)
        with self.desk() as d:                          # Baton has been restarted; nothing is left but the file
            self.assertEqual(d.brain.messages(), 0)
            self.assertEqual(d.say("Carry on"), "local")
            self.asked(d, 1)
            told = d.brain.told()
            for words in ("Paint me a cat in the snow, in blue and green", "Cat in the snow", "a blue cat stands on green grass", "1. ✓ Draw the outline",
                          "2. → next: Colour it blue", "3. · Add green grass", "Pick Blue", "The user stopped"[:8], "Screen now:"):
                self.assertIn(words, told)
            never_ran = told.split("These steps of it never ran: ")[1].splitlines()[0]
            self.assertEqual([s["target"] for s in json.loads(never_ran)], ["Blue"])
            self.assertEqual(d.brain.plays("Colour it", click("Blue"))["status"], "done")
            tool(d, "job", "done", step="2, 3")
            d.brain.answers("✓ The cat is blue and stands on the grass")
            job = d.kit.work.items[-1]
            self.assertEqual((job["state"], job["words"], len(d.kit.work.items)), ("done", "Paint me a cat in the snow, in blue and green", 1))
            self.assertIsNone(d.kit.work.find())

    def test_closed_in_the_middle_of_a_queue(self):
        """No goodbye at all: the power went."""
        with self.desk() as d:
            d.say("Paint me a cat")
            self.asked(d, 1)
            seen = []
            keep = d.ex.on_step
            d.ex.on_step = lambda it: (keep(it), d.kit.work.flush(), seen.append((self.data / "jobs.json").read_text("utf-8")))
            d.brain.plays("Start the cat", click("Pencil", "Blue", "Green"))
            half = seen[1]
        (self.data / "jobs.json").write_text(half, "utf-8")
        with self.desk() as d:
            job = d.kit.work.find("the cat")
            self.assertEqual(job["state"], "stopped")
            self.assertEqual([s["target"] for s in job["left"]], ["Green"])
            self.assertIn("Pick Pencil; Pick Blue", job["done"][-1])

    def test_which_job(self):
        with self.desk() as d:
            self.half_done(d)
            d.say("Write a letter to my landlord")
            self.asked(d, 2)
            d.brain.plays("Start", click("Inbox"))
            d.say("Stop")
            self.assertEqual(d.kit.work.find()["words"], "Write a letter to my landlord")
            self.assertIsNone(d.kit.work.find("the spreadsheet"))
            d.say("Carry on with the painting")
            self.asked(d, 3)
            self.assertIn("The job these words are about", d.brain.told())
            self.assertIn("cat in the snow", d.brain.told().split("Screen now:")[0])
            self.assertNotIn("landlord\"\nTitle", d.brain.told())

    def test_what_counts_as_carry_on(self):
        for words, about in (("carry on", ""), ("continue", ""), ("carry on where you left off", ""), ("pick up where we left off", ""), ("finish it", ""),
                             ("finish what you started", ""), ("continue with that job", ""), ("carry on with the painting", "the painting"), ("finish the letter", "the letter"),
                             ("go back", None), ("open notepad", None), ("finish", None)):
            self.assertEqual(carrying_on(words), about, words)

    def test_nothing_to_carry_on(self):
        with self.desk() as d:
            self.assertEqual(d.say("Carry on"), "upstream")

    def test_where_was_i(self):
        with self.desk() as d:
            self.half_done(d)
            d.front(d.app("chrome").hwnd)
            self.assertEqual(d.say("Where was I?"), "local")
            card = json.dumps(d.stage.state["card"], ensure_ascii=False)
            self.assertIn("Cat in the snow", card)
            self.assertIn("1 of 3 done", card)
            self.assertIn("Colour it blue", card)
            self.assertEqual(d.win().app, "mspaint.exe")            # and its window is back in front

    def test_the_bigger_model_gets_the_whole_record(self):
        """After a restart the hand-over still says what was tried."""
        with patch.object(eyes, "glance", lambda *a, **k: b"jpeg"):
            with self.desk() as d:
                self.half_done(d)
            with self.desk() as d:
                d.say("Get Sonnet to finish it")
                self.asked(d, 1)
                told = d.brain.told()
                self.assertIn("Sonnet", d.brain.line.nice)
                for words in ("Paint me a cat in the snow", "2. → next: Colour it blue", "✓ Pick Pencil", "Pick Blue"):
                    self.assertIn(words, told)
                self.assertEqual(d.brain.pictures(), 1)
                self.assertEqual(len(d.kit.work.items), 1)

    def test_passed_on_by_the_fast_one(self):
        with self.desk() as d:
            d.say("Paint me a cat")
            self.asked(d, 1)
            d.brain.plays("Try", click("Pencil"))
            d.brain.answers("PHONE opus: this needs a steady hand")
            self.asked(d, 2)
            self.assertIn("Opus", d.brain.line.nice)
            self.assertIn("✓ Pick Pencil", d.brain.told())
            self.assertIn("this needs a steady hand", d.brain.told())

    def test_finished_means_the_whole_plan(self):
        """"Done", with half of its own plan still open: it is sent back once, and nothing is shown before that."""
        with self.desk() as d:
            d.say("Paint me a cat and then a dog")
            self.asked(d, 1)
            tool(d, "job", "plan", steps=["The cat", "The dog"])
            d.brain.plays("The cat", click("Pencil"))
            tool(d, "job", "done", step="1")
            d.brain.answers("✓ Both are painted")
            self.assertEqual(d.brain.state, "thinking")
            self.assertIn("2. The dog", d.brain.told())
            self.assertNotIn("Both are painted", str(d.stage.state["bubble"]))
            tool(d, "job", "done", step="the dog")
            d.brain.answers("✓ Both are painted")
            self.assertEqual((d.brain.state, d.kit.work.items[-1]["state"]), ("idle", "done"))

    def test_limits_are_kept_mechanically(self):
        """Said once for the job; every queue of it is held to them."""
        with self.desk() as d:
            d.say("Tidy up my drawing but only in Paint, and don't send anything")
            self.asked(d, 1)
            tool(d, "job", "limits", only=["Paint"], never=["send"])
            self.assertEqual(d.brain.plays("Fine", click("Pencil"))["status"], "done")
            r = d.brain.plays("Not fine", [{"do": "focus", "target": "Chrome"}])
            self.assertEqual(r["status"], "blocked")
            self.assertIn("outside the limits", r["reason"])

    def test_every_stage_of_a_drawing_is_kept(self):
        """A picture after each stage, in the job's own folder."""
        with self.desk() as d, patch.object(eyes, "glance", lambda *a, **k: b"jpeg"):
            d.say("Draw a circle")
            self.asked(d, 1)
            for _ in range(2):
                tool(d, "run", "Draw", [{"do": "stroke", "paths": [[[200, 200], [240, 240]]]}])
            folder = Path(d.kit.work.items[-1]["folder"])
            self.assertEqual(sorted(p.name for p in folder.iterdir()), ["stage 01.jpg", "stage 02.jpg"])
            self.assertIn("Draw a circle", folder.name)

    def test_an_answer_to_its_question_is_the_same_job(self):
        with self.desk() as d:
            d.say("Pick a colour for me")
            self.asked(d, 1)
            d.brain.plays("Look", click("Pencil"))
            d.brain.answers("Blue or green?")
            d.say("The green one")
            self.asked(d, 2)
            d.brain.plays("Pick it", click("Green"))
            d.brain.answers("✓ Green it is")
            self.assertEqual([(j["words"], j["more"], j["state"]) for j in d.kit.work.items], [("Pick a colour for me", ["The green one"], "done")])

    def test_no_keys_in_the_file(self):
        key = "sk-ant-api03-" + "Xy9" * 12
        with self.desk() as d:
            d.windows[0].title = f"{key} - Paint"
            d.say("Tidy this up")
            self.asked(d, 1)
            d.brain.plays("Type", [{"do": "press", "keys": "ctrl+a", "say": f"Select {key}"}])
        self.assertNotIn(key[:20], (self.data / "jobs.json").read_text("utf-8"))


if __name__ == "__main__":
    unittest.main()
