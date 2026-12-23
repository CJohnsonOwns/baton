"""The conversation with a model, against providers that live on this PC (providers.py) and speak the real formats.

    .venv\\Scripts\\python.exe -m unittest tests.test_engine
"""
import base64
import json
import logging
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tests.providers import Cut, Error, Fault, Hold, MemoryVault, Provider, Say, Search, SignIn, Stop, Think, Use
from tests.sim import Desktop, Win
from batond import chatgpt, connect, server
from batond.engine import Engine, Got, Tools

SECRET = "sk-test-0123456789abcdefghij"


def until(what, timeout=8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.01)
    return False


class Bench:
    """Tools that only write down what they are asked."""

    def __init__(self):
        self.calls, self.gives, self.hold = [], None, None

    def names(self):
        return ["run", "see", "file"]

    def about(self, names):
        return [{"name": n, "description": f"It does {n}.", "parameters": {"type": "object", "properties": {"goal": {"type": "string"}}}} for n in names]

    async def call(self, name, args, headers):
        import asyncio
        self.calls.append((name, args, headers))
        while self.hold is not None and not self.hold.is_set():
            await asyncio.sleep(0.01)
        return self.gives or Got([("text", f"{name} is done")])


class World:
    """A provider, a connection to it, and an engine."""

    def __init__(self, kind, *answers, tools=None):
        self.kind, self.tools = kind, tools or Bench()
        self.p = SignIn(*answers) if kind == "chatgpt" else Provider(*answers)

    def __enter__(self):
        self.p.__enter__()
        self.tmp = TemporaryDirectory()
        root = self.p.root
        self.patches = [patch.dict(connect.WHERE, {"anthropic": root, "openai": root + "/v1", "chatgpt": root + "/v1"}),
                        patch.multiple(chatgpt, AUTH=root, ISSUER=root, API=root + "/v1")]
        for x in self.patches:
            x.start()
        self.book = connect.Book(Path(self.tmp.name), MemoryVault())
        if self.kind == "local":
            self.book.data["local"] = {"url": root + "/v1", "model": "llama"}
        elif self.kind == "chatgpt":
            chatgpt.Account(self.book).sign_in(show=self.p.browser)
        else:
            self.book.vault.put(self.kind, SECRET)
        self.book.use(self.kind)
        self.engine = Engine(self.book.link(), self.tools)
        return self

    def __exit__(self, *a):
        self.engine.close()
        for x in self.patches:
            x.stop()
        self.p.__exit__(*a)
        self.tmp.cleanup()

    def talk(self, model="a-model", effort="low", system="Be brief.", **more):
        return self.engine.talk(model, effort, system, **more)


def hear(talk, timeout=15):
    """Everything up to the result, and the result."""
    seen = []
    while True:
        ev = talk.next(timeout=timeout)
        if ev is None:
            return seen, None
        if ev["type"] == "result":
            return seen, ev
        seen.append(ev)


def written(seen):
    return "".join(e["event"]["delta"]["partial_json"] for e in seen if e["type"] == "stream_event" and e["event"]["type"] == "content_block_delta")


KINDS = ("anthropic", "openai", "chatgpt", "local")
PLAN = {"goal": "Save it", "steps": [{"do": "click", "target": "Save"}]}


