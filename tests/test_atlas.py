"""What can be opened by name, and which names and shortcuts Baton keeps from the apps it sees. On a made-up list of apps
(sim.START_APPS): nothing here reads this PC's own.

    .venv\\Scripts\\python.exe -m unittest tests.test_atlas
"""
import threading
import unittest
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from tests import sim
from batond import atlas as A
from batond import hands
from batond.executor import build_steps

S = "ms-settings:"
OPENS = {
    # apps
    "Open Notepad.": "Notepad", "Can you open Notepad?": "Notepad", "Could you please open the calculator for me?": "Calculator", "Launch Chrome.": "Google Chrome",
    "Open up file explorer please.": "File Explorer", "Hey Baton, open Spotify.": "Spotify", "Start Steam.": "Steam", "Open VS Code.": "Visual Studio Code",
    "Open the terminal.": "Terminal", "Bring up Task Manager.": "Task Manager", "Open Paint.": "Paint", "Open Blender.": "Blender 4.4", "Open Word.": "Word",
    "Open Edge.": "Microsoft Edge", "Open the snipping tool.": "Snipping Tool", "Open Notepad++.": "Notepad++", "Open PowerShell.": "PowerShell 7 (x64)",
    "Open Settings.": "Settings", "Open the control panel.": "Control Panel", "Open the Discord app.": "Discord", "Open note pad.": "Notepad", "Open Discored.": "Discord",
    "Okay, open calculator, thanks.": "Calculator", "Please launch Firefox.": "Firefox", "Open Excel!": "Excel", "I want to open notepad.": "Notepad",
    "Open the camera.": "Camera", "Fire up Blender 4.4.": "Blender 4.4", "Open LibreOffice.": "LibreOffice 25.8",
    # pages of Windows' settings
    "Can you open the display settings?": S + "display", "Open bluetooth": S + "bluetooth", "Go to Wi-Fi settings.": S + "network-wifi",
    "Open the sound settings please.": S + "sound", "Open night light settings.": S + "nightlight", "Open default apps.": S + "defaultapps",
    "Open Windows Update.": S + "windowsupdate", "Open mouse settings.": S + "mousetouchpad", "Open personalisation settings.": S + "personalization",
    "Open colour settings.": S + "personalization-colors", "Open date and time settings.": S + "dateandtime", "Open camera privacy settings.": S + "privacy-webcam",
    "Open about this PC.": S + "about", "Show me the settings for display.": S + "display", "Open settings for bluetooth.": S + "bluetooth",
    "Open the apps settings.": S + "appsfeatures", "Open the volume mixer.": S + "apps-volume", "Open camera settings.": S + "camera", "Take me to the sound settings.": S + "sound",
    # folders
    "Open my downloads.": "shell:Downloads", "Go to my documents.": "shell:Personal", "Open the desktop folder.": "shell:Desktop", "Show me my pictures.": "shell:My Pictures",
    "Open my music folder.": "shell:My Music", "Open the recycle bin.": "shell:RecycleBinFolder", "Open this PC.": "shell:MyComputerFolder", "Open desktop.": "shell:Desktop",
}
LEFT_ALONE = [
    "Open Notepad and write a story.", "Open notepad then type hello world.", "Open Chrome and go to YouTube.", "Open a new tab.", "Open the file.", "Open Python.",
    "Open Harbour Planner.", "How do I open settings?", "What is Notepad?", "Is Spotify open?", "Why won't Chrome open?", "Don't open Notepad.",
    "Open notepad, no wait, open calculator.", "Open YouTube.", "Open my email from yesterday.", "Open the document I was working on.", "Open the last downloaded file.",
    "Open settings and turn on dark mode.", "Start a timer for five minutes.", "Run the tests.", "Show desktop.", "Go to the desktop.", "Open the Teams meeting.", "Open Teams.",
    "Open.", "Open it.", "Open this.", "Notepad.", "The weather is nice today.", "Tell me a joke.", "Open the pod bay doors.", "Open the Word document report.",
    "Launch the missiles.", "Open help.", "Open notepad in a new window.", "Can you open the display settings and make the text bigger?", "Open command.", "Switch to Notepad.",
    "Close Notepad.", "Open the start menu.", "Open music.", "Open Python 3.", "Open a file in Notepad.", "Open my latest screenshot.", "", None,
]


def record(name, role="menuitem", shortcut="", access=""):
    return {"key": A._norm(name), "name": name, "role": role, "shortcut": shortcut, "access": access, "help": ""}


