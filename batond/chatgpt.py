"""Sign in with ChatGPT, for open-source programs that run on the user's own PC.

This follows https://developers.openai.com/siwc/token-sharing-open-source step by step. In short: the user signs in at
OpenAI in their own browser, OpenAI gives this one copy of Baton its own registration and a token that is only good for
the models, and Baton uses it for this user and nothing else. There is no secret in the program and no server of ours.

  * The registration (`client_id`) and the name of this PC's copy (`host`) are kept for the next sign-in. The tokens are
    in Windows' Credential Manager (vault.py), never in a file, a log or an address.
  * A token lives an hour. The one that renews it is good for one use, so only one process renews at a time.
  * A sign-in is only thrown away when OpenAI says it is over, not because the network was down.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import http.server
import json
import logging
import msvcrt
import secrets
import threading
import time
import uuid
import webbrowser
from typing import Any, Callable, Iterator, Optional
from urllib.parse import parse_qs, urlencode, urlsplit

log = logging.getLogger("baton.chatgpt")
APP = "Baton"                                           # the app's own name, as the user sees it at OpenAI
ISSUER = AUTH = "https://auth.openai.com"
API = "https://api.openai.com/v1"
USAGE = "https://chatgpt.com/settings/usage"
MAY = "chatgpt.tokens.use.direct"                       # without this one the plan must not be used
SCOPES = f"openid profile email offline_access resource.invoke {MAY}"
OVER = ("invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired", "refresh_token_invalidated", "refresh_token_reused")
EARLY = 180.0                                           # renew this long before it runs out


class SignedOut(Exception):
    """There is no sign-in, or OpenAI has ended it."""


class NoAnswer(Exception):
    """OpenAI could not be reached, or had trouble of its own. The sign-in is still good."""


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _post(url: str, **fields: str) -> tuple[int, dict]:
    import httpx2
    try:
        r = httpx2.post(url, data=fields, timeout=30)
    except httpx2.HTTPError as e:
        raise NoAnswer(f"No connection to OpenAI ({type(e).__name__})") from None        # (its own words can hold the address)
    if r.status_code >= 500:
        raise NoAnswer(f"OpenAI's sign-in has trouble right now ({r.status_code})")
    try:
        body = r.json() if r.content else {}
    except ValueError:
        body = {}
    return r.status_code, body if isinstance(body, dict) else {}


def _code(body: dict) -> str:
    e = body.get("error")
    return str(e.get("code") or e.get("type") or "") if isinstance(e, dict) else str(e or "")


class Listener:
    """Waits on this PC for the browser to come back from OpenAI."""

    def __init__(self) -> None:
        self.got: Optional[dict[str, str]] = None
        here = threading.Event()
        self._here = here
        outer = self

        class Page(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                at = urlsplit(self.path)
                if at.path != "/auth/callback" or outer.got is not None:
                    self.send_error(404)
                    return
                outer.got = {k: v[0] for k, v in parse_qs(at.query).items()}
                page = b"<!doctype html><meta charset=utf-8><title>Baton</title><p style='font:18px sans-serif;margin:4em'>You can close this page and go back to Baton.</p>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)
                here.set()

            def log_message(self, *a: Any) -> None:     # the address holds the code: it is never written down
                pass

        self.http = http.server.HTTPServer(("127.0.0.1", 0), Page)
        self.uri = f"http://127.0.0.1:{self.http.server_port}/auth/callback"
        threading.Thread(target=self.http.serve_forever, name="baton-sign-in", daemon=True).start()

    def wait(self, seconds: float) -> Optional[dict[str, str]]:
        return self.got if self._here.wait(seconds) else None

    def close(self) -> None:
        self.http.shutdown()
        self.http.server_close()


class Account:
    """The ChatGPT sign-in of this copy of Baton. `book` is a connect.Book: what is no secret, and the vault."""

    def __init__(self, book: Any):
        self.book = book
        self._lock = threading.Lock()

    # -- what is kept ------------------------------------------------------------------------------------------
    def kept(self) -> dict:
        raw = self.book.vault.get("chatgpt")
        return json.loads(raw) if raw else {}

    def _keep(self, record: dict) -> None:
        self.book.vault.put("chatgpt", json.dumps(record))

    @property
    def signed_in(self) -> bool:
        return bool(self.kept().get("refresh"))

    def _tokens(self, got: dict, before: dict) -> dict:
        return {**before, "access": got["access_token"], "refresh": got.get("refresh_token") or before.get("refresh", ""), "until": time.time() + float(got.get("expires_in") or 3600),
                "scopes": str(got["scope"]).split() if got.get("scope") else before.get("scopes", [])}

    # -- signing in ----------------------------------------------------------------------------------------------
    def sign_in(self, other: bool = False, patience: float = 300.0, show: Optional[Callable[[str], Any]] = None) -> dict:
        """Opens OpenAI's page in the browser and waits. `other`: with a different account than last time.
        Nothing that is kept changes until everything has been checked. Raises ValueError in plain words."""
        known = self.kept() if not other else {}
        mine = known.get("client_id", "")
        host = self.book.host()                         # kept before the first sign-in, and the same ever after
        state, nonce, verifier = (secrets.token_urlsafe(n) for n in (32, 32, 64))
        door = Listener()
        try:
            ask = {"client_id": mine or "dynamic_agent_client", "ext_agent_host_id": host, "response_type": "code", "redirect_uri": door.uri, "scope": SCOPES, "resource": API,
                   "state": state, "nonce": nonce, "code_challenge_method": "S256", "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest())}
            if not mine:
                ask["agent_name_hint"] = APP
            (show or webbrowser.open)(f"{AUTH}/api/accounts/authorize?{urlencode(ask)}")
            back = door.wait(patience)
        finally:
            door.close()
        if back is None:
            raise ValueError("Nobody signed in within five minutes, so nothing has changed")
        if not secrets.compare_digest(back.get("state", ""), state):
            raise ValueError("The answer did not belong to this sign-in, so it was thrown away. Try again")
        if back.get("error"):
            raise ValueError("You said no at OpenAI, so nothing has changed" if back["error"] == "access_denied" else f"OpenAI did not allow it ({back['error'][:60]})")
        issued = back.get("client_id", "")
        if mine and issued and issued != mine:
            raise ValueError("OpenAI answered for another registration, so nothing has changed")
        client = mine or issued
        if not client or client == "dynamic_agent_client" or not back.get("code"):
            raise ValueError("OpenAI did not finish the sign-in. Try again")
        try:
            status, got = _post(f"{AUTH}/api/accounts/oauth/token", grant_type="authorization_code", client_id=client, code=back["code"], code_verifier=verifier,
                                redirect_uri=door.uri, resource=API)
        except NoAnswer as e:
            raise ValueError(str(e)) from None
        if status != 200 or not got.get("access_token"):
            raise ValueError(f"OpenAI did not finish the sign-in ({_code(got) or status}). Try again")
        who = self._checked(got.get("id_token", ""), client, nonce)
        if known.get("sub") and known["sub"] != who["sub"]:
            raise ValueError("That is another ChatGPT account than last time. To change over: .\\connect.ps1 chatgpt --other")
        record = self._tokens(got, {"client_id": client, "sub": who["sub"], "email": who.get("email", "")})
        if MAY not in record["scopes"]:
            raise ValueError("OpenAI signed you in but did not allow Baton to use your plan. It needs ChatGPT Plus or Pro, and your yes on that page")
        self._keep(record)
        log.info("signed in with ChatGPT")
        return record

    @staticmethod
    def _checked(id_token: str, client: str, nonce: str) -> dict:
        """The proof of who signed in, checked against OpenAI's own published keys."""
        import jwt
        try:
            key = jwt.PyJWKClient(f"{AUTH}/.well-known/jwks.json", timeout=20).get_signing_key_from_jwt(id_token)
            if key.algorithm_name.startswith("HS"):
                raise ValueError("wrong kind of key")
            who = jwt.decode(id_token, key.key, algorithms=[key.algorithm_name], audience=client, issuer=ISSUER, leeway=60, options={"require": ["exp", "iss", "aud", "sub"]})
        except Exception as e:
            raise ValueError(f"OpenAI's answer could not be verified ({type(e).__name__}), so nothing has changed") from None
        if not secrets.compare_digest(str(who.get("nonce", "")), nonce):
            raise ValueError("OpenAI's answer did not belong to this sign-in, so nothing has changed")
        return who

    # -- using it --------------------------------------------------------------------------------------------------
    def token(self, refused: str = "") -> str:
        """A token that works now. `refused`: the one that has just been turned down."""
        fresh = lambda k: k.get("access") and k["access"] != refused and k["until"] - time.time() > EARLY
        k = self.kept()
        if fresh(k):
            return k["access"]
        with self._alone():
            k = self.kept()                             # another process may have done it a moment ago
            if fresh(k):
                return k["access"]
            if not k.get("refresh"):
                raise SignedOut("You are not signed in with ChatGPT. To sign in: .\\connect.ps1 chatgpt")
            try:
                status, got = _post(f"{AUTH}/api/accounts/oauth/token", grant_type="refresh_token", client_id=k["client_id"], refresh_token=k["refresh"], resource=API)
                if status == 200 and got.get("access_token"):
                    k = self._tokens(got, k)
                    self._keep(k)
                    log.info("the ChatGPT sign-in was renewed")
                    return k["access"]
                if _code(got) in OVER:
                    self._forget(k)
                    raise SignedOut("Your ChatGPT sign-in has ended. To sign in again: .\\connect.ps1 chatgpt")
                raise NoAnswer(f"OpenAI did not renew the sign-in ({_code(got) or status})")
            except NoAnswer:
                if k["access"] != refused and k["until"] - time.time() > 5:
                    return k["access"]                  # not renewed, but still good for a moment
                raise

    @contextlib.contextmanager
    def _alone(self) -> Iterator[None]:
        """Only one thread of one process renews at a time: the renewing token is good for one use."""
        with self._lock, open(self.book.path.with_name("chatgpt.lock"), "a+b") as f:
            end = time.monotonic() + 45
            while True:
                try:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() > end:
                        raise NoAnswer("Another copy of Baton is still renewing the sign-in") from None
                    time.sleep(0.1)
            try:
                yield
            finally:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)

    def _forget(self, k: dict) -> None:
        """The tokens go. Which registration it was stays, so the next sign-in doesn't make a new one."""
        self._keep({"client_id": k["client_id"], "sub": k.get("sub", "")})

    def models(self) -> list[dict]:
        """What this account may use: [{"slug", "display_name"}]."""
        import httpx2
        try:
            r = httpx2.get(f"{API}/models", headers={"Authorization": f"Bearer {self.token()}"}, timeout=20)
            return [m for m in r.json().get("models") or [] if m.get("visibility") == "list"] if r.status_code == 200 else []
        except (httpx2.HTTPError, ValueError, AttributeError):
            return []

    def sign_out(self) -> bool:
        """Ends it at OpenAI, and here. False: only here, because OpenAI could not confirm it."""
        k, ended = self.kept(), False
        if not k:
            return True
        if k.get("refresh"):
            import httpx2
            for wait in (0, 1, 3):
                time.sleep(wait)
                try:
                    where = httpx2.get(f"{AUTH}/.well-known/openid-configuration", timeout=15).json()["revocation_endpoint"]
                    ended = _post(where, token=k["refresh"], token_type_hint="refresh_token", client_id=k["client_id"])[0] == 200
                    break
                except (httpx2.HTTPError, NoAnswer, KeyError, ValueError):
                    continue
        else:
            ended = True
        self._forget(k)
        return ended


def new_host() -> str:
    return f"urn:uuid:{uuid.uuid4()}"
