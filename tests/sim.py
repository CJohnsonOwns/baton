"""A make-believe desktop, so Baton can be exercised for real without touching this PC.

Everything Baton uses to see and act (windows, controls, cursor, keyboard, opening things, the
volume knob) is swapped for a pretend version that keeps a log. The one function that can inject
real input is replaced for good the moment this file is imported, not only while a desktop is open:
a loop that outlives its desktop once had a chance to reach the real mouse wheel.

    with Desktop() as d:
        d.say("minimize chrome")
        d.log -> [("arrange", "chrome.exe", "minimized", None)]
"""
from __future__ import annotations

import json
import queue
import sys
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from batond import executor as executor_mod  # noqa: E402
from batond.brain import HEADER, Brain  # noqa: E402
from batond import direct, eyes, hands, server, uia, winman  # noqa: E402
from batond.uia import El, Snapshot  # noqa: E402



def never(*a, **k):
    raise AssertionError("the simulator tried to send real input")


hands._send = never             # never put back: nothing in this process may touch the real mouse or keyboard

APPS = {"notepad": ("notepad.exe", "Untitled - Notepad"), "calculator": ("CalculatorApp.exe", "Calculator"),
        "chrome": ("chrome.exe", "New Tab - Google Chrome"), "libreoffice": ("soffice.bin", "Untitled 1 - LibreOffice Writer"),
        "spotify": ("Spotify.exe", "Spotify Premium"), "explorer": ("explorer.exe", "Downloads - File Explorer"),
        "steam": ("steamwebhelper.exe", "Steam"), "chatgpt": ("ChatGPT.exe", "ChatGPT"),
        "settings": ("ApplicationFrameHost.exe", "Settings")}
PAGES = {
    "google.com/search": ("{q} - Google Search", [("combobox", "Search", "{q}"), ("link", "All"), ("link", "Images"),
                                                  ("link", "First result about {q}"), ("text", "A short extract about {q}.")]),
    "youtube.com/results": ("{q} - YouTube", [("combobox", "Search", "{q}"), ("link", "Top video: {q}"), ("link", "Another video")]),
    "shop.example.com": ("Products | Paper Boat Shop", [("link", "Dashboard"), ("link", "Products"), ("link", "Orders"), ("link", "Stock"),
                                                        ("link", "Settings"), ("button", "Add product")]),
}


class Win:
    n = 1000

    def __init__(self, title, app, els=(), url=""):
        Win.n += 2
        self.hwnd, self.title, self.app, self.url = Win.n, title, app, url
        self.els = [list(e) for e in els]         # [role, name, value, state, focused]
        self.state, self.place, self.rect = "restored", None, (100, 100, 1300, 900)
        self.asks = False                         # shows "save changes?" instead of closing
        self.deaf = False                         # Ctrl+N does nothing here
        self.all, self.before = False, []         # everything selected; what the text was, for Ctrl+Z