class OpeningByName(unittest.TestCase):
    def test_what_opens(self):
        atlas = sim._atlas()
        for words, want in OPENS.items():
            got = atlas.lookup(words)
            self.assertIsNotNone(got, words)
            step = got["steps"][0]
            self.assertEqual(step.get("app") or step["text"], want, words)

    def test_what_is_left_to_the_model(self):
        """More than one thing, a question, or a name that isn't certain."""
        for words in LEFT_ALONE:
            self.assertIsNone(sim._atlas().lookup(words), words)

    def test_the_steps_can_be_played(self):
        steps = [{k: v for k, v in s.items() if k != "app"} for s in sim._atlas().lookup("Open Notepad")["steps"]]
        self.assertEqual(build_steps(steps)[0].do, "open")

    def test_no_name_leads_to_two_settings_pages(self):
        index, pages = sim._atlas()._index, defaultdict(set)
        for name, rows in index["exact"].items():
            for _, target, _ in rows:
                if index["targets"][target]["kind"] == "settings":
                    pages[name].add(index["targets"][target]["target"])
        self.assertEqual({n: p for n, p in pages.items() if len(p) > 1}, {})

    def test_from_several_threads(self):
        atlas, wrong = sim._atlas(), []

        def ask():
            for _ in range(60):
                if atlas.lookup("Open Notepad.") is None:
                    wrong.append("lost Notepad")
        rows = [threading.Thread(target=ask) for _ in range(4)]
        for t in rows:
            t.start()
        for _ in range(5):
            atlas._index = atlas._build_index()
        for t in rows:
            t.join()
        self.assertEqual(wrong, [])


class WhatIsKept(unittest.TestCase):
    def test_key_names(self):
        for said, want in {"Ctrl+S": "ctrl+s", "Control+Shift+a": "ctrl+shift+a", "Alt+ArrowLeft": "alt+left", "Alt + Up Arrow": "alt+up", "Ctrl++": "ctrl+plus",
                           "Ctrl+-": "ctrl+minus", "F5": "f5", "Win+D": "win+d", "Del": "delete", "Page Down": "pagedown", "Ctrl+.": "ctrl+.",
                           "Ctrl+K Ctrl+S": None, "Alt, F": None, "Ctrl": None, "": None, "Ctrl+A+B": None, "Hello world": None}.items():
            got = A.norm_combo(said)
            self.assertEqual(got, want, said)
            if got:
                hands.parse_combo(got)

    def test_nothing_personal(self):
        """The name of a button may be kept; an address, a file, a date, the user's name or a word from the title may not."""
        screen = A._Screen("Quarterly report.docx - Word", {"ada"})
        for raw, want in ((r"C:\Users\someone\file.txt", None), ("someone@example.com", None), ("Lighthouse no. 40417", None), ("Quarterly", None), ("Ada", None),
                          ("Meeting at 10:30", None), ("report.pdf", None), ("https://example.com", None), ("Save (Ctrl+S)", ("Save", "ctrl+s")), ("Bold", ("Bold", None)),
                          ('Up to "ue" (Alt + Up Arrow)', ("Up", "alt+up")), ('Refresh "Folder" (F5)', ("Refresh", "f5")), ("Save as…", ("Save as", None)),
                          ("Ad blocker\nHas access to this site", ("Ad blocker", None))):
            got = screen.name(raw)
            self.assertEqual(None if got[0] is None else got, want, raw)
        self.assertEqual(screen.help("Back to ue", "Back")[0], "")
        self.assertEqual(screen.help("Open a new tab (Ctrl+T)", "New tab"), ("Open a new tab (Ctrl+T)", "ctrl+t"))

    def test_shortcuts(self):
        with TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            a = A.Atlas(Path(tmp))
            rows = [record("Save as", shortcut="ctrl+shift+s"), record("Save", shortcut="ctrl+s"), record("Find", shortcut="ctrl+f"),
                    record("Close", "button", "alt+f4"), record("Word wrap", "checkbox"), record("Edit in Paint", "button", access="Alt, E, P")]
            a._merge("notepad.exe", {r["key"]: r for r in rows}, ctx=1, bucket=1)
            for app, said, want in (("notepad.exe", "save as", "ctrl+shift+s"), ("Notepad", "Save As…", "ctrl+shift+s"), ("notepad", "the save button", "ctrl+s"),
                                    ("notepad.exe", "sav as", "ctrl+shift+s"), ("notepad.exe", "open", None), ("chrome.exe", "save", None), (None, None, None)):
                self.assertEqual(a.shortcut(app, said), want, said)
            self.assertEqual(a.keytips("notepad.exe", "edit in paint"), ["alt", "e", "p"])
            self.assertIsNone(a.keytips("notepad.exe", "edit"))
            self.assertNotIn("Word wrap", a.vocabulary("notepad.exe"))              # no shortcut: it has to be seen a second time
            a._merge("notepad.exe", {rows[4]["key"]: rows[4]}, ctx=2, bucket=1)
            self.assertIn("Word wrap", a.vocabulary("notepad.exe"))
            brief = a.brief("notepad.exe")
            self.assertTrue(brief.startswith("Known shortcuts in Notepad: ") and "Alt+F4" not in brief and len(brief) <= 600, brief)
            self.assertEqual((a.brief("chrome.exe"), a.brief(None)), ("", ""))
            a._merge("paint.exe", {f"tool {i}": record(f"Tool {i}", "button", "f2") for i in range(450)}, ctx=1, bucket=1)
            self.assertEqual(len(a._data["controls"]["paint.exe"]), A.CAP_PER_APP)
            a.flush()
            self.assertEqual(A.Atlas(Path(tmp)).shortcut("notepad.exe", "save as"), "ctrl+shift+s")


if __name__ == "__main__":
    unittest.main()
