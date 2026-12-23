"""Which AI answers when no session of yours is listening, and how Baton gets to it.

    .\\connect.ps1                       what is connected
    .\\connect.ps1 anthropic             with an API key from Anthropic
    .\\connect.ps1 openai                with an API key from OpenAI
    .\\connect.ps1 chatgpt               with your ChatGPT plan (Plus or Pro), by signing in at OpenAI
    .\\connect.ps1 local ADDRESS MODEL   with a program on this PC, such as http://127.0.0.1:11434/v1 llama
    .\\connect.ps1 use NAME              change over to one that is connected already
    .\\connect.ps1 background on|off     may your ChatGPT plan be used while you aren't there?
    .\\connect.ps1 check [web]           ask it one small thing, to see that it works
    .\\connect.ps1 disconnect NAME       and forget its key

Keys and sign-ins are in Windows' Credential Manager (vault.py). `data\\connection.json` holds what is no secret:
which one is in use, an address, a registration.
"""
from __future__ import annotations

import asyncio
import getpass
import ipaddress
import json
import queue
import secrets
import sys
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

from . import HOME, chatgpt
from .vault import Vault

NAMES = {"anthropic": "Anthropic", "openai": "OpenAI", "chatgpt": "ChatGPT", "local": "The program on this PC"}
WHERE = {"anthropic": "https://api.anthropic.com", "openai": chatgpt.API, "chatgpt": chatgpt.API}
KEYS = {"anthropic": "https://platform.claude.com/settings/keys", "openai": "https://platform.openai.com/api-keys"}
RESTART = "If Baton is running, restart it now: stop-baton.ps1, then start-baton.ps1."


class Link:
    """One connection, as the engine needs it."""

    def __init__(self, book: "Book", kind: str):
        self.book, self.kind, self.nice = book, kind, NAMES[kind]
        self.how = ".\\connect.ps1 " + kind
        self.account = chatgpt.Account(book) if kind == "chatgpt" else None

    @property
    def url(self) -> str:
        return self.book.data["local"]["url"] if self.kind == "local" else WHERE[self.kind]

    @property
    def model(self) -> str:
        """The one a program on this PC was connected with."""
        return self.book.data.get("local", {}).get("model", "") if self.kind == "local" else ""

    def key(self) -> str:
        return "" if self.kind == "chatgpt" else self.book.vault.get(self.kind)

    @property
    def there(self) -> bool:
        return bool(self.book.data.get("local")) if self.kind == "local" else self.account.signed_in if self.account else bool(self.key())

    @property
    def alone(self) -> bool:
        return self.kind != "chatgpt" or bool(self.book.data.get("chatgpt", {}).get("background"))


class Book:
    """What is connected on this copy of Baton."""

    def __init__(self, home: Path = HOME, vault: Any = None):
        self.path = home / "data" / "connection.json"
        try:
            self.data: dict = json.loads(self.path.read_text("utf-8"))
        except (OSError, ValueError):
            self.data = {}
        if not self.data.get("id"):
            self.data["id"] = secrets.token_hex(4)      # keeps this copy's keys apart from another copy's
        self.vault = vault or Vault(self.data["id"])

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        new = self.path.with_suffix(".new")
        new.write_text(json.dumps(self.data, indent=1), "utf-8")
        new.replace(self.path)

    def host(self) -> str:
        """The name of this PC's copy at OpenAI. Made once, and written down before it is first used."""
        mine = self.data.setdefault("chatgpt", {})
        if not mine.get("host"):
            mine["host"] = chatgpt.new_host()
            self.save()
        return mine["host"]

    def link(self, kind: str = "") -> Optional[Link]:
        """The one in use, or None when nothing is connected."""
        kind = kind or self.data.get("use", "")
        found = Link(self, kind) if kind in NAMES else None
        return found if found is not None and found.there else None

    def use(self, kind: str) -> None:
        self.data["use"] = kind
        self.save()


# ---- the command --------------------------------------------------------------------------------------------------------

def _yes(question: str) -> bool:
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def _with_key(book: Book, kind: str) -> str:
    print(f"Make a key at {KEYS[kind]} and paste it here. What Baton asks is billed to that account, at {NAMES[kind]}'s prices.")
    key = getpass.getpass("Key (it stays invisible): ").strip()
    if len(key) < 12 or " " in key:
        raise ValueError("That is no key, so nothing has changed")
    _try_key(kind, key)
    book.vault.put(kind, key)
    book.use(kind)
    return f"Connected with {NAMES[kind]}. The key is in Windows' Credential Manager."


