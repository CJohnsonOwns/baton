"""What Baton does without the mouse, and who listens while it works.
On the make-believe desktop in sim.py: a pretend clipboard, a pretend Recycle Bin, folders in a scratch place.

    .venv\\Scripts\\python.exe -m unittest tests.test_rooms
"""
import asyncio
import threading
import time
import unittest

from unittest.mock import patch

from tests.sim import Ctx, Desktop, PuppetBrain, Win, rooms
from batond import brain, desk, direct, executor, eyes, server


def painting():
    return [Win("Untitled - Paint", "mspaint.exe", [("button", "Pencil"), ("button", "Fill"), ("button", "Blue"), ("button", "Green")]),
            Win("Inbox - Google Chrome", "chrome.exe", [("link", "Inbox"), ("link", "Compose")], "https://mail.example.com/inbox")]


def click(*names):
    return [{"do": "click", "target": n, "say": f"Pick {n}"} for n in names]


def tool(who, tool_name, *a, **k):
    out = asyncio.run(getattr(server, tool_name)(*a, ctx=who, **k))
    return out if isinstance(out, str) else out[0]


def until(what, seconds=5.0):
    end = time.monotonic() + seconds
    while not what() and time.monotonic() < end:
        time.sleep(0.01)
    return what()


class WithoutTheMouse(unittest.TestCase):
    """A text file is written directly, not by opening Notepad and typing."""

    def test_files(self):
        with Desktop(brain=PuppetBrain()) as d:
            me = Ctx(d.brain)
            d.brain.ask("write my notes")
            until(lambda: d.brain.req)
            self.assertIn("Wrote", tool(me, "file", "write", path="Documents/notes.txt", text="one\ntwo\n"))
            self.assertEqual((d.docs / "notes.txt").read_bytes(), b"one\r\ntwo\r\n")
            tool(me, "file", "append", path="notes.txt", text="three")
            tool(me, "file", "replace", path="Documents/notes.txt", find="two", text="2")
            self.assertIn("one\n2\nthree", tool(me, "file", "read", path="Documents/notes.txt").replace("\r\n", "\n"))
            self.assertIn("notes.txt:3: three", tool(me, "file", "find", path="Documents", text="THREE"))
            self.assertEqual(d.log, [])                             # nothing was opened, clicked or typed
            self.assertEqual(d.kit.work.items[-1]["files"], [str(d.docs / "notes.txt")])
            d.brain.answers("✓ Written")
            self.assertEqual(d.say("Undo what you just did"), "local")
            self.assertFalse((d.docs / "notes.txt").exists())

    def test_many_moves_and_back(self):
        with Desktop(brain=PuppetBrain()) as d:
            down = d.docs.parent / "Downloads"
            for n in ("a.pdf", "b.pdf", "c.txt"):
                (down / n).write_text(n)
            (d.docs / "PDFs").mkdir()
            (d.docs / "PDFs" / "b.pdf").write_text("another one")
            d.brain.ask("sort them")
            until(lambda: d.brain.req)
            said = tool(Ctx(d.brain), "file", "move", items=[["Downloads/a.pdf", "Documents/PDFs/"], ["Downloads/b.pdf", "Documents/PDFs/"]])
            self.assertIn("Moved 1 of 2", said)
            self.assertIn("already there", said)
            self.assertEqual((d.docs / "PDFs" / "b.pdf").read_text(), "another one")
            d.brain.answers("✓ Sorted")
            d.say("Undo what you just did")
            self.assertEqual(sorted(p.name for p in down.iterdir()), ["a.pdf", "b.pdf", "c.txt"])

    def test_what_stays_closed(self):
        with Desktop() as d:
            f = direct.Files([d.docs])
            (d.docs / "keys").mkdir()
            for path in ("../outside.txt", "C:/Windows/win.ini", "passwords.txt", ".env", "keys/server.pem", ".ssh/config", "a.txt:hidden"):
                with self.assertRaises(direct.No, msg=path):
                    f.place(path)
            for path in ("start.bat", "CLAUDE.md", "run.ps1"):
                f.place(path)
                with self.assertRaises(direct.No, msg=path):
                    f.write(path, "x")
            with self.assertRaises(direct.No):
                direct.Files([direct.ROOT]).write("config.toml", "[commands]")      # it can't approve commands for itself

    def test_a_key_it_was_not_shown_is_not_lost(self):
        key = "sk-ant-api03-" + "Xy9" * 12
        with Desktop() as d:
            (d.docs / "setup.txt").write_text(f"name: x\nkey {key}\n")
            f = direct.Files([d.docs])
            seen = f.read("setup.txt")
            self.assertNotIn(key[:20], seen)
            with self.assertRaises(direct.No):
                f.write("setup.txt", seen.split("\n", 1)[1])
            f.replace("setup.txt", "name: x", "name: y")
            self.assertIn(key, (d.docs / "setup.txt").read_text())

    def test_clipboard_and_commands(self):
        with Desktop(brain=PuppetBrain()) as d:
            rooms(d)
            d.brain.ask("copy that")
            until(lambda: d.brain.req)
            me = Ctx(d.brain)
            self.assertIn("copied earlier", tool(me, "clipboard", "read"))
            tool(me, "clipboard", "write", text="new")
            self.assertEqual(d.clip, "new")
            self.assertIn("none yet", tool(me, "command"))
            self.assertIn("no approved command", tool(me, "command", name="format c"))
            d.kit.commands_ok = direct.Commands({"say hello": ["cmd", "/c", "echo", "hello there"]})
            self.assertIn("hello there", tool(me, "command", name="say hello"))
            d.brain.answers("✓ ok")
            d.say("Undo what you just did")
            self.assertEqual(d.clip, "copied earlier")


