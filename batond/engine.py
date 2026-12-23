"""Talking to a model through its provider's API.

`Engine` is the connection the user made (connect.py). A `Talk` is one conversation over it: a system prompt, a few of
Baton's own tools, and a memory of what was said. Whoever holds a talk (brain, errand, back room, desk) sends words and
pictures in, and reads what happens as it comes:

    {"type": "stream_event", "event": ...}      a call to one of the tools, letter by letter while it is being written
    {"type": "assistant", "message": ...}       a call to a tool, complete
    {"type": "result", "result": words, ...}    the answer. There is exactly one for everything that is sent, also when
                                                it was interrupted or went wrong ("is_error", and "why" in one word)

Everything goes over one background thread. Tools are called in this same process, in the order the model wrote them,
and only once the reader has seen all that came before: the plan reader has to have started a queue before `run` joins it.

Anthropic is spoken to with its Messages API, all others with OpenAI's Responses API (OpenAI itself, a ChatGPT plan, and
programs on this PC that speak it: Ollama, LM Studio, llama.cpp, vLLM).
"""
from __future__ import annotations

import asyncio
import json
import logging
import queue
import re
import threading
import time
from typing import Any, Iterator, NamedTuple, Optional, Sequence

from . import chatgpt
from .mask import mask

log = logging.getLogger("baton.engine")
MOST = 32_000               # the longest answer, thinking included
SOON = 4.0                  # a provider that asks for a longer pause than this is reported instead of waited for
ROUNDS = 200                # tool calls in one answer, before something must be wrong
SILENCE = 300.0             # seconds without a sign of life
STOPPED = "[The user interrupted you here.]"
# A refusal by one of these is answered by another model at Anthropic, where nothing is played while it is being written.
STANDS_IN = re.compile(r"claude-(?:sonnet-5-[56]|opus-5(?:-[56])?|fable-5-[12])$")


class Trouble(Exception):
    """Something went wrong at the provider, in words for the user. `kind`: key, credit, limit, busy, offline, refused, model, cut, other."""

    def __init__(self, kind: str, words: str, again: bool = False, wait: float = 0.0):
        super().__init__(words)
        self.kind, self.words, self.again, self.wait = kind, words, again, wait


class Call(NamedTuple):
    id: str
    name: str
    args: Optional[dict]        # None: what it wrote was no valid JSON
    written: str = ""


class Turn(NamedTuple):
    text: str
    calls: list[Call]
    more: bool = False          # it isn't finished, it only needs to be asked to go on


class Got(NamedTuple):
    """What a tool gave back: ("text", words) or ("jpeg", base64), in order."""
    parts: list[tuple[str, str]]
    failed: bool = False


class Inside:
    """Who is calling, as a tool sees it: one of Baton's own talks. The headers say which."""

    def __init__(self, headers: Optional[dict]):
        self.headers = headers or {}

    async def report_progress(self, *a: Any, **k: Any) -> None:
        pass


class Tools:
    """Baton's own tools, the same ones a session from outside gets, called without the detour over the network."""

    @staticmethod
    def _all() -> dict:
        from . import server
        return {t.name: t for t in server.mcp._tool_manager.list_tools()}

    def names(self) -> list[str]:
        return list(self._all())

    def about(self, names: Sequence[str]) -> list[dict]:
        every = self._all()
        return [{"name": n, "description": every[n].description, "parameters": every[n].parameters} for n in names]

    async def call(self, name: str, args: dict, headers: Optional[dict]) -> Got:
        try:
            out = await self._all()[name].run(args, Inside(headers))
        except asyncio.CancelledError:
            raise
        except Exception as e:                          # wrong arguments: the model reads why, and puts it right
            log.info("%s was not run: %s", name, mask(str(e))[:300])
            return Got([("text", mask(str(e))[:2000])], True)
        parts = []
        for x in out if isinstance(out, list) else [out]:
            parts.append(("jpeg", x.to_image_content().data) if hasattr(x, "to_image_content") else ("text", str(x)))
        return Got(parts)


