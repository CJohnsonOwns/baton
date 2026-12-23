"""Muscle memory: a spoken request that worked before is replayed with no model call.

What is remembered is the checklist the model wrote, with every target turned into a role and
a name (never a screen position), so it still works when a window has moved. Each step is
still checked as it plays. If a replay stops at a surprise, the request goes to the model as
usual and the memory is dropped.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Optional

from rapidfuzz import fuzz

log = logging.getLogger("baton.memory")
ROUTINE = 3                 # this many times without a hitch

FILLER = re.compile(r"\b((?:hey|okay|ok) computer|can you|could you|would you|will you|please|hey|okay|ok|uh|um|er|so|now|just|go ahead and|"
                    r"i want you to|i need you to|i'd like you to|for me|thanks|thank you|baton|claude)\b")
# Words that point at something only true at the moment they were said.
POINTING = re.compile(r"\b(this|that|these|those|here|there|again|same|selected|current|another|next|previous|last)\b")


# A request that asks to be told something needs a fresh look at the screen every time; replaying
# it from memory would repeat an old answer as if it were true now.
ASKS = re.compile(r"\b(what|what's|which|who|whose|when|where|why|how|whether|tell me|let me know|read me|read out|"
                  r"show me what|is there|are there|is it|are they|does it|do i|did it|find out)\b")


# An answer that admits the job wasn't finished. Replaying such a plan would repeat the failure.
UNFINISHED = re.compile(r"\b(sign(?:ed)?[- ]?in|log(?:ged)?[- ]?in|couldn't|could not|unable|can't|cannot|didn't|did not|failed|"
                        r"not able|wasn't|isn't|you(?:'ll| will)? need to|needs? you|not found|no such)\b", re.I)


def norm(words: str) -> str:
    t = re.sub(r"[^\w\s']", " ", words.lower())
    t = FILLER.sub(" ", t)
    return " ".join(t.split())


def _is_ref(target) -> bool:
    return isinstance(target, int) or (isinstance(target, str) and re.fullmatch(r"\[?\d+\]?", target.strip()) is not None)


def portable(raw_steps: list, steps: list) -> Optional[list]:
    """The steps as they can be replayed later, or None if they depend on this moment."""
    out = []
    for raw, step in zip(raw_steps, steps):
        r = dict(raw)
        r.pop("commit", None)
        if r.get("paths") or r.get("px_paths"):
            return None                     # a drawing
        for key in ("target", "to"):
            t = r.get(key)
            if t is None:
                continue
            if isinstance(t, dict) and ("x" in t or "y" in t or "px" in t or "ref" in t):
                return None
            if _is_ref(t):
                seen = step.seen if key == "target" else None
                if not seen or not seen.get("name") or seen.get("role") in ("point", "", None):
                    return None
                r[key] = {"role": seen["role"], "name": seen["name"], "exact": True}
        if "expect" in r and re.search(r"(?<![\w\"])\[?\d+\]?(?![\w\"])", json.dumps(r["expect"])):
            r.pop("expect")                 # it checked a numbered control; the number means nothing later
        if len(str(r.get("text") or "")) > 120 and r.get("do") in ("type", "fill"):
            return None                     # written-to-order text (a story, an email): not a habit
        out.append(r)
    return out


class Memory:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self.items: list[dict] = []
        self.last: Optional[dict] = None    # the one most recently replayed, for "forget that"
        try:
            self.items = json.loads(path.read_text("utf-8")).get("items", [])
            bad = [it for it in self.items if not it.get("named") and UNFINISHED.search(it.get("answer") or "")]
            if bad:
                self.items = [it for it in self.items if it not in bad]
                self._save()
                log.info("dropped %d remembered request(s) that never really worked", len(bad))
        except FileNotFoundError:
            pass
        except Exception:
            log.exception("could not read %s; starting empty", path)

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"items": self.items}, indent=1), "utf-8")
            tmp.replace(self.path)
        except Exception:
            log.exception("could not save memory")

    def named(self, words: str) -> Optional[dict]:
        """A routine the user gave a name to. It may be a single word, and it means the same anywhere."""
        n = norm(words)
        n = re.sub(r"^(?:do|run|start|play|begin|open)\s+(?:the |my )?|^(?:the|my)\s+", "", n)
        with self._lock:
            for it in self.items:
                if it.get("named") and n and (it["norm"] == n or (len(n) >= 6 and fuzz.ratio(it["norm"], n) >= 92)):
                    return it
        return None

    def name(self, name: str, app: str, queues: list[dict]) -> bool:
        n = re.sub(r"^(?:the|my)\s+", "", norm(name))
        if not n or not queues:
            return False
        item = {"words": name.strip(), "norm": n, "app": app, "queues": queues, "answer": "", "named": True,
                "self_contained": True, "uses": 0, "made": time.strftime("%Y-%m-%d")}
        with self._lock:
            self.items = [it for it in self.items if it["norm"] != n]
            self.items.append(item)
            self._save()
        log.info("named a routine %r", n)
        return True

    def lookup(self, words: str, app: str) -> Optional[dict]:
        n = norm(words)
        if len(n.split()) < 2 or POINTING.search(n) or ASKS.search(n) or words.strip().endswith("?"):
            return None
        best, score = None, 0.0
        with self._lock:
            for it in self.items:
                if not (it["self_contained"] or it["app"] == app):
                    continue
                s = 100.0 if it["norm"] == n else fuzz.ratio(it["norm"], n)
                if s > score:
                    best, score = it, s
        # With no confirmation step, a wrong replay costs more than a four-second wait.
        if best is not None and score >= 95 and re.findall(r"\d+", best["norm"]) == re.findall(r"\d+", n):
            return best
        return None

    def learn(self, words: str, app: str, queues: list[dict], answer: str) -> bool:
        n = norm(words)
        if len(n.split()) < 2 or POINTING.search(n) or not queues or len(queues) > 3:
            return False
        if ASKS.search(n) or words.strip().endswith("?") or UNFINISHED.search(answer or ""):
            return False
        first = (queues[0]["steps"] or [{}])[0].get("do", "")
        item = {"words": words, "norm": n, "app": app, "queues": queues, "answer": answer,
                "self_contained": str(first).lower() in ("open", "focus", "launch", "switch"),
                "uses": 0, "made": time.strftime("%Y-%m-%d")}
        with self._lock:
            self.items = [it for it in self.items if not (it["norm"] == n and it["app"] == app)]
            self.items.append(item)
            extra = len(self.items) - 300
            if extra > 0:                   # drop the oldest unnamed ones
                drop = [it for it in self.items if not it.get("named")][:extra]
                self.items = [it for it in self.items if it not in drop]
            self._save()
        log.info("remembered %r (%d queue(s))", n, len(queues))
        return True

    def used(self, item: dict) -> bool:
        """It worked again. True the moment it has become a routine: from then on one bad day doesn't erase it."""
        with self._lock:
            item["uses"] = item.get("uses", 0) + 1
            became = item["uses"] == ROUTINE and not item.get("named")
            if became:
                item["kept"] = True
            self.last = item
            self._save()
        return became

    def forget(self, item: Optional[dict] = None) -> Optional[str]:
        with self._lock:
            item = item or self.last
            if item is None or item not in self.items:
                return None
            self.items.remove(item)
            if self.last is item:
                self.last = None
            self._save()
        log.info("forgot %r", item["norm"])
        return item["words"]
