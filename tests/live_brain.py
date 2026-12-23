"""A real AI driving the make-believe desktop in sim.py: the one this copy is connected with (.\\connect.ps1).

    .venv\\Scripts\\python.exe -m tests.live_brain [scene ...]

Costs a little at that provider. Nothing on this PC is clicked, typed or opened, and a running
Baton is left alone. Prints what each request led to and how long it took.
"""
import logging
import sys
import threading
import time

from tests.sim import Desktop, Win
from batond import connect, server
from batond.brain import Brain
from batond.engine import Engine

PORT = 8398


class Live:
    def __init__(self, windows=None, data=None):
        self.d = Desktop(windows=windows, brain=None, data=data)

    def __enter__(self):
        import uvicorn
        self.d.__enter__()
        self.serve = uvicorn.Server(uvicorn.Config(server.app(), host="127.0.0.1", port=PORT, log_level="error"))
        threading.Thread(target=self.serve.run, daemon=True).start()
        while not self.serve.started:
            time.sleep(0.05)
        self.wait = 60
        link = connect.Book().link()
        if link is None:
            sys.exit("Nothing is connected: .\\connect.ps1")
        self.brain = Brain({"port": PORT, "brain": {"idle_seconds": 60}}, server.stage, Engine(link))
        self.brain.kit = self.d.kit
        server.brain = self.d.kit.brain = self.d.brain = self.brain
        self.d.ex.on_receipt, self.d.ex.on_step = self.brain.on_receipt, self.brain.on_step
        from batond.__main__ import open_rooms
        open_rooms(self.d.kit, {"brain": {}, "timer_sound": False}, self.brain, self.d.ex, self.d.docs.parent)
        self.answers = []
        orig = self.d.stage.bubble

        def bubble(text, tone="act", ttl=None):
            if text and tone in ("ok", "warn"):
                self.answers.append((tone, text))
            orig(text, tone, ttl)
        self.d.stage.bubble = bubble
        return self

    def __exit__(self, *a):
        self.d.kit.desk.close()
        self.brain.close()
        self.d.__exit__(*a)
        self.serve.should_exit = True
        time.sleep(0.4)

    def finish(self, timeout=0):
        end = time.monotonic() + (timeout or self.wait)
        time.sleep(0.15)
        while time.monotonic() < end and self.brain.state != "idle":
            time.sleep(0.02)
        self.d.idle()

    def say(self, words):
        n, m, t = len(self.d.log), len(self.answers), time.monotonic()
        self.brain.times.clear()
        how = self.d.say(words, wait=False)
        self.finish()
        first = f"first step {self.brain.times[0]:.1f} s, " if self.brain.times else ""
        print(f"\n> {words}\n  {how}, {first}all done {time.monotonic() - t:.1f} s")
        print("  did:", self.d.log[n:][:12])
        print("  said:", [a for a in self.answers[m:]][-2:])


def shop():
    return [Win("Products | Paper Boat Shop - Google Chrome", "chrome.exe", [("link", "Dashboard"), ("link", "Products"), ("link", "Orders"),
                                                                             ("link", "Stock"), ("link", "Settings"), ("button", "Add product"),
                                                                             ("text", "Paper boats"), ("text", "Paper planes")], "https://shop.example.com/products"),
            Win("notes - Notepad", "notepad.exe", [("document", "Text editor", "")])]


def scene_talk():
    with Live() as s:
        s.brain.warm()
        time.sleep(1.0)
        s.say("What's the capital of Australia?")
        s.say("Can you open up a picture of the different cloud types, like cirrus and stratus, that sort of thing?")
        s.say("I only want to know how high each of them sits. Put a little chart on the screen for that.")
        print("  card:", s.d.stage.state["card"])
        s.say("Hide that")
        s.say("Can you bring back that chart with the clouds?")
        print("  card up:", bool(s.d.stage.state["card"]))
        s.say("Open Notepad and write a two line poem about snow")
        s.say("Which windows do I have open?")


def scene_page():
    with Live(shop()) as s:
        s.brain.warm()
        time.sleep(1.0)
        s.say("Take me to where the stock is")
        s.say("Move the browser to the left half and put my notes next to it")
        s.brain.close()
        time.sleep(0.3)
        s.say("Open the shop page again, the same one as before")


