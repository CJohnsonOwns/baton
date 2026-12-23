"""Cards: a proper answer on screen when one sentence isn't enough.

A model fills a card with plain blocks (text, a list, steps, a table, bars, facts); the overlay
draws them in Baton's own style, so a card always looks right and nothing in it can run. The last
ones are kept, so "show me that chart again" needs no model.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Optional

from rapidfuzz import fuzz, utils

from .stage import Stage

log = logging.getLogger("baton.cards")
KEEP = 30
STAY = 300.0            # seconds on screen before a card folds away by itself
KINDS = ("text", "list", "steps", "table", "bars", "facts")

HELP = {"title": "Things you can say", "blocks": [
    {"facts": [
        ["Mic", "Tap Right Ctrl: on. Tap again: off. Or “keep listening” and “mic off”. “Next look” changes the light around the icon"],
        ["Windows", "“Put Chrome on my left monitor” · “Minimize Paint” · “Snap this to the right half” · “Put it back”"],
        ["Layouts", "“Save this layout as work” · “Work layout”"],
        ["Open", "“Open Notepad” · “Go to YouTube” · “Sound settings”"],
        ["Search", "“Google easy bread recipes” · “Search YouTube for lo-fi”"],
        ["Click", "“Click Save” · “Show numbers”, then “twelve”"],
        ["Read", "“Scroll down” · “Keep scrolling”, then “faster”, “slower”, “stop”"],
        ["Write", "“Type hello there” · “Start dictating”, then “scratch that”, “stop dictating”"],
        ["Sound", "“Volume thirty” · “Mute” · “Next song”"],
        ["Time", "“Timer for ten minutes” · “Remind me in an hour to check the oven”"],
        ["Teach", "“Watch me”, do it, “done”, then “call that morning setup”"],
        ["Again", "“Do that again” · “Show that chart again” · “What did we do today?”"],
        ["Undo", "“Undo what you just did” puts back what Baton changed"],
        ["Jobs", "“Carry on” · “Carry on with the painting” · “Where was I?”"],
        ["Meanwhile", "“In the background, look up …” · “When you're done, …” · “Tell me when the download is ready”"],
        ["Smarter", "“Get Sonnet to do it” · “Ask Opus why” · “Use Fable for this” · “Hang up”"],
        ["Stop", "“Stop”, “wait” or “skip”, any time"]]},
    {"text": "Join them up: “Open Notepad and put it on my left monitor.” “Hide that” puts a card away. Anything else goes to your AI."}]}

NEWS = {"title": "New in Baton 0.6", "blocks": [
    {"facts": [
        ["First", "This is the first public version. There is nothing older to compare it with"]]},
    {"text": "“What can I say?” shows everything. “Hide that” puts this away."}]}


def _s(v: Any, n: int) -> str:
    return " ".join(str("" if v is None else v).split())[:n]


def tidy(title: str, blocks: Any) -> dict:
    """Check and trim what a model wrote. Raises ValueError with advice it can act on."""
    if isinstance(blocks, dict):
        blocks = [blocks]
    if isinstance(blocks, str):
        blocks = [{"text": blocks}]
    if not isinstance(blocks, list) or not blocks:
        raise ValueError('blocks must be a list such as [{"text": "..."}, {"bars": [["Rent", 1200], ["Food", 640]]}]')
    out = []
    for i, b in enumerate(blocks[:8], 1):
        if isinstance(b, str):
            b = {"text": b}
        if not isinstance(b, dict):
            raise ValueError(f"block {i}: expected an object")
        kind = next((k for k in KINDS if k in b), None)
        if kind is None:
            raise ValueError(f"block {i}: use one of {', '.join(KINDS)}")
        v = b[kind]
        if kind == "text":
            clean: dict = {"text": _s(v, 600)}
        elif kind in ("list", "steps"):
            if not isinstance(v, list):
                raise ValueError(f"block {i}: {kind} must be a list of strings")
            clean = {kind: [_s(x, 220) for x in v[:14]]}
        elif kind == "facts":
            rows = list(v.items()) if isinstance(v, dict) else v
            if not isinstance(rows, list) or any(not isinstance(r, (list, tuple)) or len(r) != 2 for r in rows):
                raise ValueError(f"block {i}: facts must be pairs, [[\"Name\", \"value\"], ...]")
            clean = {"facts": [[_s(a, 40), _s(c, 240)] for a, c in rows[:16]]}
        elif kind == "table":
            rows = v.get("rows") if isinstance(v, dict) else v
            head = v.get("head") if isinstance(v, dict) else None
            if not isinstance(rows, list) or any(not isinstance(r, (list, tuple)) for r in rows):
                raise ValueError(f'block {i}: table must be {{"head": [...], "rows": [[...], ...]}}')
            clean = {"table": {"head": [_s(x, 40) for x in (head or [])[:6]], "rows": [[_s(x, 90) for x in r[:6]] for r in rows[:16]]}}
        else:
            rows = list(v.items()) if isinstance(v, dict) else v
            bars = []
            for r in rows if isinstance(rows, list) else []:
                if isinstance(r, dict):
                    r = [r.get("label") or r.get("name"), r.get("value"), r.get("note")]
                try:
                    bars.append([_s(r[0], 40), float(r[1]), _s(r[2], 40) if len(r) > 2 and r[2] is not None else ""])
                except (TypeError, ValueError, IndexError, KeyError):
                    raise ValueError(f'block {i}: each bar is ["label", number] or ["label", number, "text to show"]')
            if not bars:
                raise ValueError(f"block {i}: bars is empty")
            clean = {"bars": bars[:14], "unit": _s(b.get("unit"), 12)}
        if b.get("head"):
            clean["title"] = _s(b["head"], 60)
        out.append(clean)
    return {"title": _s(title, 90) or "Note", "blocks": out}


class Cards:
    def __init__(self, path: Path, stage: Stage):
        self.path, self.stage = path, stage
        self._lock = threading.Lock()
        self.items: list[dict] = []
        try:
            self.items = json.loads(path.read_text("utf-8"))
        except FileNotFoundError:
            pass
        except Exception:
            log.exception("could not read %s", path)

    def _put_up(self, card: dict, stay: float = STAY) -> None:
        cid = f"c{int(time.time() * 1000)}"
        self.stage.set(card={**card, "id": cid})
        self.stage.later("card", stay, lambda: self._fold(cid))

    def _fold(self, cid: str) -> None:
        c = self.stage.state.get("card")
        if c and c.get("id") == cid:
            self.stage.set(card=None)

    def show(self, title: str, blocks: Any) -> dict:
        card = tidy(title, blocks)
        with self._lock:
            self.items = [c for c in self.items if c["title"].lower() != card["title"].lower()]
            self.items.append({**card, "at": time.strftime("%Y-%m-%d %H:%M")})
            del self.items[:-KEEP]
            try:
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.items, ensure_ascii=False, indent=1), "utf-8")
                tmp.replace(self.path)
            except Exception:
                log.exception("could not save cards")
        self._put_up(card)
        return card

    def hide(self) -> bool:
        was = self.stage.state.get("card") is not None
        if was:
            self.stage.set(card=None)
        return was

    def find(self, name: str) -> Optional[dict]:
        best, score = None, 0.0
        for c in reversed(self.items):
            s = fuzz.token_set_ratio(name, c["title"], processor=utils.default_process)
            if s > score:
                best, score = c, s
        if score >= 80:
            return best
        want = set(utils.default_process(name).split())         # not in a title: one that says it inside, newest first
        for c in reversed(self.items):
            if want and want <= set(utils.default_process(json.dumps(c["blocks"], ensure_ascii=False)).split()):
                return c
        return None

    def again(self, name: str = ""):
        card = self.find(name) if name else (self.items[-1] if self.items else None)
        if card is None:
            return "warn", "There is no card to show yet"
        self._put_up({k: v for k, v in card.items() if k != "at"})

    def help(self):
        self._put_up(HELP, stay=90)

    def news(self):
        self._put_up(NEWS)

    def news_once(self, version: str) -> None:
        """The very first start shows what can be said; the first one after an update, what changed. Never again after that."""
        seen = self.path.with_name("version.txt")
        before = seen.read_text("utf-8").strip() if seen.exists() else ""
        if before != version:
            seen.write_text(version, "utf-8")
            self.news() if before else self.help()

    def remembered(self, memory):
        items = sorted(memory.items, key=lambda it: (not it.get("named"), -it.get("uses", 0)))
        if not items:
            return "say", "Nothing yet. Things that work are remembered as you go"
        self._put_up({"title": "What I remember", "blocks": [
            {"facts": [[it["words"].strip(" .")[:40], " · ".join(q["goal"] for q in it["queues"])[:120]
                        + (f"  (used {it['uses']}×)" if it.get("uses") else "")] for it in items[:14]]},
            {"text": "Say “forget that” right after one plays to drop it."}]})

    def history(self, journal):
        rows = journal.today() or journal.entries[-8:]
        if not rows:
            return "say", "Nothing yet today"
        self._put_up({"title": "What we did", "blocks": [
            {"facts": [[e["at"][11:16], e["words"].strip(" .") + (f" → {e['answer']}" if e.get("answer") else "")] for e in rows[-14:]]}]})