class WhileItWorks(unittest.TestCase):
    """Not everything said in the middle of a job is about that job."""

    def busy(self, d, **k):
        """In the middle of a painting: the hands stand still, as they do from the first word somebody says."""
        chat = rooms(d, **k)
        d.say("Paint me a cat", wait=False)
        until(lambda: d.brain.req)
        self.queue = threading.Thread(target=lambda: setattr(self, "result", d.brain.plays("Paint", [{"do": "wait", "seconds": 0.6, "exact": True, "say": "Mix the paint"}] + click("Pencil", "Blue"))))
        self.queue.start()
        until(lambda: d.ex.busy())
        d.ex.hush(True)
        return chat

    def speak(self, d, words):
        how = d.interp.handle(words, "", None)
        d.ex.hush(False)
        return how

    def test_a_file_job_and_an_unrelated_question(self):
        """Both finish, and so does the painting."""
        ready = threading.Event()

        def worker(j):
            ready.wait(5)
            said = tool(Ctx(job=j), "file", "write", path="Documents/planets.txt", text="Mercury\nVenus")
            return "✓ The list is written\n- Mercury\n- Venus" if "Wrote" in said else "✗ " + said
        with Desktop(windows=painting(), brain=PuppetBrain()) as d:
            self.busy(d, table={"capital": "QUESTION: Canberra."}, work=worker)
            self.speak(d, "In the background, write a file with all the planets in it")
            self.assertTrue(until(lambda: d.stage.state["jobs"]))
            self.assertEqual([j["name"] for j in d.stage.state["jobs"]], ["Write a file with all the"])
            d.ex.hush(True)
            self.speak(d, "What's the capital of Australia?")
            self.assertTrue(until(lambda: "Canberra" in str(d.stage.state["bubble"]) or "Canberra" in str(d.stage.state["card"])))
            self.queue.join(8)
            self.assertEqual(self.result["status"], "done")
            self.assertEqual([e[1] for e in d.log if e[0] == "click"], ["Pencil", "Blue"])
            self.assertEqual(d.brain.messages(), 1)                 # the painter never heard about any of it
            ready.set()
            self.assertTrue(until(lambda: not d.kit.back.working()))
            self.assertTrue(until(lambda: d.stage.state["card"]))
            self.assertIn("Mercury", str(d.stage.state["card"]))
            self.assertTrue((d.docs / "planets.txt").exists())
            d.brain.answers("✓ Painted")

    def test_a_separate_job_waits_its_turn(self):
        with Desktop(windows=painting(), brain=PuppetBrain()) as d:
            self.busy(d, table={"calculator": "NEXT"})
            self.speak(d, "Open the calculator and work out my rent")
            self.assertTrue(until(lambda: d.stage.state["next"]))
            self.queue.join(8)
            self.assertEqual((self.result["status"], d.brain.messages()), ("done", 1))
            d.brain.answers("✓ Painted")
            self.assertTrue(until(lambda: d.brain.messages() == 2))
            self.assertIn("work out my rent", d.brain.told())
            self.assertEqual([j["words"] for j in d.kit.work.items], ["Paint me a cat", "Open the calculator and work out my rent"])

    def test_a_correction_still_reaches_it_at_once(self):
        with Desktop(windows=painting(), brain=PuppetBrain()) as d:
            chat = self.busy(d)
            self.speak(d, "Make it green instead")
            self.assertTrue(until(lambda: any("Make it green" in str(m) for l in d.brain.lines for m in l.told) or d.brain._next))
            self.queue.join(8)
            self.assertEqual((self.result["status"], chat.told), ("cancelled", []))     # and nobody had to be asked where it belongs

    def test_no_answer_from_the_desk_is_a_change(self):
        with Desktop(windows=painting(), brain=PuppetBrain()) as d:
            chat = self.busy(d)
            self.speak(d, "Some sunshine over the hills")
            self.queue.join(8)
            self.assertEqual((self.result["status"], len(chat.told)), ("cancelled", 1))
            self.assertIn("Paint me a cat", chat.told[0])
            self.assertIn("→ now Mix the paint", chat.told[0])

    def test_stop_drops_what_was_waiting(self):
        with Desktop(windows=painting(), brain=PuppetBrain()) as d:
            self.busy(d, table={"calculator": "NEXT"})
            self.speak(d, "Open the calculator for me")
            until(lambda: d.stage.state["next"])
            d.say("Stop")
            self.queue.join(8)
            self.assertEqual((self.result["status"], d.stage.state["next"], d.brain.messages()), ("cancelled", [], 1))

    def test_sorting_by_words(self):
        for words, want in (("In the background look up the best folding bikes", ("background", "web", "look up the best folding bikes")),
                            ("Sort my downloads folder in the background", ("background", "files", "Sort my downloads folder")),
                            ("While you're doing that, find out when the library opens", ("background", "web", "find out when the library opens")),
                            ("When you're done, open Spotify", ("next", "", "open Spotify")), ("Open Spotify after that", ("next", "", "Open Spotify")),
                            ("Make the sky darker", ("change", "", "")), ("No, the other one", ("change", "", "")), ("How tall is Everest?", None)):
            self.assertEqual(desk.plainly(words), want and desk.Sorted(*want), words)
        self.assertEqual(desk.read("BACKGROUND web: find a good lasagne recipe", "x"), desk.Sorted("background", "web", "find a good lasagne recipe"))
        self.assertEqual(desk.read("BACKGROUND files | Packing list | write a packing list", "x"), desk.Sorted("background", "files", "write a packing list", "Packing list"))
        self.assertEqual(desk.read("I think it is a change", "x").what, "change")