class Desktop:
    def __init__(self, windows=None, brain=None, atlas=True, latency=0.02, data=None):
        self.data = data                            # keep what Baton remembers here, to "restart" it later
        self.log: list[tuple] = []
        self.latency = latency
        self.brain = brain
        self.want_atlas = atlas
        self.windows = windows if windows is not None else [
            Win("Quarterly plan - Notepad", "notepad.exe", [("document", "Text editor", ""), ("menuitem", "File"), ("menuitem", "Edit"),
                                                             ("menuitem", "View"), ("button", "Close")]),
            Win("Inbox - Google Chrome", "chrome.exe", [("link", "Compose"), ("link", "Inbox"), ("button", "Send"), ("button", "Delete")],
                "https://mail.example.com/inbox"),
            Win("letter - LibreOffice Writer", "soffice.bin", [("button", "Export page"), ("button", "Print page"), ("tab", "Layout"),
                                                               ("tab", "Preview"), ("button", "Export all")]),
            Win("Downloads - File Explorer", "explorer.exe", [("listitem", "Reports"), ("listitem", "Hyde Gardens"), ("listitem", "photo 1.jpg"),
                                                              ("button", "New"), ("button", "Sort"), ("treeitem", "Documents")]),
        ]
        self.level, self.muted = 50, False
        self.undo: list = []
        self.cursor = (640, 400)
        self.typed = ""
        self.landed: dict[str, str] = {}          # window title at the start -> every character that went into that window
        self.names = {w.hwnd: w.title for w in self.windows}
        self.clip = "copied earlier"
        self.on_key = None                        # called after each key: a test can change the world in the middle of a word
        self.on_click = None                      # called after each click with the window and the name of what was clicked: what a page does then

    # -- the pretend screen --------------------------------------------------------------------
    def win(self, hwnd=None):
        hwnd = hwnd or self.fg()
        return next((w for w in self.windows if w.hwnd == hwnd), None)

    def app(self, stem):
        return next((w for w in self.windows if stem in w.app.lower()), None)

    def fg(self):
        return next((w.hwnd for w in self.windows if w.state != "minimized"), 0)

    def front(self, hwnd):
        w = self.win(hwnd)
        if w is None:
            return False
        if w.state == "minimized":
            w.state = "restored"
        self.windows.remove(w)
        self.windows.insert(0, w)
        return True

    def snapshot(self, hwnd=None, cap=1800):
        time.sleep(self.latency)
        w = self.win(hwnd)
        els = []
        if w is None:
            return Snapshot(0, "", "", [], time.perf_counter())
        rows = [("window", w.title, None, None, False, 0)]
        if w.app == "chrome.exe":
            rows += [("tab", w.title.split(" - ")[0], None, "selected", False, 1), ("button", "Back", None, None, False, 1),
                     ("button", "Reload", None, None, False, 1),
                     ("textbox", "Address and search bar", w.url.split("://")[-1], None, False, 1), ("document", w.title, None, None, False, 1)]
            rows += [(e[0], e[1], *(e[2:3] or [None]), *(e[3:4] or [None]), bool(e[4:5] and e[4]), 2) for e in w.els]
        else:
            rows += [(e[0], e[1], *(e[2:3] or [None]), *(e[3:4] or [None]), bool(e[4:5] and e[4]), 1) for e in w.els]
        for i, (role, name, value, state, focused, depth) in enumerate(rows):
            y = 100 + i * 24
            els.append(El(ref=i + 1, role=role, name=name, rect=(120, y, 420, y + 20), value=value, state=state, focused=focused, depth=depth, com=True))
        return Snapshot(w.hwnd, w.title, w.app, els, time.perf_counter(), windows=[w.hwnd])

    # -- the pretend hands ------------------------------------------------------------------------
    def click(self, button="left", count=1):
        x, y = self.cursor
        snap = self.snapshot()
        el = next((e for e in snap.els if e.rect[0] <= x <= e.rect[2] and e.rect[1] <= y <= e.rect[3]), None)
        self.log.append(("click" if button == "left" and count == 1 else "double_click" if count == 2 else "right_click", el.name if el else None))
        w = self.win()
        if el is None or w is None:
            return
        for e in w.els:
            if e[1] == el.name and e[0] == el.role:
                while len(e) < 5:
                    e.append(None)
                if el.role in ("checkbox", "switch"):
                    e[3] = "off" if e[3] == "on" else "on"
                elif el.role in ("textbox", "document", "combobox"):
                    for o in w.els:
                        if len(o) > 4:
                            o[4] = False
                    e[4] = True
                else:
                    e[3] = "selected"
        if el.role == "link" and w.app == "chrome.exe":
            w.title = f"{el.name} - Google Chrome"
            nav = [["link", e[1]] for e in w.els if e[0] == "link"]          # a site keeps its menu from page to page
            w.els = nav + [["text", f"This is the {el.name} page."], ["link", "Home"], ["button", "Done"], ["text", "More words here"]]
            w.url = "/".join(w.url.split("/")[:3]) + "/" + el.name.lower().replace(" ", "-")
        if self.on_click:
            self.on_click(w, el.name)

    def _land(self, what):
        w = self.win()
        if w is None:
            return
        name = self.names.setdefault(w.hwnd, w.title)
        self.landed[name] = self.landed.get(name, "") + what
        box = next((e for e in w.els if len(e) > 4 and e[4]), None) or next((e for e in w.els if e[0] == "document"), None)
        if box is None:
            return
        while len(box) < 3:
            box.append("")
        have = box[2] or ""
        if what in ("<enter>", "<return>", "<shift+enter>") and box[0] == "document":
            what = "\n"
        if what == "<ctrl+a>":
            w.all = True
        elif what == "<ctrl+z>":
            box[2] = w.before.pop() if w.before else have
        elif what in ("<backspace>", "<delete>") or len(what) == 1:
            if len(what) > 1 or w.all or not w.before:          # one undo step for each stretch of typing
                w.before.append(have)
            kept = "" if w.all else have
            box[2] = kept + what if len(what) == 1 else kept[:-1] if what == "<backspace>" else kept
            w.all = False
        else:
            w.all = False

    def press(self, combo):
        self.log.append(("press", combo))
        self._land(f"<{combo}>")
        w = self.win()
        if combo == "ctrl+n" and w is not None and w.app == "notepad.exe" and not w.deaf:       # a new tab, like the real one
            w.title = "Untitled - Notepad"
            for e in w.els:
                if e[0] == "document":
                    e[2:] = [""]
        if self.on_key:
            self.on_key(combo)

    def type_text(self, text, abort, per_char=0):
        """One character at a time, like the real one: the world can change in the middle of a word."""
        done = ""
        try:
            for ch in text:
                if abort():
                    return False
                self._land(ch)
                done += ch
                if self.on_key:
                    self.on_key(ch)
            return True
        finally:
            if done:
                self.log.append(("type", done))
                self.typed += done

    def glide(self, x, y, abort, speed=1.0):
        self.cursor = (x, y)
        return not abort()

    def stroke(self, points, abort, pace=0):
        if abort():
            return False
        self.log.append(("stroke", points))
        return True

    def set_value(self, el, text):
        w = self.win()
        for e in w.els if w else ():
            if e[0] == el.role and e[1] == el.name:
                while len(e) < 3:
                    e.append(None)
                e[2] = text
                self.log.append(("set", el.name, text))
                return True
        return False

    def bin(self, path):
        self.log.append(("bin", path.name))
        path.unlink() if path.is_file() else path.rmdir()

    def startfile(self, target, *a):
        self.log.append(("open", target))

        def later():
            time.sleep(0.12)
            low = target.lower()
            if low.startswith("http"):
                from urllib.parse import parse_qs, urlsplit
                q = next((v[0] for v in parse_qs(urlsplit(target).query).values()), "")
                title, els = next((v for k, v in PAGES.items() if k in low), (low.split("/")[2], [("link", "Home"), ("text", "Welcome"), ("link", "About"),
                                                                                                  ("button", "Sign in")]))
                els = [[(x.format(q=q) if isinstance(x, str) else x) for x in e] for e in els]
                w = self.app("chrome")
                if w is None:
                    w = Win("", "chrome.exe")
                    self.windows.append(w)
                w.title, w.els, w.url = title.format(q=q) + " - Google Chrome", els, target
                self.front(w.hwnd)
                return
            key = next((k for k in APPS if k in low.replace("windowsterminal", "")), None)
            if low.startswith("ms-settings"):
                key = "settings"
            app, title = APPS.get(key, (low.rsplit("\\", 1)[-1] + ".exe", low))
            w = Win(title, app, [("document", "Text editor", "")] if key == "notepad" else [("button", "One"), ("button", "Two")])
            self.windows.insert(0, w)
        threading.Thread(target=later, daemon=True).start()

    # -- the pretend window manager -----------------------------------------------------------------
    def arrange(self, hwnds, state="", place=None):
        state = {"minimize": "minimized", "maximize": "maximized"}.get(state, state)
        self.undo = [(h, self.win(h).state, self.win(h).place) for h in hwnds]
        winman.last_move = time.monotonic()
        for h in hwnds:
            w = self.win(h)
            w.state, w.place = state or "restored", place
            self.log.append(("arrange", w.app.lower(), state, place))
        return state or "moved"

    def put_back(self):
        n = len(self.undo)
        for h, state, place in self.undo:
            w = self.win(h)
            w.state, w.place = state, place
        self.undo = []
        self.log.append(("put_back", n))
        return n

    def close(self, hwnds):
        for h in hwnds:
            w = self.win(h)
            self.log.append(("close", w.app.lower()))
            if not w.asks:
                self.windows.remove(w)

    def set_volume(self, level=None, by=0, mute=None):
        if mute is not None:
            self.muted = mute
        self.level = max(0, min(100, level if level is not None else self.level + by))
        self.log.append(("volume", self.level, self.muted))
        return self.level, self.muted

    # -- on and off ------------------------------------------------------------------------------------
    def __enter__(self):
        P = lambda mod, **k: [patch.object(mod, n, v) for n, v in k.items()]
        self.patches = (
            P(hands, press=self.press, click=self.click, type_text=self.type_text, glide=self.glide,
              stroke=self.stroke, move_to=never, wheel=lambda n, horizontal=False: self.log.append(("wheel", n)), creep=lambda u: self.log.append(("creep", u)),
              mouse_down=never, mouse_up=never, cursor_pos=lambda: self.cursor, release_modifiers=lambda: None)
            + P(hands.HandWatch, arm=lambda s: None, disarm=lambda s: None, start=lambda s: None)
            + P(uia, foreground=self.fg, top_windows=lambda: [(w.hwnd, w.title, w.app) for w in self.windows], snapshot=self.snapshot,
                recent=lambda age: None, focus_window=self.front, window_title=lambda h: (self.win(h).title if self.win(h) else ""),
                window_pid=lambda h: h, app_name=lambda p: (self.win(p).app if self.win(p) else ""), live_rect=lambda el: None,
                element_at=lambda x, y: None, _companions=lambda h: [1] if self.win(h) and self.win(h).asks else [],
                window_rect=lambda h: self.win(h).rect if self.win(h) else (0, 0, 0, 0), point_root=lambda x, y: self.fg(),
                exists=lambda h: self.win(h) is not None, shown=lambda h: self.win(h) is not None, owner_of=lambda h: 0,
                full_text=lambda el: el.value, selected_text=lambda el: None, set_value=self.set_value)
            + P(winman, arrange=self.arrange, put_back=self.put_back, close=self.close, set_volume=self.set_volume,
                volume=lambda: (self.level, self.muted), still_open=lambda hs: [h for h in hs if self.win(h)], last_move=0.0,
                _placement=never, _set_rect=never)
            + P(executor_mod.os, startfile=self.startfile) + P(executor_mod, subprocess=SimpleNamespace(Popen=never))
            + P(eyes, capture=lambda h: None)
            + P(direct, clip_get=lambda: self.clip, clip_set=lambda t: setattr(self, "clip", t), _bin=self.bin, own_folders=lambda extra=(): [self.docs, self.docs.parent / "Downloads"]))
        for p in self.patches:
            p.start()
        self.tmp = TemporaryDirectory(ignore_cleanup_errors=True)
        data = Path(self.tmp.name).resolve()
        self.docs = data / "Documents"              # stands in for the user's own folders
        for folder in (self.docs, data / "Downloads"):
            folder.mkdir()
        # A fresh set of Baton's own parts, with an empty memory in a scratch folder.
        from batond.executor import Executor
        from batond.memory import Memory
        from batond.stage import Stage
        server._sights.clear()
        server._pids.clear()
        self.saved = {k: getattr(server, k) for k in ("stage", "executor", "memory", "atlas", "brain", "kit", "interp")}
        server.stage = self.stage = Stage()
        server.executor = self.ex = Executor(self.stage)
        server.kit = self.kit = server.new_kit()
        from batond.__main__ import fill_kit
        fill_kit(self.kit, self.data or data, {"timer_sound": False})
        if self.kit.work is not None:
            self.kit.work._base = data / "Documents"        # never the real one
        self.kit.layouts.save = lambda n: (self.kit.layouts.items.__setitem__(n, []), self.log.append(("layout saved", n)), 4)[2]
        self.kit.layouts.restore = lambda n: (self.log.append(("layout", n)), (4, []))[1]
        self.ex.layouts = self.kit.layouts
        server.memory = self.kit.memory = Memory(data / "memory.json")
        server.atlas = self.kit.atlas = _atlas() if self.want_atlas else None
        self.floors: list[float] = []
        self.kit.floor = self.floors.append
        server.brain = self.kit.brain = self.brain
        if isinstance(self.brain, Brain):
            self.brain.kit, self.brain.stage = self.kit, self.stage
            self.ex.on_receipt, self.ex.on_step = self.brain.on_receipt, self.brain.on_step
        self.interp = server.setup()
        return self

    def __exit__(self, *a):
        if self.kit.back is not None:
            self.kit.back.cancel(every=True)
        if self.kit.errands is not None:
            self.kit.errands.close()
        if self.brain is not None and hasattr(self.brain, "close"):
            self.brain.close()
        end = time.monotonic() + 12
        while not self.idle(1.0) and time.monotonic() < end:       # something that never ends by itself ("keep scrolling")
            self.ex.cancel("the test is over")
        still = self.ex.busy()
        if self.kit.work is not None:
            self.kit.work.flush()
        for k, v in self.saved.items():
            setattr(server, k, v)
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()
        assert not still, "a queue was still playing when its desktop closed"

    # -- talking to it --------------------------------------------------------------------------------------
    def say(self, words, wait=True, point=None):
        """What the ear does when you let go of the key. Returns 'local', 'steer' or 'upstream'."""
        how = self.interp.handle(words, "", point)
        if wait:
            self.idle()
        return how

    def idle(self, timeout=12.0):
        """Wait until nothing local is still going on."""
        names = ("baton-desk-ask", "baton-direct", "baton-replay", "baton-head-start", "baton-dictate", "baton-live-queue")
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if not self.ex.busy() and not any(t.name in names for t in threading.enumerate()):
                return True
            time.sleep(0.01)
        return False