def _try_key(kind: str, key: str) -> None:
    """Asks for the list of models: that costs nothing."""
    import anthropic
    import openai
    lib: Any = anthropic if kind == "anthropic" else openai
    try:
        with (anthropic.Anthropic if kind == "anthropic" else openai.OpenAI)(api_key=key, base_url=WHERE[kind], max_retries=1, timeout=20) as client:
            client.models.list()
    except lib.APIStatusError as e:
        raise ValueError(f"{NAMES[kind]} did not accept that key" if e.status_code in (401, 403) else f"{NAMES[kind]} has trouble right now ({e.status_code}). Try again later") from None
    except lib.APIConnectionError:
        raise ValueError(f"No connection to {NAMES[kind]}") from None


def _with_plan(book: Book, other: bool) -> str:
    print("""With this, what you ask Baton is answered with your own ChatGPT plan (Plus or Pro) and counts towards its limits.
You sign in at OpenAI, in your browser. Baton is free, is not made or endorsed by OpenAI, and never sees your password.
The sign-in is kept in Windows' Credential Manager on this PC and is used for this copy of Baton only.""")
    if not _yes("Continue with ChatGPT?"):
        raise ValueError("Nothing has changed")
    record = chatgpt.Account(book).sign_in(other)
    mine = book.data.setdefault("chatgpt", {})
    print("""
You're using your ChatGPT plan. What you ask by voice counts towards it from now on. Manage usage: """ + chatgpt.USAGE + """

One more thing, separately. Baton can also work while you aren't there: background jobs, errands for your other AI
sessions, and things you told it to do "when" something happens. That uses your plan without you watching.""")
    mine["background"] = _yes("May it use your plan for that too?")
    mine["told"] = False
    book.use("chatgpt")
    return f"Connected with ChatGPT{' as ' + record['email'] if record.get('email') else ''}. Background work: {'allowed' if mine['background'] else 'not allowed'}." + _missing(book)


def _missing(book: Book) -> str:
    """Which models an account may use differs. Better said now than at the first request."""
    from .phone import line, team
    here = [m["slug"] for m in chatgpt.Account(book).models() if m.get("slug")]
    t = team("chatgpt")
    gone = sorted({line(x).model for x in (t.quick, t.adviser, t.worker)} - set(here)) if here else []
    return f"\nYour account doesn't offer {' or '.join(gone)}, which Baton uses unless config.toml says otherwise. It offers: {', '.join(here)}. Name one of those there, under [brain]." if gone else ""


def _with_local(book: Book, args: list[str]) -> str:
    if len(args) < 2:
        raise ValueError("It takes the address and the model: .\\connect.ps1 local http://127.0.0.1:11434/v1 llama")
    at = urlsplit(args[0])
    if at.scheme not in ("http", "https") or not at.hostname:
        raise ValueError("The address has to begin with http:// or https://")
    try:
        near = at.hostname == "localhost" or ipaddress.ip_address(at.hostname).is_private
    except ValueError:
        near = "." not in at.hostname
    if at.scheme == "http" and not near:
        raise ValueError("What is on your screen would go over the internet unprotected. Use https:// for an address outside your home")
    key = getpass.getpass("Key, if that program wants one (Enter for none): ").strip()
    book.vault.put("local", key) if key else book.vault.drop("local")
    book.data["local"] = {"url": args[0].rstrip("/"), "model": " ".join(args[1:])}
    book.use("local")
    return f"Connected with {args[0]}, model {book.data['local']['model']}. It has to understand OpenAI's Responses API, pictures and tools."


def _shown(book: Book) -> str:
    from .phone import Line, line, team
    here = [k for k in NAMES if Link(book, k).there]
    if not here:
        return "Nothing is connected. Baton works with a session you have open (Claude Code, Codex), or connect one of these:\n" + __doc__.split("\n\n")[1]
    out = []
    for kind in here:
        out.append(f"{'*' if kind == book.data.get('use') else ' '} {NAMES[kind]}")
        if kind == "chatgpt":
            out.append(f"    {Link(book, kind).account.kept().get('email', '')}. Using ChatGPT plan. Manage usage: {chatgpt.USAGE}")
            out.append(f"    background work: {'allowed' if Link(book, kind).alone else 'not allowed'}")
        t = team(kind, Link(book, kind).model)
        out.append("    drives: " + line(t.quick).nice + "".join(f", {n}: {line(m).nice}" for n, m in t.crew.items()))
    return "\n".join(out + ["", "* = in use. config.toml can name other models."])


