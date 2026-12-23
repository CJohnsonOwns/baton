"""Connecting to a provider: the sign-in, where keys are kept, and the command. No real account and no real vault.

    .venv\\Scripts\\python.exe -m unittest tests.test_connect
"""
import io
import json
import logging
import secrets
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tests.providers import Fault, MemoryVault, Provider, Say, SignIn, Use
from batond import chatgpt, connect

KEY = "sk-test-0123456789abcdefghij"


class World:
    """An empty home, a vault in memory, and OpenAI and Anthropic on this PC."""

    def __init__(self, *answers):
        self.p = SignIn(*answers)

    def __enter__(self):
        self.p.__enter__()
        self.tmp = TemporaryDirectory()
        root = self.p.root
        self.vault = MemoryVault()
        self.patches = [patch.dict(connect.WHERE, {"anthropic": root, "openai": root + "/v1", "chatgpt": root + "/v1"}), patch.multiple(chatgpt, AUTH=root, ISSUER=root, API=root + "/v1"),
                        patch.object(chatgpt.webbrowser, "open", self.p.browser), patch.object(connect, "Book", self.open_book)]
        self.real_book = connect.Book
        for x in self.patches:
            x.start()
        self.book = self.open_book()
        self.account = chatgpt.Account(self.book)
        return self

    def open_book(self):
        return self.real_book(Path(self.tmp.name), self.vault)

    def __exit__(self, *a):
        for x in self.patches:
            x.stop()
        self.p.__exit__(*a)
        self.tmp.cleanup()

    def sign_in(self, **k):
        return self.account.sign_in(show=self.p.browser, **k)

    def types(self, *args, answers=(), key=""):
        """The command, as somebody would use it. (what it printed, its exit code)"""
        says, out = list(answers), io.StringIO()
        with patch("builtins.input", lambda q="": print(q) or says.pop(0)), patch.object(connect.getpass, "getpass", lambda q="": key), redirect_stdout(out):
            code = connect.main(list(args))
        return out.getvalue(), code

    def on_disk(self):
        return "".join(p.read_text("utf-8", errors="replace") for p in Path(self.tmp.name).rglob("*") if p.is_file())