class StubBrain:
    """Stands in for the built-in driver: writes down what it is asked."""
    state = "idle"
    req = None

    def __init__(self):
        self.asked: list[tuple] = []
        self.interrupts = 0

    def terms(self):
        return {}

    def warm(self):
        pass

    def ask(self, words, pointing="", started=None, note="", ready=None):
        self.asked.append((words, started or [], note))

    def draft(self, words, pointing="", started=None):
        self.asked.append(("draft", words, started or []))

    def drop_draft(self):
        self.asked.append(("undraft",))

    def interrupt(self):
        self.interrupts += 1
        return True

    def hang_up(self):
        self.asked.append(("hang up",))
        return "Back to Haiku"

    def owns(self, headers):
        return False

    def on_receipt(self, *a):
        pass


class FakeTalk:
    """The other end of a conversation (engine.Talk): what the model was told, and what the test lets it say."""

    def __init__(self, model="", effort="", system="", **more):
        self.model, self.effort, self.system, self.more = model, effort, system, more
        self.told: list[tuple[str, list]] = []          # words, pictures
        self.alive, self.out = True, queue.Queue()

    def send(self, text, pictures=()):
        self.told.append((text, list(pictures)))

    def interrupt(self):
        self.out.put({"type": "result", "result": "interrupted", "is_error": True})

    def close(self):
        self.alive = False
        self.out.put(None)

    def next(self, timeout=None):
        return self.out.get(timeout=timeout)

    def __iter__(self):
        while (ev := self.out.get()) is not None:
            yield ev


