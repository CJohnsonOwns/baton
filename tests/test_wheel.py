"""One session at the wheel: who may use the hands, who waits, and what they are told. On the make-believe desktop in sim.py.

    .venv\\Scripts\\python.exe -m unittest tests.test_wheel
"""
import asyncio
import time
import unittest
from unittest.mock import patch

from tests.sim import Desktop, PuppetBrain, Session, StubBrain, Win
from batond import server, wheel


def wins():
    return [Win("Orders - Notepad", "notepad.exe", [("document", "Text editor", ""), ("button", "Save"), ("button", "Print")]),
            Win("Shop - Google Chrome", "chrome.exe", [("link", "Orders"), ("link", "Stock"), ("button", "Export")], "https://shop.example.com/")]


def click(name, **k):
    return [{"do": "click", "target": name, "say": f"Click {name}", **k}]


SLOW = [{"do": "wait", "seconds": 0.5, "exact": True}]


def until(what, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.01)
    return False


class Turns(unittest.TestCase):
    def setUp(self):
        for name, value in (("IDLE", 0.8), ("AFTER", 0.2)):
            p = patch.object(wheel, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(server, "_patience", lambda me: 6.0)
        p.start()
        self.addCleanup(p.stop)

    def clicks(self, d):
        return [e[1] for e in d.log if e[0] == "click"]

    def test_a_job_is_more_than_one_queue(self):
        """The bug: between two queues of A, B slips in and moves things."""
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            a, b = Session("a"), Session("b", "codex-mcp-client")
            self.assertIn("status: done", a.call("run", "Save it", click("Save")))
            waiting = b.start("run", "Print it", click("Print"))
            self.assertTrue(until(lambda: d.stage.state["line"] == ["Codex"]))
            time.sleep(0.3)                                 # A thinks
            got = a.call("run", "Save again", click("Save"))
            self.assertIn("status: done", got)
            self.assertIn("waiting for the screen: Codex", got)
            self.assertEqual(self.clicks(d), ["Save", "Save"])
            self.assertIn("status: done", waiting.answer())     # A has gone quiet: B's turn, and B had seen nothing yet
            self.assertEqual(self.clicks(d), ["Save", "Save", "Print"])
            self.assertEqual(d.stage.state["line"], [])

    def test_looking_never_waits_and_counts_as_still_at_it(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            a, b = Session("a"), Session("b")
            going = a.start("run", "Take a while", SLOW)
            self.assertTrue(until(d.ex.busy))
            t = time.monotonic()
            self.assertIn("Save", b.call("look"))
            self.assertIn("Text editor", b.call("read", window="Orders"))
            self.assertLess(time.monotonic() - t, 0.4)
            going.answer()
            waiting = b.start("run", "Print it", [{"do": "open", "target": "notepad"}])
            for _ in range(4):                              # A only reads for longer than it may be quiet
                time.sleep(0.4)
                a.call("look")
                self.assertTrue(waiting.going())
            self.assertIn("status: done", waiting.answer())

    def test_in_order(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            order = []
            d.ex.on_receipt = lambda it, r: order.append(it.goal)
            Session("a").call("run", "A", click("Save"))
            late = []
            for name in "bcd":
                late.append(Session(name).start("run", name.upper(), click("Print"), last=True))
                self.assertTrue(until(lambda: len(d.ex.wheel.waiting()) == len(late)))
            for x in late:
                self.assertIn("status: done", x.answer())
            self.assertEqual(order, ["A", "B", "C", "D"])

    def test_last_lets_go_at_once(self):
        with Desktop(windows=wins(), brain=StubBrain()):
            Session("a").call("run", "A", click("Save"), last=True)
            t = time.monotonic()
            self.assertIn("status: done", Session("b").call("run", "B", click("Print")))
            self.assertLess(time.monotonic() - t, 0.7)

    def test_a_program_that_has_gone(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d, patch.object(wheel, "IDLE", 60.0):
            there = {7001, 7002}
            d.ex.wheel.alive = lambda pid: pid in there
            with patch.object(server, "owner_of_port", lambda port, ours: port):
                Session("a", pid=7001).call("run", "A", click("Save"))
                waiting = Session("b", pid=7002).start("run", "B", click("Print"))
                time.sleep(0.4)
                self.assertTrue(waiting.going())
                there.discard(7001)                         # crashed
                self.assertIn("status: done", waiting.answer(4))

    def test_a_session_that_ended(self):
        """DELETE on its session id, through the real wrapper."""
        with Desktop(windows=wins(), brain=StubBrain()) as d, patch.object(wheel, "IDLE", 60.0):
            Session("a").call("run", "A", click("Save"))
            waiting = Session("b").start("run", "B", click("Print"))
            self.assertTrue(until(lambda: d.ex.wheel.waiting()))

            async def inner(scope, receive, send):
                pass
            asyncio.run(server.Watched(inner)({"type": "http", "path": "/mcp", "method": "DELETE", "headers": [(b"host", b"127.0.0.1"), (b"mcp-session-id", b"a")]}, None, None))
            self.assertIn("status: done", waiting.answer(3))

    def test_a_useful_no(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d, patch.object(server, "_patience", lambda me: 0.3), patch.object(wheel, "IDLE", 60.0):
            Session("a", "codex-mcp-client").call("run", "Fill in the order", click("Save"))
            b, c = Session("b"), Session("c")
            no = b.call("run", "B", click("Print"))
            for words in ("status: busy", "Codex has the wheel", "Fill in the order", "you are next", "Don't call again straight away", "place in line is kept"):
                self.assertIn(words, no)
            self.assertEqual(self.clicks(d), ["Save"])
            with patch.object(server, "_patience", lambda me: 5.0):
                second = c.start("run", "C", click("Print", window="Orders"))
                self.assertTrue(until(lambda: d.ex.wheel.waiting()))
                first = b.start("run", "B", click("Export", window="Shop"))      # it had left, and its place was kept
                self.assertTrue(until(lambda: len(d.ex.wheel.waiting()) == 2))
                self.assertEqual([p.who.key for p in d.ex.wheel.waiting()], ["b", "c"])
                d.ex.wheel.leave("a")
                self.assertIn("status: done", first.answer())
                self.assertEqual(self.clicks(d), ["Save", "Export"])
                d.ex.wheel.leave("b")
                self.assertIn("status: done", second.answer())

    def test_old_picture(self):
        """B looked, waited, and A has changed the page meanwhile: B's plan is for a page that is gone."""
        with Desktop(windows=wins()[::-1], brain=StubBrain()) as d:
            a, b = Session("a", "codex-mcp-client"), Session("b")
            seen = b.call("look")
            number = int(seen.split('link "Stock"')[0].rsplit("[", 1)[1].split("]")[0])
            a.call("run", "Open the stock list", click("Stock"), last=True)
            n = len(d.log)
            for plan in ([{"do": "click", "target": number}], [{"do": "focus", "target": "Orders"}, {"do": "type", "text": "x"}]):
                got = b.call("run", "Go on", plan)
                self.assertIn("status: not_played", got)
                self.assertIn('Codex did "Open the stock list"', got)
                self.assertIn("This is the Stock page", got)
                self.assertEqual(d.log[n:], [])
                b_sight = server._sights["b"]
                b_sight.upto -= 1                       # the second plan: as if it had still not looked
                b_sight._whole.clear()
            b_sight.upto += 1
            self.assertIn("status: done", b.call("run", "Go on", click("Home")))       # it has the turn, and has seen it now
            # And one that begins by opening something new doesn't build on the old picture.
            a.call("run", "Something else", [{"do": "focus", "target": "Orders"}])
            self.assertIn("status: done", b.call("run", "A new note", [{"do": "open", "target": "notepad"}, {"do": "type", "text": "hi"}]))
            self.assertEqual(d.win().app, "notepad.exe")

    def test_checked_run_waits_too(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            a, b = Session("a"), Session("b")
            token = b.call("look").splitlines()[0].split("view=")[1].split()[0]
            a.call("run", "A", [{"do": "focus", "target": "Shop"}], last=True)
            got = b.call("checked_run", "B", click("Save"), token)
            self.assertIn("status: not_played", got)
            self.assertEqual(self.clicks(d), [])
            d.front(d.app("notepad").hwnd)
            token = b.call("look").splitlines()[0].split("view=")[1].split()[0]
            self.assertIn("status: done", b.call("checked_run", "B", click("Save"), token, last=True))

    # -- the user comes first ------------------------------------------------------------------------------
    def test_a_word_in_between(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            a = Session("a")
            a.call("run", "Save it", click("Save"))
            t = time.monotonic()
            self.assertEqual(d.say("Minimize notepad"), "local")
            self.assertLess(time.monotonic() - t, 1.0)          # nobody asked A
            got = a.call("run", "Print it", click("Print"))
            self.assertIn("status: not_played", got)
            self.assertIn("the user had Baton do", got)
            self.assertEqual(self.clicks(d), ["Save"])
            self.assertIn("Shop", got.split("screen now:")[1])
            d.say("Volume thirty")                              # that changes nothing on the screen
            self.assertIn("status: done", a.call("run", "Print it", [{"do": "focus", "target": "Orders"}] + click("Print")))

    def test_a_spoken_job_is_not_interrupted(self):
        """The driver that works for the user thinks between its queues too. No session gets in there."""
        with Desktop(windows=wins(), brain=PuppetBrain()) as d:
            d.say("Tidy up my orders", wait=False)
            self.assertTrue(until(lambda: d.brain.req is not None))
            d.brain.plays("First part", click("Save"))
            a = Session("a").start("run", "A", click("Export", window="Shop"))
            time.sleep(0.5)
            self.assertEqual(self.clicks(d), ["Save"])
            d.brain.plays("Second part", click("Print"))
            d.brain.answers("\u2713 Tidied")
            self.assertIn("status: done", a.answer())
            self.assertEqual(self.clicks(d), ["Save", "Print", "Export"])

    def test_stop_between_two_queues(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            a, b = Session("a"), Session("b")
            a.call("run", "Save it", click("Save"))
            waiting = b.start("run", "B", click("Print"))
            self.assertTrue(until(lambda: d.ex.wheel.waiting()))
            d.say("Stop")
            no = waiting.answer(1)
            self.assertIn("status: cancelled", no)
            self.assertIn("the user said stop while you were waiting", no)
            got = a.call("run", "Print it", click("Print"))
            self.assertIn("status: cancelled", got)
            self.assertIn("the user said stop after your last queue", got)
            self.assertEqual(self.clicks(d), ["Save"])
            self.assertEqual(d.stage.state["line"], [])
            self.assertIn("status: done", a.call("run", "Print it", click("Print")))       # they asked for it again

    def test_stop_in_a_queue_stops_the_line(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            going = Session("a").start("run", "A", [{"do": "wait", "seconds": 5, "exact": True}])
            self.assertTrue(until(d.ex.busy))
            waiting = Session("b").start("run", "B", click("Print"))
            self.assertTrue(until(lambda: d.ex.wheel.waiting()))
            d.say("Are you there? Stop please")
            self.assertIn("the user said stop", going.answer(2))
            self.assertIn("nothing starts by itself", waiting.answer(2))
            self.assertEqual(self.clicks(d), [])

    def test_a_session_that_listens_acts_for_the_user(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d, patch.object(wheel, "IDLE", 60.0):
            a, b, c = Session("a"), Session("b"), Session("c")
            hearing = a.start("listen", wait_seconds=5)
            self.assertTrue(until(lambda: d.ex.listeners_waiting))
            b.call("run", "B", click("Save"))
            waiting = c.start("run", "C", click("Save"))
            self.assertTrue(until(lambda: d.ex.wheel.waiting()))
            d.say("Do the thing with the printer")
            self.assertIn("Do the thing", hearing.answer())
            self.assertIn("status: done", a.call("run", "Print", click("Print")))          # in B's pause, and before C
            self.assertEqual(self.clicks(d), ["Save", "Print"])
            a.call("cancel")
            self.assertIn("status: done", waiting.answer())
            self.assertIn("status: not_played", b.call("run", "B", click("Save"), last=True) if d.ex.wheel.leave("c") else "")

    def test_listening_fits_the_program_that_calls(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d, patch.object(d.ex, "hear", side_effect=lambda t, gone: waits.append(t)):
            waits = []
            for name, more in (("claude-code", {}), ("codex-mcp-client", {}), ("something", {}), ("codex-mcp-client", {"wait_seconds": 270}), ("claude-code", {"wait_seconds": 9999})):
                self.assertIn("nothing_heard", Session(name, name).call("listen", **more))
            self.assertEqual(waits, [240, 50, 50, 270, 280])

    # -- who is who, and what is whose ------------------------------------------------------------------------
    def test_without_a_session_id(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d, patch.object(wheel, "IDLE", 60.0):
            with patch.object(server, "owner_of_port", lambda port, ours: port):
                d.ex.wheel.alive = lambda pid: True
                a, b = Session(None, "some-tool", pid=8001), Session(None, "other", pid=8002)
                self.assertIn("status: done", a.call("run", "A", click("Save")))
                self.assertEqual(d.ex.wheel.at_it().who.name, "Some tool")
                with patch.object(server, "_patience", lambda me: 0.2):
                    self.assertIn("status: busy", b.call("run", "B", click("Print")))        # told apart by the program they run in
                self.assertIn("status: done", a.call("run", "A", click("Save"), last=True))
            with patch.object(server, "owner_of_port", lambda port, ours: 0):                 # and when even that can't be told
                for _ in range(2):
                    self.assertIn("status: done", Session(None).call("run", "X", click("Print")))
                self.assertIsNone(d.ex.wheel.at_it())

    def test_cancel_and_undo_are_for_ones_own(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            a, b = Session("a"), Session("b")
            going = a.start("run", "A", [{"do": "type", "text": "from A", "say": "Type"}, {"do": "wait", "seconds": 1, "exact": True}], last=True)
            self.assertTrue(until(lambda: "from A" in d.typed))
            self.assertIn("left alone", b.call("cancel"))
            self.assertIn("status: done", going.answer())
            self.assertIn("nothing recent of yours", b.call("undo"))
            self.assertEqual(d.win().els[0][2], "from A")
            self.assertIn("Undone", a.call("undo"))
            self.assertEqual(d.win().els[0][2], "")

    def test_a_cancelled_call_stops_only_its_own_queue(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            a, b = Session("a"), Session("b")
            token = b.call("look").splitlines()[0].split("view=")[1].split()[0]
            going = a.start("run", "A", [{"do": "wait", "seconds": 1, "exact": True}])
            self.assertTrue(until(d.ex.busy))
            for tool, more in (("run", ()), ("checked_run", (token,))):
                waiting = b.start(tool, "B", click("Print"), *more)
                self.assertTrue(until(lambda: d.ex.wheel.waiting()))
                b.cancel_call()
                self.assertEqual(waiting.answer(2), "(cancelled)")
                self.assertTrue(until(lambda: not d.ex.wheel.waiting()))
            self.assertIn("status: done", going.answer())
            self.assertEqual(self.clicks(d), [])

    def test_hanging_up_in_the_middle(self):
        with Desktop(windows=wins(), brain=StubBrain()) as d:
            a = Session("a")
            going = a.start("run", "A", [{"do": "wait", "seconds": 6, "exact": True}] + click("Save"))
            self.assertTrue(until(d.ex.busy))
            a.hang_up()
            going.answer(2)
            self.assertTrue(until(lambda: not d.ex.busy(), 1))
            self.assertEqual(self.clicks(d), [])
            self.assertEqual(d.ex.wheel.turn.calls, 0)


class Windows(unittest.TestCase):
    """The two questions put to Windows itself."""

    def test_who_is_at_the_other_end(self):
        import os
        import socket
        with socket.create_server(("127.0.0.1", 0)) as s:
            port = s.getsockname()[1]
            with socket.create_connection(("127.0.0.1", port)) as c:
                self.assertEqual(wheel.owner_of_port(c.getsockname()[1], port), os.getpid())
        self.assertEqual(wheel.owner_of_port(1, 2), 0)

    def test_is_it_still_there(self):
        import os
        import subprocess
        import sys
        self.assertTrue(wheel.alive(os.getpid()))
        p = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE, creationflags=0x08000000)
        self.assertTrue(wheel.alive(p.pid))
        p.communicate(b"\n")
        self.assertFalse(wheel.alive(p.pid))

    def test_names(self):
        self.assertEqual([wheel.nice(n) for n in ("claude-code", "codex-mcp-client", "my_tool", "")], ["Claude Code", "Codex", "My tool", "A session"])


if __name__ == "__main__":
    unittest.main()