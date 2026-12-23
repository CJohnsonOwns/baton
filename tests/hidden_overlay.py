r"""The real overlay (Electron) and the real server, on a desktop nobody can see.

    .venv\Scripts\python.exe -m tests.hidden_overlay

Puts a card, timers and a checklist on the stage, reads back what the page drew, and presses the
card's X and a ringing timer the way a click would.
"""
import asyncio
import json
import os
import sys
import threading
import time
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.hidden_desktop import N, NAME, check, u
from tests.sim import Desktop
from batond import server

ROOT = Path(__file__).resolve().parent.parent
PORT, DEBUG = 8397 + 10 * N, 8396 + 10 * N              # upwards: a running Baton is on 8377


async def talk(url, *scripts):
    import websockets
    out = []
    async with websockets.connect(url, max_size=None) as ws:
        for i, js in enumerate(scripts, 1):
            await ws.send(json.dumps({"id": i, "method": "Runtime.evaluate", "params": {"expression": js, "returnByValue": True, "awaitPromise": True}}))
            while True:
                m = json.loads(await ws.recv())
                if m.get("id") == i:
                    r = m["result"]
                    out.append(r["exceptionDetails"]["exception"]["description"] if "exceptionDetails" in r else r["result"].get("value"))
                    break
    return out if len(out) > 1 else out[0]


def ask_all(pages, js):
    """The same question to every page at the same time."""
    async def go():
        return await asyncio.gather(*(talk(p["webSocketDebuggerUrl"], js) for p in pages))
    return asyncio.run(go())