class FakeEngine:
    """A connection to nobody (engine.Engine)."""
    nice, alone, searches = "Nobody", True, True

    def __init__(self, kind="anthropic"):
        from batond.engine import Tools
        self.link, self.tools, self.tokens = SimpleNamespace(kind=kind, model=""), Tools(), {}
        self.talks: list[FakeTalk] = []

    def talk(self, *a, **k):
        self.talks.append(FakeTalk(*a, **k))
        return self.talks[-1]


class PuppetBrain(Brain):
    """The real thing, from the words to the job sheet, with the test speaking for the model."""

    def __init__(self):
        super().__init__({"brain": {}}, server.stage, FakeEngine())

    @property
    def lines(self) -> list[FakeTalk]:
        return [t for t in self.engine.talks if t.more.get("live")]

    def _rows(self) -> list[tuple[str, list]]:
        return [m for l in self.lines for m in l.told]

    def told(self, n=-1) -> str:
        """The words of one of the messages sent to it (the last one)."""
        text, pictures = self._rows()[n]
        return "\n".join([text, *(what for what, _ in pictures)])

    def pictures(self, n=-1) -> int:
        return len(self._rows()[n][1])

    def messages(self) -> int:
        return len(self._rows())

    def plays(self, goal, steps):
        return server.executor.run(goal, steps, owner="brain", **self.terms())

    def answers(self, words):
        self._result({"type": "result", "result": words, "num_turns": 1})