class WhenThis(unittest.TestCase):
    """"When this happens, do that", with nobody waiting and no model asked meanwhile."""

    def start(self, d, **k):
        rooms(d)
        d.brain.ask("tell me when")
        until(lambda: d.brain.req)
        said = tool(Ctx(d.brain), "when", "add", **k)
        d.brain.answers("✓ I'll tell you")
        return said

    def test_a_download(self):
        with Desktop(brain=PuppetBrain()) as d:
            down = d.docs.parent / "Downloads"
            (down / "old.zip").write_text("x")
            self.assertIn("Looking out", self.start(d, name="The download is ready", file="Downloads/*.zip"))
            (down / "new.zip.crdownload").write_text("half")
            time.sleep(0.2)
            self.assertNotIn("ready", str(d.stage.state["bubble"]))
            (down / "new.zip.crdownload").rename(down / "new.zip")
            self.assertTrue(until(lambda: "The download is ready" in str(d.stage.state["bubble"])))
            self.assertEqual((d.kit.whens.items, d.brain.messages()), ([], 1))
            self.assertTrue(until(lambda: d.kit.whens._thread is None))        # nothing is left running

    def test_words_in_a_window_and_then_something_to_do(self):
        with Desktop(brain=PuppetBrain()) as d:
            w = d.app("soffice")
            self.start(d, name="The export is done", window="LibreOffice", text="Export complete", do="Press Print page")
            time.sleep(0.2)
            self.assertEqual(d.brain.messages(), 1)
            w.els.append(["text", "Export complete"])
            self.assertTrue(until(lambda: d.brain.messages() == 2))
            self.assertIn('The user said: "Press Print page"', d.brain.told())
            self.assertIn("The export is done", d.brain.told())

    def test_a_window_that_closes(self):
        with Desktop(brain=PuppetBrain()) as d:
            self.assertIn("nothing to wait for", self.start(d, name="x", window="GIMP", closed=True))
            self.start(d, name="Chrome is closed", window="Chrome", closed=True)
            d.windows.remove(d.app("chrome"))
            self.assertTrue(until(lambda: "Chrome is closed" in str(d.stage.state["bubble"])))


