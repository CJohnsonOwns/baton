"""Start Baton: hands, eyes, ear, overlay and the tool server, in one process."""
from __future__ import annotations

import atexit
import logging
import logging.handlers
import os
import re
import socket
import sys
import threading
import time
import tomllib
from pathlib import Path

from . import HOME, ROOT

(HOME / "logs").mkdir(parents=True, exist_ok=True)
HEADLESS = sys.stderr is None or sys.stdout is None
if HEADLESS:
    # Started with no console (pythonw): give libraries that write to the console a file instead,
    # before any of them is imported. Started fresh each run, so it can never grow without end.
    _console = open(HOME / "logs" / "console.log", "w", encoding="utf-8", buffering=1)
    sys.stdout = sys.stdout or _console
    sys.stderr = sys.stderr or _console

from . import hands  # noqa: E402

hands.set_dpi_aware()  # before anything measures the screen

from . import connect, jobs, server, uia  # noqa: E402
from .commands import clean  # noqa: E402
from .mask import LogMask  # noqa: E402

log = logging.getLogger("baton")


def load_config() -> dict:
    cfg = {"port": 8377, "talk_key": "right ctrl", "speed": 1.0, "overlay": True, "hide_from_capture": False,
           "auto_resume_seconds": 2.0, "hand_back_seconds": 45,
           "brain": {"enabled": True}}
    for path in dict.fromkeys((ROOT / "config.toml", HOME / "config.toml")):     # a home of its own only needs what differs
        if path.exists():
            with path.open("rb") as f:
                user = tomllib.load(f)
            brain = {**cfg["brain"], **user.pop("brain", {})}
            cfg.update(user)
            cfg["brain"] = brain
    return cfg