class Answers:
    """Stands in for the desk's small session: a word it looks for in what was said -> its answer."""

    def __init__(self, table):
        self.table, self.told = table, []

    def ask(self, text, pictures=(), timeout=0, stop=None):
        self.told.append(text)
        said = text.rsplit('They just said: "', 1)[-1]
        return next((a for k, a in self.table.items() if k in said), None)


def rooms(d, table=None, work=None):
    """Open the desk and the back room of a pretend desktop. `table` is what the desk answers, `work(job)` what a
    background worker does (it returns its answer)."""
    from batond import backroom, desk
    from batond.__main__ import open_rooms
    open_rooms(d.kit, {"brain": {}, "timer_sound": False}, d.brain, d.ex, d.docs.parent)
    d.kit.whens.every = 0.03
    chat = Answers(table or {})
    d.kit.desk.warm = lambda: None
    d.kit.desk.chat = chat

    def run(self, j):
        answer = work(j) if work else "\u2713 Done"
        self._finish(j, answer, None)
    d.kit.back._work = run.__get__(d.kit.back, backroom.Backroom)
    return chat


class Ctx:
    """Who is calling a tool: the built-in driver."""
    def __init__(self, brain=None, job=None):
        self.headers = {HEADER: brain.token} if job is None else {"x-baton-job": job.token}


