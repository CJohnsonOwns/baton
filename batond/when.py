"""When this happens, do that: "tell me when the download is done", "when the export has finished, press Print".

One thread looks, once a second or so, and only while there is something to look out for. No model is asked until it
has happened, and then only if there is something to do rather than to say.
"""
from __future__ import annotations

import fnmatch
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from . import uia, winman

log = logging.getLogger("baton.when")
LASTS = 24 * 3600.0
HALF = (".crdownload", ".part", ".partial", ".tmp", ".download", ".opdownload", ".!ut", ".baton-tmp")     # still on its way


def _windows(name: str) -> dict[int, str]:
    return {h: t for h, t, a in uia.top_windows() if winman.score(name, t, a) >= 60}


class Whens:
    def __init__(self, path: Path, stage, act: Callable[[str, str], None] = lambda do, why: None, chime: Callable[[], None] = lambda: None, every: float = 1.0):
        self.path, self.stage, self.act, self.chime, self.every = path, stage, act, chime, every
        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._wake = threading.Event()
        self.items: list[dict] = []
        try:
            for it in json.loads(path.read_text("utf-8")):
                if time.time() - it["made"] < LASTS:
                    self.items.append(it)
                    self._baseline(it)
        except FileNotFoundError:
            pass
        except Exception:
            log.exception("could not read %s", path)
        if self.items:
            self._go()

    def _save(self) -> None:
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps([{k: v for k, v in it.items() if not k.startswith("_")} for it in self.items], ensure_ascii=False, indent=1), "utf-8")
            tmp.replace(self.path)
        except Exception:
            log.exception("could not save what to look out for")

    def _go(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._look_out, name="baton-when", daemon=True)
            self._thread.start()
        self._wake.set()

    # -- what counts as "before" --------------------------------------------------------------------
    @staticmethod
    def _files(it: dict) -> dict[str, tuple[int, int]]:
        p = Path(it["file"])
        top, pattern = (p, "*") if p.is_dir() else (p.parent, p.name)
        out = {}
        try:
            for e in top.iterdir():
                if e.is_file() and fnmatch.fnmatch(e.name.lower(), pattern.lower()) and not e.name.lower().endswith(HALF):
                    st = e.stat()
                    out[str(e)] = (st.st_size, st.st_mtime_ns)
        except OSError:
            pass
        return out

    def _baseline(self, it: dict) -> None:
        if it.get("file"):
            it["_had"], it["_new"] = self._files(it), {}
        elif it.get("text"):
            it["_had"] = self._says(it)
        elif it.get("window"):
            it["_had"] = set(_windows(it["window"]))

    @staticmethod
    def _says(it: dict) -> bool:
        from .executor import Executor
        return any(Executor.reads(it["text"], uia.snapshot(h)) for h in list(_windows(it["window"]))[:3])

    # -- from outside ----------------------------------------------------------------------------------
    def add(self, name: str, do: str = "", window: str = "", closed: bool = False, text: str = "", file: str = "") -> str:
        if not window and not file:
            raise ValueError('say what to look out for: `window` (with `closed`, or `text` that appears in it), or `file`')
        if (closed or text) and not _windows(window):
            raise ValueError(f'no open window matches "{window}", so there is nothing to wait for')
        it: dict[str, Any] = {"id": f"w{int(time.time() * 1000) % 10_000_000}", "name": name.strip()[:80] or "It has happened", "do": do.strip()[:600], "window": window, "closed": closed,
                              "text": text, "file": file, "made": time.time()}
        self._baseline(it)
        if text and it["_had"]:
            raise ValueError(f'"{text}" is there already')
        with self._lock:
            self.items = (self.items + [it])[-12:]
            self._save()
        self._go()
        log.info("looking out for: %s", it["name"])
        return it["name"]

    def cancel(self, name: str = "") -> int:
        with self._lock:
            keep = [it for it in self.items if name and name.lower() not in it["name"].lower() and name != it["id"]]
            n = len(self.items) - len(keep)
            self.items = keep
            self._save()
        self._wake.set()
        return n

    def brief(self) -> str:
        return "\n".join(f"- {it['name']}" + (f" -> {it['do']}" if it["do"] else " (just say so)") for it in self.items)

    # -- looking ----------------------------------------------------------------------------------------------
    def _happened(self, it: dict) -> str:
        """What happened, in words, or nothing."""
        if it.get("file"):
            now = self._files(it)
            for path, how in now.items():
                if it["_had"].get(path) != how:
                    if it["_new"].get(path) == how:         # the same twice in a row: it has finished growing
                        return f"{path} is there"
                    it["_new"][path] = how
            return ""
        if it.get("text"):
            return f'"{it["text"]}" is on screen in {it["window"]}' if self._says(it) else ""
        now = _windows(it["window"])
        if it["closed"]:
            return f"{it['window']} has closed" if not now else ""
        new = [t for h, t in now.items() if h not in it["_had"]]
        it["_had"] = set(now)
        return f'the window "{new[0][:60]}" has opened' if new else ""

    def _look_out(self) -> None:
        n = 0
        while True:
            self._wake.wait(self.every)
            self._wake.clear()
            with self._lock:
                self.items = [it for it in self.items if time.time() - it["made"] < LASTS]
                if not self.items:
                    self._thread = None
                    return
                rows = list(self.items)
            n += 1
            for it in rows:
                if it.get("text") and n % 3:                # reading a whole window costs more than counting them
                    continue
                try:
                    why = self._happened(it)
                except Exception:
                    log.debug("could not look", exc_info=True)
                    continue
                if why:
                    with self._lock:
                        if it not in self.items:
                            continue
                        self.items.remove(it)
                        self._save()
                    log.info("it happened: %s", it["name"])
                    self._fire(it, why)

    def _fire(self, it: dict, why: str) -> None:
        self.stage.bubble(it["name"], "ring" if not it["do"] else "act", ttl=20)
        if not it["do"]:
            self.chime()
        else:
            self.act(it["do"], f'They arranged this earlier: "{it["name"]}". It has just happened: {why}.')