class Wires(unittest.TestCase):
    """What is the same whoever is asked."""

    def each(self, *answers, kinds=KINDS, **k):
        for kind in kinds:
            with self.subTest(kind), World(kind, *answers, **k) as w:
                yield w
                self.assertEqual(w.p.wrong, [], kind)

    def test_an_answer_a_call_and_a_second_question(self):
        for w in self.each([Think(), Use("run", PLAN)], [Say("✓ It is "), Say("saved")], [Say("You are welcome")]):
            t = w.talk(tools=("run", "see"), headers={"x-who": "me"})
            t.send("Save it")
            seen, r = hear(t)
            self.assertEqual(json.loads(written(seen)), PLAN)
            starts = [e["event"]["content_block"] for e in seen if e["type"] == "stream_event" and e["event"]["type"] == "content_block_start"]
            self.assertEqual(starts, [{"type": "tool_use", "name": "run"}])
            self.assertEqual([e["event"]["type"] for e in seen if e["type"] == "stream_event"][-1], "content_block_stop")
            self.assertEqual(w.tools.calls, [("run", PLAN, {"x-who": "me"})])
            self.assertTrue(r["result"].startswith("✓ It is") if w.kind == "anthropic" else r["result"] == "saved", r["result"])
            self.assertEqual((r["is_error"], r["num_turns"], r["usage"]), (False, 2, {"in": 240, "cached": 200, "out": 60}))
            t.send("Thanks")
            self.assertEqual(hear(t)[1]["result"], "You are welcome")
            self.assertTrue(t.alive)
            t.close()
            self.assertEqual(hear(t), ([], None))
            _, headers, body = w.p.asked[-1]
            if w.kind == "anthropic":
                self.assertEqual([m["role"] for m in body["messages"]], ["user", "assistant", "user", "assistant", "user"])
                self.assertEqual(body["messages"][1]["content"][0], {"type": "thinking", "thinking": "", "signature": "signed-1-0"})      # given back as it came
                self.assertEqual((body["output_config"], body["system"][0]["text"], headers["authorization"]), ({"effort": "low"}, "Be brief.", "Bearer " + SECRET))
                self.assertTrue(all(x["eager_input_streaming"] for x in body["tools"]))
            else:
                self.assertEqual([x.get("type") or x["role"] for x in body["input"]][-6:], ["reasoning", "function_call", "function_call_output", "message", "message", "user"])
                self.assertIn("sealed-1-0", json.dumps(body["input"]))
                self.assertEqual(body["reasoning"], {"effort": "low"})
                self.assertEqual("instructions" in body, w.kind == "local")
            if w.kind == "chatgpt":                         # in a group, and what it called goes back with the group's name
                self.assertEqual([(x["type"], x["name"]) for x in body["tools"]], [("namespace", "baton")])
                self.assertEqual([x["namespace"] for x in body["input"] if x.get("type") == "function_call"], ["baton"])
            tools = body["tools"][0]["tools"] if w.kind == "chatgpt" else body["tools"]
            self.assertEqual([x.get("name") for x in tools], ["run", "see"])

    def test_nothing_is_changed_that_was_said_before(self):
        """The provider remembers what it has read by its first letters. Whatever is changed there is read, and paid for, again."""
        for w in self.each([Use("run", PLAN)], [Say("one")], [Say("two")], [Say("three")]):
            t = w.talk(tools=("run",))
            for words in ("a", "b", "c"):
                t.send(words)
                hear(t)
            rows = [b["messages"] if w.kind == "anthropic" else b["input"] for _, _, b in w.p.asked]
            for before, after in zip(rows, rows[1:]):
                self.assertEqual(json.dumps(before)[:-1], json.dumps(after)[:len(json.dumps(before)) - 1])
            fixed = [{k: v for k, v in b.items() if k not in ("messages", "input")} for _, _, b in w.p.asked]
            self.assertTrue(all(f == fixed[0] for f in fixed))
            t.close()

    def test_pictures_both_ways(self):
        jpeg = b"\xff\xd8 not really a picture"
        data = base64.b64encode(jpeg).decode()
        for w in self.each([Use("see", {})], [Say("A red door")]):
            w.tools.gives = Got([("text", "The window:"), ("jpeg", data)])
            t = w.talk(tools=("see",))
            t.send("What is this?", [("The window in front:", jpeg)])
            self.assertEqual(hear(t)[1]["result"], "A red door")
            first, second = (json.dumps(b.get("messages") or b["input"]) for _, _, b in w.p.asked)
            self.assertEqual((first.count(data), second.count(data)), (1, 2))
            self.assertIn("The window in front:", first)
            self.assertIn("The window:", second)
            t.close()

    def test_two_calls_in_one_answer(self):
        for w in self.each([Use("run", PLAN), Use("see", {})], [Say("Both")]):
            t = w.talk(tools=("run", "see"))
            t.send("Do both")
            self.assertEqual(hear(t)[1]["result"], "Both")
            self.assertEqual([c[0] for c in w.tools.calls], ["run", "see"])
            t.close()

    def test_a_call_waits_until_what_came_before_it_was_seen(self):
        """`run` joins the queue that the plan reader began. So the reader has to come first, always."""
        for w in self.each([Use("run", PLAN)], [Say("ok")]):
            t = w.talk(tools=("run",))
            t.send("Go")
            while t.next(timeout=10)["type"] != "assistant":
                self.assertEqual(w.tools.calls, [])
                time.sleep(0.002)
            hear(t)
            self.assertEqual(len(w.tools.calls), 1)
            t.close()

    def test_a_call_that_is_no_call(self):
        for w in self.each([Use("run", '{"goal": "Save it", "steps": [{"do": "cli')], [Use("launch", {})], [Say("✗ I could not")]):
            t = w.talk(tools=("run",))
            t.send("Go")
            self.assertEqual(hear(t)[1]["result"], "✗ I could not")
            self.assertEqual(w.tools.calls, [])                     # never a guess at what was meant
            said = json.dumps(w.p.asked[-1][2])
            self.assertIn("not valid JSON", said)
            self.assertIn("There is no tool called launch", said)
            t.close()

    def test_interrupted_while_it_writes(self):
        """It lets go at once, says so once, and the next answer knows what it had begun."""
        for kind in KINDS:
            gate = threading.Event()
            half = json.dumps(PLAN)[:40]
            with self.subTest(kind), World(kind, [Use("run", half), Hold(gate)], [Say("Fine")]) as w:
                t = w.talk(tools=("run",), live=True)
                t.send("Save it")
                got = ""
                while len(got) < 40:
                    ev = t.next(timeout=10)
                    got += ((ev.get("event") or {}).get("delta") or {}).get("partial_json", "")
                began = time.monotonic()
                t.interrupt()
                seen, r = hear(t)
                self.assertLess(time.monotonic() - began, 0.5)
                self.assertEqual((r["is_error"], r["why"]), (True, "interrupted"))
                t.send("Something else")
                self.assertEqual(hear(t)[1]["result"], "Fine")
                last = json.dumps(w.p.asked[-1][2], ensure_ascii=False)
                self.assertIn("The user interrupted you here", last)
                self.assertIn("writing this call to run", last)
                self.assertIn("Something else", last)
                self.assertEqual((w.p.wrong, w.tools.calls), ([], []))
                gate.set()
                t.close()

    def test_interrupted_while_a_tool_works(self):
        for w in self.each([Use("see", {}), Use("run", PLAN)], [Say("Fine")]):
            t, w.tools.hold = w.talk(tools=("run", "see")), threading.Event()
            t.send("Save it")
            self.assertTrue(until(lambda: w.tools.calls or not t._out.empty() and t.next(timeout=1) is None))
            t.interrupt()
            self.assertEqual(hear(t)[1]["why"], "interrupted")
            w.tools.hold.set()
            t.send("Something else")
            self.assertEqual(hear(t)[1]["result"], "Fine")          # (each call has its answer, or `wrong` would say so)
            self.assertEqual(len(w.tools.calls), 1)
            t.close()

    def test_a_break_is_tried_once_more_but_never_after_something_was_played(self):
        for w in self.each([Say("Hal"), Cut()], [Say("Whole")]):
            t = w.talk()
            t.send("Go")
            self.assertEqual(hear(t)[1]["result"], "Whole")
            t.close()
        for w in self.each([Cut()], [Cut()], [Say("too late")]):
            t = w.talk()
            t.send("Go")
            r = hear(t)[1]
            self.assertEqual((r["is_error"], r["why"], len(w.p.asked)), (True, "offline", 2))
            self.assertEqual(hear(t), ([], None))                   # that conversation is over, and says so
            self.assertFalse(t.alive)
            with self.assertRaises(RuntimeError):
                t.send("Hello?")
        for w in self.each([Use("run", '{"goal": "Save it", "steps": [{"do": "click"'), Cut()], [Use("run", PLAN)]):
            t = w.talk(tools=("run",), live=True)
            t.send("Go")
            self.assertEqual(hear(t)[1]["why"], "offline")
            self.assertEqual(len(w.p.asked), 1)                     # or the first steps would be done twice

    def test_refused_and_cut_off(self):
        for w, stop in ((w, s) for s in (Stop("refusal", "cyber"), Stop("max_tokens")) for w in self.each([Say("I"), s], kinds=("anthropic",))):
            t = w.talk()
            t.send("Go")
            r = hear(t)[1]
            self.assertEqual((r["is_error"], r["why"]), (True, "refused" if stop.reason == "refusal" else "cut"))
        for w, stop in ((w, s) for s in (Stop("content_filter"), Stop("max_output_tokens")) for w in self.each([Say("I"), s], kinds=("openai", "chatgpt", "local"))):
            t = w.talk()
            t.send("Go")
            r = hear(t)[1]
            self.assertEqual((r["is_error"], r["why"]), (True, "refused" if stop.reason == "content_filter" else "cut"))

    def test_half_a_plan_is_not_done_when_it_was_cut_off(self):
        """Its steps may have been played, but the call itself is not made: it was never finished."""
        for w in self.each([Use("run", PLAN), Stop("max_tokens")], kinds=("anthropic",)):
            t = w.talk(tools=("run",))
            t.send("Go")
            self.assertEqual((hear(t)[1]["why"], w.tools.calls), ("cut", []))

    def test_too_busy(self):
        busy = {"anthropic": Fault(429, {"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}}, {"retry-after": "0"}),
                "openai": Fault(429, {"error": {"code": "rate_limit_exceeded", "message": "slow down", "type": "requests", "param": None}}, {"retry-after-ms": "50"})}
        for kind in ("anthropic", "openai"):
            short = busy[kind]._replace(headers={"retry-after-ms": "50"})
            with self.subTest(kind), World(kind, short, [Say("Now")]) as w:
                t = w.talk()
                t.send("Go")
                self.assertEqual(hear(t)[1]["result"], "Now")       # a moment is worth waiting for
                t.close()
            with self.subTest(kind), World(kind, busy[kind]._replace(headers={"retry-after": "40"}), [Say("Now")]) as w:
                t, began = w.talk(), time.monotonic()
                t.send("Go")
                r = hear(t)[1]
                self.assertLess(time.monotonic() - began, 2)
                self.assertEqual((r["why"], len(w.p.asked)), ("limit", 1))
                self.assertIn("Try again in 40 seconds", r["result"])

    def test_what_goes_wrong_is_said_in_plain_words(self):
        a = lambda status, type, words="x": Fault(status, {"type": "error", "error": {"type": type, "message": words}})
        o = lambda status, code, words="x": Fault(status, {"error": {"code": code, "message": words, "type": "x", "param": None}})
        for kind, answers, why, words in (
                ("anthropic", [a(401, "authentication_error", "invalid x-api-key " + SECRET)], "key", "Connect again: .\\connect.ps1 anthropic"),
                ("anthropic", [a(400, "invalid_request_error", "Your credit balance is too low")], "credit", "no credit left"),
                ("anthropic", [a(404, "not_found_error", "model: a-model")], "model", "doesn't offer a-model"),
                ("anthropic", [a(529, "overloaded_error")] * 2, "busy", "overloaded"),
                ("anthropic", [[Say("I"), Error("overloaded_error")]] * 2, "busy", "overloaded"),
                ("anthropic", [[Say("I"), Error("api_error")]] * 2, "busy", "overloaded"),
                ("openai", [o(401, "invalid_api_key", "Incorrect API key provided: " + SECRET)], "key", "Connect again: .\\connect.ps1 openai"),
                ("openai", [o(429, "insufficient_quota")], "credit", "no credit left"),
                ("openai", [o(404, "model_not_found")], "model", "doesn't offer a-model"),
                ("openai", [o(500, "server_error")] * 2, "busy", "overloaded"),
                ("openai", [[Say("I"), Error("rate_limit_exceeded")]], "limit", "wants a pause"),
                ("openai", [[Stop("failed", "server_error")]] * 2, "busy", "overloaded"),
                ("chatgpt", [o(429, "subscription_sharing_usage_limit_exceeded")], "limit", "chatgpt.com/settings/usage"),
                ("chatgpt", [o(403, "subscription_sharing_user_not_eligible")], "credit", "Plus or Pro"),
                ("chatgpt", [Fault(503, {"detail": "try later"})] * 2, "busy", "overloaded")):
            with self.subTest(kind=kind, why=why, words=words), World(kind, *answers) as w, self.assertLogs("baton.engine", logging.WARNING) as logs:
                t = w.talk()
                t.send("Go")
                r = hear(t)[1]
                self.assertEqual((r["is_error"], r["why"]), (True, why), r)
                self.assertIn(words, r["result"])
                self.assertEqual(len(w.p.asked), len(answers))
                self.assertNotIn(SECRET, r["result"] + "".join(logs.output))

    def test_nobody_there(self):
        for kind, words in (("local", "does not answer. Is the program running?"), ("openai", "No connection to OpenAI")):
            with self.subTest(kind), World(kind) as w:
                w.p.http.shutdown()
                w.p.http.server_close()
                t = w.talk()
                t.send("Go")
                r = hear(t)[1]
                self.assertEqual(r["why"], "offline")
                self.assertIn(words, r["result"])

    def test_read_ahead(self):
        """While the user is still speaking, the provider reads what never changes. It is asked for no answer, and only where that costs next to nothing."""
        for w in self.each([Say("Hi")]):
            t = w.talk(tools=("run",), warm=True)
            if w.kind in ("anthropic", "openai"):
                self.assertTrue(until(lambda: w.p.warmed), w.kind)
            else:
                time.sleep(0.2)
                self.assertEqual(w.p.warmed, [])
            t.send("Hello")
            self.assertEqual(hear(t)[1]["result"], "Hi")
            if w.p.warmed:
                a, b = w.p.warmed[0], w.p.asked[0][2]
                self.assertEqual((a["tools"], a.get("system")), (b["tools"], b.get("system")))
                self.assertFalse(a.get("stream"))
            t.close()

    def test_a_key_in_the_environment_is_not_touched(self):
        with patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-ant-someone-elses", "ANTHROPIC_AUTH_TOKEN": "someone-elses", "ANTHROPIC_BASE_URL": "http://127.0.0.1:1", "OPENAI_API_KEY": "sk-someone-elses",
                                       "OPENAI_BASE_URL": "http://127.0.0.1:1", "OPENAI_ORG_ID": "org-x", "OPENAI_PROJECT_ID": "proj-x"}):
            for w in self.each([Say("Hi")]):
                t = w.talk()
                t.send("Hello")
                self.assertEqual(hear(t)[1]["result"], "Hi")
                self.assertNotIn("someone-elses", json.dumps(w.p.asked[0][1]))
                t.close()


