r"""Real Windows windows, on a desktop nobody can see.

    .venv\Scripts\python.exe -m tests.hidden_desktop

Windows can hold more than one desktop. This makes a second one, opens throwaway windows there and
lets Baton's window code push them around. Your screen, mouse, keyboard and focus are not involved.
"""
import ctypes
import os
import sys
import threading
import time
import traceback
from ctypes import wintypes
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
u = ctypes.WinDLL("user32", use_last_error=True)
u.CreateDesktopW.restype = wintypes.HANDLE
u.CreateDesktopW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
u.SetThreadDesktop.argtypes = [wintypes.HANDLE]
N = int(os.environ.get("BATON_TEST_N", "0"))         # several of these checks at the same time: give each its own number
NAME = f"BatonTest{N or ''}"
FORM = ("Add-Type -AssemblyName System.Windows.Forms; $f = New-Object Windows.Forms.Form; $f.Text = '{t}'; $f.StartPosition='Manual'; "
        "$f.Location='{x},140'; $f.Size='620,420'; $b = New-Object Windows.Forms.Button; $b.Text='Bright orange button'; $b.Width=300; "
        "$b.Height=60; $f.Controls.Add($b); [void]$f.ShowDialog()")
PAGE = ("Add-Type -AssemblyName System.Windows.Forms; $f = New-Object Windows.Forms.Form; $f.Text = '{t}'; $f.StartPosition='Manual'; "
        "$f.Location='{x},140'; $f.Size='620,420'; $b = New-Object Windows.Forms.{kind}; $b.Multiline=$true; $b.Dock='Fill'; $b.AccessibleName='Story'; "
        "$b.MaxLength=0; $b.Text = ((1..700 | ForEach-Object {{ 'Line ' + $_ + ': the weather was fair and nothing of note happened.' }}) -join [char]10) + [char]10 "
        "+ 'Then the lighthouse keeper went home. The end.'; $f.Controls.Add($b); [void]$f.ShowDialog()")
failed = 0


def check(what, ok, more=""):
    global failed
    failed += not ok
    print(("ok    " if ok else "FAIL  ") + what + (f"   {more}" if more or not ok else ""))


def near(a, b, slack=3):
    return all(abs(x - y) <= slack for x, y in zip(a, b))


