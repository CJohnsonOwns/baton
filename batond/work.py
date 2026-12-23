"""Jobs that survive: what was asked, the plan, what is done, what is left, and where it all is.

The model on the line comes and goes. It is closed when Baton is idle, swapped for a bigger one, or stopped in the
middle of a sentence, and everything it knew goes with it. So the job does not live in the model: it lives here, in
a small file, written down as it happens. Whoever picks it up next (the same model tomorrow, a smarter one a minute
from now) is handed the whole sheet, like the job card that stays with a car in a garage while the mechanics change.

Kept on this PC (data/jobs.json, and one small picture per job). Long typed text is cut short, keys and passwords
are left out.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any, Optional

from rapidfuzz import fuzz, utils

from . import uia, winman
from .mask import mask

log = logging.getLogger("baton.work")
KEEP = 24
RECENT = 900.0              # a job touched this lately is still "just now"
OPEN = ("working", "stopped", "unfinished", "waiting")
PRIVATE = re.compile(r"\b(password|passcode|pin|cvv|cvc|card number|ssn|social security)\b", re.I)
_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|~[\\/]|\\\\)")


def documents() -> Path:
    """The Documents folder, wherever Windows keeps it (OneDrive likes to move it)."""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
            return Path(buf.value)
    except Exception:
        pass
    return Path.home() / "Documents"


def slim(steps: list) -> list[dict]:
    """Steps as they are written down: long text cut short, drawings as a count, nothing private."""
    out = []
    for s in steps:
        if not isinstance(s, dict):
            continue
        s = dict(s)
        if s.get("text") and s.get("do") in ("type", "fill"):
            t = str(s["text"])
            s["text"] = "(not kept)" if PRIVATE.search(json.dumps(s.get("target", ""))) else t if len(t) <= 90 else f"{t[:70]}… ({len(t)} characters)"
        for key in ("px_paths", "paths"):
            if s.get(key):
                s[key] = f"({len(s[key])} strokes)"
        out.append(s)
    return out


def _clean(v: Any) -> Any:
    """Keys and passwords out of every string, wherever it sits."""
    return mask(v) if isinstance(v, str) else [_clean(x) for x in v] if isinstance(v, list) else {k: _clean(x) for k, x in v.items()} if isinstance(v, dict) else v


def ago(at: float) -> str:
    s = max(0, time.time() - at)
    return "just now" if s < 60 else f"{s / 60:.0f} min ago" if s < 5400 else f"{s / 3600:.0f} hours ago" if s < 86400 else time.strftime("on %A %d %B", time.localtime(at))


class Jobs:
    def __init__(self, path: Path, folder: Optional[Path] = None):
        self.path, self._base = path, folder
        self.pictures = path.with_name("jobs")
        self._lock = threading.RLock()
        self._timer: Optional[threading.Timer] = None
        self.items: list[dict] = []
        try:
            self.items = json.loads(path.read_text("utf-8"))
        except FileNotFoundError:
            pass
        except Exception:
            log.exception("could not read %s", path)
        for j in self.items:
            now = j.pop("now", None)
            if now:                                 # and in the middle of a queue
                if now["did"]:
                    j["done"].append(f"{now['goal']} (only: {'; '.join(now['did'])[:200]})")
                j["left"], j["stopped_at"] = now["left"], now["at"]
            if j["state"] == "working":             # Baton was closed in the middle of it
                j["state"], j["ended"] = "stopped", "Baton was closed in the middle of it"

    # -- keeping -------------------------------------------------------------------------------------
    def _save(self) -> None:
        """Written within a third of a second; many changes in a row are one write."""
        with self._lock:
            if self._timer is None:
                self._timer = threading.Timer(0.3, self.flush)
                self._timer.daemon = True
                self._timer.start()

    def flush(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = None
            try:
                worth = [j for j in self.items if j["queues"] or j["plan"] or j.get("now") or j["state"] in ("waiting", "unfinished")]
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(_clean(worth), ensure_ascii=False, indent=1), "utf-8")
                tmp.replace(self.path)
            except Exception:
                log.exception("could not save the jobs")

    def drop(self, j: dict) -> None:
        """It came to nothing: no record of it."""
        with self._lock:
            self.items = [x for x in self.items if x is not j]

    def _trim(self) -> None:
        """Finished errands go first; a job that is still open is kept as long as possible."""
        while len(self.items) > KEEP:
            gone = next((j for j in self.items if j["state"] not in OPEN and j["queues"] < 3), None) or next((j for j in self.items if j["state"] not in OPEN), self.items[0])
            self.items.remove(gone)
            try:
                (self.pictures / f"{gone['id']}.jpg").unlink(missing_ok=True)
            except OSError:
                pass

    def begin(self, words: str, who: Optional[dict] = None) -> dict:
        now = time.time()
        j = {"id": time.strftime("%Y%m%d-%H%M%S-") + str(int(now * 1000) % 1000).zfill(3), "words": words[:600], "more": [], "title": "", "plan": [], "done": [], "left": [],
             "stopped_at": "", "windows": [], "files": [], "done_when": "", "notes": [], "failed": [], "receipts": [], "queues": 0, "drew": 0,
             "limits": {}, "folder": "", "who": who or {}, "state": "working", "ended": "", "started": now, "touched": now}
        with self._lock:
            self.items.append(j)
            self._trim()
        return j

    def touch(self, j: dict, **changes: Any) -> None:
        with self._lock:
            j.update(changes)
            j["touched"] = time.time()
            self._save()

    def end(self, j: dict, state: str, how: str = "") -> None:
        """How it was left: "done", "stopped" (by the user), "unfinished" (it could not), "waiting" (for an answer)."""
        self.touch(j, state=state, ended=how[:500])

    def add_words(self, j: dict, words: str) -> None:
        if words and words != j["words"] and words not in j["more"][-1:]:
            self.touch(j, more=(j["more"] + [words[:400]])[-8:], state="working")

    # -- as it happens ---------------------------------------------------------------------------------
    def progress(self, j: dict, it) -> None:
        """In the middle of a queue. If Baton is closed right now, this is what is known of it."""
        did = [s.caption() for s in it.steps if s.status == "done"]
        left = [(raw, s) for raw, s in zip(it.raw, it.steps) if s.status not in ("done", "skipped")]
        self.touch(j, now={"goal": it.goal, "did": did, "left": slim([raw for raw, _ in left]), "at": f"“{left[0][1].caption()}”" if left else ""})

    def receipt(self, j: dict, it, result: dict) -> None:
        """One queue has been played: what it did, what it left, and where."""
        steps = list(zip(it.raw, it.steps))
        left = slim([raw for raw, s in steps if s.status not in ("done", "skipped")])
        status = result.get("status", "")
        with self._lock:
            j.pop("now", None)
            j["queues"] += 1
            j["left"] = left
            j["stopped_at"] = ""
            if status == "done":
                j["done"] = (j["done"] + [it.goal])[-40:]
            else:
                stuck = next((s for _, s in steps if s.status not in ("done", "skipped")), None)
                j["stopped_at"] = f"“{stuck.caption()}”" if stuck else ""
                partly = [s.caption() for _, s in steps if s.status == "done"]
                if partly:
                    j["done"] = (j["done"] + [f"{it.goal} (only: {'; '.join(partly)[:200]})"])[-40:]
                if status == "blocked":
                    j["failed"] = (j["failed"] + [f"{it.goal}: {result.get('reason', '')[:260]}"])[-8:]
            lines = [f"{'✓' if s.status == 'done' else '✗' if s.status == 'blocked' else '·'} {s.caption()}" + (f" ({s.detail[:120]})" if s.detail else "") for _, s in steps]
            j["receipts"] = (j["receipts"] + [f"{it.goal} -> {status}" + (f" ({result['reason'][:260]})" if result.get("reason") else "") + "\n  " + "\n  ".join(lines)[:1200]])[-6:]
            for raw, s in steps:
                if s.do == "open" and s.status == "done" and _PATH.match(str(raw.get("target") or "")):
                    self._file(j, str(raw["target"]))
            self._window(j)
        self.touch(j)

    def _window(self, j: dict) -> None:
        try:
            hwnd = uia.foreground()
            title, app = uia.window_title(hwnd), uia.app_name(uia.window_pid(hwnd))
        except Exception:
            return
        if title:
            j["windows"] = ([w for w in j["windows"] if w["hwnd"] != hwnd] + [{"hwnd": hwnd, "title": title[:120], "app": app}])[-5:]

    @staticmethod
    def _file(j: dict, path: str) -> None:
        if path and path not in j["files"]:
            j["files"] = (j["files"] + [path])[-12:]

    def add_file(self, j: dict, path: str) -> None:
        with self._lock:
            self._file(j, path)
        self.touch(j)

    def picture(self, j: dict, jpeg: Optional[bytes]) -> None:
        """How it looked after a stage of drawing: the last one for whoever picks it up, and all of them in its folder."""
        if not jpeg:
            return
        try:
            self.pictures.mkdir(parents=True, exist_ok=True)
            (self.pictures / f"{j['id']}.jpg").write_bytes(jpeg)
            j["drew"] += 1
            (self.folder(j) / f"stage {j['drew']:02d}.jpg").write_bytes(jpeg)
        except Exception:
            log.exception("could not keep the picture")
        self.touch(j)

    def last_picture(self, j: dict) -> Optional[bytes]:
        try:
            return (self.pictures / f"{j['id']}.jpg").read_bytes()
        except OSError:
            return None

    def folder(self, j: dict) -> Path:
        """Documents\\Baton\\2030-01-31 a boat on a lake: where what is being made is saved, stage by stage."""
        if not j["folder"]:
            name = re.sub(r"[^\w\s'-]", "", j["title"] or re.sub(r"^(?:(?:hey|okay|ok|so|can you|could you|please|i want you to)[\s,.]+)+", "", j["words"], flags=re.I))
            base = (self._base or documents() / "Baton") / f"{time.strftime('%Y-%m-%d')} {' '.join(name.split())[:48].strip() or 'job'}"
            path, n = base, 2
            while path.exists():
                path, n = base.with_name(f"{base.name} {n}"), n + 1
            path.mkdir(parents=True)
            self.touch(j, folder=str(path))
        return Path(j["folder"])

    # -- what the model writes down ----------------------------------------------------------------------
    def plan(self, j: dict, steps: list, done_when: str = "", title: str = "") -> None:
        had = {p["text"].lower() for p in j["plan"] if p["done"]}
        plan = [{"text": " ".join(str(s).split())[:200], "done": str(s).strip().lower() in had} for s in steps if str(s).strip()][:30]
        self.touch(j, plan=plan or j["plan"], done_when=done_when[:300] or j["done_when"], title=title[:90] or j["title"])

    def tick(self, j: dict, which: str) -> Optional[str]:
        """Mark a step of the plan as done, by its number or its words."""
        m = re.fullmatch(r"\s*#?(\d+)\s*", which or "")
        if m and 1 <= int(m[1]) <= len(j["plan"]):
            hit = j["plan"][int(m[1]) - 1]
        else:
            hit = max(j["plan"], key=lambda p: fuzz.WRatio(which, p["text"], processor=utils.default_process), default=None)
            if hit is None or fuzz.WRatio(which, hit["text"], processor=utils.default_process) < 60:
                return None
        hit["done"] = True
        self.touch(j)
        return hit["text"]

    # -- finding it again ---------------------------------------------------------------------------------
    def unfinished(self) -> list[dict]:
        """Newest first."""
        with self._lock:
            return sorted((j for j in self.items if j["state"] in OPEN and (j["queues"] or j["plan"] or time.time() - j["touched"] < RECENT)), key=lambda j: -j["touched"])

    def find(self, about: str = "") -> Optional[dict]:
        """The unfinished job they mean: "the painting", or just the last one."""
        rows = self.unfinished()
        about = re.sub(r"^(?:the|my|that|this|our)\s+|\s+(?:job|task|thing|work|one)$", "", about.strip(), flags=re.I)
        if not about or about.lower() in ("it", "that", "this", "what you were doing", "what we were doing", "job", "task", "work"):
            return rows[0] if rows else None
        say = lambda j: " ".join([j["words"], j["title"], *j["more"], *(w["title"] for w in j["windows"]), *(p["text"] for p in j["plan"])])
        best = max(rows, key=lambda j: fuzz.partial_token_set_ratio(about, say(j), processor=utils.default_process) + (4 if about.lower() in say(j).lower() else 0), default=None)
        stem = lambda t: {w[:4] for w in utils.default_process(t).split() if len(w) > 2}
        return best if best is not None and stem(about) & stem(say(best)) else None

    def next_step(self, j: dict) -> str:
        p = next((p for p in j["plan"] if not p["done"]), None)
        if p is not None:
            return p["text"]
        if j["left"]:
            return str(j["left"][0].get("say") or j["stopped_at"] or j["left"][0].get("do"))
        return ""

    def name(self, j: dict) -> str:
        return (j["title"] or " ".join(j["words"].split())[:70]).strip(" .")

    # -- handing it over ------------------------------------------------------------------------------------
    def sheet(self, j: dict, full: bool = True) -> str:
        """The whole job card, for whoever takes it on."""
        out = [f'They asked ({ago(j["started"])}): "{j["words"]}"']
        out += [f'and then said: "{w}"' for w in j["more"]]
        if j["title"]:
            out.append(f"Title: {j['title']}")
        if j["done_when"]:
            out.append(f"It is finished when: {j['done_when']}")
        if j["plan"]:
            first = next((i for i, p in enumerate(j["plan"]) if not p["done"]), None)
            out.append("Plan:\n" + "\n".join(f"  {i + 1}. {'✓' if p['done'] else '→ next:' if i == first else '·'} {p['text']}" for i, p in enumerate(j["plan"])))
        if j["done"]:
            out.append("Done so far: " + "; ".join(j["done"][-14:]))
        if j["left"]:
            out.append(f"The last queue stopped at {j['stopped_at'] or 'its next step'}. These steps of it never ran: {json.dumps(j['left'], ensure_ascii=False)[:1800]}")
        if j["failed"]:
            out.append("Tried, and it did not work:\n" + "\n".join("  - " + f for f in j["failed"][-5:]))
        if j["notes"]:
            out.append("Notes: " + "; ".join(j["notes"]))
        if j["windows"]:
            here = {h: (t, a) for h, t, a in uia.top_windows()}
            rows = []
            for w in j["windows"]:
                h = w["hwnd"] if here.get(w["hwnd"], ("", ""))[1] == w["app"] else next((h for h, t, a in uia.top_windows() if a == w["app"] and winman.score(w["title"], t, a) >= 60), 0)
                rows.append(f'"{w["title"][:60]}" ({w["app"]}) ' + (f"#{h}" if h else "(not open now)"))
            out.append("Windows it used: " + "; ".join(rows))
        if j["files"] or j["folder"]:
            out.append("Files: " + "; ".join(j["files"] + ([f"its own folder {j['folder']}"] if j["folder"] else [])))
        if j["limits"]:
            out.append("Limits they set: " + self.limits(j))
        if full and j["receipts"]:
            out.append("The last receipts, oldest first:\n" + "\n".join(j["receipts"][-4:]))
        if j["ended"]:
            out.append(f"How it was left ({ago(j['touched'])}): {j['ended']}")
        return "\n".join(out)

    @staticmethod
    def limits(j: dict) -> str:
        lim = j["limits"]
        return "; ".join(([f"only in {', '.join(lim['only'])}"] if lim.get("only") else []) + ([f"never {', '.join(lim['never'])}"] if lim.get("never") else []))

    def recent(self, but: Optional[dict] = None, seconds: float = RECENT) -> list[dict]:
        with self._lock:
            return [j for j in self.items if j is not but and time.time() - j["touched"] < seconds and (j["queues"] or j["ended"])]

    def brief(self, but: Optional[dict] = None) -> str:
        """One line for each job left open, for a model that has just woken up."""
        rows = [j for j in self.unfinished() if j is not but and (j["queues"] or j["plan"])][:4]
        return "\n".join(f"- {j['id']}: {self.name(j)} ({ago(j['touched'])}" + (f"; next: {self.next_step(j)[:90]}" if self.next_step(j) else "") + ")" for j in rows)

    # -- "where was I?" ----------------------------------------------------------------------------------------
    def card(self) -> Optional[tuple[str, list]]:
        rows = [j for j in self.unfinished() if j["queues"] or j["plan"]][:6]
        if not rows:
            return None
        facts = []
        for j in rows:
            n, of = sum(p["done"] for p in j["plan"]), len(j["plan"])
            bits = [ago(j["touched"])] + ([f"{n} of {of} done"] if of else []) + ([f"next: {self.next_step(j)}"] if self.next_step(j) else []) \
                + ([f"in {winman.LABELS.get(j['windows'][-1]['app'].lower(), j['windows'][-1]['title'][:40]) or j['windows'][-1]['title'][:40]}"] if j["windows"] else [])
            facts.append([self.name(j)[:40], " · ".join(bits)])
        return "Where you were", [{"facts": facts}, {"text": f"“Carry on” picks up the first one. “Carry on with {self.name(rows[-1])[:40].lower()}” picks that one." if len(rows) > 1 else "“Carry on” picks it up."}]