def main():
    import uvicorn
    import win32con
    import win32process
    u.CreateDesktopW(NAME, None, None, 0, 0x10000000, None)
    with Desktop() as d, TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        serve = uvicorn.Server(uvicorn.Config(server.mcp.streamable_http_app(), host="127.0.0.1", port=PORT, log_level="error"))
        up = threading.Thread(target=serve.run, daemon=True)
        up.start()
        while not serve.started:
            if not up.is_alive():
                sys.exit(f"port {PORT} is taken")
            time.sleep(0.05)
        exe = ROOT / "overlay" / "node_modules" / "electron" / "dist" / "electron.exe"
        s = win32process.STARTUPINFO()
        s.lpDesktop = NAME
        env = {k: v for k, v in os.environ.items() if k != "ELECTRON_RUN_AS_NODE"} | {"BATON_URL": f"http://127.0.0.1:{PORT}"}
        cmd = f'"{exe}" "{ROOT / "overlay"}" --user-data-dir="{tmp}" --remote-debugging-port={DEBUG}'
        proc = win32process.CreateProcess(None, cmd, None, None, False, win32con.CREATE_NO_WINDOW, env, str(ROOT), s)[0]
        try:
            pages = []
            for _ in range(80):
                time.sleep(0.25)
                try:
                    pages = [p for p in json.load(urllib.request.urlopen(f"http://127.0.0.1:{DEBUG}/json", timeout=2)) if p["type"] == "page"]
                    if pages and d.stage.watchers:
                        break
                except OSError:
                    pass
            check("overlay up and connected", bool(pages) and d.stage.watchers > 0, f"{len(pages)} window(s)")
            time.sleep(1.0)
            ask = lambda *js: [asyncio.run(talk(p["webSocketDebuggerUrl"], *js)) for p in pages]

            d.kit.cards.show("Cloud types", [{"bars": [["Cirrus", 6], ["Stratus", 4]]}, {"table": {"head": ["Cloud"], "rows": [["Cumulus"]]}}])
            time.sleep(0.5)
            shown = ask("document.getElementById('sheet').hidden ? '' : document.getElementById('sheet').innerText")
            check("the card is on one screen only", sum(bool(x) for x in shown) == 1 and "Cirrus" in "".join(shown), str([len(x) for x in shown]))
            i = next((k for k, x in enumerate(shown) if x), 0)
            spots = asyncio.run(talk(pages[i]["webSocketDebuggerUrl"], "JSON.stringify(document.getElementById('s-close').getBoundingClientRect())"))
            check("its X has a place", json.loads(spots)["width"] > 10, spots[:80])
            asyncio.run(talk(pages[i]["webSocketDebuggerUrl"], "document.getElementById('s-close').click()"))
            time.sleep(0.5)
            check("pressing the X puts it away", d.stage.state["card"] is None)
            check("and it has gone", not any(ask("document.getElementById('sheet').hidden ? '' : 'still there'")))

            d.stage.set(errand={"id": "e1", "who": "Codex", "goal": "Book a table"}, line=["Claude Code"])
            time.sleep(0.4)
            chips = ask("[...document.querySelectorAll('.chip')].map(c => c.innerText.trim()).join('|')")
            check("whose errand it is, and who is waiting", all(c == "Errand for Codex|Claude Code is waiting" for c in chips), str(chips))
            d.stage.set(errand=None, line=[])

            d.kit.timers.add(300, "tea")
            time.sleep(0.4)
            chips = ask("[...document.querySelectorAll('.chip')].map(c => c.innerText.replace(/\\s+/g, ' ')).join('|')")
            check("timer counts down on every screen", all("tea" in c and ("4:5" in c or "5:00" in c) for c in chips), str(chips))
            d.kit.timers.items[0]["ends"] = time.time()
            d.kit.timers._changed()
            time.sleep(0.8)
            check("it rings", d.kit.timers.ringing and all(m == "ring" for m in ask("document.getElementById('dock').dataset.mode")))
            asyncio.run(talk(pages[0]["webSocketDebuggerUrl"], "document.querySelector('.chip.ringing').click()"))
            time.sleep(0.5)
            check("clicking it stops it", not d.kit.timers.items and d.stage.state["bubble"] is None)

            d.kit.teach._show.__self__.rec = type("R", (), {"steps": [{"do": "click", "say": f"Step {n}"} for n in range(1, 13)]})()
            d.kit.teach._show()
            time.sleep(0.4)
            rows = [r for r in ask("[...document.querySelectorAll('#q-steps li')].map(l => l.innerText.trim()).join('|')") if r]
            check("a long watch-me list shows its newest steps", bool(rows) and rows[0].endswith("Step 12") and rows[0].startswith("Step 4"), str(rows))
            d.stage.set(card=None, queue={"gen": 901, "goal": "Fill it in", "status": "running", "note": "", "who": "", "steps": [
                {"n": n, "say": f"Field {n}", "status": "active" if n == 1 else "pending", "detail": "", "commit": False} for n in range(1, 8)]})
            time.sleep(0.6)
            where = "(() => { const r = document.getElementById('rail').getBoundingClientRect(); return JSON.stringify(r.height ? [r.x, r.y, r.width, r.height, innerWidth, innerHeight, ...state.viewBox] : null); })()"
            has = next(i for i, r in enumerate(ask(where)) if r != "null")
            rail = lambda: json.loads(asyncio.run(talk(pages[has]["webSocketDebuggerUrl"], where)))

            def work_at(x, y, w, h):                             # in the page's own units; the stage speaks in screen pixels
                r = rail()
                f = r[8] / r[4]
                d.stage.mark("t0", [round(r[6] + x * f), round(r[7] + y * f), round(r[6] + (x + w) * f), round(r[7] + (y + h) * f)])
                time.sleep(0.7)
                n = rail()
                return n, n[0] < x + w and x < n[0] + n[2] and n[1] < y + h and y < n[1] + n[3]
            x, y, w, h, W, H = rail()[:6]
            first, _ = work_at(W / 2, H / 2, 60, 20)
            check("the checklist stays put when it is not in the way", first[:2] == [x, y], str(first[:4]))
            second, under = work_at(x + 40, y + 60, 120, 30)
            check("and steps aside when the work is underneath it", not under and second[0] < W / 2, str(second[:4]))
            third, under = work_at(30, 60, 120, 30)
            check("again, and not back to where it was in the way before", not under and third[1] > y + 100, str(third[:4]))
            fourth, _ = work_at(0, 0, W, H)
            check("something as big as the screen doesn't chase it around", fourth[:2] == third[:2], str(fourth[:4]))
            d.stage.unmark()
            d.stage.set(queue=None)
            time.sleep(0.3)
            d.stage.set(queue={"gen": 902, "goal": "Another job", "status": "running", "note": "", "who": "", "steps": []})
            time.sleep(0.5)
            check("the next job starts at the top right", rail()[:2] == [x, y], str(rail()[:4]))
            d.stage.set(queue=None)
            d.stage.set(queue=None, mic=True, look="ribbon")
            time.sleep(0.5)
            sentence = json.loads((ROOT / "overlay" / "demo-voice.js").read_text("utf-8").split("DEMO_VOICE =", 1)[1].rstrip(" ;\n"))
            watch = """new Promise((done) => { let n = 0, lit = 0, top = 0, worst = 0, was = performance.now(), tall = 0; const t0 = was;
              const look = (now) => { n += 1; worst = Math.max(worst, now - was); was = now; top = Math.max(top, Voice.level); lit += Voice.awake ? 1 : 0;
                tall = Math.max(tall, document.querySelector('#orb i').offsetHeight);
                if (now - t0 < 2500) requestAnimationFrame(look); else done(JSON.stringify({ frames: n, lit, top, worst: Math.round(worst), tall, look: Voice.look })); };
              requestAnimationFrame(look); })"""

            def speak():
                time.sleep(0.3)
                for row in sentence[:110]:
                    d.stage.voice(row)
                    time.sleep(0.02)
            for look in ("eclipse", "ribbon", "ripples"):
                d.stage.set(look=look)
                time.sleep(2.8)                                   # it shows itself off first
                threading.Thread(target=speak, daemon=True).start()
                seen = [json.loads(s) for s in ask_all(pages, watch)]
                on = [s for s in seen if s["top"] > 0.3]
                check(f"{look}: the icon moves with the voice, on one screen", len(on) == 1 and on[0]["tall"] > 12 and on[0]["look"] == look, str(seen))
                time.sleep(2.5)
                still = ask("Voice.awake || document.getElementById('dock').classList.contains('voiced')")
                check("and is still when the voice is", not any(still), str(still))
            # Thinking, with the microphone open: that used to hide it.
            d.stage.set(thinking="Baton")
            time.sleep(0.5)
            state = "JSON.stringify({ dots: document.querySelector('#orb i').offsetWidth === 5, spark: Voice.mind > 0.9, says: document.getElementById('p-text').textContent, wide: document.getElementById('p-wrap').offsetWidth > 20 })"
            seen = [json.loads(s) for s in ask(state)]
            check("thinking: a spark around the icon, on one screen, and nothing written yet", sum(s["spark"] for s in seen) == 1 and all(s["dots"] for s in seen) and not any(s["wide"] for s in seen), str(seen))
            time.sleep(0.9)
            seen = [json.loads(s) for s in ask(state)]
            check("after a moment it says so", all(s["wide"] and s["says"] == "Thinking" for s in seen), str(seen))
            cost = """new Promise((done) => { let n = 0, worst = 0, was = performance.now(); const t0 = was;
              const look = (now) => { n += 1; worst = Math.max(worst, now - was); was = now; if (now - t0 < 1000) requestAnimationFrame(look); else done(JSON.stringify({ frames: n, worst: Math.round(worst) })); };
              requestAnimationFrame(look); })"""
            busy = [json.loads(s) for s in ask_all(pages, cost)]
            check("without a hitch", max(b["worst"] for b in busy) < 80, str(busy))
            d.stage.set(thinking="Opus 5.6")
            threading.Thread(target=speak, daemon=True).start()
            time.sleep(1.2)
            check("the voice goes before it", any(ask("Voice.level > 0.05 && Voice.mind < 0.1")) and all("Opus 5.6 is thinking" == s for s in ask("document.getElementById('p-text').textContent")))
            time.sleep(2.2)
            d.stage.set(thinking="")
            time.sleep(1.0)
            still = ask("Voice.awake || document.getElementById('dock').classList.contains('thinks') || document.getElementById('p-wrap').offsetWidth > 20")
            check("and nothing moves when the thinking is over", not any(still), str(still))
            d.stage.set(mic=False)
            d.stage.set(mode="dictating")
            time.sleep(0.4)
            check("dictating is visible", all("Dictating" in t for t in ask("document.getElementById('p-text').textContent")))
            d.stage.set(mode="", floor=int((time.time() + 1.0) * 1000))
            time.sleep(0.4)
            on = ask("document.getElementById('dock').classList.contains('open')")
            time.sleep(1.2)
            off = ask("document.getElementById('dock').classList.contains('open')")
            check("the open floor shows, then closes by itself", all(on) and not any(off))
        finally:
            win32process.TerminateProcess(proc, 0)
            serve.should_exit = True
            time.sleep(0.5)


if __name__ == "__main__":
    import tests.hidden_desktop as h
    main()
    print("all good" if not h.failed else f"{h.failed} problem(s)")
    sys.stdout.flush()
    os._exit(bool(h.failed))
