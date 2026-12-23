"""One session at the wheel, over a real connection: real clients, each in a program of its own, on both generations of the
protocol, against the make-believe desktop. No model is asked.

    .venv\\Scripts\\python.exe -m unittest tests.test_wire
"""
import socket
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

from tests.sim import Desktop, StubBrain, Win
from batond import server, wheel

CLIENT = r"""
import asyncio, json, os, sys
from mcp.client.client import Client
from mcp_types import Implementation
async def main():
    async with Client(sys.argv[1], mode=sys.argv[2], client_info=Implementation(name=sys.argv[3], version="1")) as c:
        print(os.getpid(), flush=True)
        while line := (await asyncio.to_thread(sys.stdin.readline)).strip():
            tool, args = json.loads(line)
            r = await c.call_tool(tool, args)
            print(json.dumps("\n".join(getattr(x, "text", "") for x in r.content)), flush=True)
asyncio.run(main())
"""


class Client:
    def __init__(self, port, mode, name):
        self.p = subprocess.Popen([sys.executable, "-c", CLIENT, f"http://127.0.0.1:{port}/mcp", mode, name], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                  encoding="utf-8", creationflags=0x08000000)
        self.pid = int(self.p.stdout.readline())        # (python.exe in a .venv only starts the real one)

    def send(self, tool, **args):
        import json
        self.p.stdin.write(json.dumps([tool, args]) + "\n")
        self.p.stdin.flush()

    def answer(self):
        import json
        line = self.p.stdout.readline()
        return json.loads(line) if line else ""

    def call(self, tool, **args):
        self.send(tool, **args)
        return self.answer()

    def leave(self):
        """Say goodbye properly."""
        self.p.stdin.write("\n")
        self.p.stdin.flush()
        self.p.wait(10)
        self.shut()

    def crash(self):
        if self.p.poll() is None:
            subprocess.run(["taskkill", "/PID", str(self.p.pid), "/T", "/F"], capture_output=True, creationflags=0x08000000)
        self.p.wait(5)
        self.shut()

    def shut(self):
        for f in (self.p.stdin, self.p.stdout):
            try:
                f.close()
            except OSError:
                pass


def click(name):
    return [{"do": "click", "target": name}]


def until(what, timeout=6.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.02)
    return False


class Wire(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import uvicorn
        with socket.create_server(("127.0.0.1", 0)) as s:
            cls.port = s.getsockname()[1]
        cls.serve = uvicorn.Server(uvicorn.Config(server.app(), host="127.0.0.1", port=cls.port, log_level="error"))
        cls.thread = threading.Thread(target=cls.serve.run, daemon=True)
        cls.thread.start()
        assert until(lambda: cls.serve.started)

    @classmethod
    def tearDownClass(cls):
        cls.serve.should_exit = True
        cls.thread.join(8)

    def one(self, mode):
        with Desktop(windows=[Win("Orders - Notepad", "notepad.exe", [("document", "Text editor", ""), ("button", "Save"), ("button", "Print")])], brain=StubBrain()) as d, \
                patch.object(wheel, "IDLE", 60.0), patch.object(server, "_patience", lambda me: 8.0):
            clicks = lambda: [e[1] for e in d.log if e[0] == "click"]
            a, b = Client(self.port, mode, "claude-code"), Client(self.port, mode, "codex-mcp-client")
            try:
                self.assertIn("errand", a.call("run", goal="A", steps=click("Save")) and server.INSTRUCTIONS)
                turn = d.ex.wheel.at_it()
                self.assertEqual((turn.who.name, turn.who.pid), ("Claude Code", a.pid))          # known by its program, id or no id
                b.send("run", goal="B", steps=click("Print"))
                self.assertTrue(until(lambda: d.stage.state["line"] == ["Codex"]))
                self.assertIn("status: done", a.call("run", goal="A2", steps=click("Save")))
                self.assertEqual(clicks(), ["Save", "Save"])
                a.crash()                                       # in the middle of its job, without a word
                self.assertIn("status: done", b.answer())
                self.assertEqual(clicks(), ["Save", "Save", "Print"])
                # It crashes in the middle of a queue: that stops, and the wheel is free.
                b.send("run", goal="B2", steps=[{"do": "wait", "seconds": 20, "exact": True}] + click("Save"))
                self.assertTrue(until(d.ex.busy))
                b.crash()
                self.assertTrue(until(lambda: not d.ex.busy(), 4))
                c = Client(self.port, mode, "claude-code")
                try:
                    self.assertIn("status: done", c.call("run", goal="C", steps=click("Print")))
                    c.leave()
                finally:
                    c.crash()
                self.assertTrue(until(lambda: d.ex.wheel.take(wheel.Caller("z"), "z", 0) is None))   # goodbye frees it, or its program being gone
                self.assertEqual(clicks(), ["Save", "Save", "Print", "Print"])
            finally:
                a.crash()
                b.crash()

    def test_a_listener_that_went_away(self):
        """What is said after that goes to the next one, and isn't lost with it."""
        for mode in ("legacy", "auto"):
            with self.subTest(mode), Desktop(windows=[Win("notes - Notepad", "notepad.exe", [("button", "Save")])]) as d:
                a = b = None
                try:
                    a = Client(self.port, mode, "codex-mcp-client")
                    a.send("listen")
                    self.assertTrue(until(lambda: d.ex.listeners_waiting))
                    a.crash()
                    self.assertTrue(until(lambda: not d.ex.listeners_waiting, 4))
                    d.ex.hand_back("Tidy this up")
                    b = Client(self.port, mode, "claude-code")
                    self.assertIn('user_said: "Tidy this up"', b.call("listen"))
                finally:
                    for x in (a, b):
                        if x is not None:
                            x.crash()

    def test_a_web_page_gets_nothing(self):
        """Not from another site, and not from one that gave this PC a name of its own (DNS rebinding)."""
        import http.client

        def ask(how, path, **headers):
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            try:
                c.request(how, path, body="{}" if how == "POST" else None, headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **headers})
                return c.getresponse().status
            finally:
                c.close()
        evil = f"evil.example:{self.port}"
        for how, path in (("GET", "/stage"), ("GET", "/status"), ("POST", "/hear"), ("POST", "/overlay"), ("POST", "/mcp")):
            with self.subTest(path):
                self.assertEqual(ask(how, path, Host=evil), 421)
                if how == "POST":
                    self.assertEqual(ask(how, path, Origin="https://evil.example"), 403)
        for name in ("127.0.0.1", "localhost", "LOCALHOST"):
            self.assertEqual(ask("GET", "/status", Host=f"{name}:{self.port}"), 200)

    def test_sessions_with_an_id(self):
        self.one("legacy")

    def test_clients_without_one(self):
        self.one("auto")


if __name__ == "__main__":
    unittest.main()