class TheWeb(unittest.TestCase):
    def test_searching(self):
        """The provider searches, not this PC. What it finds goes back as it came."""
        with World("anthropic", [Search("bread"), Stop("pause_turn")], [Say("✓ Found it")]) as w:
            t = w.talk("claude-sonnet-5-6", tools=("file",), web=True)
            t.send("Find a recipe")
            seen, r = hear(t)
            self.assertEqual((r["result"], w.p.wrong), ("✓ Found it", []))
            self.assertIn({"type": "tool_use", "name": "web_search", "input": {"query": "bread"}}, [e["message"]["content"][0] for e in seen if e["type"] == "assistant"])
            _, headers, body = w.p.asked[-1]
            self.assertEqual([x.get("type", x["name"]) for x in body["tools"]], ["file", "web_search_20260318", "web_fetch_20260318"])
            self.assertEqual((body["container"], body["fallbacks"]), ("container_1", "default"))
            self.assertEqual([b["type"] for b in body["messages"][1]["content"]], ["server_tool_use", "web_search_tool_result"])
            t.close()
        for kind in ("openai", "chatgpt"):
            with self.subTest(kind), World(kind, [Search("bread"), Say("✓ Found it")]) as w:
                t = w.talk(tools=("file",), web=True)
                t.send("Find a recipe")
                seen, r = hear(t)
                self.assertEqual((r["result"], w.p.wrong), ("✓ Found it", []))
                self.assertIn("web_search", str(seen))
                self.assertIn({"type": "web_search"}, w.p.asked[0][2]["tools"])
                t.close()

    def test_who_can_not_search_is_not_offered_it(self):
        for kind in KINDS:
            with self.subTest(kind), World(kind, [Say("ok")]) as w:
                self.assertEqual(w.engine.searches, kind != "local")
                t = w.talk(tools=("file",))
                t.send("Sort my files")
                hear(t)
                self.assertNotIn("web_", json.dumps(w.p.asked[0][2].get("tools")))
                t.close()

    def test_another_model_steps_in_only_where_nothing_is_played(self):
        with World("anthropic", [Say("a")], [Say("b")], [Say("c")]) as w:
            for model, live in (("claude-sonnet-5-6", False), ("claude-sonnet-5-6", True), ("claude-haiku-5-5", False)):
                t = w.talk(model, live=live)
                t.send("Go")
                hear(t)
                t.close()
            self.assertEqual(["fallbacks" in b for _, _, b in w.p.asked], [True, False, False])