def work():
    import win32con
    import win32process
    from batond import eyes, uia, winman
    u.SetThreadDesktop(u.CreateDesktopW(NAME, None, None, 0, 0x10000000, None))
    procs = []

    def window(title, x, form=FORM, **more):
        s = win32process.STARTUPINFO()
        s.lpDesktop = NAME
        cmd = f'pwsh -NoProfile -Command "{form.format(t=title, x=x, **more)}"'
        had = {h for h, _, _ in uia.top_windows()}
        procs.append(win32process.CreateProcess(None, cmd, None, None, False, win32con.CREATE_NO_WINDOW, None, None, s)[0])
        for _ in range(80):
            time.sleep(0.15)
            hit = next((h for h, t, _ in uia.top_windows() if t == title and h not in had), None)
            if hit:
                time.sleep(0.2)
                return hit
        raise RuntimeError(f"{title} never appeared")

    def seen(h):                # what you'd see, without the invisible border
        r, (l, t, a, b) = uia.window_rect(h), winman._frame(h)
        return r[0] + l, r[1] + t, r[2] - a, r[3] - b
    try:
        one, two = window("Bench one", 140), window("Bench two", 260)
        mons = winman.monitors()
        print(f"{len(mons)} display(s): {[m.rect for m in mons]}")
        start = uia.window_rect(one)

        def area(m, a):
            w, h = m.work[2] - m.work[0], m.work[3] - m.work[1]
            return m.work[0] + w * a[0], m.work[1] + h * a[1], m.work[0] + w * a[2], m.work[1] + h * a[3]

        t = time.perf_counter()
        said = winman.arrange([one], place=winman.parse_place("left half"))
        ms = (time.perf_counter() - t) * 1000
        time.sleep(0.15)
        check("left half", near(seen(one), area(mons[winman.monitor_of(start, mons)], (0, 0, .5, 1))), f"{ms:.0f} ms, {said}")
        winman.put_back()
        time.sleep(0.1)
        check("put it back", near(uia.window_rect(one), start), str(uia.window_rect(one)))
        if len(mons) > 1:
            for words, i in (("right monitor", len(mons) - 1), ("left monitor", 0), ("other screen", 1), ("monitor one", 0)):
                winman.arrange([one], place=winman.parse_place(words))
                time.sleep(0.15)
                check(words, winman.monitor_of(uia.window_rect(one)) == i, str(uia.window_rect(one)))
                size = uia.window_rect(one)
            check("kept its size across displays", abs((size[2] - size[0]) - (start[2] - start[0])) <= 4, str(size))
            winman.arrange([one], place=winman.parse_place("top right of my right monitor"))
            time.sleep(0.15)
            check("top right of the right monitor", near(seen(one), area(mons[-1], (.5, 0, 1, .5))), str(seen(one)))
            winman.arrange([one], "maximized")
            winman.arrange([one], place=winman.parse_place("left monitor"))
            time.sleep(0.15)
            check("maximised stays maximised on the other display", bool(u.IsZoomed(one)) and winman.monitor_of(uia.window_rect(one)) == 0)
            winman.put_back()
            time.sleep(0.1)
            check("and goes back maximised", bool(u.IsZoomed(one)) and winman.monitor_of(uia.window_rect(one)) == len(mons) - 1, str(uia.window_rect(one)))
        winman.arrange([one], "minimized")
        check("minimised", bool(u.IsIconic(one)))
        winman.arrange([one], place={"area": "right half"})
        time.sleep(0.15)
        check("a minimised window can be placed", not u.IsIconic(one) and not u.IsZoomed(one), str(seen(one)))

        with TemporaryDirectory() as d:
            lay = winman.Layouts(Path(d) / "layouts.json")
            winman.arrange([one], place={"area": "left half"})
            winman.arrange([two], place={"area": "right half"})
            time.sleep(0.15)
            want = uia.window_rect(one), uia.window_rect(two)
            check("layout saved", lay.save("work") >= 2)
            winman.arrange([one], "maximized")
            winman.arrange([two], "minimized")
            moved, missing = winman.Layouts(Path(d) / "layouts.json").restore("work")
            time.sleep(0.2)
            check("layout restored", near(uia.window_rect(one), want[0]) and near(uia.window_rect(two), want[1]), f"{moved} moved, missing {missing}")
            winman.put_back()
            time.sleep(0.15)
            check("layout undone", bool(u.IsZoomed(one)) and bool(u.IsIconic(two)))
            winman.arrange([one, two], "restored")
        time.sleep(0.3)
        im = eyes._window_pixels(one)
        words = [" ".join(w for w, _ in line) for line in eyes.read(im)] if im is not None else []
        check("a picture of a window that is not on screen", any("orange" in w.lower() for w in words), str(words[:3]))
        winman.close([one, two])
        for _ in range(40):
            time.sleep(0.05)
            if not winman.still_open([one, two]):
                break
        check("closed when asked", not winman.still_open([one, two]))

        # Long texts, and two windows with one name.
        from batond.executor import Executor
        from batond.stage import Stage
        ex, end = Executor(Stage()), "Then the lighthouse keeper went home"
        a, b = window("Untitled - Bench", 140, PAGE, kind="TextBox"), window("Untitled - Bench", 260, PAGE, kind="RichTextBox")
        for h, kind in ((a, "plain"), (b, "rich")):
            snap = uia.snapshot(h)
            el = next((e for e in snap.els if e.role in ("textbox", "document")), None)
            t = time.perf_counter()
            text = uia.full_text(el) if el else ""
            check(f"all of a long {kind} text", len(text or "") > 30000 and end in text, f"{len(text or '')} characters in {(time.perf_counter() - t) * 1000:.0f} ms, value {len(el.value or '') if el else 0}")
            check(f"a text check near the end of it ({kind})", ex.check({"text": end}, snap)[0])
            check(f"and one that is not there ({kind})", not ex.check({"text": "the dragon ate him"}, snap)[0])
            if el is not None and uia.set_value(el, "short again"):
                check(f"put back without typing ({kind})", (uia.full_text(el) or "").strip() == "short again")
            else:
                print(f"      ({kind}: takes no text directly, so undo uses ctrl+z there)")
        check("two windows, one name: the number tells them apart", [w[0] for w in winman.matching(f"#{b}")] == [b] and len(winman.matching("Untitled - Bench")) == 2)
        winman.close([a, b])
    except Exception:
        traceback.print_exc()
        check("ran to the end", False)
    finally:
        for p in procs:
            try:
                win32process.TerminateProcess(p, 0)
            except Exception:
                pass


if __name__ == "__main__":
    th = threading.Thread(target=work)
    th.start()
    th.join(120)
    print("all good" if not failed and not th.is_alive() else f"{failed} problem(s)")
    sys.exit(bool(failed) or th.is_alive())