def scene_stop():
    with Live(shop()) as s:
        s.brain.warm()
        time.sleep(1.0)
        for wait in (0.3, 0.9, 1.6):
            n = len(s.d.log)
            t = time.monotonic()
            s.d.say("Go through the orders, then the stock, then the settings, and tell me what is on each page", wait=False)
            time.sleep(wait)
            s.d.say("Stop", wait=False)
            s.finish()
            print(f"\n> stopped after {wait} s: quiet again {time.monotonic() - t - wait:.2f} s later; did {s.d.log[n:]}; brain {s.brain.state}")
        n = len(s.answers)
        s.d.say("Go through the orders, then the stock, then the settings, and tell me what is on each page", wait=False)
        time.sleep(1.0)
        t = time.monotonic()
        s.d.say("Never mind that. What's seventeen times twenty three?", wait=False)
        s.finish()
        print(f"\n> changed my mind: {time.monotonic() - t:.1f} s, said {s.answers[n:]}")


def scene_draft():
    """The same request, spoken hands-free: with a draft started at the pause, and without."""
    with Live(shop()) as s:
        s.brain.warm()
        time.sleep(1.0)
        s.d.kit.memory.learn = lambda *a, **k: None         # or the second time round needs no thinking at all
        asks = ["Take me to where the stock is", "Show me the place with the orders", "Get me to the page with all the settings"]
        for i, words in enumerate(asks * 2):
            s.brain.times.clear()
            s.d.windows = shop()
            drafted = i % 2 == 0
            n = len(s.d.log)
            if drafted:
                s.d.interp.judge(words)
                s.d.interp.draft(words)
                time.sleep(0.45)                # the rest of the quiet that ends the request
                assert not s.d.log[n:], "acted on a draft!"
            t = time.monotonic()
            s.d.say(words, wait=False)
            while not s.d.log[n:] and time.monotonic() - t < 20:
                time.sleep(0.005)
            print(f"  {'draft' if drafted else 'plain'}: hands moved {time.monotonic() - t:.2f} s after the end of the request; {s.d.log[n:]}")
            s.finish()
        # and one that is torn up because they carried on talking
        n = len(s.d.log)
        s.d.windows = shop()
        s.d.interp.judge("Take me to the stock")
        s.d.interp.draft("Take me to the stock")
        time.sleep(0.5)
        s.brain.drop_draft()
        t = time.monotonic()
        s.d.say("Take me to the stock settings, actually no, just the orders", wait=False)
        s.finish()
        print(f"  torn up and asked again: {time.monotonic() - t:.1f} s, did {s.d.log[n:]}, said {s.answers[-1:]}")


def scene_see():
    """A window with nothing to say for itself (a game): the AI has to look at the picture, and click in it."""
    from unittest.mock import patch
    from PIL import Image, ImageDraw
    from batond import eyes
    im = Image.new("RGB", (1200, 800), "#203040")
    g = ImageDraw.Draw(im)
    g.ellipse((800, 500, 1000, 700), fill="#e02020")
    g.rectangle((150, 120, 350, 320), fill="#20c040")
    with Live([Win("Shape Game", "shapes.exe", [])]) as s, patch.object(eyes, "capture", lambda h: (im, 100, 100)):
        s.brain.warm()
        time.sleep(1.0)
        s.say("What shapes can you see in this game, and what colour are they?")
        s.say("Click the red one")
        x, y = s.d.cursor
        print(f"  clicked at {x},{y}: {'on the red circle' if 900 <= x <= 1100 and 600 <= y <= 800 else 'MISSED'}")


def scene_phone():
    """Asked for by name after a poor job, passed on by itself, a follow-up, hanging up, and a model that can't be had."""
    from unittest.mock import patch
    from PIL import Image, ImageDraw
    from batond import eyes
    im = Image.new("RGB", (1200, 800), "white")
    pen = ImageDraw.Draw(im)
    pen.rectangle((0, 0, 1200, 90), fill="#e8e8e8")

    def paint():
        return [Win("Untitled - Paint", "mspaint.exe", [("button", "Pencil"), ("button", "Brushes"), ("button", "Black"), ("slider", "Size", "3")])]
    with Live(paint()) as s, patch.object(eyes, "capture", lambda h: (im.copy(), 100, 100)):
        drawn = s.d.stroke

        def stroke(points, abort, pace=0):          # what is drawn turns up in the pictures it takes
            p = [(x - 100, y - 100) for x, y in points]
            pen.line(p, fill="black", width=3) if len(p) > 1 else pen.ellipse((p[0][0] - 1, p[0][1] - 1, p[0][0] + 1, p[0][1] + 1), fill="black")
            return drawn(points, abort, pace)
        from batond import hands
        hands.stroke = stroke
        s.wait = 400
        s.brain.warm()
        time.sleep(1.0)
        s.say("Open Notepad and write hello")
        print("  on the line:", s.brain.line.nice)
        s.d.windows = paint()
        s.say("Draw me a lighthouse on a cliff in black and white, as good as you can make it. Use small dots, or lines, "
              "or whatever works best")
        print("  on the line:", s.brain.line.nice, "| strokes:", sum(1 for e in s.d.log if e[0] == "stroke"))
        out = s.brain.home.parent / "phone-scene.png"
        im.save(out)
        print("  picture:", out)
        s.say("Hang up")
        print("  on the line:", s.brain.line.nice)


