"""The rules this copy of Baton holds to, each with a test that fails when it is broken. See AGENTS.md."""
from __future__ import annotations

import ast
import json
import re
import sys
import threading
import time
import tomllib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from . import sim

ROOT = Path(__file__).resolve().parent.parent


class WaitsForAGo(unittest.TestCase):
    """What can't be undone waits for the user."""

    def play(self, d, steps, answer, after=0.4):
        d.ex.confirm = True
        d.ex.floor = lambda s: opened.append(s)
        opened, box = [], []
        t = threading.Thread(target=lambda: box.append(d.ex.run("Send it", steps)), daemon=True)
        t.start()
        end = time.monotonic() + 5
        while not (d.ex.cur and d.ex.cur.status == "waiting_go") and time.monotonic() < end and t.is_alive():
            time.sleep(0.01)
        self.assertEqual(d.ex.cur.status, "waiting_go")
        time.sleep(after)
        clicked = [x for x in d.log if x[0] == "click"]
        answer(d)
        t.join(5)
        self.assertTrue(box, "it never came back")
        self.assertEqual(clicked, [], "it clicked before anybody said go")
        return box[0], [x[1] for x in d.log if x[0] == "click"], opened

    SEND = [{"do": "focus", "target": "Inbox"}, {"do": "click", "target": 'button "Send"'}]

    def test_the_shipped_setting(self):
        self.assertIs(tomllib.loads((ROOT / "config.toml").read_text("utf-8"))["confirm_irreversible"], True)

    def test_go(self):
        with sim.Desktop() as d:
            got, clicks, opened = self.play(d, self.SEND, lambda d: d.say("go", wait=False))
            self.assertEqual((got["status"], clicks), ("done", ["Send"]))
            self.assertEqual(opened, [10.0, 0.0])       # no wake phrase needed for the answer, for a moment

    def test_stop(self):
        with sim.Desktop() as d:
            got, clicks, _ = self.play(d, self.SEND, lambda d: d.say("stop", wait=False))
            self.assertEqual((got["status"], clicks), ("cancelled", []))

    def test_their_own_click_counts(self):
        with sim.Desktop() as d:
            got, clicks, _ = self.play(d, self.SEND, lambda d: d.ex._on_click(d.cursor[0], d.cursor[1]))
            self.assertEqual((got["status"], clicks), ("done", []))      # they clicked it: not a second time

    def test_a_step_the_model_marked(self):
        with sim.Desktop() as d:
            got, clicks, _ = self.play(d, [{"do": "focus", "target": "Inbox"}, {"do": "click", "target": 'link "Compose"', "commit": True}], lambda d: d.say("yes", wait=False))
            self.assertEqual((got["status"], clicks), ("done", ["Compose"]))

    def test_nothing_else_waits(self):
        with sim.Desktop() as d:
            d.ex.confirm = True
            self.assertEqual(d.ex.run("Look", [{"do": "focus", "target": "Inbox"}, {"do": "click", "target": 'link "Compose"'}])["status"], "done")


class StartsNobodyElsesProgram(unittest.TestCase):
    """Baton never starts `claude`, `codex` or another vendor's program, and never uses its login. A plan is used only
    through a session the user opened."""

    # Every place that can start a program, and what for. A new one has to be written down here, by somebody who has read the rule.
    MAY_START = {
        ("batond/__main__.py", "spawn"): "the overlay",
        ("batond/atlas.py", "_start_apps"): "Windows' own list of installed apps",
        ("batond/direct.py", "run"): "a command the user wrote into config.toml",
        ("batond/executor.py", "_launch"): "what the user asked to have opened",
        ("batond/jobs.py", "end"): "taskkill",
        ("batond/jobs.py", "spawn"): "the one way in for the first and the third",
        ("voice/__main__.py", "synth"): "Windows' own voice, for the self-test",
        ("voice/waketest.py", "synth"): "the same, for the wake test",
    }
    STARTS = re.compile(r"^(?:subprocess\.(?:run|Popen|call|check_call|check_output)|jobs\.spawn|os\.(?:system|startfile|popen|exec\w*|spawn\w*)|asyncio\.create_subprocess_\w+|win32process\.CreateProcess|\w+\.ShellExecute\w*)$")

    def shipped(self):
        for folder in ("batond", "voice"):
            for p in sorted((ROOT / folder).glob("*.py")):
                if not p.name.startswith("test_"):
                    yield p.relative_to(ROOT).as_posix(), p.read_text("utf-8")

    def test_every_place_that_starts_a_program_is_known(self):
        found = set()
        for name, text in self.shipped():
            def walk(node, inside=""):
                for x in ast.iter_child_nodes(node):
                    here = x.name if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef)) else inside
                    if isinstance(x, ast.Call) and self.STARTS.match(ast.unparse(x.func)):
                        found.add((name, here))
                    walk(x, here)
            walk(ast.parse(text))
        self.assertEqual(found, set(self.MAY_START))

    def test_nothing_in_the_code_looks_for_their_programs_or_logins(self):
        signs = re.compile(r"""which\([^)]*(?:claude|codex)|["'](?:claude|codex)(?:\.exe|\.cmd|\.ps1)?["']\s*,\s*["'](?:-|exec|login|mcp)|stream-json|--append-system-prompt|--strict-mcp-config|setup-token
                               |CLAUDE_CODE_\w+|CLAUDE_CONFIG_DIR|CODEX_HOME|\.claude[\\/]|\.codex[\\/]|\.credentials\.json|codex[\\/]auth\.json|claude_agent_sdk|codex_sdk|claude\.ai/(?:oauth|login)""", re.X | re.I)
        rest = [(p.relative_to(ROOT).as_posix(), p.read_text("utf-8")) for p in (*ROOT.glob("*.ps1"), *(ROOT / "overlay").glob("*.js"), ROOT / "config.toml", *ROOT.glob("requirements*.txt"))]
        for name, text in [*self.shipped(), *rest]:
            self.assertIsNone(signs.search(text), f"{name}: {signs.search(text)}")

    def test_nothing_is_started_when_it_works(self):
        """The driver, its adviser, the desk, an errand and background work, each with somebody to talk to: not one program starts."""
        from .providers import Say, Use
        from .test_engine import World, until
        from batond import server
        from batond.__main__ import open_rooms
        from batond.brain import Brain
        from batond.engine import Tools
        from batond.wheel import Caller
        started, on = [], [True]
        sys.addaudithook(lambda what, args: started.append((what, args)) if on[0] and what in ("subprocess.Popen", "os.system", "os.startfile", "os.exec", "os.spawn", "os.posix_spawn", "_winapi.CreateProcess") else None)
        try:
            for kind in ("anthropic", "chatgpt"):
                no = [{"do": "click", "target": "Nowhere", "timeout": 0.05}]
                answers = [[Use("run", {"goal": "Try", "steps": no})], [Use("run", {"goal": "Again", "steps": no})], [Say("Tell the user it isn't there")], [Say("\u2717 It isn't there")], [Say("QUESTION It is noon")], [Say("\u2713 Sorted")],
                           [Say("\u2717 No.")]]
                with self.subTest(kind), World(kind, *answers) as w:
                    w.engine.tools = Tools()
                    w.book.data.setdefault("chatgpt", {})["background"] = True
                    b = Brain({"brain": {}}, server.stage, w.engine)
                    with sim.Desktop(brain=b) as d:
                        open_rooms(d.kit, {"brain": {}, "timer_sound": False}, b, d.ex, d.docs.parent)
                        b.ask("Press the button that is nowhere")
                        self.assertTrue(until(lambda: b.state == "idle", 20))
                        self.assertEqual(len(w.p.asked), 4)                             # the third was the adviser
                        d.kit.desk.warm()
                        self.assertTrue(until(lambda: d.kit.desk.chat is not None))
                        d.kit.desk.chat.ask("What time is it?")
                        d.kit.back.start("sort it", "files")
                        self.assertTrue(until(lambda: not d.kit.back.working()))
                        e = d.kit.errands.start(Caller("a", "Claude Code"), goal="Press Save")
                        self.assertTrue(e.over.wait(15))
                        d.kit.desk.close()
                        b.close()
                    self.assertGreaterEqual(len(w.p.asked), 7)
                    self.assertEqual(w.p.wrong, [])
        finally:
            on[0] = False
        self.assertEqual(started, [])