class ThePlan(unittest.TestCase):
    """With a ChatGPT plan: the token."""

    def test_a_token_that_was_turned_down_is_renewed_once(self):
        with World("chatgpt", [Say("Hi")]) as w:
            w.p.good.clear()
            t = w.talk()
            t.send("Hello")
            self.assertEqual(hear(t)[1]["result"], "Hi")
            self.assertEqual((w.p.renewals, [h["authorization"] for _, h, _ in w.p.asked]), (1, ["Bearer access-1", "Bearer access-2"]))
            self.assertEqual(w.p.wrong, [])
            t.close()

    def test_a_sign_in_that_is_over(self):
        with World("chatgpt", [Say("Hi")]) as w:
            w.p.good.clear()
            w.p.renewers.clear()
            t = w.talk()
            t.send("Hello")
            r = hear(t)[1]
            self.assertEqual(r["why"], "key")
            self.assertIn(".\\connect.ps1 chatgpt", r["result"])
            self.assertFalse(w.book.link("chatgpt"))

    def test_not_alone_without_a_yes(self):
        with World("chatgpt") as w:
            self.assertFalse(w.engine.alone)
            w.book.data["chatgpt"]["background"] = True
            self.assertTrue(w.engine.alone)
        with World("openai") as w:
            self.assertTrue(w.engine.alone)