def scene_carry():
    """Stopped half way, Baton restarted, "carry on": by the same model, then by a bigger one that has never seen it."""
    from pathlib import Path
    from tempfile import TemporaryDirectory
    ask = ("Set up the shop pages: open Orders first, then Stock, then Settings, then Products, one at a time in separate steps, "
           "and at the end write a one line summary of what you opened in Notepad")
    with TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        for again in ("Carry on", "Get Sonnet to finish that"):
            for f in Path(tmp).glob("*"):
                f.unlink()
            with Live(shop(), Path(tmp)) as s:
                s.brain.warm()
                time.sleep(1.0)
                click = s.d.click

                def clicked(button="left", count=1):
                    click(button, count)
                    if sum(e[0] == "click" for e in s.d.log) == 2:
                        s.d.interp.handle("Stop", "", None)
                from batond import hands
                hands.click = clicked
                s.say(ask)
                here = s.d.windows
            print("  the record:", (Path(tmp) / "jobs.json").read_text("utf-8")[:900])
            with Live(here, Path(tmp)) as s:            # restarted
                s.wait = 150
                s.brain.warm()
                time.sleep(1.0)
                s.say(again)
                print("  on the line:", s.brain.line.nice, "| state:", [j["state"] for j in s.d.kit.work.items])
                print("  notepad says:", s.d.landed)


def scene_busy():
    """Things said in the middle of a job: a file job, a web job, a question, a separate job, a correction. Everything finishes."""
    with Live(shop()) as s:
        d, back = s.d, s.d.kit.back
        (d.docs / "trip.txt").write_text("Packing: tent, stove\nBudget: 400 dollars\n")
        s.brain.warm()
        time.sleep(1.0)
        ask = ("Open Orders, wait three seconds, open Stock, wait three seconds, open Settings, wait three seconds, then open Products")
        d.say(ask, wait=False)
        t0 = time.monotonic()
        while not d.ex.busy() and time.monotonic() - t0 < 20:
            time.sleep(0.02)

        def speak(words):
            d.ex.hush(True)
            d.kit.desk.warm()
            time.sleep(1.2)                         # as long as it takes to say it
            t, n = time.monotonic(), len(s.answers)
            d.interp.handle(words, "", None)
            d.ex.hush(False)
            while d.ex.paused == "listening" and time.monotonic() - t < 15:
                time.sleep(0.02)
            print(f"  + {time.monotonic() - t0:.1f} s, said {words!r}: hands free again after {time.monotonic() - t:.1f} s; {s.answers[n:]} background: {[j.title for j in back.working()]} next: {[x['name'] for x in d.stage.state['next']]}")
        speak("Read my trip file and make a new file next to it with a shopping list for what's still missing for camping")
        speak("What's the capital of Australia?")
        speak("Find out which year the first paper mill in Europe opened")
        speak("How far are you?")
        speak("Open Notepad and write hello there")
        s.finish(90)
        while (back.working() or s.brain.state != "idle") and time.monotonic() - t0 < 200:
            time.sleep(0.2)
        d.idle()
        print(f"  all finished after {time.monotonic() - t0:.1f} s; did {d.log}")
        for j in back.items:
            print(f"  background {j.kind}: {j.state} in {j.ended - j.started:.0f} s: {j.answer!r}")
        print("  files:", {p.name: p.read_text('utf-8', 'replace')[:160] for p in d.docs.rglob("*") if p.is_file()})
        print("  jobs:", [(j["words"][:40], j["state"]) for j in d.kit.work.items])


def scene_names():
    """Quick: each model by name, a follow-up, a job left undone, and one that doesn't exist. For a connection with Anthropic."""
    with Live(shop()) as s:
        s.wait = 120
        s.brain.warm()
        time.sleep(1.0)
        for words in ("Which windows do I have open?", "Get Sonnet on the phone", "Which model are you?", "Ask Opus what seventeen times twenty three is",
                      "Use Fable to take me to the stock", "Hang up", "Which model are you?"):
            s.say(words)
            print("  on the line:", s.brain.line.nice)
        s.brain.book.crew["opus"] = "claude-opus-9-9 high"
        s.say("Get Opus to open the orders")
        print("  on the line:", s.brain.line.nice)


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    if "-v" in sys.argv:
        logging.getLogger("baton").setLevel(logging.INFO)
    for name in [a for a in sys.argv[1:] if not a.startswith("-")] or ["talk", "page", "stop", "draft", "see"]:
        print(f"\n===== {name}")
        globals()[f"scene_{name}"]()
