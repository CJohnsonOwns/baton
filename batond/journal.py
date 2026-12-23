"""The journal: what was asked and what came of it, in one short local file.

The background conversation is closed when Baton is idle, and with it goes everything it knew. The
journal is what the next one is handed when it wakes, like the note a night nurse leaves for the
day shift: that is why "open that page again" still means something an hour later. It also holds
the pages you have named ("call this page the timetable").

It stays on this PC. Typed text is never written here, and addresses are kept without anything
that looks like a sign-in or a key.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit, urlunsplit

from rapidfuzz import fuzz

from . import uia

log = logging.getLogger("baton.journal")
KEEP = 80
SECRET = re.compile(r"token|session|secret|passw|auth|sign[-_]?in|log[-_]?in|oauth|sso|code=|key=|sig=|ticket", re.I)


def safe_url(url: str) -> str:
    """The address without anything private in it, or "" if the page itself is a sign-in."""
    try:
        p = urlsplit(url)
    except ValueError:
        return ""
    if p.scheme not in ("http", "https") or not p.hostname or p.username or SECRET.search(p.netloc + p.path):
        return ""
    query = p.query if len(p.query) <= 120 and not SECRET.search(p.query) else ""
    return urlunsplit((p.scheme, p.netloc, p.path, query, ""))


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", s.lower()).split())


def page_name(title: str) -> str:
    return re.sub(r"\s+[-–—]\s+(Google Chrome|Microsoft\u200b? ?Edge|Mozilla Firefox|Brave|Opera|Vivaldi).*$", "", title).strip()[:90]


class Journal:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self.entries: list[dict] = []
        self.places: dict[str, dict] = {}
        try:
            d = json.loads(path.read_text("utf-8"))
            self.entries, self.places = d.get("entries", []), d.get("places", {})
        except FileNotFoundError:
            pass
        except Exception:
            log.exception("could not read %s", path)

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"entries": self.entries, "places": self.places}, ensure_ascii=False, indent=1), "utf-8")
            tmp.replace(self.path)
        except Exception:
            log.exception("could not save the journal")

    def add(self, words: str, answer: str = "", did: Optional[list[str]] = None, ok: bool = True, page: Optional[dict] = None) -> None:
        with self._lock:
            e = {"at": time.strftime("%Y-%m-%d %H:%M"), "words": words[:200], "answer": answer[:240], "ok": ok}
            if did:
                e["did"] = did[:6]
            if page and page.get("url"):
                e["page"] = page
            self.entries.append(e)
            del self.entries[:-KEEP]
            self._save()

    def today(self) -> list[dict]:
        day = time.strftime("%Y-%m-%d")
        return [e for e in self.entries if e["at"].startswith(day)]

    # -- pages ----------------------------------------------------------------------------------
    @staticmethod
    def page_now(snap=None) -> Optional[dict]:
        """The page in front, if the window in front is a browser."""
        try:
            snap = snap or uia.snapshot()
            url = safe_url(snap.url())
            return {"name": page_name(snap.title), "url": url} if url else None
        except Exception:
            return None

    def name_page(self, name: str):
        page = self.page_now()
        if page is None:
            return "warn", "The window in front isn't a web page I can remember"
        name = re.sub(r"\s+(?:page|site|website)$", "", _norm(name))
        with self._lock:
            self.places[name] = {"name": name, "url": page["url"]}
            self._save()
        return "say", f"Saved. Say “open {name}” any time"

    def place(self, name: str) -> Optional[dict]:
        n = _norm(name)
        if n in self.places:
            return self.places[n]
        for key, p in self.places.items():
            if len(n) >= 5 and fuzz.ratio(n, key) >= 90:
                return p
        return None

    # -- for the model ----------------------------------------------------------------------------
    def brief(self, limit: int = 8) -> str:
        """The last few requests, oldest first, as a note to a model that has just been woken up."""
        rows = self.entries[-limit:]
        out = []
        today = time.strftime("%Y-%m-%d")
        for e in rows:
            when = e["at"][11:] if e["at"].startswith(today) else e["at"]
            line = f'- {when} they said "{e["words"]}"'
            if e.get("answer"):
                line += f" -> {e['answer']}"
            elif e.get("did"):
                line += f" -> {'; '.join(e['did'])}"
            if e.get("page"):
                line += f' [page: {e["page"]["name"]} {e["page"]["url"]}]'
            out.append(line)
        if self.places:
            out.append("Pages they have named: " + "; ".join(f"{p['name']} = {p['url']}" for p in list(self.places.values())[-20:]))
        return "\n".join(out)