class FreshEyes(unittest.TestCase):
    """A drawing is compared with what was asked for before it is called done."""

    def drawn(self, d, says):
        asked = []

        class Judge:
            def __init__(self, *a):
                pass

            def ask(self, text, pictures=(), **k):
                asked.append((text, len(pictures)))
                return says.pop(0)

            def close(self):
                pass
        with patch.object(brain, "Chat", Judge), patch.object(eyes, "glance", lambda *a, **k: b"jpeg"):
            d.brain.ask("Draw a house with a red door")
            until(lambda: d.brain.req)
            d.brain.plays("Draw", [{"do": "stroke", "paths": [[[200, 200], [240, 240]]]}])
            d.brain.answers("✓ The house is drawn")
            until(lambda: d.brain.messages() == 2 or d.brain.state == "idle")
            if d.brain.state != "idle":
                self.assertIn("The door is not red", d.brain.told())
                self.assertEqual(d.brain.pictures(), 1)
                self.assertNotIn("The house is drawn", str(d.stage.state["bubble"]))
                d.brain.answers("✓ The house has a red door now")
                until(lambda: d.brain.state == "idle")
        return asked

    def test_it_is_put_right_first(self):
        with Desktop(windows=painting(), brain=PuppetBrain()) as d:
            asked = self.drawn(d, ["FIX: The door is not red. Fill it in, middle of the house", "PASS"])
            self.assertEqual(len(asked), 2)
            self.assertIn("Draw a house with a red door", asked[0][0])
            self.assertIn("red door now", str(d.stage.state["bubble"]))
            self.assertEqual(d.kit.work.items[-1]["state"], "done")

    def test_no_judge_no_delay(self):
        with Desktop(windows=painting(), brain=PuppetBrain()) as d:
            self.drawn(d, [None])
            self.assertIn("The house is drawn", str(d.stage.state["bubble"]))


class Routines(unittest.TestCase):
    """What has worked three times is kept, and one bad day doesn't erase it."""

    def test_three_times(self):
        with Desktop(brain=PuppetBrain()) as d:
            steps = [{"do": "focus", "target": "Chrome"}, {"do": "click", "target": 'link "Compose"'}]
            d.kit.memory.learn("start a new email", "", [{"goal": "New email", "steps": steps}], "")
            for _ in range(3):
                d.app("chrome").els[0] = ["link", "Compose"]
                d.say("Start a new email")
            self.assertIn("a routine now", str(d.stage.state["bubble"]))
            d.app("chrome").els[:] = [["link", "Something else"]]
            for left in (1, 0):
                with patch.object(executor.Step, "timeout", 0.2):
                    d.say("Start a new email")
                self.assertEqual(len(d.kit.memory.items), left)


class TheBackRoom(unittest.TestCase):
    def test_each_kind_has_only_its_own_tools(self):
        """What a web page says must never reach your files, and what is in your files must never reach the web."""
        with Desktop(brain=PuppetBrain()) as d:
            hold = threading.Event()
            rooms(d, work=lambda j: hold.wait(5) and "✓ ok")
            (d.docs / "diary.txt").write_text("private")
            for kind in ("web", "files", "web"):
                d.kit.back.start("do it", kind)
            web, files, other = d.kit.back.working()
            self.assertIn("outside the folders", tool(Ctx(job=web), "file", "read", path=str(d.docs / "diary.txt")))
            self.assertIn("Wrote", tool(Ctx(job=web), "file", "write", path="found.md", text="x"))
            self.assertTrue((web.folder / "found.md").exists())
            self.assertIn("private", tool(Ctx(job=files), "file", "read", path="Documents/diary.txt"))
            self.assertIn("outside the folders", tool(Ctx(job=other), "file", "read", path=str(web.folder / "found.md")))
            for j in (web, files):
                talk = d.kit.back._talk(j)
                self.assertEqual((talk.more["web"], talk.more["tools"]), (j is web, ("file",)))
                self.assertIn("background work", tool(Ctx(job=j), "run", "x", click("Send")))
                for other_way, args in (("clipboard", ("read",)), ("command", ()), ("when", ("list",))):
                    self.assertIn("background work", tool(Ctx(job=j), other_way, *args), other_way)
            self.assertEqual(d.log, [])
            self.assertIn("already running", d.kit.back.start("one more", "web")[1])
            self.assertEqual(d.say("Cancel all background jobs"), "local")
            self.assertEqual(d.kit.back.working(), [])
            hold.set()

    def test_cancel_one_by_name(self):
        with Desktop(brain=PuppetBrain()) as d:
            hold = threading.Event()
            rooms(d, work=lambda j: hold.wait(5) and "✓ ok")
            d.kit.back.start("find bikes", "web", "Folding bikes")
            d.kit.back.start("sort downloads", "files", "Downloads")
            self.assertEqual(d.say("Cancel the bikes search"), "local")
            self.assertEqual([j.title for j in d.kit.back.working()], ["Downloads"])
            hold.set()
            until(lambda: not d.kit.back.working())
            self.assertEqual({j.title: j.state for j in d.kit.back.items}, {"Folding bikes": "stopped", "Downloads": "done"})


if __name__ == "__main__":
    unittest.main()