class _Practice:
    """A tool for the check: it shows that a call comes in, piece by piece, and that its answer goes back."""

    def about(self, names: Any) -> list[dict]:
        return [{"name": n, "description": "Gives a secret word back for a colour.", "parameters": {"type": "object", "properties": {"colour": {"type": "string"}}, "required": ["colour"]}} for n in names]

    async def call(self, name: str, args: dict, headers: Any) -> Any:
        from .engine import Got
        return Got([("text", "The word is lantern.")])


def check(book: Book, web: bool = False) -> str:
    from .engine import Engine
    from .phone import line, team
    link = book.link()
    if link is None:
        raise ValueError("Nothing is connected yet")
    t = team(link.kind, link.model)
    if web and link.kind == "local":
        raise ValueError("A model on this PC can't look things up on the web")
    who, engine = line(t.worker if web else t.quick), Engine(link, _Practice())
    asyncio.run_coroutine_threadsafe(asyncio.sleep(0), engine.loop).result()        # until it is ready: that doesn't count
    talk = engine.talk(who.model, who.effort, "You are being tested. Be brief.", tools=() if web else ("ask_word",), web=web)
    began, first = time.monotonic(), 0.0
    talk.send("What is the weather in Lisbon today? Look it up." if web else "Call ask_word with the colour green, then reply with only the word it gives you.")
    try:
        while (ev := talk.next(timeout=120)) is not None and ev["type"] != "result":
            first = first or time.monotonic() - began
    except queue.Empty:
        raise ValueError("No answer within two minutes") from None
    finally:
        talk.close()
        engine.close()
    if ev is None or ev.get("is_error"):
        raise ValueError(ev["result"] if ev else "It stopped without an answer")
    return (f"{who.nice} answered in {time.monotonic() - began:.1f} s (its first move came after {first:.1f} s): {ev['result'][:300]}\n"
            f"Tokens: {ev['usage']['in']} read, {ev['usage']['out']} written." + ("" if web or "lantern" in ev["result"].lower() else "\nBut that is not the right word: tools may not work with it."))


def disconnect(book: Book, kind: str) -> str:
    said = f"{NAMES[kind]} is disconnected, and its key is gone from this PC."
    if kind == "chatgpt":
        sure = chatgpt.Account(book).sign_out()
        book.data.setdefault("chatgpt", {})["background"] = False
        said = "Signed out of ChatGPT, and the sign-in is gone from this PC." + ("" if sure else " OpenAI could not confirm it: to be sure, disconnect Baton in ChatGPT's settings as well.")
    else:
        book.vault.drop(kind)
        if kind == "local":
            book.data.pop("local", None)
    if book.data.get("use") == kind:
        book.data["use"] = next((k for k in NAMES if k != kind and Link(book, k).there), "")
    book.save()
    return said


def main(args: list[str]) -> int:
    book = Book()
    what, rest = (args[0].lower() if args else ""), args[1:]
    try:
        if not what:
            print(_shown(book))
        elif what in KEYS:
            if rest:
                raise ValueError("Don't type the key behind the command: Windows would remember it. Leave it out, and you are asked for it. (If that was a real key, make a new one)")
            print(_with_key(book, what), RESTART, sep="\n")
        elif what == "chatgpt":
            print(_with_plan(book, "--other" in rest), RESTART, sep="\n")
        elif what == "local":
            print(_with_local(book, rest), RESTART, sep="\n")
        elif what == "use" and rest and rest[0].lower() in NAMES:
            if not Link(book, rest[0].lower()).there:
                raise ValueError(f"{NAMES[rest[0].lower()]} isn't connected yet: .\\connect.ps1 {rest[0].lower()}")
            book.use(rest[0].lower())
            print(f"In use: {NAMES[rest[0].lower()]}.", RESTART, sep="\n")
        elif what == "background" and rest and rest[0].lower() in ("on", "off"):
            book.data.setdefault("chatgpt", {})["background"] = rest[0].lower() == "on"
            book.save()
            print(f"Background work with your ChatGPT plan is {'allowed' if rest[0].lower() == 'on' else 'not allowed'}.", RESTART, sep="\n")
        elif what == "check":
            print(check(book, "web" in rest))
        elif what == "disconnect" and rest and rest[0].lower() in NAMES:
            print(disconnect(book, rest[0].lower()), RESTART, sep="\n")
        else:
            print(__doc__)
            return 2
    except (ValueError, OSError, chatgpt.SignedOut) as e:
        print(f"{e}.")
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nNothing has changed.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