class WebAndFilesStayApart(unittest.TestCase):
    def test_no_conversation_has_both(self):
        """Whatever a page says, whoever read it can't get at the user's files. And the other way round."""
        from batond import backroom, brain, errand
        self.assertEqual({k: (v["web"], v["tools"]) for k, v in backroom.KINDS.items()}, {"web": (True, ("file",)), "files": (False, ("file",))})
        self.assertNotIn("file", errand.TOOLS)
        for name in ("brain", "errand", "desk"):                        # they work on the screen, or not at all: never on the web by themselves
            self.assertNotRegex((ROOT / "batond" / f"{name}.py").read_text("utf-8"), r"web\s*=\s*True")
        with sim.Desktop(brain=sim.PuppetBrain()) as d, TemporaryDirectory() as tmp:
            sim.rooms(d, work=lambda j: time.sleep(2) or "x")
            d.kit.back.start("look it up", "web")
            j = d.kit.back.working()[0]
            self.assertEqual(j.files.roots, [Path(j.folder)] if hasattr(j.files, "roots") else [])
            d.kit.back.cancel(every=True)


class APlanIsTheUsersOwn(unittest.TestCase):
    """With a ChatGPT plan nothing happens in the background until the user has said yes to that."""

    def test_nothing_alone_without_a_yes(self):
        with sim.Desktop(brain=sim.PuppetBrain()) as d:
            sim.rooms(d)
            d.brain.engine.alone = False
            good, why = d.kit.back.start("look it up", "web")
            self.assertFalse(good)
            self.assertIn("connect.ps1 background on", why)
            with self.assertRaisesRegex(ValueError, "has not allowed"):
                d.kit.errands.start(None, goal="Press Save")
            d.kit.whens.act("Tell me the weather", "It is noon.")
            time.sleep(0.2)
            self.assertEqual((d.brain.messages(), d.brain._later), (0, []))
            self.assertIn("Say it yourself", str(d.stage.state["bubble"]))


class SecretsStayWhereTheyAre(unittest.TestCase):
    def test_the_settings_have_no_place_for_one(self):
        text = (ROOT / "config.toml").read_text("utf-8")
        self.assertNotRegex(text, r"(?im)^\s*#?\s*\w*(?:api_?key|token|secret|password)\w*\s*=")

    def test_masked_before_it_is_sent(self):
        """A key on the screen reaches the model as a black bar, whatever way it goes."""
        key = "sk-ant-api03-" + "A1b2C3d4" * 6
        w = [sim.Win("Notes - Notepad", "notepad.exe", [("document", "Text editor", f"my key is {key}"), ("button", "Save")])]
        with sim.Desktop(windows=w, brain=sim.PuppetBrain()) as d:
            d.brain.ask("What does it say?")
            end = time.monotonic() + 5
            while not d.brain.messages() and time.monotonic() < end:
                time.sleep(0.01)
            self.assertIn("my key is", d.brain.told())
            self.assertNotIn(key, json.dumps(d.brain._rows(), default=str))


if __name__ == "__main__":
    unittest.main()
