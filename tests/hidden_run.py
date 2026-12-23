r"""The whole program, started for real, on a desktop nobody can see.

    .venv\Scripts\python.exe -m tests.hidden_run

Its own port, settings, memory and wake phrase, so a running Baton is left alone. Opens the microphone (as any
second app can) but listens for a phrase nobody says. Asks only for things that need no mouse or keyboard.
The AI is a made-up one on this PC (tests/providers.py), so this costs nothing. It answers from what it is sent.
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.hidden_desktop import N, FORM, NAME, check, u
from tests.providers import Provider, Say, Use
import tests.hidden_desktop as shared

ROOT = Path(__file__).resolve().parent.parent
PORT = 8395 + 10 * N                                     # upwards: a running Baton is on 8377
URL = f"http://127.0.0.1:{PORT}"


def get(path):
    return json.load(urllib.request.urlopen(URL + path, timeout=3))


def say(text):
    r = urllib.request.Request(URL + "/hear", json.dumps({"text": text}).encode(), {"content-type": "application/json"})
    t = time.perf_counter()
    how = json.load(urllib.request.urlopen(r, timeout=20))["handled"]
    return how, (time.perf_counter() - t) * 1000


class Mind(Provider):
    """An AI of few words. It only knows what Baton tells it."""

    def __init__(self):
        super().__init__()
        self.on_ask = self.think

    def think(self, path, headers, body):
        last = body["input"][-1]
        words = json.dumps(last, ensure_ascii=False)
        if last.get("type") == "function_call_output":
            seen = re.search(r'button \\"([^"\\]*orange[^"\\]*)', words)
            self.answers = [[Say(f"\u2713 It says {seen[1]}" if seen else "\u2713 There you are")]]
        elif "What does the button" in words:
            self.answers = [[Use("look", {"window": "Zebra bench"})]]
        elif "small chart" in words:
            self.answers = [[Use("show", {"title": "Mountains", "blocks": [{"bars": [["Everest", 8849], ["K2", 8611], ["Denali", 6190]], "unit": "m"}]})]]
        elif "over to the side" in words:
            self.answers = [[Use("run", {"goal": "Move the bench", "steps": [{"do": "window", "target": "Zebra bench", "place": "left half", "say": "Move it to the left"}]})]]


def family(pid):
    """The names of the programs it started, and that those started."""
    import win32com.client
    import pythoncom
    pythoncom.CoInitialize()
    all_ = [(p.ProcessId, p.ParentProcessId, p.Name.lower()) for p in win32com.client.GetObject("winmgmts:").ExecQuery("SELECT ProcessId, ParentProcessId, Name FROM Win32_Process")]
    found, names = {pid}, []
    while more := [p for p in all_ if p[1] in found and p[0] not in found]:
        found |= {p[0] for p in more}
        names += [p[2] for p in more]
    return names


def work():
    import win32con
    import win32process
    from batond import uia, winman
    u.SetThreadDesktop(u.CreateDesktopW(NAME, None, None, 0, 0x10000000, None))
    states = []
    with TemporaryDirectory(ignore_cleanup_errors=True) as tmp, Mind() as mind:
        home = Path(tmp)
        cfg = (ROOT / "config.toml").read_text("utf-8")
        cfg = cfg.replace("port = 8377", f"port = {PORT}")
        cfg, n = re.subn(r'(?m)^wake_phrase = ".*"$', 'wake_phrase = "zanzibar marmalade"', cfg)
        assert n == 1, "the wake phrase has moved in config.toml"
        (home / "config.toml").write_text(cfg, "utf-8")
        use = lambda which: (home / "data" / "connection.json").write_text(json.dumps({"id": "test", "use": which, "local": {"url": mind.root + "/v1", "model": "made-up"}}), "utf-8")
        (home / "data").mkdir()
        use("")
        s = win32process.STARTUPINFO()
        s.lpDesktop = NAME
        env = {k: v for k, v in os.environ.items() if k not in ("ELECTRON_RUN_AS_NODE", "ANTHROPIC_API_KEY")} | {"BATON_HOME": str(home)}
        start = lambda cmd: win32process.CreateProcess(None, cmd, None, None, False, win32con.CREATE_NO_WINDOW, env, str(ROOT), s)
        bench = start(f'pwsh -NoProfile -Command "{FORM.format(t="Zebra bench", x=200)}"')
        baton = f'"{ROOT / ".venv" / "Scripts" / "python.exe"}" -m batond'

        def ready():
            st, t = {}, time.monotonic()
            while time.monotonic() - t < 60:
                time.sleep(0.25)
                try:
                    st = get("/status")
                    if st["ear_ready"] and st["overlay_connected"]:
                        break
                except OSError:
                    pass
            check("starts, with voice and overlay", bool(st.get("ear_ready") and st.get("overlay_connected")), f"{time.monotonic() - t:.1f} s, {st}")
            return st
        end = lambda: subprocess.run(["taskkill", "/pid", str(proc[2]), "/t", "/f"], capture_output=True)
        proc = start(baton)
        try:
            check("with no AI connected, it says so", ready().get("answers") == "nobody")
            how, _ = say("What does the button in the Zebra bench window say?")
            state = json.loads(next(x for x in urllib.request.urlopen(URL + "/stage", timeout=5) if x.startswith(b"data:"))[5:])
            check("and what to do about it", (state["bubble"] or {}).get("text", "").startswith("No session is listening") and (state["card"] or {}).get("title") == "No session is listening", str(state["bubble"]))
            check("nothing was sent anywhere", not mind.asked and not mind.warmed)
            end()
            use("local")
            proc = start(baton)
            check("with one connected, that one answers", ready().get("answers") == "The program on this PC")

            def watch():
                try:
                    for line in urllib.request.urlopen(URL + "/stage", timeout=90):
                        if line.startswith(b"data:"):
                            states.append((time.monotonic(), json.loads(line[5:])))
                except OSError:
                    pass                    # it was closed at the end
            threading.Thread(target=watch, daemon=True).start()
            time.sleep(3)
            hwnd = next((h for h, title, _ in uia.top_windows() if title == "Zebra bench"), 0)
            check("the test window is there", bool(hwnd))

            how, ms = say("Put the zebra bench on the right half of my left monitor")
            time.sleep(0.6)
            r, m = uia.window_rect(hwnd), winman.monitors()[0].work
            check("a window command, done on this PC", how == "local" and abs(r[0] - (m[0] + m[2]) // 2) < 12, f"{how}, {ms:.0f} ms, {r}")
            how, ms = say("Put it back")
            time.sleep(0.4)
            check("put it back", how == "local" and abs(uia.window_rect(hwnd)[0] - 200) < 4, f"{ms:.0f} ms")
            how, ms = say("Timer for ten minutes")
            time.sleep(0.4)
            check("a timer", how == "local" and len(states[-1][1]["timers"]) == 1, f"{ms:.0f} ms")
            how, _ = say("What can I say?")
            time.sleep(0.4)
            check("the help card", how == "local" and (states[-1][1]["card"] or {}).get("title") == "Things you can say")
            say("Hide that")
            time.sleep(0.4)
            check("hidden again", states[-1][1]["card"] is None)

            for words, want in (("What does the button in the Zebra bench window say?", "orange"), ("Make me a small chart comparing the heights of Everest, K2 and Denali", ""),
                                ("The zebra thing is in my way, get it over to the side somewhere", "done")):
                t, n = time.monotonic(), len(states)
                how, _ = say(words)
                seen = None
                while time.monotonic() - t < 45 and seen is None:
                    time.sleep(0.05)
                    for at, x in states[n:]:
                        b = x.get("bubble") or {}
                        if b.get("tone") in ("ok", "warn"):
                            seen = (at - t, b["text"], x.get("card"))
                            break
                ok = bool(seen) and (want in seen[1].lower() if want else bool(seen[2] or states[-1][1]["card"]))
                check(f"the AI: {words}", ok, f"{how}, {seen[0]:.1f} s, {seen[1]!r}" if seen else "no answer")
            m = winman.monitors()
            check("and it moved the window", any(abs(uia.window_rect(hwnd)[0] - x.work[0]) < 12 for x in m), str(uia.window_rect(hwnd)))
            check("what was sent was in order", not mind.wrong, str(mind.wrong[:2]))
            names = family(proc[2])
            check("no other AI's program was started", "electron.exe" in names and not [x for x in names if "claude" in x or "codex" in x or x == "node.exe"], str(sorted(set(names))))
            st = get("/status")
            check("still healthy", st["ok"] and st["brain"] == "idle", str(st))
            log = (home / "logs" / "baton.log").read_text("utf-8")
            bad = [x for x in log.splitlines() if " ERROR " in x or " WARNING " in x or "Traceback" in x]
            check("nothing went wrong in the log", not bad, str(bad[:4]))
            if "-v" in sys.argv or bad:
                print(log[-6000:])
        finally:
            end()
            win32process.TerminateProcess(bench[0], 0)
            time.sleep(1.0)
            left = family(proc[2])
            check("nothing left running", not left, str(left[:2]))


if __name__ == "__main__":
    th = threading.Thread(target=work)
    th.start()
    th.join(240)
    print("all good" if not shared.failed else f"{shared.failed} problem(s)")
    sys.stdout.flush()
    os._exit(bool(shared.failed))