def trouble(who: str, model: str, status: int, code: str, said: str, wait: float = 0.0, again: str = "") -> Trouble:
    """A provider's error, in plain words. `again`: how to connect again."""
    log.warning("%s: %s %s %s", who, status, code, mask(said)[:400])
    low = f"{code} {said}".lower()
    if code == "subscription_sharing_usage_limit_exceeded":
        return Trouble("limit", f"You have reached a limit of your ChatGPT plan. Manage usage: {chatgpt.USAGE.split('//')[1]}")
    if code == "subscription_sharing_user_not_eligible":
        return Trouble("credit", "ChatGPT plan usage isn't available for your account. It needs Plus or Pro")
    if code.startswith("subscription_sharing_"):
        return Trouble("busy", "ChatGPT can't check your plan right now. Try again in a moment", again=True, wait=wait or 1.0)
    if status == 401:
        return Trouble("key", f"{who} did not accept the {'sign-in' if who == 'ChatGPT' else 'key'}. Connect again: {again}")
    if status == 402 or re.search(r"credit.balance|insufficient_quota|billing|spend_limit", low):
        return Trouble("credit", f"Your {who} account has no credit left, or has reached the limit you set there")
    if status == 404 or status == 400 and "model" in low and re.search(r"not (?:found|exist|supported)|does not exist|unknown model", low):
        return Trouble("model", f"{who} doesn't offer {model}. Another one can be named in config.toml")
    if status == 403:
        return Trouble("model", f"Your {who} account may not use {model}")
    if status == 429 or "rate_limit" in low:
        return Trouble("limit", f"{who} wants a pause: too much was asked in a short time" + (f". Try again in {wait:.0f} seconds" if wait > SOON else ""), again=bool(0 < wait <= SOON), wait=wait)
    if status >= 500 or re.search(r"overloaded|server_error|api_error|timeout", low):
        return Trouble("busy", f"{who} is overloaded right now. Try again in a moment", again=wait <= SOON, wait=wait)
    return Trouble("other", f"{who} did not accept the request ({code or status})")


def _pause(headers: Any) -> float:
    """How long the provider asks to wait, in seconds; 0 if it doesn't say."""
    try:
        return float(headers.get("retry-after-ms", 0)) / 1000 or float(headers.get("retry-after", 0))
    except (TypeError, ValueError, AttributeError):
        return 0.0


def _args(written: str) -> Optional[dict]:
    """The arguments of a call, or None if they are cut off or wrong. Never a guess at what was meant."""
    try:
        got = json.loads(written) if written.strip() else {}
        return got if isinstance(got, dict) else None
    except ValueError:
        return None


# ---- Anthropic ------------------------------------------------------------------------------------------------------