def setup_logging() -> None:
    handler = logging.handlers.RotatingFileHandler(HOME / "logs" / "baton.log", maxBytes=600_000, backupCount=2,
                                                   encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    # With no console, baton.log (which rotates) is the only copy; console.log keeps raw crashes only.
    handlers = [handler] if HEADLESS else [handler, logging.StreamHandler(sys.stderr)]
    for h in handlers:
        h.addFilter(LogMask())          # a key that was on screen never reaches the disk
    logging.basicConfig(level=logging.INFO, handlers=handlers, force=True)
    for noisy in ("uvicorn.access", "mcp", "httpx", "httpx2", "anthropic", "openai", "faster_whisper"):   # one line per request otherwise
        logging.getLogger(noisy).setLevel(logging.WARNING)


def port_free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def start_overlay(cfg: dict):
    exe = ROOT / "overlay" / "node_modules" / "electron" / "dist" / "electron.exe"
    if not exe.exists():
        log.warning("overlay not installed (run npm install in overlay); continuing without it")
        return None
    env = {**os.environ, "BATON_URL": f"http://127.0.0.1:{cfg['port']}", "BATON_HOME": str(HOME),
           "BATON_HIDE_FROM_CAPTURE": "1" if cfg["hide_from_capture"] else "0"}
    env.pop("ELECTRON_RUN_AS_NODE", None)
    holder = {"proc": None}

    def spawn():
        path = HOME / "logs" / "overlay.log"
        out = open(path, "a" if path.exists() and path.stat().st_size < 500_000 else "w", encoding="utf-8")
        apart = [f"--user-data-dir={HOME / 'data' / 'overlay'}"]        # or it would take another copy's layer for its own, and quit
        holder["proc"] = jobs.spawn([str(exe), str(ROOT / "overlay"), *apart], env=env, stdout=out, stderr=out)

    def keep_alive():
        """If the overlay ever dies, bring it back quietly (a few times; not in a tight loop)."""
        restarts = 0
        while restarts < 8:
            time.sleep(3)
            if holder["proc"].poll() is not None:
                restarts += 1
                log.warning("overlay exited (code %s); restarting it", holder["proc"].returncode)
                spawn()

    spawn()
    threading.Thread(target=keep_alive, name="baton-overlay-watch", daemon=True).start()
    atexit.register(lambda: holder["proc"].poll() is None and holder["proc"].terminate())
    return holder


class Hints(list):
    """The one list of on-screen names the recogniser is biased toward. It is handed over when the
    talk key goes down and filled in place while the key is held, so it has to stay the same
    object even while empty (an empty plain list is easily swapped for a fresh one by `or []`)."""

    def __bool__(self) -> bool:
        return True


# Things people say to themselves, or to somebody else, when the microphone happens to be open. (Whisper also
# hears "thank you" in a cough.)
CHATTER = re.compile(r"^(?:(?:u[mh]+|h+mm*|mm+|mhm|oh+|ah+|wow|whoa|nice|cool|sweet|great|awesome|perfect|sick|damn|huh|okay|ok|yeah|yep|"
                     r"yes|no|nope|right|alright|so|well|you|bye|haha|lol|thank you|thanks|very much|so much|for watching|good)\s*)+$")


class EarWire:
    """Connects the voice module to the executor. Pressing the key is itself the pause signal,
    so the hands stop before a single word has been recognised."""

    def __init__(self, cfg: dict):
        self.ex, self.stage, self.interp = server.executor, server.stage, server.interp
        self.key = cfg["talk_key"]
        self.wake = str(cfg.get("wake_phrase", "") or "").strip()
        self.silence = float(cfg.get("wake_silence", 0.8))
        self.toggle = str(cfg.get("talk_key_does", "toggle")).strip().lower() != "hold"
        self.open_silence = float(cfg.get("mic_silence", 1.2))
        self.forgotten = 60 * float(cfg.get("mic_off_after_minutes", 10))
        self.mic_on = False                # latched open by a tap of the talk key
        self._used = 0.0                   # when something was last said into it
        self._asked = 0.0                  # until when a one-word answer is expected
        self.we_paused = False
        self.was_paused = False
        self.point = None
        self.pointing = ""
        self.hints: list[str] = Hints()
        self._hinting = threading.Lock()
        self._down = False                  # voice stopped working and is being brought back
        self._holding = False               # the talk key is down (or a wake request is being heard)
        self._warming = threading.Lock()
        self.ear = None
        self._draft_no = 0                 # goes up whenever the words said so far are no longer the latest
        self._sorry = 0.0                  # when it last said "I didn't catch that"

    def start(self) -> None:
        try:
            from voice import Ear
        except Exception as e:
            log.warning("voice module unavailable: %s", e)
            self.stage.ear("off")
            return
        extra = {"judge": self.interp.judge, "on_draft": self.on_draft, "on_undraft": self.on_undraft, "on_level": self.stage.voice}
        if self.wake or self.toggle:
            extra.update(on_wake=self.on_wake, wake_silence=self.silence)
            server.kit.floor = self.floor
        if self.wake:
            extra.update(wake_phrase=self.wake)
            server.wake_phrase = self.wake
            log.info("wake phrase on: %r", self.wake)
        if self.toggle:
            extra.update(toggle=True, on_mic=self.on_mic, open_silence=self.open_silence)
            server.kit.mic = self.mic
        self.ear = Ear(hotkey=self.key, on_press=self.on_press, on_tap=self.on_tap, on_partial=self.on_partial,
                       on_final=self.on_final, on_cancel=self.on_cancel, on_unclear=self.on_unclear,
                       get_hints=lambda: self.hints, **extra)
        self.ear.start()
        threading.Thread(target=self._watch_ready, name="baton-ear-ready", daemon=True).start()

    def _watch_ready(self) -> None:
        """Says when voice is ready, and brings it back if the microphone goes away (a headset
        switched off, a driver hiccup, the PC waking up)."""
        pretty = " ".join(w.capitalize() for w in self.key.split())
        was, tries, retry_at = None, 0, 0.0
        while True:
            ready = bool(self.ear and self.ear.ready)
            if ready != was:
                if ready and tries:
                    self.stage.bubble("The microphone is back", "ok", ttl=3)
                    log.info("ear recovered after %d attempt(s)", tries)
                was = ready
                self.ex.ear_ready = ready
                self.stage.state["ear"]["key"] = pretty if ready else ""
                self.stage.ear("idle" if ready else "off")
                log.info("ear %s (talk key: %s)", "ready" if ready else "not ready", pretty)
            now = time.monotonic()
            if self.mic_on and self.forgotten and now - self._used > self.forgotten and not self.interp.dictating:
                log.info("microphone closed: nothing said for %.0f minutes", self.forgotten / 60)
                self._used = now
                self.mic(False)
            if ready:
                tries, retry_at = 0, 0.0
                self._down = False
            elif self._down and now >= retry_at:
                if retry_at:
                    tries += 1
                    log.info("trying the microphone again (%d)", tries)
                    self.ear.start()            # does nothing while the old one is still shutting down
                retry_at = now + (2, 3, 5, 10, 20, 30)[min(tries, 5)]
            time.sleep(1.0)

    def mic(self, on: bool) -> None:
        if self.ear is not None:
            self.ear.mic(on)

    def on_mic(self, on: bool) -> None:
        """The talk key (or "mic off") opened or closed the microphone."""
        self.mic_on = server.kit.mic_open = on
        self._used = time.monotonic()
        self.stage.set(mic=on)
        self.stage.bubble("Mic on" if on else "Mic off", "ok", ttl=1.8)
        log.info("microphone %s", "open" if on else "closed")
        if on:
            threading.Thread(target=self._refresh_hints, name="baton-hints", daemon=True).start()
            if server.brain is not None and not self.ex.listeners_waiting:
                threading.Thread(target=server.brain.warm, daemon=True).start()

    def _just_talk(self, text: str) -> bool:
        """With the microphone open, is this only a "nice" or a "thank you" that nobody was waiting for?"""
        return bool(self.mic_on and CHATTER.match(clean(text)) and time.monotonic() > self._asked
                    and not (self.interp._working() or self.interp.dictating or self.interp.numbered or self.stage.state["mode"])
                    and (server.brain is None or server.brain.state != "thinking"))

    def floor(self, seconds: float) -> None:
        self._asked = time.monotonic() + seconds
        if self.ear is not None:
            self.ear.floor(seconds)
        self.stage.set(floor=int((time.time() + seconds) * 1000) if seconds > 0 else 0)
        if seconds > 0:
            self.stage.later("floor", seconds, lambda: self.stage.set(floor=0))

    def _refresh_hints(self) -> None:
        """Read the screen for names to bias the recogniser toward. Runs when the talk key goes
        down (never on a timer, so nothing reads the screen while Baton is idle) and finishes
        long before the key comes back up. The list is updated in place: the recogniser is
        handed this same list at key-down and reads it at release."""
        if self._hinting.acquire(blocking=False):
            try:
                hints = self.interp.hint_words()
                if server.atlas is not None:        # names of this app's own buttons, learned earlier
                    app = uia.app_name(uia.window_pid(uia.foreground()))
                    hints = hints + [n for n in server.atlas.vocabulary(app) if n not in hints][:20]
                self.hints[:] = hints
                if server.atlas is not None and not self.ex.busy():
                    server.atlas.observe()          # and learn this app's shortcuts while we are here
            except Exception:
                log.exception("could not refresh hints")
            finally:
                self._hinting.release()

    def _keep_warm(self) -> None:
        """While the key is held, keep the speech model's graphics card from dozing off, so the
        words come back in about 0.15 s when the key is released instead of about 0.4 s."""
        try:
            from voice import engine
            t0 = time.monotonic()
            while self._holding and time.monotonic() - t0 < 60:
                if engine.FINAL is not None:
                    engine.FINAL.warm()
                time.sleep(0.8)
        finally:
            self._warming.release()

    def on_wake(self) -> None:
        self.on_press()

    def on_draft(self, text: str) -> None:
        """A pause in the middle of (or after) a request: let the brain get going on it."""
        self._draft_no += 1
        n = self._draft_no

        def work():
            if n != self._draft_no:
                return
            try:
                self.interp.draft(text, self.pointing)
            except Exception:
                log.exception("could not draft")
            if n != self._draft_no and server.brain is not None:
                server.brain.drop_draft()
        threading.Thread(target=work, name="baton-draft", daemon=True).start()

    def on_undraft(self) -> None:
        self._draft_no += 1
        if server.brain is not None:
            server.brain.drop_draft()

    def on_press(self) -> None:
        self._holding = True
        if self._warming.acquire(blocking=False):
            threading.Thread(target=self._keep_warm, name="baton-speech-warm", daemon=True).start()
        self.was_paused = self.ex.paused is not None
        self.we_paused = self.ex.pause("listening")
        self.ex.hush(True)                          # and nothing new starts until they have finished
        self.interp.talking(True)
        self.point = hands.cursor_pos()
        self.pointing = ""
        self.stage.ear("listening", "")
        threading.Thread(target=self._describe_point, args=(self.point,), daemon=True).start()
        threading.Thread(target=self._refresh_hints, name="baton-hints", daemon=True).start()
        if server.brain is not None and not self.ex.busy() and not self.ex.listeners_waiting:
            threading.Thread(target=server.brain.warm, daemon=True).start()   # wake it while he is still talking
        if server.brain is not None and server.brain.state == "thinking" and getattr(server.kit, "desk", None) is not None:
            threading.Thread(target=server.kit.desk.warm, daemon=True).start()     # it is busy: somebody else takes this one

    def _describe_point(self, point) -> None:
        el = uia.element_at(*point)
        if el and (el.name or el.role not in ("pane", "window", "custom")):
            self.pointing = f'{el.role} "{el.name}" in window "{uia.window_title(uia.foreground())[:60]}"'

    def on_partial(self, text: str) -> None:
        self.stage.ear("listening", text)

    def _carry_on(self) -> None:
        """They have finished and it was nothing that changes what is going on."""
        self.ex.hush(False)
        if self.ex.paused == "listening" and self.interp.held is None:
            self.ex.resume()

    def on_tap(self) -> None:
        self._holding = False
        self.ex.hush(False)
        self.interp.talking(False)
        self.stage.ear("idle")
        cur = self.ex.cur
        if cur and cur.status == "waiting_go":
            self.ex.resume()
        elif self.was_paused:
            self.ex.resume()
        elif self.we_paused:
            self.ex.pause("voice")                  # a tap while running means pause
            if self.ex.cur:
                self.ex.cur.note = "Paused"
                self.ex._show()
        elif self.interp.numbered:
            self.interp.hide_numbers()
        log.info("tap")

    def on_cancel(self, reason: str) -> None:
        self._holding = False
        self.on_undraft()
        self.stage.ear("idle" if (self.ear and self.ear.ready) else "off")
        self.interp.talking(False)
        self._carry_on()                            # nothing was said: carry on as before
        if reason.startswith(("Voice unavailable", "Microphone stopped")):
            first, self._down = not self._down, True
            self.mic_on = server.kit.mic_open = False      # a new one starts closed
            self.stage.set(mic=False)
            if first:
                self.stage.bubble("Lost the microphone. Trying to get it back", "warn", ttl=5)
        elif not reason.lower().startswith(("no speech", "nothing after")):   # silence is not an error
            self.stage.bubble(reason[:120], "warn", ttl=4)
        log.info("ear cancel: %s", reason)

    def on_unclear(self, guess: str) -> None:
        """They said something and no reading of it can be trusted. Say so, instead of losing it without a word."""
        self._holding = False
        self._used = now = time.monotonic()
        self.on_undraft()
        self.stage.ear("idle")
        server.kit.heard.add(guess or "(speech that could not be made out)", "could not be made out")
        if not self.mic_on or now - self._sorry > 6:            # (an open microphone may only be hearing the television)
            self._sorry = now
            self.stage.bubble("I didn't catch that", "warn", ttl=3.5)
        log.info("unclear speech")
        self.interp.talking(False)
        self._carry_on()

    def on_final(self, u) -> None:
        self._holding = False
        self._used = time.monotonic()
        if self._just_talk(u.text) and self.interp.held is None:
            log.info("open microphone: that was just talk")
            server.kit.heard.add(u.text, "taken as talk")
            self.on_undraft()
            self.stage.ear("idle")
            self._carry_on()
            return
        self.stage.ear("thinking", u.text)
        how = ""
        try:
            sure = getattr(u, "confidence", None)
            how = self.interp.handle(u.text, self.pointing, self.point, sure)
            log.info("heard %r -> %s (%.0f ms after release%s%s)", u.text, how, (u.t_final - u.t_release) * 1000,
                     ", hands-free" if getattr(u, "source", "key") == "wake" else "", f", sure {sure:.2f}" if sure is not None else "")
        except Exception:
            log.exception("handling speech failed")
        finally:
            self.stage.ear("idle")
            self.ex.hush(False)
            if how in ("local", "steer", ""):
                self._carry_on()


def fill_kit(kit, data: Path, cfg: dict) -> None:
    """Timers, cards, layouts, the journal and "watch me". Each stands alone: if one can't load, the rest do."""
    data.mkdir(parents=True, exist_ok=True)
    stage = server.stage

    def add(name: str, make) -> None:
        try:
            setattr(kit, name, make())
        except Exception as e:
            log.warning("%s unavailable: %s", name, e)

    from . import cards, journal, looks, teach, timers, winman, work
    add("timers", lambda: timers.Timers(data / "timers.json", stage, bool(cfg.get("timer_sound", True))))
    add("cards", lambda: cards.Cards(data / "cards.json", stage))
    add("layouts", lambda: winman.Layouts(data / "layouts.json"))
    add("work", lambda: work.Jobs(data / "jobs.json"))
    add("looks", lambda: looks.Looks(data / "look.txt", stage))
    if cfg.get("journal", True):
        add("journal", lambda: journal.Journal(data / "journal.json"))
    add("teach", lambda: teach.Teach(stage, kit))


def open_rooms(kit, cfg: dict, brain, ex, data: Path) -> None:
    """Somebody to listen while it works (desk.py), and hands that need no mouse (backroom.py, direct.py)."""
    from . import backroom, desk, direct, errand, phone, when
    b, team, engine, usual = cfg["brain"], brain.book.team, brain.engine, brain.book.usual
    kit.ex = ex
    kit.commands_ok = direct.Commands(cfg.get("commands"))
    kit.folders = (cfg.get("files") or {}).get("folders")
    kit.back = backroom.Backroom(cfg, server.stage, kit, engine, phone.line(str(b.get("background_model") or team.worker), "", str(b.get("background_effort") or "")), brain.home)
    kit.errands = errand.Errands(server.stage, kit, ex, engine, phone.line(str(b.get("errand_model") or f"{usual.model} {usual.effort}"), "", str(b.get("errand_effort") or "")))

    def act(words: str, why: str) -> None:
        if engine is not None and not engine.alone:         # nobody has asked for this just now
            server.stage.bubble(f"{why[:90]} Say it yourself: “{words[:60]}”", "warn", ttl=20)
        elif brain.state == "thinking" or ex.busy() or kit.errands.current is not None:
            brain.later(words, note=why)
        else:
            brain.ask(words, note=why, apart=True)
    chime = (lambda: kit.timers.chime()) if kit.timers is not None and cfg.get("timer_sound", True) else (lambda: None)
    kit.whens = when.Whens(data / "when.json", server.stage, act, chime)
    if cfg["brain"].get("desk", True):
        kit.desk = desk.Desk(engine, usual._replace(effort="low" if usual.effort else ""))


def main() -> int:
    setup_logging()
    cfg = load_config()
    if not port_free(cfg["port"]):
        print(f"Baton is already running on port {cfg['port']} (or something else is using it).", file=sys.stderr)
        return 2
    ex = server.executor
    os.environ["BATON_SPEECH_MODEL"] = str(cfg.get("speech_model", "large-v3-turbo"))
    ex.confirm = bool(cfg.get("confirm_irreversible", True))
    ex.floor = lambda seconds: server.kit.floor and server.kit.floor(seconds)
    ex.speed = float(cfg["speed"])
    ex.auto_resume_s = float(cfg["auto_resume_seconds"])
    ex.hand_back_s = float(cfg.get("hand_back_seconds", 45))
    kit = server.kit
    fill_kit(kit, HOME / "data", cfg)
    ex.layouts = kit.layouts
    server.setup()
    ex.hand.start()
    wire = EarWire(cfg)
    wire.start()
    if cfg.get("memory", True):
        try:
            from .memory import Memory
            server.memory = kit.memory = Memory(HOME / "data" / "memory.json")
            log.info("memory: %d remembered request(s)", len(server.memory.items))
        except Exception as e:
            log.warning("memory unavailable: %s", e)
    if cfg.get("prefill", True) and (ROOT / "batond" / "atlas.py").exists():
        try:
            from .atlas import Atlas
            server.atlas = kit.atlas = atlas = Atlas(HOME / "data")

            def build_atlas() -> None:
                atlas.refresh()                 # installed apps, settings pages, folders; once a day at most
                log.info("prefill ready: %s", atlas.stats())

            threading.Thread(target=build_atlas, name="baton-atlas", daemon=True).start()
            atexit.register(atlas.flush)
            atexit.register(lambda: kit.work and kit.work.flush())
        except Exception as e:
            log.warning("prefill unavailable: %s", e)
    link = connect.Book().link() if cfg["brain"].get("enabled") else None
    if link is None:
        log.info("no AI is connected, so what needs one goes to a session that listens")
    else:
        try:
            from .brain import Brain
            from .engine import Engine
            server.brain = kit.brain = Brain(cfg, server.stage, Engine(link))
            server.brain.kit = kit
            ex.on_receipt, ex.on_step = server.brain.on_receipt, server.brain.on_step
            open_rooms(kit, cfg, server.brain, ex, HOME / "data")
        except Exception as e:
            log.warning("built-in brain unavailable: %s", e)
    if cfg["overlay"]:
        start_overlay(cfg)

    def welcome() -> None:
        for _ in range(120):
            if ex.ear_ready and server.stage.watchers:
                break
            time.sleep(0.5)
        if kit.cards is not None:
            kit.cards.news_once(server.VERSION)
            if link is not None and link.kind == "chatgpt" and not link.book.data["chatgpt"].get("told"):
                kit.cards.show("You're using your ChatGPT plan", [{"text": f"What you ask Baton counts towards it. Manage usage: {connect.chatgpt.USAGE.split('//')[1]}"}])
                link.book.data["chatgpt"]["told"] = True
                link.book.save()
    threading.Thread(target=welcome, name="baton-welcome", daemon=True).start()

    import uvicorn
    app = server.app()
    log.info("Baton listening on http://127.0.0.1:%s/mcp", cfg["port"])
    uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=cfg["port"], log_level="warning",
                                  timeout_graceful_shutdown=2)).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