def shop():
    return [Win("New order - Google Chrome", "chrome.exe", [("textbox", "Name", ""), ("button", "Save"), ("button", "Help")], "https://orders.example.com/new")]


class Driving(unittest.TestCase):
    """The whole way, from the words to the click: the real driver, the real engine and the real tools on the make-believe desktop."""

    STEPS = [{"do": "fill", "target": "Name", "text": "Ada Kent", "say": "Fill in the name"}, {"do": "click", "target": "Save", "say": "Save it"}]

    def drive(self, kind, *answers, before=None):
        from batond.brain import Brain
        w = World(kind, *answers)
        with w:
            w.engine.tools = Tools()
            b = Brain({"brain": {}}, server.stage, w.engine)
            with Desktop(windows=shop(), brain=b) as d:
                (before or (lambda *a: None))(w, d)
                b.ask("Put Ada Kent in and save it")
                self.assertTrue(until(lambda: b.state == "idle", 20), b.state)
                yield w, d
                b.close()

    def test_a_request(self):
        for kind in KINDS:
            with self.subTest(kind):
                for w, d in self.drive(kind, [Think(), Use("run", {"goal": "Save the order", "steps": self.STEPS})], [Say("✓ The order is saved")]):
                    self.assertEqual([e[1] for e in d.log if e[0] == "click"], ["Name", "Save"] if d.log and d.log[0][0] == "click" else ["Save"])
                    self.assertIn("The order is saved", str(d.stage.state["bubble"]))
                    self.assertEqual((w.p.wrong, len(w.p.asked)), ([], 2))
                    receipt = json.dumps(w.p.asked[1][2], ensure_ascii=False)
                    self.assertIn("status: done", receipt)

    def test_it_moves_before_the_plan_is_written(self):
        """The first step is done while the model is still writing the second."""
        for kind in KINDS:
            gate = threading.Event()
            whole = json.dumps({"goal": "Save the order", "steps": self.STEPS})
            cut = whole.index('{"do": "click"')
            slow = [Use("run", [whole[:cut], Hold(gate), whole[cut:]])]
            with self.subTest(kind):
                moved = []

                def before(w, d):
                    def watch():
                        moved.append(until(lambda: d.log, 8))
                        gate.set()
                    threading.Thread(target=watch, daemon=True).start()
                for w, d in self.drive(kind, slow, [Say("✓ Saved")], before=before):
                    self.assertEqual(moved, [True])
                    self.assertEqual([e[1] for e in d.log if e[0] == "click"][-1], "Save")
                    self.assertEqual(sum(e[0] == "click" and e[1] == "Save" for e in d.log), 1)     # and nothing twice


if __name__ == "__main__":
    unittest.main()