class Messages:
    """One conversation in the words of Anthropic's Messages API. What has been said is only ever added to."""

    def __init__(self, talk: "Talk"):
        self.talk, self.messages, self.container = talk, [], ""
        self.tools = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"], "eager_input_streaming": True} for t in talk.engine.tools.about(talk.tools)]
        if talk.web:
            self.tools += [{"type": "web_search_20260318", "name": "web_search"}, {"type": "web_fetch_20260318", "name": "web_fetch"}]

    @staticmethod
    def client(engine: "Engine") -> Any:
        import anthropic
        return anthropic.AsyncAnthropic(api_key=engine.link.key(), base_url=engine.link.url, max_retries=0, timeout=anthropic.Timeout(SILENCE, connect=8.0))

    def _ask(self) -> dict:
        t = self.talk
        ask: dict = {"model": t.model, "max_tokens": MOST, "messages": self.messages, "system": [{"type": "text", "text": t.system, "cache_control": {"type": "ephemeral"}}]}
        if self.tools:
            ask["tools"] = self.tools
        if t.effort:
            ask["output_config"] = {"effort": t.effort}
        if self.container:
            ask["container"] = self.container
        return ask

    async def warm(self) -> None:
        """Have the fixed part read ahead of the first words. It writes nothing, so it costs next to nothing."""
        await self.talk.engine.client.messages.create(**{**self._ask(), "max_tokens": 0, "messages": [{"role": "user", "content": "warmup"}]})

    def tell(self, results: list[tuple[Call, Got]], text: str = "", pictures: Any = ()) -> None:
        picture = lambda data: {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}}
        content: list[dict] = []
        for call, got in results:
            content.append({"type": "tool_result", "tool_use_id": call.id, "is_error": got.failed,
                            "content": [picture(x) if kind == "jpeg" else {"type": "text", "text": x or "(nothing)"} for kind, x in got.parts]})
        if text:
            content.append({"type": "text", "text": text})
        for what, data in pictures:
            content += ([{"type": "text", "text": what}] if what else []) + [picture(data)]
        self.messages.append({"role": "user", "content": content})

    async def turn(self) -> Turn:
        import anthropic
        t, client = self.talk, self.talk.engine.client
        ask = {**self._ask(), "cache_control": {"type": "ephemeral"}, "stream": True}
        blocks: dict[int, dict] = {}
        written: dict[int, str] = {}
        stop, detail, used, ended = "", "", {}, False
        try:
            if not t.live and STANDS_IN.match(t.model):
                stream = await client.beta.messages.create(**ask, betas=["server-side-fallback-2026-07-01"], fallbacks="default")
            else:
                stream = await client.messages.create(**ask)
            async with stream:
                async for e in stream:
                    if e.type == "message_start":
                        used = e.message.usage.to_dict()
                        self._room(e.message)
                    elif e.type == "content_block_start":
                        b = blocks[e.index] = e.content_block.to_dict(mode="json")
                        written[e.index] = ""
                        if b["type"] == "tool_use":
                            t.starts(e.index, b["name"])
                    elif e.type == "content_block_delta":
                        b, d = blocks[e.index], e.delta
                        if d.type == "input_json_delta":
                            written[e.index] += d.partial_json
                            if b["type"] == "tool_use":
                                t.writes(e.index, d.partial_json)
                        elif d.type == "text_delta":
                            b["text"] = b.get("text", "") + d.text
                        elif d.type == "thinking_delta":
                            b["thinking"] = b.get("thinking", "") + d.thinking
                        elif d.type == "signature_delta":
                            b["signature"] = d.signature
                        elif d.type == "citations_delta":
                            b["citations"] = (b.get("citations") or []) + [d.citation.to_dict(mode="json")]
                    elif e.type == "content_block_stop":
                        b = blocks[e.index]
                        if b["type"] == "tool_use":
                            t.ends(e.index)
                        elif b["type"] == "server_tool_use":
                            b["input"] = _args(written[e.index]) or b.get("input") or {}
                            t.does(b["name"], b["input"])
                    elif e.type == "message_delta":
                        stop = e.delta.stop_reason or stop
                        detail = str(getattr(getattr(e.delta, "stop_details", None), "category", None) or "")
                        used.update({k: v for k, v in e.usage.to_dict().items() if isinstance(v, int)})
                        self._room(e.delta)
                    elif e.type == "message_stop":
                        ended = True
        except anthropic.APIStatusError as e:
            raise trouble(t.engine.nice, t.model, e.status_code, str(getattr(e, "type", "") or ""), e.message, _pause(e.response.headers), t.engine.link.how) from None
        except anthropic.APIConnectionError as e:
            raise Trouble("offline", f"No connection to {t.engine.nice}", again=True) from e
        t.used(sum(used.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")), used.get("cache_read_input_tokens") or 0, used.get("output_tokens") or 0)
        if not ended:
            raise Trouble("offline", f"The connection to {t.engine.nice} broke off", again=True)
        if stop == "refusal":
            raise Trouble("refused", f"The model declined this one{f' ({detail})' if detail else ''}")
        if stop not in ("tool_use", "end_turn", "stop_sequence", "pause_turn"):     # cut off at its longest, or what it wrote didn't hold
            raise Trouble("cut", "The answer got too long and was cut off" if "max_tokens" in stop or "context" in stop else f"The answer could not be used ({stop or 'no reason given'})")
        content = self._kept([blocks[i] for i in sorted(blocks)])
        calls = []
        for i in sorted(blocks):
            b = blocks[i]
            if b["type"] == "tool_use" and any(b is x for x in content):
                args = _args(written[i])
                b["input"] = args if args is not None else {"INVALID_JSON": written[i]}
                calls.append(Call(b["id"], b["name"], args, written[i]))
        self.messages.append({"role": "assistant", "content": content})
        return Turn("".join(b.get("text") or "" for b in content if b["type"] == "text").strip(), calls if stop == "tool_use" else [], stop == "pause_turn")

    def _room(self, x: Any) -> None:
        """Where the web tools keep their things between two parts of one answer."""
        room = getattr(x, "container", None)
        self.container = getattr(room, "id", None) or self.container

    @staticmethod
    def _kept(content: list[dict]) -> list[dict]:
        """What goes back as the model's own words. When another model took over half way, what the first one was thinking
        and doing before that stays out."""
        last = max((i for i, b in enumerate(content) if b["type"] == "fallback"), default=-1)
        if last < 0:
            return content
        paired = {b.get("tool_use_id") for b in content}
        before = [b for b in content[:last] if b["type"] in ("text", "fallback") or b["type"].endswith("_tool_result") or b["type"] == "server_tool_use" and b["id"] in paired]
        return before + content[last:]


# ---- OpenAI, a ChatGPT plan, and programs on this PC ----------------------------------------------------------------

class Responses:
    """One conversation in the words of OpenAI's Responses API. Nothing is kept at OpenAI: all of it is sent each time."""

    def __init__(self, talk: "Talk"):
        self.talk, self.kind, self.token = talk, talk.engine.link.kind, ""
        self.items: list[dict] = [] if self.kind == "local" else [{"role": "developer", "content": [{"type": "input_text", "text": talk.system}]}]
        self.tools: list[dict] = [{"type": "function", "strict": False, **t} for t in talk.engine.tools.about(talk.tools)]
        if self.kind == "chatgpt" and self.tools:       # a plan takes tools only in a group
            self.tools = [{"type": "namespace", "name": "baton", "description": "Baton's own tools, for this PC.", "tools": self.tools}]
        if talk.web:
            self.tools.append({"type": "web_search"})

    @staticmethod
    def client(engine: "Engine") -> Any:
        import openai
        nobody = {"OpenAI-Organization": openai.Omit(), "OpenAI-Project": openai.Omit()}        # not from this PC's environment either
        return openai.AsyncOpenAI(api_key=engine.link.key() or "none", base_url=engine.link.url, max_retries=0, timeout=openai.Timeout(SILENCE, connect=8.0), default_headers=nobody)

    def _ask(self) -> dict:
        t = self.talk
        ask: dict = {"model": t.model, "input": self.items, "store": False}
        if self.kind == "local":
            ask["instructions"] = t.system
        else:
            ask["include"] = ["reasoning.encrypted_content"]
        if self.tools:
            ask["tools"] = self.tools
        if t.effort:
            ask["reasoning"] = {"effort": t.effort}
        return ask

    async def warm(self) -> None:
        if self.kind == "openai":
            await self.talk.engine.client.responses.create(**self._ask(), prompt_cache_options={"prewarm": True})

    def tell(self, results: list[tuple[Call, Got]], text: str = "", pictures: Any = ()) -> None:
        words = lambda x: {"type": "input_text", "text": x or "(nothing)"}
        picture = lambda data: {"type": "input_image", "detail": "auto", "image_url": f"data:image/jpeg;base64,{data}"}
        shots: list[dict] = []
        for call, got in results:
            out: Any = ("Error: " if got.failed else "") + "\n".join(x for kind, x in got.parts if kind == "text")
            seen = [picture(x) for kind, x in got.parts if kind == "jpeg"]
            if seen and self.kind != "local":
                out = [words(out), *seen]
            elif seen:                                  # (programs on this PC take pictures from the user only)
                shots += [words("The picture that came with it:"), *seen]
            self.items.append({"type": "function_call_output", "call_id": call.id, "output": out})
        content = shots + ([words(text)] if text else [])
        for what, data in pictures:
            content += ([words(what)] if what else []) + [picture(data)]
        if content:
            self.items.append({"role": "user", "content": content})

    async def _open(self, refused: str = "") -> Any:
        engine = self.talk.engine
        client = engine.client
        if self.kind == "chatgpt":
            try:
                self.token = await asyncio.to_thread(engine.link.account.token, refused)
            except chatgpt.SignedOut as e:
                raise Trouble("key", str(e)) from None
            except chatgpt.NoAnswer as e:
                raise Trouble("offline", str(e), again=True) from None
            client = client.with_options(api_key=self.token)
        return await client.responses.create(**self._ask(), stream=True)

    async def turn(self) -> Turn:
        import openai
        t = self.talk
        who = t.engine.nice
        done: dict[int, dict] = {}
        final: Any = None
        try:
            try:
                stream = await self._open()
            except openai.AuthenticationError as e:
                if self.kind != "chatgpt":
                    raise
                log.info("the token was turned down (%s); renewing it once", e.code or 401)
                stream = await self._open(refused=self.token)
            async with stream:
                async for e in stream:
                    if e.type == "response.output_item.added" and e.item.type == "function_call":
                        t.starts(e.output_index, e.item.name)
                    elif e.type == "response.function_call_arguments.delta":
                        t.writes(e.output_index, e.delta)
                    elif e.type == "response.output_item.done":
                        item = done[e.output_index] = e.item.to_dict(mode="json")
                        if item["type"] == "function_call":
                            t.ends(e.output_index)
                        elif item["type"] == "web_search_call":
                            what = item.get("action") or {}
                            t.does("web_search" if what.get("type") == "search" else "web_fetch", {"query": what.get("query") or " / ".join(what.get("queries") or []), "url": what.get("url") or ""})
                    elif e.type in ("response.completed", "response.incomplete", "response.failed"):
                        final = e.response
                        break
                    elif e.type == "error":
                        raise trouble(who, t.model, 200, e.code or "", e.message, again=t.engine.link.how)
        except openai.APIStatusError as e:
            said = e.message if e.code else str((e.body or {}).get("detail") or e.message) if isinstance(e.body, dict) else e.message
            fault = trouble(who, t.model, e.status_code, e.code or "", said, _pause(e.response.headers), t.engine.link.how)
            fault.again = fault.again and e.response.headers.get("x-should-retry") != "false"
            raise fault from None
        except openai.APIConnectionError as e:
            raise Trouble("offline", f"{t.engine.link.url} does not answer. Is the program running?" if self.kind == "local" else f"No connection to {who}", again=True) from e
        except openai.APIError as e:                    # in the middle of the stream
            raise trouble(who, t.model, 200, e.code or "", e.message, again=t.engine.link.how) from None
        if final is None:
            raise Trouble("offline", f"The connection to {who} broke off", again=True)
        if final.usage is not None:
            t.used(final.usage.input_tokens or 0, getattr(final.usage.input_tokens_details, "cached_tokens", 0) or 0, final.usage.output_tokens or 0)
        if final.status == "failed":
            fault = final.error
            raise trouble(who, t.model, 200, str(getattr(fault, "code", "") or ""), str(getattr(fault, "message", "") or ""), again=t.engine.link.how)
        if final.status == "incomplete":
            why = str(getattr(final.incomplete_details, "reason", "") or "")
            raise Trouble("refused", "The model declined this one") if why == "content_filter" else Trouble("cut", "The answer got too long and was cut off")
        items = [done[i] for i in sorted(done)] or [x.to_dict(mode="json") for x in final.output or []]
        said = [x for x in items if x["type"] == "message"]
        no = next((c["refusal"] for x in said for c in x.get("content") or [] if c.get("type") == "refusal"), "")
        if no:
            raise Trouble("refused", f"The model declined this one: {no[:200]}")
        self.items += items
        calls = [Call(x["call_id"], x["name"], _args(x.get("arguments") or ""), x.get("arguments") or "") for x in items if x["type"] == "function_call"]
        return Turn("".join(c.get("text") or "" for c in (said[-1].get("content") or [] if said else [])).strip(), calls)


# ---- a conversation ---------------------------------------------------------------------------------------------------

class Talk:
    """One conversation. `send`, `interrupt` and `close` can be called from any thread; one thread reads it, as a loop."""

    def __init__(self, engine: "Engine", model: str, effort: str, system: str, tools: Sequence[str] = (), headers: Optional[dict] = None, web: bool = False,
                 live: bool = False, warm: bool = False):
        self.engine, self.model, self.effort, self.system = engine, model, effort, system
        self.tools, self.headers, self.web, self.live = tuple(tools), headers, web, live
        self.tokens = {"in": 0, "cached": 0, "out": 0}
        self.first = 0.0                                # when the first thing of the latest answer came
        self._out: queue.Queue = queue.Queue()
        self._jobs: set[asyncio.Task] = set()
        self._over = False
        self._owed: list[Call] = []                     # calls it still has to hear about
        self._have: dict[str, Got] = {}
        self._half: Optional[tuple[str, str]] = None    # a call it was in the middle of writing
        self._cut = False                               # interrupted since it last heard anything
        self._playing = False                           # part of a plan is out: it can't be asked for again
        self._wire: Any = None
        self._turns: Optional[asyncio.Lock] = None
        self._call(self._open, warm)

    # -- from any thread ------------------------------------------------------------------------------------------
    def _call(self, what: Any, *a: Any) -> None:
        self.engine.loop.call_soon_threadsafe(what, *a)

    def send(self, text: str, pictures: Any = ()) -> None:
        """`pictures`: (what it is, JPEG) each."""
        import base64
        if self._over:
            raise RuntimeError("this conversation is over")
        self._call(self._begin, text, [(what, base64.b64encode(jpeg).decode()) for what, jpeg in pictures])

    def interrupt(self) -> None:
        """Stop what it is doing for what was sent last. That is answered with a result, like everything else."""
        self._call(lambda: [t.cancel() for t in self._jobs])

    def close(self) -> None:
        if not self._over:
            self._over = True
            self._call(self._end)

    @property
    def alive(self) -> bool:
        return not self._over

    def __iter__(self) -> Iterator[dict]:
        while (ev := self.next()) is not None:
            yield ev

    def next(self, timeout: Optional[float] = None) -> Optional[dict]:
        """The next thing that happens, or None when it is over. queue.Empty if nothing does in time."""
        while True:
            ev = self._out.get(timeout=timeout)
            if not isinstance(ev, asyncio.Future):
                return ev
            self._call(lambda f=ev: f.done() or f.set_result(None))

    # -- on the engine's thread: what the wire tells ----------------------------------------------------------------
    def starts(self, index: int, name: str) -> None:
        self._half = (name, "")
        self._out.put({"type": "stream_event", "event": {"type": "content_block_start", "index": index, "content_block": {"type": "tool_use", "name": name}}})

    def writes(self, index: int, part: str) -> None:
        if self._half is not None:
            self._half = (self._half[0], self._half[1] + part)
            self._playing = self._playing or self.live and self._half[0] == "run"
        self._out.put({"type": "stream_event", "event": {"type": "content_block_delta", "index": index, "delta": {"type": "input_json_delta", "partial_json": part}}})

    def ends(self, index: int) -> None:
        self._out.put({"type": "stream_event", "event": {"type": "content_block_stop", "index": index}})

    def does(self, name: str, args: dict) -> None:
        self._out.put({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": name, "input": args}]}})

    def used(self, heard: int, cached: int, said: int) -> None:
        for box in (self.tokens, self.engine.tokens):
            box["in"] += heard
            box["cached"] += cached
            box["out"] += said

    # -- on the engine's thread: the conversation ---------------------------------------------------------------------
    def _open(self, warm: bool) -> None:
        self._turns = asyncio.Lock()
        if warm:
            job = asyncio.ensure_future(self._warm())
            self._warming = job                         # (kept, or it could be thrown away half way)

    async def _warm(self) -> None:
        try:
            self._dress()
            await self._wire.warm()
        except Exception as e:
            log.debug("nothing was read ahead: %s", mask(str(e))[:200])

    def _dress(self) -> None:
        if self._wire is None:
            self._wire = (Messages if self.engine.link.kind == "anthropic" else Responses)(self)

    def _begin(self, text: str, pictures: list) -> None:
        job = asyncio.ensure_future(self._answer(text, pictures))
        self._jobs.add(job)
        job.add_done_callback(self._finished)

    def _finished(self, job: asyncio.Task) -> None:
        """Whatever became of it, there is one result."""
        self._jobs.discard(job)
        ev: dict = {"type": "result", "is_error": True, "num_turns": 0}
        if job.cancelled():
            self._cut = True
            ev.update(result="interrupted", why="interrupted")
        elif job.exception() is None:
            ev = job.result()
        else:
            e = job.exception()
            if not isinstance(e, Trouble):
                log.error("the answer could not be read", exc_info=e)
                e = Trouble("other", f"{self.engine.nice} sent something Baton could not read")
            ev.update(result=e.words, why=e.kind)
            self._over = True                           # what was said may be the reason: the next request starts afresh
        self._out.put(ev)
        if self._over and not self._jobs:
            self._out.put(None)

    def _end(self) -> None:
        if not self._jobs:
            self._out.put(None)
        for job in list(self._jobs):
            job.cancel()

    async def _answer(self, text: str, pictures: list) -> dict:
        async with self._turns:
            self._dress()
            if self._cut:
                name, part = self._half or ("", "")
                text = STOPPED + (f"\n(You were writing this call to {name}. The steps in it that are complete may have been carried out: {part[:1500]})" if part else "") + "\n\n" + text
            owed = [(c, self._have.get(c.id) or Got([("text", STOPPED)], True)) for c in self._owed]
            self._wire.tell(owed, text, pictures)
            self._owed, self._have, self._half, self._cut, self._playing = [], {}, None, False, False
            for n in range(1, ROUNDS + 1):
                turn = await self._turn()
                self._half = None
                if not turn.calls and not turn.more:
                    return {"type": "result", "result": turn.text, "is_error": False, "num_turns": n, "usage": dict(self.tokens)}
                if turn.calls:
                    self._owed = turn.calls
                    for call in turn.calls:
                        await self._seen()
                        self._have[call.id] = await self._do(call)
                    self._wire.tell([(c, self._have[c.id]) for c in turn.calls])
                    self._owed, self._have, self._playing = [], {}, False
            raise Trouble("cut", "It went round in circles, so it was stopped")

    async def _turn(self) -> Turn:
        """One answer. A hiccup at the start of it is tried once more; not when part of a plan has been played already."""
        try:
            return await self._wire.turn()
        except Trouble as e:
            if not e.again or e.wait > SOON or self._playing:
                raise
            log.info("once more in %.1f s: %s", e.wait or 0.4, e.kind)
            await asyncio.sleep(e.wait or 0.4)
            return await self._wire.turn()

    async def _seen(self) -> None:
        """Until the reader has dealt with everything so far."""
        mark = self.engine.loop.create_future()
        self._out.put(mark)
        try:
            await asyncio.wait_for(mark, 10)
        except asyncio.TimeoutError:
            log.warning("nobody is reading this conversation")

    async def _do(self, call: Call) -> Got:
        if call.args is None:
            return Got([("text", "That call was not valid JSON, so nothing of it counts as a call. Write it again.")], True)
        if call.name not in self.tools:                 # (this is what keeps the web and the user's files apart)
            log.warning("a tool it does not have: %s", call.name)
            return Got([("text", f"There is no tool called {call.name}.")], True)
        self.does(call.name, call.args)
        return await self.engine.tools.call(call.name, call.args, self.headers)


class Engine:
    """The connection, and the thread its conversations live on."""

    def __init__(self, link: Any, tools: Any = None):
        self.link, self.tools = link, tools or Tools()
        self.nice: str = link.nice
        self.tokens = {"in": 0, "cached": 0, "out": 0}  # since Baton started
        self.loop = asyncio.new_event_loop()
        self._client: Any = None
        threading.Thread(target=self._run, name="baton-engine", daemon=True).start()
        self.loop.call_soon_threadsafe(lambda: self.client)     # reading the provider's library in takes a second or two: now, not later

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()
        self.loop.close()

    @property
    def client(self) -> Any:
        if self._client is None:
            t = time.monotonic()
            self._client = (Messages if self.link.kind == "anthropic" else Responses).client(self)
            log.info("%s is ready to be asked (%.1f s)", self.nice, time.monotonic() - t)
        return self._client

    @property
    def searches(self) -> bool:
        """Can it look things up on the web by itself?"""
        return self.link.kind != "local"

    @property
    def alone(self) -> bool:
        """May it work while the user isn't there? With a ChatGPT plan that takes a yes of its own."""
        return self.link.alone

    def talk(self, model: str, effort: str, system: str, **more: Any) -> Talk:
        return Talk(self, model, effort, system, **more)

    def close(self) -> None:
        async def end() -> None:
            try:
                if self._client is not None:
                    await self._client.close()
            finally:
                self.loop.stop()
        asyncio.run_coroutine_threadsafe(end(), self.loop)