class SigningIn(unittest.TestCase):
    def test_a_model_the_account_does_not_have(self):
        for offered, told in (([], False), (["gpt-6-luna", "gpt-6.2-sol"], False), (["gpt-6.2-sol"], True)):
            with self.subTest(offered), World() as w:
                w.p.catalog = offered
                said, code = w.types("chatgpt", answers=["y", "n"])
                self.assertEqual((code, "doesn't offer gpt-6-luna," in said), (0, told), said)
                self.assertEqual("It offers: gpt-6.2-sol." in said, told)

    def test_the_first_time_and_again(self):
        with World() as w:
            r = w.sign_in()
            self.assertEqual((r["client_id"], r["email"], r["access"]), ("agent-client-1", "ada@example.com", "access-1"))
            page = w.p.pages[0]
            self.assertEqual({k: page[k] for k in ("path", "client_id", "agent_name_hint", "response_type", "code_challenge_method", "resource")},
                             {"path": "/api/accounts/authorize", "client_id": "dynamic_agent_client", "agent_name_hint": "Baton", "response_type": "code", "code_challenge_method": "S256", "resource": chatgpt.API})
            self.assertEqual(set(page["scope"].split()), {"openid", "profile", "email", "offline_access", "resource.invoke", "chatgpt.tokens.use.direct"})
            self.assertRegex(page["redirect_uri"], r"^http://127\.0\.0\.1:\d+/auth/callback$")
            self.assertRegex(page["ext_agent_host_id"], r"^urn:uuid:[0-9a-f-]{36}$")
            w.sign_in()                                         # the same registration, not a second one
            again = w.p.pages[1]
            self.assertEqual((again["client_id"], again["ext_agent_host_id"], again.get("agent_name_hint")), ("agent-client-1", page["ext_agent_host_id"], None))
            self.assertTrue(all(page[k] != again[k] for k in ("state", "nonce", "code_challenge")))

    def test_nothing_secret_is_written_down(self):
        with World([Say("Hi")]) as w, self.assertLogs("baton", logging.DEBUG) as logs:
            w.sign_in()
            w.account.token(refused="access-1")
            seen = w.on_disk() + "".join(logs.output)
            for secret in ("access-", "renew-", "code-1", w.p.pages[0]["state"], "ada@example.com"):
                self.assertNotIn(secret, seen)

    def test_answers_that_are_not_right_change_nothing(self):
        for twist, words in (({"state": "someone-elses"}, "did not belong"), ({"nonce": "old"}, "did not belong"), ({"aud": "another-app"}, "could not be verified"), ({"iss": "https://example.com"}, "could not be verified"),
                             ({"exp": int(time.time()) - 600}, "could not be verified"), ({"forged": True}, "could not be verified"), ({"error": "access_denied"}, "You said no")):
            with self.subTest(twist), World() as w:
                w.p.twist = twist
                with self.assertRaisesRegex(ValueError, words):
                    w.sign_in()
                self.assertEqual(w.vault.kept, {})
        with World() as w:                                      # the second time, with an answer for another registration
            before = w.sign_in()
            w.p.twist = {"client_id": "agent-client-2"}
            with self.assertRaisesRegex(ValueError, "another registration"):
                w.sign_in()
            self.assertEqual(w.account.kept(), before)

    def test_the_plan_was_not_allowed(self):
        with World() as w:
            w.p.scope = "openid profile email offline_access"
            with self.assertRaisesRegex(ValueError, "did not allow Baton to use your plan"):
                w.sign_in()
            self.assertFalse(w.account.signed_in)

    def test_somebody_else_only_when_that_is_meant(self):
        with World() as w:
            w.sign_in()
            w.p.who = {"sub": "user-2", "email": "ben@example.com"}
            with self.assertRaisesRegex(ValueError, "--other"):
                w.sign_in()
            self.assertEqual(w.account.kept()["sub"], "user-1")
            self.assertEqual(w.sign_in(other=True)["email"], "ben@example.com")

    def test_nobody_comes_back(self):
        with World() as w, self.assertRaisesRegex(ValueError, "Nobody signed in"):
            w.account.sign_in(patience=0.1, show=lambda url: None)


class TheToken(unittest.TestCase):
    def late(self, w, seconds):
        k = w.account.kept()
        w.account._keep({**k, "until": time.time() + seconds})

    def test_used_until_shortly_before_it_runs_out(self):
        with World() as w:
            w.sign_in()
            self.assertEqual((w.account.token(), w.p.renewals), ("access-1", 0))
            self.late(w, 100)
            self.assertEqual((w.account.token(), w.account.token(), w.p.renewals), ("access-2", "access-2", 1))
            k = w.account.kept()
            self.assertEqual((k["refresh"], k["client_id"], k["scopes"]), ("renew-2", "agent-client-1", chatgpt.SCOPES.split()))

    def test_many_at_once_renew_it_once(self):
        """The renewing token is good for one use. Two at the same moment, and the sign-in would be lost."""
        with World() as w:
            w.sign_in()
            self.late(w, 0)
            others = [chatgpt.Account(w.open_book()) for _ in range(3)]
            got = []
            threads = [threading.Thread(target=lambda a=a: got.append(a.token())) for a in [w.account, *others] * 3]
            for t in threads:
                t.start()
            for t in threads:
                t.join(20)
            self.assertEqual((got, w.p.renewals), (["access-2"] * 12, 1))

    def test_trouble_on_the_way_keeps_the_sign_in(self):
        for fault in (Fault(503, {"error": "server_error"}), Fault(429, {"error": "slow_down"}), Fault(400, {"error": "invalid_request"})):
            with self.subTest(fault.status), World() as w:
                w.sign_in()
                self.late(w, 100)
                w.p.token_fault = fault
                self.assertEqual(w.account.token(), "access-1")                 # still good for a moment
                self.late(w, 0)
                self.assertRaises(chatgpt.NoAnswer, w.account.token)
                w.p.token_fault = None
                self.assertEqual(w.account.token(), "access-2")                 # and nothing was lost
        with World() as w:
            w.sign_in()
            self.late(w, 0)
            with patch.object(chatgpt, "AUTH", "http://127.0.0.1:1"):
                self.assertRaises(chatgpt.NoAnswer, w.account.token)
            self.assertEqual(w.account.token(), "access-2")

    def test_over(self):
        for code in chatgpt.OVER:
            with self.subTest(code), World() as w:
                w.sign_in()
                w.p.token_fault = Fault(400, {"error": code})
                self.assertRaises(chatgpt.SignedOut, w.account.token, "access-1")
                self.assertEqual((w.account.signed_in, w.account.kept()), (False, {"client_id": "agent-client-1", "sub": "user-1"}))
                self.assertIsNone(w.book.link("chatgpt"))

    def test_signing_out(self):
        with World() as w:
            w.sign_in()
            self.assertTrue(w.account.sign_out())
            self.assertEqual((w.p.revoked, w.account.signed_in), (["renew-1"], False))
            w.sign_in()
            with patch.object(chatgpt, "AUTH", "http://127.0.0.1:1"), patch.object(chatgpt.time, "sleep", lambda s: None):
                self.assertFalse(w.account.sign_out())                          # it is gone here, and that OpenAI doesn't know is said
            self.assertFalse(w.account.signed_in)