class Session:
    """Who is calling a tool: another session. `id` None: a client that sends no session id. `hang_up()` closes its
    connection in the middle of a call."""

    def __init__(self, id="a", client="claude-code", pid=0):
        self.headers = {"mcp-session-id": id} if id else {}
        self.session = SimpleNamespace(client_params=SimpleNamespace(client_info=SimpleNamespace(name=client, title="")))
        self.client, self.pid = client, pid
        self.loop = None

    @property
    def request_context(self):
        return SimpleNamespace(request=SimpleNamespace(client=SimpleNamespace(port=self.pid or 1), scope={"server": ("127.0.0.1", 8399), "baton.gone": self.gone}))

    async def report_progress(self, *a):
        pass

    def call(self, tool, *a, **k):
        """Call one of the tools and wait for the answer, as text."""
        import asyncio

        async def go():
            self.loop, self.gone = asyncio.get_running_loop(), asyncio.Event()
            self.task = asyncio.current_task()
            return await getattr(server, tool)(*a, ctx=self, **k)
        out = asyncio.run(go())
        return out if isinstance(out, str) else out[0]

    def start(self, tool, *a, **k):
        """The same without waiting. Returns something with `.answer()`."""
        box = []
        t = threading.Thread(target=lambda: box.append(self._safe(tool, *a, **k)), daemon=True)
        t.start()

        def answer(timeout=10):
            t.join(timeout)
            assert box, f"{tool} did not come back"
            return box[0]
        return SimpleNamespace(answer=answer, going=t.is_alive)

    def _safe(self, *a, **k):
        import asyncio
        try:
            return self.call(*a, **k)
        except asyncio.CancelledError:
            return "(cancelled)"

    def hang_up(self):
        self.loop.call_soon_threadsafe(self.gone.set)

    def cancel_call(self):
        self.loop.call_soon_threadsafe(self.task.cancel)


