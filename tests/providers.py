"""Providers that live on this PC, for the tests: they speak the formats of Anthropic's Messages API and OpenAI's Responses
API, and OpenAI's sign-in. No test ever talks to a real one.

    with Provider([Use("run", {...})], [Say("✓ Done")]) as p:      one list for each request it will get
        ...
        p.asked      what it was sent: (path, headers, body)
        p.wrong      what the real one would have turned down

An answer can also hold back (Hold), break off (Cut), end in another way (Stop, Error) or be refused at the door (Fault).
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import json
import threading
import time
from typing import Any, NamedTuple
from urllib.parse import parse_qs, urlsplit


class Say(NamedTuple):
    text: str


class Think(NamedTuple):
    text: str = ""


class Use(NamedTuple):
    name: str
    args: Any               # a dict; or the letters themselves, when they are to be wrong; or a list of letters with a Hold in between
    id: str = ""


class Search(NamedTuple):
    query: str


class Hold(NamedTuple):
    gate: threading.Event   # nothing more comes until it is set


class Cut(NamedTuple):
    """The connection breaks."""


class Stop(NamedTuple):
    reason: str             # as the provider calls it
    detail: str = ""


class Error(NamedTuple):
    code: str
    message: str = "Something went wrong"


class Fault(NamedTuple):
    status: int
    body: dict
    headers: dict = {}


class MemoryVault:
    """vault.Vault without Windows: tests leave nothing in the Credential Manager."""

    def __init__(self) -> None:
        self.kept: dict[str, str] = {}

    def put(self, what: str, secret: str) -> None:
        self.kept[what] = secret

    def get(self, what: str) -> str:
        return self.kept.get(what, "")

    def drop(self, what: str) -> None:
        self.kept.pop(what, None)


def _pieces(text: str, n: int = 7) -> list[str]:
    return [text[i:i + n] for i in range(0, len(text), n)] or [""]


def _letters(args: Any) -> str:
    return args if isinstance(args, str) else "".join(x for x in args if isinstance(x, str)) if isinstance(args, list) else json.dumps(args)


def _written(args: Any) -> list:
    """The same, piece by piece."""
    return [y for x in args for y in (_pieces(x) if isinstance(x, str) else [x])] if isinstance(args, list) else _pieces(_letters(args))


# ---- Anthropic --------------------------------------------------------------------------------------------------------

def anthropic_events(parts: list, model: str, n: int) -> Any:
    usage = {"input_tokens": 20, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 100, "output_tokens": 1}
    yield {"type": "message_start", "message": {"id": f"msg_{n}", "type": "message", "role": "assistant", "model": model, "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}}
    yield {"type": "ping"}
    i, reason, detail = 0, "", ""
    for part in parts:
        if isinstance(part, (Hold, Cut)):
            yield part
        elif isinstance(part, Error):
            yield {"type": "error", "error": {"type": part.code, "message": part.message}}
            return
        elif isinstance(part, Stop):
            reason, detail = part
        else:
            blocks = _anthropic_blocks(part, n, i)
            for block, deltas in blocks:
                yield {"type": "content_block_start", "index": i, "content_block": block}
                for d in deltas:
                    yield d if isinstance(d, (Hold, Cut)) else {"type": "content_block_delta", "index": i, "delta": d}
                yield {"type": "content_block_stop", "index": i}
                i += 1
    reason = reason or ("tool_use" if any(isinstance(p, Use) for p in parts) else "end_turn")
    delta: dict = {"stop_reason": reason, "stop_sequence": None}
    if detail:
        delta["stop_details"] = {"type": "refusal", "category": detail, "explanation": "No."}
    if any(isinstance(p, Search) for p in parts):
        delta["container"] = {"id": "container_1", "expires_at": "2030-01-01T00:00:00Z"}
    yield {"type": "message_delta", "delta": delta, "usage": {"output_tokens": 30}}
    yield {"type": "message_stop"}


def _anthropic_blocks(part: Any, n: int, i: int) -> list[tuple[dict, list]]:
    if isinstance(part, Say):
        return [({"type": "text", "text": ""}, [{"type": "text_delta", "text": x} for x in _pieces(part.text)])]
    if isinstance(part, Think):
        return [({"type": "thinking", "thinking": "", "signature": ""}, [{"type": "signature_delta", "signature": f"signed-{n}-{i}"}])]
    if isinstance(part, Search):
        id = f"srvtoolu_{n}_{i}"
        return [({"type": "server_tool_use", "id": id, "name": "web_search", "input": {}}, [{"type": "input_json_delta", "partial_json": x} for x in _pieces(json.dumps({"query": part.query}))]),
                ({"type": "web_search_tool_result", "tool_use_id": id, "content": [{"type": "web_search_result", "url": "https://example.com/", "title": "A page", "encrypted_content": "abc", "page_age": None}]}, [])]
    return [({"type": "tool_use", "id": part.id or f"toolu_{n}_{i}", "name": part.name, "input": {}}, [x if isinstance(x, Hold) else {"type": "input_json_delta", "partial_json": x} for x in ["", *_written(part.args)]])]


ANTHROPIC_FIELDS = {"model", "max_tokens", "messages", "system", "tools", "output_config", "container", "cache_control", "stream", "fallbacks"}


def anthropic_wrong(body: dict, headers: dict) -> str:
    """What the real one would say no to."""
    if set(body) - ANTHROPIC_FIELDS:
        return f"unknown fields: {set(body) - ANTHROPIC_FIELDS}"
    if not (headers.get("x-api-key") or headers.get("authorization", "").startswith("Bearer ")) or not headers.get("anthropic-version"):
        return "no key or version"
    if ("fallbacks" in body) != ("server-side-fallback" in headers.get("anthropic-beta", "")):
        return "fallbacks and its header go together"
    owed: list[str] = []
    for m in body["messages"]:
        content = m["content"] if isinstance(m["content"], list) else [{"type": "text", "text": m["content"]}]
        if not content:
            return "an empty message"
        given = [b["tool_use_id"] for b in content if b["type"] == "tool_result"]
        if sorted(given) != sorted(owed):
            return f"tool_use without its tool_result: {owed} but {given}"
        if any(b["type"] == "text" and not b["text"] for b in content):
            return "text content blocks must be non-empty"
        owed = [b["id"] for b in content if b["type"] == "tool_use"]
        if m["role"] == "assistant" and any(b["type"] == "thinking" and not b.get("signature") for b in content):
            return "thinking without its signature"
    return "the last call was not answered" if owed else ""


# ---- OpenAI ------------------------------------------------------------------------------------------------------------

def openai_events(parts: list, model: str, n: int, group: str = "") -> Any:
    base = {"id": f"resp_{n}", "object": "response", "created_at": 1, "model": model, "output": [], "error": None, "incomplete_details": None, "instructions": None, "metadata": {},
            "parallel_tool_calls": True, "temperature": 1.0, "tool_choice": "auto", "tools": [], "top_p": 1.0, "usage": None, "status": "in_progress"}
    k = iter(range(10_000))
    ev = lambda type, **f: {"type": type, "sequence_number": next(k), **f}
    yield ev("response.created", response=base)
    yield ev("response.in_progress", response=base)
    i, out, status, more = 0, [], "completed", {}
    for part in parts:
        if isinstance(part, (Hold, Cut)):
            yield part
            continue
        if isinstance(part, Error):
            yield ev("error", code=part.code, message=part.message, param=None)
            return
        if isinstance(part, Stop):
            status = "failed" if part.reason == "failed" else "incomplete"
            more = {"error": {"code": part.detail, "message": "It failed"}} if status == "failed" else {"incomplete_details": {"reason": part.reason}}
            continue
        id = f"item_{n}_{i}"
        if isinstance(part, Think):
            item = {"id": id, "type": "reasoning", "summary": [], "encrypted_content": f"sealed-{n}-{i}"}
            yield ev("response.output_item.added", output_index=i, item={**item, "encrypted_content": ""})
        elif isinstance(part, Search):
            item = {"id": id, "type": "web_search_call", "status": "completed", "action": {"type": "search", "query": part.query, "queries": [part.query]}}
            yield ev("response.output_item.added", output_index=i, item={**item, "status": "in_progress"})
        elif isinstance(part, Say):
            text = {"type": "output_text", "text": part.text, "annotations": [], "logprobs": []}
            item = {"id": id, "type": "message", "role": "assistant", "status": "completed", "content": [text]}
            yield ev("response.output_item.added", output_index=i, item={**item, "status": "in_progress", "content": []})
            yield ev("response.content_part.added", output_index=i, item_id=id, content_index=0, part={**text, "text": ""})
            for x in _pieces(part.text):
                yield ev("response.output_text.delta", output_index=i, item_id=id, content_index=0, delta=x, logprobs=[])
            yield ev("response.output_text.done", output_index=i, item_id=id, content_index=0, text=part.text, logprobs=[])
        else:
            item = {"id": id, "type": "function_call", "status": "completed", "name": part.name, "call_id": part.id or f"call_{n}_{i}", "arguments": _letters(part.args),
                    **({"namespace": group} if group else {})}
            yield ev("response.output_item.added", output_index=i, item={**item, "status": "in_progress", "arguments": ""})
            for x in _written(part.args):
                yield x if isinstance(x, Hold) else ev("response.function_call_arguments.delta", output_index=i, item_id=id, delta=x)
            yield ev("response.function_call_arguments.done", output_index=i, item_id=id, name=part.name, arguments=item["arguments"])
        yield ev("response.output_item.done", output_index=i, item=item)
        out.append(item)
        i += 1
    usage = {"input_tokens": 120, "input_tokens_details": {"cached_tokens": 100}, "output_tokens": 30, "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 150}
    yield ev(f"response.{status}", response={**base, "status": status, "output": out, "usage": usage, **more})


OPENAI_FIELDS = {"model", "input", "store", "include", "tools", "reasoning", "stream", "instructions", "prompt_cache_options"}
# From OpenAI's rules for a ChatGPT plan. (Some of these it ignores, some it turns down: none of them belongs there.)
NOT_ON_A_PLAN = {"background", "conversation", "max_output_tokens", "max_tool_calls", "metadata", "moderation", "multi_agent", "prompt", "prompt_cache_retention", "safety_identifier", "temperature",
                 "top_logprobs", "top_p", "truncation", "user", "previous_response_id", "service_tier", "prompt_cache_options"}


def openai_wrong(body: dict, headers: dict) -> str:
    if set(body) - OPENAI_FIELDS:
        return f"unknown fields: {set(body) - OPENAI_FIELDS}"
    if body.get("store") is not False:
        return "store has to be false"
    if not headers.get("authorization", "").startswith("Bearer ") or headers.get("openai-organization") or headers.get("openai-project"):
        return "the wrong headers"
    calls = [x["call_id"] for x in body["input"] if x.get("type") == "function_call"]
    given = [x["call_id"] for x in body["input"] if x.get("type") == "function_call_output"]
    return "" if calls == given else f"No tool output found for function call: {calls} but {given}"


# ---- the server ----------------------------------------------------------------------------------------------------------

class Provider:
    def __init__(self, *answers: Any):
        self.answers = list(answers)
        self.asked: list[tuple[str, dict, dict]] = []
        self.warmed: list[dict] = []                # what was only read ahead
        self.wrong: list[str] = []
        self.on_ask: Any = None                     # (path, headers, body) -> a Fault, or None
        self.models = 0
        self.catalog: list[str] = []                # what a ChatGPT account is offered
        outer = self

        class Page(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a: Any) -> None:
                pass

            def handle(self) -> None:
                try:
                    super().handle()
                except (ConnectionError, OSError):
                    pass                            # the other side hung up: that is one of the things being tested

            def reply(self, status: int, body: Any, headers: dict = {}) -> None:
                raw = json.dumps(body).encode()
                self.send_response(status)
                for k, v in {"Content-Type": "application/json", "Content-Length": str(len(raw)), **headers}.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                outer.get(self, urlsplit(self.path).path)

            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.post(self, urlsplit(self.path).path, {k.lower(): v for k, v in self.headers.items()}, raw)

            def stream(self, events: Any) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                for e in events:
                    if isinstance(e, Hold):
                        e.gate.wait(20)
                    elif isinstance(e, Cut):
                        self.close_connection = True
                        self.connection.close()
                        return
                    else:
                        raw = f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode()
                        self.wfile.write(f"{len(raw):x}\r\n".encode() + raw + b"\r\n")
                        self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, *a: Any) -> None:
                pass

        self.http = Server(("127.0.0.1", 0), Page)
        self.root = f"http://127.0.0.1:{self.http.server_port}"

    def __enter__(self) -> "Provider":
        threading.Thread(target=lambda: self.http.serve_forever(0.05), daemon=True).start()
        return self

    def __exit__(self, *a: Any) -> None:
        self.http.shutdown()
        self.http.server_close()

    def get(self, page: Any, path: str) -> None:
        if path == "/v1/models":
            self.models += 1
            page.reply(200, {"object": "list", "data": [], "has_more": False, "first_id": None, "last_id": None, "models": [{"slug": m, "display_name": m, "visibility": "list"} for m in self.catalog]})
        else:
            page.reply(404, {})

    def post(self, page: Any, path: str, headers: dict, raw: bytes) -> None:
        body = json.loads(raw)
        ours = path == "/v1/messages"
        if body.get("max_tokens") == 0 or body.get("prompt_cache_options"):
            self.warmed.append(body)
            page.reply(200, {"id": "x", "type": "message", "role": "assistant", "model": body["model"], "content": [], "output": [], "stop_reason": None, "stop_sequence": None,
                             "usage": {"input_tokens": 0, "output_tokens": 0}})
            return
        self.asked.append((path, headers, body))
        no = anthropic_wrong(body, headers) if ours else openai_wrong(body, headers) if path == "/v1/responses" else f"nothing at {path}"
        if no:
            self.wrong.append(no)
        fault = self.on_ask(path, headers, body) if self.on_ask else None
        answer = fault or (Fault(400, {"type": "error", "error": {"type": "invalid_request_error", "code": "invalid_request_error", "message": no}}) if no else self.answers.pop(0) if self.answers else [Say("(nothing more was planned)")])
        if isinstance(answer, Fault):
            page.reply(answer.status, answer.body, answer.headers)
        else:
            group = next((t["name"] for t in body.get("tools", []) if t.get("type") == "namespace"), "")
            page.stream(anthropic_events(answer, body["model"], len(self.asked)) if ours else openai_events(answer, body["model"], len(self.asked), group))


class SignIn(Provider):
    """OpenAI's sign-in and its models in one: `browser` is the user, who says yes there."""

    def __init__(self, *answers: Any):
        super().__init__(*answers)
        import jwt
        from cryptography.hazmat.primitives.asymmetric import rsa
        self.jwt, self.key = jwt, rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.codes: dict[str, dict] = {}
        self.good: set[str] = set()                 # tokens that work
        self.renewers: dict[str, bool] = {}         # each is good once
        self.renewals = 0
        self.pages: list[dict] = []                 # what the browser was sent to
        self.revoked: list[str] = []
        self.scope = ""                             # "" = all that was asked for
        self.who = {"sub": "user-1", "email": "ada@example.com"}
        self.twist: dict = {}                       # what this answer gets wrong
        self.token_fault: Any = None                # a Fault for the next requests for a token

    # -- the browser ------------------------------------------------------------------------------------------------
    def browser(self, url: str) -> None:
        import urllib.request
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        self.pages.append({"path": urlsplit(url).path, **q})
        client = q["client_id"] if q["client_id"] != "dynamic_agent_client" else "agent-client-1"
        code = f"code-{len(self.pages)}"
        self.codes[code] = {"q": q, "client": client}
        back = {"code": code, "state": q["state"], "client_id": client, **{k: v for k, v in self.twist.items() if k in ("state", "client_id", "error")}}
        from urllib.parse import urlencode
        urllib.request.urlopen(q["redirect_uri"] + "?" + urlencode(back), timeout=5).read()

    # -- the server ---------------------------------------------------------------------------------------------------
    def get(self, page: Any, path: str) -> None:
        if path == "/.well-known/jwks.json":
            n = self.key.public_key().public_numbers()
            b64 = lambda i: base64.urlsafe_b64encode(i.to_bytes((i.bit_length() + 7) // 8, "big")).rstrip(b"=").decode()
            page.reply(200, {"keys": [{"kty": "RSA", "use": "sig", "alg": "RS256", "kid": "k1", "n": b64(n.n), "e": b64(n.e)}]})
        elif path == "/.well-known/openid-configuration":
            page.reply(200, {"issuer": self.root, "revocation_endpoint": self.root + "/oauth/revoke"})
        else:
            super().get(page, path)

    def tokens(self, client: str, nonce: str, scope: str) -> dict:
        n = len(self.renewers) + 1
        access, renew = f"access-{n}", f"renew-{n}"
        self.good.add(access)
        self.renewers[renew] = True
        now = int(time.time())
        claims = {"iss": self.root, "aud": client, "iat": now, "exp": now + 600, "nonce": nonce, **self.who, **{k: v for k, v in self.twist.items() if k in ("iss", "aud", "exp", "nonce")}}
        key: Any = self.key
        if self.twist.get("forged"):
            from cryptography.hazmat.primitives.asymmetric import rsa
            key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        return {"access_token": access, "refresh_token": renew, "id_token": self.jwt.encode(claims, key, "RS256", headers={"kid": "k1"}), "token_type": "Bearer", "expires_in": 3600, "scope": self.scope or scope}

    def post(self, page: Any, path: str, headers: dict, raw: bytes) -> None:
        if path == "/v1/messages" or path == "/v1/responses" and headers.get("authorization", "").startswith("Bearer sk-"):
            super().post(page, path, headers, raw)              # with a key, not with a plan
            return
        if path == "/v1/responses":
            body = json.loads(raw)
            if set(body) & NOT_ON_A_PLAN:
                self.wrong.append(f"not on a plan: {set(body) & NOT_ON_A_PLAN}")
            if any(t["type"] not in ("namespace", "web_search") for t in body.get("tools", [])):
                self.wrong.append("on a plan, tools go in a namespace")
            if headers.get("authorization", "").removeprefix("Bearer ") not in self.good:
                self.asked.append((path, headers, body))
                page.reply(401, {"detail": "Your authentication token has expired."})
                return
            super().post(page, path, headers, raw)
            return
        q = {k: v[0] for k, v in parse_qs(raw.decode()).items()}
        if path == "/oauth/revoke":
            self.revoked.append(q["token"])
            page.reply(200, {})
        elif path != "/api/accounts/oauth/token":
            page.reply(404, {})
        elif self.token_fault is not None:
            page.reply(self.token_fault.status, self.token_fault.body, self.token_fault.headers)
        elif q["grant_type"] == "authorization_code":
            was = self.codes.pop(q["code"], None)
            proof = base64.urlsafe_b64encode(hashlib.sha256(q["code_verifier"].encode()).digest()).rstrip(b"=").decode()
            if was is None or was["client"] != q["client_id"] or was["q"]["code_challenge"] != proof or was["q"]["redirect_uri"] != q["redirect_uri"]:
                page.reply(400, {"error": "invalid_grant"})
            else:
                page.reply(200, self.tokens(q["client_id"], was["q"]["nonce"], was["q"]["scope"]))
        else:
            self.renewals += 1
            if not self.renewers.get(q["refresh_token"]):
                page.reply(400, {"error": {"code": "refresh_token_reused", "message": "used before"}})
            else:
                self.renewers[q["refresh_token"]] = False
                got = self.tokens(q["client_id"], "", "")
                got.pop("scope")
                page.reply(200, got)