class TheCommand(unittest.TestCase):
    def test_nothing_connected(self):
        with World() as w:
            said, code = w.types()
            self.assertIn("Nothing is connected", said)
            self.assertIn("connect.ps1 anthropic", said)
            self.assertEqual((code, w.book.link()), (0, None))
            self.assertEqual(w.types("check"), ("Nothing is connected yet.\n", 1))
            self.assertEqual(w.types("nonsense")[1], 2)

    def test_with_a_key(self):
        for kind in ("anthropic", "openai"):
            with self.subTest(kind), World() as w:
                said, code = w.types(kind, key=KEY)
                self.assertEqual((code, w.vault.kept, w.p.models), (0, {kind: KEY}, 1))
                self.assertIn("restart it now", said)
                self.assertNotIn(KEY, said + w.on_disk())
                self.assertEqual((w.open_book().link().kind, w.open_book().link().key()), (kind, KEY))
                said, _ = w.types()
                self.assertNotIn(KEY, said)
                self.assertIn({"anthropic": "drives: Haiku 5.5, sonnet: Sonnet 5.6", "openai": "drives: GPT-6 Luna, terra: GPT-6.1 Terra"}[kind], said)
                said, _ = w.types("disconnect", kind)
                self.assertEqual((w.vault.kept, w.open_book().link()), ({}, None))

    def test_a_key_that_does_not_work_is_not_kept(self):
        with World() as w:
            for status, words in ((401, "did not accept that key"), (500, "has trouble right now")):
                with patch.object(w.p, "get", lambda page, path: page.reply(status, {"error": {"message": KEY, "type": "x"}})):
                    said, code = w.types("openai", key=KEY)
                self.assertEqual((code, w.vault.kept), (1, {}))
                self.assertIn(words, said)
                self.assertNotIn(KEY, said)
            self.assertIn("That is no key", w.types("openai", key="oops")[0])

    def test_a_key_on_the_command_line_is_refused(self):
        with World() as w:
            said, code = w.types("anthropic", KEY, key=KEY)
            self.assertEqual((code, w.vault.kept, w.p.models), (1, {}, 0))
            self.assertIn("Windows would remember it", said)
            self.assertNotIn(KEY, said)

    def test_with_a_plan(self):
        """Two questions, each its own: signing in, and use while nobody is there. Enter means no."""
        for answers, link, alone in ((["n"], False, None), ([""], False, None), (["y", ""], True, False), (["y", "n"], True, False), (["y", "y"], True, True)):
            with self.subTest(answers), World() as w:
                said, _ = w.types("chatgpt", answers=answers)
                got = w.open_book().link()
                self.assertEqual((got is not None, got and got.alone), (link, alone if link else None))
                self.assertEqual(len(w.p.pages), int(link))
                self.assertIn("Continue with ChatGPT?", said)
                self.assertIn("counts towards its limits", said.split("Continue with ChatGPT?")[0])
                if link:
                    self.assertIn("You're using your ChatGPT plan", said)
                    self.assertIn(chatgpt.USAGE, said)
                    shown, _ = w.types()
                    for words in ("ada@example.com", "Using ChatGPT plan", chatgpt.USAGE, f"background work: {'allowed' if alone else 'not allowed'}"):
                        self.assertIn(words, shown)
                    w.types("background", "off" if alone else "on")
                    self.assertEqual(w.open_book().link().alone, not alone)
                    w.types("disconnect", "chatgpt")
                    self.assertEqual((w.p.revoked, w.open_book().link()), (["renew-1"], None))
                    self.assertFalse(w.open_book().data["chatgpt"]["background"])           # a new sign-in asks again

    def test_with_a_program_on_this_pc(self):
        with World() as w:
            for address, words in (("127.0.0.1:11434/v1", "http"), ("http://example.com/v1", "unprotected"), ("ftp://127.0.0.1/", "http")):
                said, code = w.types("local", address, "llama")
                self.assertEqual((code, w.open_book().link()), (1, None), address)
                self.assertIn(words, said)
            self.assertEqual(w.types("local")[1], 1)
            for address in ("http://127.0.0.1:11434/v1/", "http://10.0.0.5:8000/v1", "http://localhost:1234/v1", "https://example.com/v1"):
                self.assertEqual(w.types("local", address, "llama")[1], 0, address)
            link = w.open_book().link()
            self.assertEqual((link.url, link.model, link.key()), ("https://example.com/v1", "llama", ""))

    def test_two_connected(self):
        with World() as w:
            w.types("anthropic", key=KEY)
            w.types("openai", key=KEY + "2")
            self.assertEqual(w.open_book().link().kind, "openai")
            w.types("use", "anthropic")
            self.assertEqual(w.open_book().link().kind, "anthropic")
            self.assertIn("isn't connected yet", w.types("use", "chatgpt")[0])
            w.types("disconnect", "anthropic")
            self.assertEqual((w.open_book().link().kind, w.vault.kept), ("openai", {"openai": KEY + "2"}))

    def test_checking(self):
        for kind in ("anthropic", "openai", "chatgpt"):
            with self.subTest(kind), World([Use("ask_word", {"colour": "green"})], [Say("lantern")]) as w:
                w.types(kind, key=KEY, answers=["y", "n"])
                said, code = w.types("check")
                self.assertEqual((code, w.p.wrong), (0, []), said)
                self.assertIn("answered in", said)
                self.assertNotIn("not the right word", said)
        with World(Fault(429, {"error": {"code": "insufficient_quota", "message": "x", "type": "x", "param": None}})) as w:
            w.types("openai", key=KEY)
            said, code = w.types("check")
            self.assertEqual(code, 1)
            self.assertIn("no credit left", said)


class TheVault(unittest.TestCase):
    def test_windows_keeps_it(self):
        """The one test that uses the real Credential Manager: made-up values under a name of its own, gone at the end."""
        from batond import vault
        v = vault.Vault("test-" + secrets.token_hex(4))
        try:
            self.assertEqual(v.get("x"), "")
            for text in ("short", "ü" * 3000, "a" * vault.PIECE, "b" * 9000):
                v.put("x", text)
                self.assertEqual(v.get("x"), text)
                head = v._head("x")
            self.assertEqual(vault.Vault("somebody-else").get("x"), "")
        finally:
            v.drop("x")
        self.assertEqual(v.get("x"), "")
        self.assertIsNone(vault._read(v._name(f"x/{head['mark']}.1")))


if __name__ == "__main__":
    unittest.main()