class Puppet:
    """Errands on the make-believe desktop, everything real but the model."""

    def __init__(self, d):
        from batond.errand import Errands
        from batond.phone import line
        self.d, self.engine = d, FakeEngine()
        d.kit.errands = Errands(d.stage, d.kit, d.ex, self.engine, line("a-quick-model low"))

    @property
    def lines(self) -> list[FakeTalk]:
        return self.engine.talks

    @property
    def e(self):
        return self.d.kit.errands.items[-1]

    def told(self, n=-1):
        end = time.monotonic() + 5
        while (not self.lines or not self.lines[-1].told) and time.monotonic() < end:
            time.sleep(0.01)
        return self.lines[-1].told[n][0]

    def calls(self, tool, *a, **k):
        from batond.errand import HEADER as ERRAND
        s = Session()
        s.headers = {ERRAND: self.e.token}
        return s.call(tool, *a, **k)

    def plays(self, goal, steps):
        self.told()
        return self.calls("run", goal, steps)

    def writes(self, goal, steps):
        """Its plan, coming in as it is written."""
        self.told()
        say = lambda ev: self.lines[-1].out.put({"type": "stream_event", "event": ev})
        text = json.dumps({"goal": goal, "steps": steps})
        say({"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "name": "run"}})
        for i in range(0, len(text), 9):
            say({"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": text[i:i + 9]}})
        say({"type": "content_block_stop", "index": 1})

    def answers(self, words):
        self.told()
        self.lines[-1].out.put({"type": "result", "result": words})


# What the Start menu of the make-believe PC holds: the tests never look at this one's.
START_APPS = {
    "Notepad": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App", "Calculator": "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App", "Google Chrome": "Chrome",
    "Microsoft Edge": "MSEdge", "Firefox": "Mozilla.Firefox", "File Explorer": "Microsoft.Windows.Explorer", "Spotify": "Spotify.Spotify", "Steam": "Valve.Steam.Client",
    "Discord": "com.example.Discord", "Visual Studio Code": "Microsoft.VisualStudioCode", "Terminal": "Microsoft.WindowsTerminal_8wekyb3d8bbwe!App",
    "PowerShell 7 (x64)": "Microsoft.PowerShell.7", "Command Prompt": "Example.CommandPrompt", "Task Manager": "Microsoft.AutoGenerated.TaskManager",
    "Control Panel": "Microsoft.Windows.ControlPanel", "Settings": "windows.immersivecontrolpanel_cw5n1h2txyewy!microsoft.windows.immersivecontrolpanel",
    "Paint": "Microsoft.Paint_8wekyb3d8bbwe!App", "Snipping Tool": "Microsoft.ScreenSketch_8wekyb3d8bbwe!App", "Camera": "Microsoft.WindowsCamera_8wekyb3d8bbwe!App",
    "Microsoft Store": "Microsoft.WindowsStore_8wekyb3d8bbwe!App", "Word": "Example.Office.WINWORD", "Excel": "Example.Office.EXCEL", "Outlook": "Example.Outlook",
    "Notepad++": "Example.NotepadPlusPlus", "Blender 4.4": "Example.Blender", "GIMP 3.0": "Example.Gimp", "LibreOffice 25.8": "Example.LibreOffice",
    "ChatGPT": "Example.ChatGPT", "Claude": "Example.Claude", "Python 3.12 (64-bit)": "Example.Python312", "Python 3.13 (64-bit)": "Example.Python313",
}
_cached_atlas = None


def _atlas():
    """The real index, made from that list."""
    global _cached_atlas
    if _cached_atlas is None:
        from batond.atlas import Atlas
        a = Atlas(Path(TemporaryDirectory(delete=False).name))
        a._data["apps"] = [{"name": n, "appid": i, "target": "shell:AppsFolder\\" + i} for n, i in START_APPS.items()]
        a._data["built"] = time.time()
        a._index = a._build_index()
        _cached_atlas = a
    return _cached_atlas
