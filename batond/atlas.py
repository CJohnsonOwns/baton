"""Atlas: the muscle memory. Common requests answered on this PC with no model.

Two halves:
  * An index of what can be opened (Start menu apps, Windows Settings pages, known folders), so
    "open notepad" or "can you open the display settings?" becomes a one-step queue in a few
    milliseconds instead of a 4-second model turn. Precision over recall: anything with more
    intent than opening one thing, anything ambiguous and anything weak returns None.
  * A harvest of application chrome read through UI Automation (button and menu names, their
    keyboard shortcuts and tooltips), so later requests can press Ctrl+Shift+S instead of
    hunting for a menu, the recogniser can be biased toward words on screen, and the model's
    prompt can carry the shortcuts it would otherwise have to guess.

Privacy: only chrome roles are read (buttons, menu items, checkboxes, radio buttons, split
buttons, combo boxes), never values, never list/tab/tree items, documents, edits, text or links.
Names that look like content (paths, addresses, numbers, file names, quoted names, words from
the window title, the user's name) are dropped, browser page content is skipped entirely, and a
control without a declared shortcut is only kept once it has been seen in two different contexts.

Every public method is safe to call from any thread and never raises.
"""
from __future__ import annotations

import ctypes
import glob
import json
import logging
import math
import os
import re
import subprocess
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any, Optional

log = logging.getLogger("baton.atlas")

VERSION = 1
DAY = 86400.0
SAVE_EVERY = 30.0
CAP_PER_APP = 400
PENDING_CAP = 1500

# ---- the curated tables ---------------------------------------------------------------------

# (uri, what to call it, names said bare or with "settings", names only said with "settings")
# Every uri here was found as a string inside Windows 11's own Settings binaries; refresh()
# re-checks that and drops any that disappear. None has been opened to see where it lands.
SETTINGS: list[tuple[str, str, list[str], list[str]]] = [
    ("ms-settings:display", "display settings",
     ["display", "screen resolution", "resolution", "display resolution", "scaling", "display scaling",
      "brightness", "screen brightness"], ["screen"]),
    ("ms-settings:nightlight", "night light settings", ["night light", "nightlight", "night mode"], []),
    ("ms-settings:display-advanced", "advanced display settings",
     ["advanced display", "refresh rate", "monitor refresh rate", "display refresh rate"], []),
    ("ms-settings:display-advancedgraphics", "graphics settings", ["graphics", "gpu preference"], []),
    ("ms-settings:display-hdr", "HDR settings", ["hdr"], []),
    ("ms-settings:sound", "sound settings", ["sound", "sounds", "audio", "audio output", "sound output"],
     ["speaker", "speakers"]),
    ("ms-settings:sound-devices", "sound devices", ["sound devices", "audio devices", "all sound devices"], []),
    ("ms-settings:apps-volume", "volume mixer", ["volume mixer", "app volume", "app volumes"], ["mixer"]),
    ("ms-settings:notifications", "notification settings", ["notifications", "do not disturb"], ["notification"]),
    ("ms-settings:powersleep", "power settings",
     ["power", "power and sleep", "power and battery", "sleep", "screen timeout"], ["power options"]),
    ("ms-settings:batterysaver", "battery settings", ["battery", "battery saver", "energy saver"], []),
    ("ms-settings:storagesense", "storage settings", ["storage", "storage sense", "disk space", "drive space"], []),
    ("ms-settings:multitasking", "multitasking settings", ["multitasking", "snap layouts", "snap windows"], ["snap"]),
    ("ms-settings:clipboard", "clipboard settings", ["clipboard", "clipboard history"], []),
    ("ms-settings:remotedesktop", "remote desktop settings", ["remote desktop"], []),
    ("ms-settings:about", "About this PC",
     ["about this pc", "about my pc", "about my computer", "about this computer", "pc info", "device specifications",
      "my specs", "pc specs", "computer specs", "system specs"], ["about"]),
    ("ms-settings:activation", "activation settings", ["activation", "windows activation", "product key"], []),
    ("ms-settings:troubleshoot", "troubleshoot settings",
     ["troubleshoot", "troubleshooter", "troubleshooters", "troubleshooting"], []),
    ("ms-settings:recovery", "recovery settings", ["recovery", "reset this pc", "reset my pc"], []),
    ("ms-settings:project", "projecting settings", ["projecting to this pc", "projection"], []),
    ("ms-settings:system", "system settings", [], ["system"]),
    ("ms-settings:bluetooth", "Bluetooth settings",
     ["bluetooth", "bluetooth and devices", "bluetooth devices"], ["devices"]),
    ("ms-settings:printers", "printers and scanners",
     ["printers", "printer", "printers and scanners", "scanners", "scanner"], []),
    ("ms-settings:mousetouchpad", "mouse settings", ["mouse", "mouse speed", "scroll speed"], []),
    ("ms-settings:devices-touchpad", "touchpad settings", ["touchpad", "trackpad"], []),
    ("ms-settings:typing", "typing settings", ["typing", "autocorrect", "spell check", "spellcheck",
                                               "text suggestions"], []),
    ("ms-settings:pen", "pen settings", ["pen and windows ink", "windows ink"], ["pen"]),
    ("ms-settings:autoplay", "AutoPlay settings", ["autoplay", "auto play"], []),
    ("ms-settings:usb", "USB settings", ["usb"], []),
    ("ms-settings:camera", "camera settings", [], ["camera", "cameras", "webcam", "webcams"]),
    ("ms-settings:network-status", "network settings",
     ["network", "network and internet", "internet", "network status"], []),
    ("ms-settings:network-wifi", "Wi-Fi settings", ["wifi", "wi fi", "wireless", "wireless network", "wifi networks"], []),
    ("ms-settings:network-ethernet", "Ethernet settings", ["ethernet"], []),
    ("ms-settings:network-vpn", "VPN settings", ["vpn"], []),
    ("ms-settings:network-proxy", "proxy settings", ["proxy"], []),
    ("ms-settings:network-airplanemode", "airplane mode settings", ["airplane mode", "flight mode", "aeroplane mode"], []),
    ("ms-settings:network-mobilehotspot", "mobile hotspot settings", ["mobile hotspot", "hotspot"], []),
    ("ms-settings:network-advancedsettings", "advanced network settings",
     ["advanced network", "network adapters", "network adapter"], []),
    ("ms-settings:personalization", "personalisation settings",
     ["personalisation", "personalization", "personalize", "personalise"], []),
    ("ms-settings:personalization-background", "background settings",
     ["background", "wallpaper", "desktop background", "desktop wallpaper"], []),
    ("ms-settings:personalization-colors", "colour settings",
     ["colours", "colors", "colour", "color", "dark mode", "light mode", "accent colour", "accent color", "dark theme",
      "light theme"], []),
    ("ms-settings:themes", "theme settings", ["themes", "theme"], []),
    ("ms-settings:lockscreen", "lock screen settings", ["lock screen", "lockscreen"], []),
    ("ms-settings:personalization-start", "Start menu settings", [], ["start menu", "start"]),
    ("ms-settings:taskbar", "taskbar settings", ["taskbar", "task bar"], []),
    ("ms-settings:fonts", "font settings", ["fonts"], ["font"]),
    ("ms-settings:personalization-lighting", "dynamic lighting settings", ["dynamic lighting"], ["lighting"]),
    ("ms-settings:appsfeatures", "installed apps",
     ["installed apps", "apps and features", "installed programs", "uninstall apps", "uninstall a program",
      "uninstall programs", "add or remove programs"], ["apps", "app", "programs"]),
    ("ms-settings:defaultapps", "default apps", ["default apps", "default programs", "default browser", "default app"], []),
    ("ms-settings:optionalfeatures", "optional features", ["optional features"], []),
    ("ms-settings:startupapps", "startup apps", ["startup apps", "startup programs", "start up apps"], ["startup"]),
    ("ms-settings:videoplayback", "video playback settings", ["video playback"], []),
    ("ms-settings:yourinfo", "your account info", ["your info", "my account", "your account", "account info"], []),
    ("ms-settings:signinoptions", "sign-in options",
     ["sign in options", "signin options", "login options", "log in options", "windows hello"], ["password", "pin"]),
    ("ms-settings:emailandaccounts", "email and accounts", ["email and accounts", "email accounts"], []),
    ("ms-settings:otherusers", "other users", ["other users", "family and other users"], []),
    ("ms-settings:family-group", "family settings", [], ["family"]),
    ("ms-settings:dateandtime", "date and time settings",
     ["date and time", "date", "time", "time zone", "timezone", "date time"], ["clock"]),
    ("ms-settings:regionformatting", "region settings", ["region", "regional format", "region format"], []),
    ("ms-settings:regionlanguage", "language settings",
     ["language", "languages", "language and region", "display language", "keyboard layout", "keyboard language",
      "input language"], []),
    ("ms-settings:speech", "speech settings", ["speech"], []),
    ("ms-settings:gaming-gamebar", "Game Bar settings", [], ["game bar", "xbox game bar"]),
    ("ms-settings:gaming-gamemode", "Game Mode settings", ["game mode"], []),
    ("ms-settings:gaming-gamedvr", "captures settings", ["captures", "game captures", "game dvr"], []),
    ("ms-settings:easeofaccess", "accessibility settings", ["accessibility", "ease of access"], []),
    ("ms-settings:easeofaccess-display", "text size settings", ["text size", "font size"], []),
    ("ms-settings:easeofaccess-mousepointer", "mouse pointer settings",
     ["mouse pointer", "pointer size", "cursor size", "mouse cursor"], ["cursor", "pointer"]),
    ("ms-settings:easeofaccess-highcontrast", "contrast themes", ["contrast themes", "high contrast"], ["contrast"]),
    ("ms-settings:easeofaccess-colorfilter", "colour filters",
     ["colour filters", "color filters", "colour filter", "color filter", "colorblind mode", "colour blind mode",
      "color blind mode"], []),
    ("ms-settings:easeofaccess-closedcaptioning", "caption settings", ["closed captions", "subtitles"], ["captions"]),
    ("ms-settings:easeofaccess-magnifier", "magnifier settings", [], ["magnifier"]),
    ("ms-settings:easeofaccess-narrator", "narrator settings", [], ["narrator"]),
    ("ms-settings:easeofaccess-keyboard", "accessibility keyboard settings", ["sticky keys", "filter keys", "toggle keys"],
     ["on screen keyboard"]),
    ("ms-settings:easeofaccess-visualeffects", "visual effects settings", ["visual effects", "animation effects"],
     ["animations"]),
    ("ms-settings:easeofaccess-audio", "accessibility audio settings", ["mono audio"], []),
    ("ms-settings:privacy", "privacy settings", ["privacy", "privacy and security"], []),
    ("ms-settings:privacy-microphone", "microphone privacy settings",
     ["microphone", "mic", "microphone privacy", "microphone permissions", "microphone access", "mic access",
      "mic permissions"], []),
    ("ms-settings:privacy-webcam", "camera privacy settings",
     ["camera privacy", "camera permissions", "camera access", "webcam privacy", "webcam access", "webcam permissions"], []),
    ("ms-settings:privacy-location", "location settings", ["location", "location services", "location privacy"], []),
    ("ms-settings:windowsupdate", "Windows Update",
     ["windows update", "windows updates", "updates", "update"], []),
    ("ms-settings:windowsupdate-history", "update history", ["update history", "windows update history"], []),
    ("ms-settings:windowsupdate-options", "advanced update options", ["advanced update options", "update options"], []),
    ("ms-settings:windowsupdate-optionalupdates", "optional updates", ["optional updates", "driver updates"], []),
    ("ms-settings:windowsupdate-activehours", "active hours settings", ["active hours"], []),
    ("ms-settings:delivery-optimization", "delivery optimisation settings",
     ["delivery optimisation", "delivery optimization"], []),
    ("ms-settings:windowsinsider", "Windows Insider settings",
     ["windows insider", "insider program", "windows insider program"], []),
    ("ms-settings:developers", "developer settings", ["for developers", "developer mode", "developer options"],
     ["developer", "developers"]),
    ("ms-settings:backup", "backup settings", [], ["backup", "windows backup"]),
    ("ms-settings:windowsdefender", "Windows Security settings", [], ["windows security", "security"]),
    ("ms-settings:findmydevice", "Find my device settings", ["find my device"], []),
    ("ms-settings:deviceencryption", "device encryption settings", ["device encryption"], []),
    ("ms-settings:search", "search settings", [], ["search", "windows search"]),
    ("ms-settings:mobile-devices", "mobile devices settings", ["mobile devices"], []),
    ("ms-settings:datausage", "data usage settings", ["data usage"], []),
    ("ms-settings:personalization-textinput", "text input settings", ["text input", "touch keyboard"], []),
]

# (what to call it, shell target, names; "open_only" names need an open/launch verb, not show/go to)
FOLDERS: list[tuple[str, str, list[str], list[str]]] = [
    ("Downloads", "shell:Downloads", ["downloads", "my downloads", "downloads folder", "download folder"], []),
    ("Documents", "shell:Personal", ["documents", "my documents", "documents folder", "document folder"], []),
    ("Desktop", "shell:Desktop", ["desktop folder", "my desktop folder"], ["desktop"]),
    ("Pictures", "shell:My Pictures", ["pictures", "my pictures", "pictures folder", "picture folder"], []),
    ("Music", "shell:My Music", ["my music", "music folder", "my music folder"], []),
    ("Videos", "shell:My Video", ["videos", "my videos", "videos folder", "video folder"], []),
    ("Recycle Bin", "shell:RecycleBinFolder", ["recycle bin", "the recycle bin", "recycling bin"], []),
    ("This PC", "shell:MyComputerFolder", ["this pc", "my computer", "this computer", "my pc"], []),
    ("your home folder", "shell:UsersFilesFolder", ["home folder", "my home folder", "user folder", "my user folder"], []),
]

# Extra spoken names for Start apps, keyed by the normalised display name (applied only if installed).
APP_SYNONYMS: dict[str, list[str]] = {
    "file explorer": ["explorer", "files", "file manager", "windows explorer", "my files"],
    "google chrome": ["chrome", "chrome browser", "google chrome browser"],
    "microsoft edge": ["edge", "edge browser"],
    "firefox": ["firefox browser", "mozilla firefox"],
    "visual studio code": ["vs code", "vscode", "visual studio code editor"],
    "calculator": ["calc", "the calculator"],
    "command prompt": ["cmd", "command line"],
    "microsoft store": ["app store", "windows store"],
    "snipping tool": ["snip tool", "screenshot tool", "snipping"],
    "terminal": ["windows terminal"],
    "powershell 7 x64": ["powershell", "pwsh", "power shell", "powershell 7"],
    "notepad plus plus": ["notepad plus plus"],
    "registry editor": ["regedit"],
    "paint": ["ms paint", "microsoft paint"],
    "word": ["microsoft word", "ms word"],
    "excel": ["microsoft excel", "ms excel"],
    "powerpoint": ["microsoft powerpoint", "power point"],
    "settings": ["windows settings", "pc settings", "the settings app", "settings app"],
    "task manager": ["the task manager"],
    "microsoft to do": ["to do", "todo", "to do list"],
    "sticky notes": ["sticky note", "stickies"],
    "control panel": ["the control panel"],
    "outlook": ["outlook email"],
    "spotify": ["spotify music"],
    "discord": ["discord app"],
    "obsidian": ["obsidian notes"],
    "claude": ["claude app", "claude desktop"],
    "chatgpt": ["chat gpt"],
}

STOP_DERIVED = {"help", "documentation", "manual", "samples", "tools", "read me", "readme", "website", "uninstall",
                "launcher", "settings", "update", "app", "apps", "setup", "the", "news", "family", "security", "run"}

# Apps whose windows we never read.
NEVER_OBSERVE = {"lockapp.exe", "logonui.exe", "consent.exe", "credentialuibroker.exe", "keepass.exe",
                 "keepassxc.exe", "1password.exe", "bitwarden.exe", "dashlane.exe", "lastpass.exe",
                 "textinputhost.exe", "shellexperiencehost.exe", "startmenuexperiencehost.exe",
                 "searchhost.exe", "electron.exe", "proton vpn.exe", "protonvpn.client.exe"}
BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe", "arc.exe",
            "iexplore.exe", "chromium.exe", "librewolf.exe", "waterfox.exe"}
EXE_LABELS = {"explorer.exe": "File Explorer", "notepad.exe": "Notepad", "chrome.exe": "Chrome",
              "msedge.exe": "Edge", "firefox.exe": "Firefox", "claude.exe": "Claude", "code.exe": "VS Code",
              "windowsterminal.exe": "Terminal", "systemsettings.exe": "Settings",
              "snippingtool.exe": "Snipping Tool", "mspaint.exe": "Paint", "winword.exe": "Word",
              "excel.exe": "Excel", "powerpnt.exe": "PowerPoint", "outlook.exe": "Outlook",
              "taskmgr.exe": "Task Manager", "calculatorapp.exe": "Calculator", "discord.exe": "Discord",
              "obsidian.exe": "Obsidian", "spotify.exe": "Spotify", "steamwebhelper.exe": "Steam"}
CAPTION_NAMES = {"minimize", "maximize", "restore", "close", "system", "minimise", "maximise"}

# ---- text helpers ---------------------------------------------------------------------------


def _norm(s: str) -> str:
    """Lowercase words for matching: 'Notepad++' -> 'notepad plus plus', 'GIMP 3.0' keeps '3.0'."""
    s = (s or "").lower().replace("&", " and ").replace("+", " plus ")
    s = re.sub(r"[®™©’'`]", "", s)
    s = re.sub(r"[^\w\s.]", " ", s)
    s = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", s).replace("_", " ")
    return " ".join(s.split())


_POLITE_HEAD = re.compile(
    r"^(?:hey|hi|hello|ok|okay|so|um|uhm|uh|erm|alright|all right|right|now|and|then|please|pls|just|quickly|"
    r"baton|claude|computer|(?:can|could|would|will) (?:you|u)(?: please| just| quickly)?|would you mind|"
    r"i (?:want|need|would like|d like) (?:you )?to|id like (?:you )?to|i wanna|lets|let us|go ahead and|"
    r"try to|try and)\b\s*")
_POLITE_TAIL = re.compile(
    r"\s*\b(?:please|pls|for me|now|right now|thanks|thank you|thx|real quick|quickly|if you can|if you could|"
    r"again|for me please|please and thank you|real fast)$")
_VERB = re.compile(
    r"^(open(?: up)?|launch|start(?: up)?|run|fire up|load(?: up)?|bring up|pull up|show me|show|go to|"
    r"take me to|navigate to|get me to|get me|head to|jump to)\s+(.+)$")
OPEN_VERBS = {"open", "open up", "launch", "start", "start up", "run", "fire up", "load", "load up", "get me"}
_CONNECTORS = re.compile(r"\b(and|then|to|with|in|on|for|from|at|so|but|after|before|if|that|which|where|while|"
                         r"into|onto|about|using|or|also|plus)\b")
_QUESTION = re.compile(r"^(what|whats|how|why|where|when|which|who|whose|is|are|was|were|does|did|do|should|"
                       r"shall|isnt|arent|doesnt|didnt|dont|cant|wont|has|have|hasnt)\b")


def _clean_object(obj: str) -> str:
    for _ in range(3):
        before = obj
        obj = re.sub(r"^(?:the|my|a|an|up|me|to|this|that)\s+", "", obj)
        obj = re.sub(r"\s+(?:app|application|program|programme|window|page|for me|please|now|real quick)$", "", obj)
        obj = _POLITE_TAIL.sub("", obj).strip()
        if obj == before:
            break
    m = re.match(r"^settings? (?:for|of|on|about) (?:the |my )?(.+)$", obj)
    if m:
        obj = f"{m.group(1)} settings"
    m = re.match(r"^(.+?) (?:in|from|under|inside) (?:the )?settings(?: app)?$", obj)
    if m:
        obj = f"{m.group(1)} settings"
    return obj.strip()


# ---- key combos -----------------------------------------------------------------------------

_KEY_ALIASES = {
    "control": "ctrl", "ctl": "ctrl", "strg": "ctrl", "ctrl": "ctrl", "shift": "shift", "alt": "alt", "option": "alt",
    "win": "win", "windows": "win", "meta": "win", "super": "win", "cmd": "win", "command": "win",
    "arrowleft": "left", "leftarrow": "left", "left": "left", "arrowright": "right", "rightarrow": "right",
    "right": "right", "arrowup": "up", "uparrow": "up", "up": "up", "arrowdown": "down", "downarrow": "down",
    "down": "down", "escape": "esc", "esc": "esc", "del": "delete", "delete": "delete", "ins": "insert",
    "insert": "insert", "pgup": "pageup", "pageup": "pageup", "pgdn": "pagedown", "pgdown": "pagedown",
    "pagedown": "pagedown", "return": "enter", "enter": "enter", "spacebar": "space", "space": "space",
    "tab": "tab", "backspace": "backspace", "bksp": "backspace", "home": "home", "end": "end",
    "plus": "plus", "minus": "minus", "add": "plus", "subtract": "minus", "comma": "comma", "period": "period",
    "apps": "apps", "menu": "apps", "contextmenu": "apps", "printscreen": "printscreen", "prtsc": "printscreen",
}
_MOD_ORDER = ["ctrl", "shift", "alt", "win"]


def norm_combo(raw: str) -> Optional[str]:
    """'Control+Shift+a' / 'Alt + Up Arrow' / 'Ctrl++' -> 'ctrl+shift+a' / 'alt+up' / 'ctrl+plus'.
    None for chords ('Ctrl+K Ctrl+S'), sequences ('Alt, F') or anything hands.parse_combo would refuse."""
    if not raw:
        return None
    s = raw.strip()
    if not s or len(s) > 40 or re.search(r",\s*\w", s) or ";" in s or re.search(r"\bthen\b", s, re.I):
        return None
    s = re.sub(r"\s*\+\s*", "+", s)
    s = re.sub(r"(?i)\b(up|down|left|right)\s+arrow\b|\barrow\s+(up|down|left|right)\b",
               lambda m: m.group(1) or m.group(2), s)
    s = re.sub(r"(?i)\bpage\s+(up|down)\b", r"page\1", s)
    s = re.sub(r"(?i)\b(print)\s+(screen)\b|\b(space)\s+(bar)\b|\b(caps)\s+(lock)\b",
               lambda m: "".join(g for g in m.groups() if g), s)
    s = re.sub(r"(?i)\s+key$", "", s)
    if re.search(r"\s", s):
        return None                          # 'Ctrl+K Ctrl+S' is a chord, not one press
    plus_key = s.endswith("++") or s == "+"
    if plus_key:
        s = s[:-2] if s.endswith("++") else ""
    parts = [p for p in s.split("+") if p != ""] + (["plus"] if plus_key else [])
    if not parts or len(parts) > 4:
        return None
    mods, key = [], None
    for i, p in enumerate(parts):
        t = p.lower()
        t = _KEY_ALIASES.get(t, t)
        if t == "-":
            t = "minus"
        last = i == len(parts) - 1
        if t in _MOD_ORDER:
            if last:
                return None                  # a bare modifier is not a shortcut
            if t not in mods:
                mods.append(t)
            continue
        if not last:
            return None                      # two non-modifier keys
        if re.fullmatch(r"f([1-9]|1\d|2[0-4])", t) or t in _KEY_ALIASES.values() or len(t) == 1:
            key = t
        else:
            return None
    if key is None:
        return None
    combo = "+".join([m for m in _MOD_ORDER if m in mods] + [key])
    try:
        from . import hands
        hands.parse_combo(combo)
    except Exception:
        return None
    return combo


def pretty_combo(combo: str) -> str:
    out = []
    for p in combo.split("+"):
        out.append({"ctrl": "Ctrl", "shift": "Shift", "alt": "Alt", "win": "Win", "esc": "Esc", "pageup": "PgUp",
                    "pagedown": "PgDn", "plus": "Plus", "minus": "Minus"}.get(
            p, p.upper() if len(p) == 1 or re.fullmatch(r"f\d{1,2}", p) else p.capitalize()))
    return "+".join(out)


# ---- UI Automation (our own cache request) ----------------------------------------------------

_ui_local = threading.local()
CHROME_TYPES = {50000: "button", 50011: "menuitem", 50002: "checkbox", 50013: "radio", 50031: "splitbutton",
                50003: "combobox"}
DOC_TYPE = 50030


def _ui():
    """Per-thread automation object plus a cache request for the harvest (chrome roles and documents only)."""
    a = getattr(_ui_local, "auto", None)
    if a is not None:
        return a
    from . import uia  # noqa: F401  (sets multithreaded COM and generates the type library)
    import comtypes
    from comtypes.gen import UIAutomationClient as U
    try:
        comtypes.CoInitializeEx(0)
    except OSError:
        pass
    a = comtypes.CoCreateInstance(U.CUIAutomation8._reg_clsid_, interface=U.IUIAutomation2,
                                  clsctx=comtypes.CLSCTX_INPROC_SERVER)
    try:
        a.ConnectionTimeout = 2000
        a.TransactionTimeout = 4000
    except Exception:
        pass
    props = (U.UIA_NamePropertyId, U.UIA_ControlTypePropertyId, U.UIA_AcceleratorKeyPropertyId,
             U.UIA_AccessKeyPropertyId, U.UIA_HelpTextPropertyId, U.UIA_ClassNamePropertyId,
             U.UIA_AutomationIdPropertyId)
    conds = [a.CreatePropertyCondition(U.UIA_ControlTypePropertyId, t) for t in list(CHROME_TYPES) + [DOC_TYPE]]
    req = a.CreateCacheRequest()
    for p in props:
        req.AddProperty(p)
    req.TreeScope = U.TreeScope_Subtree
    req.TreeFilter = a.CreateOrConditionFromArray(conds)
    _ui_local.auto, _ui_local.req, _ui_local.U = a, req, U
    return a


def _cached(el, pid):
    try:
        v = el.GetCachedPropertyValue(pid)
    except Exception:
        return ""
    return v if isinstance(v, str) else ("" if v is None else str(v))


def _walk(root, cap: int = 6000):
    """Yield (element, in_document) over a cached tree, depth first."""
    stack = [(root, False)]
    seen = 0
    while stack and seen < cap:
        el, in_doc = stack.pop()
        seen += 1
        try:
            ctype = el.CachedControlType
        except Exception:
            continue
        yield el, ctype, in_doc
        child_doc = in_doc or ctype == DOC_TYPE
        try:
            kids = el.GetCachedChildren()
            n = kids.Length if kids else 0
        except Exception:
            n = 0
        for i in range(n - 1, -1, -1):
            try:
                stack.append((kids.GetElement(i), child_doc))
            except Exception:
                pass


# ---- windows --------------------------------------------------------------------------------

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
_user32.GetWindow.restype = wintypes.HWND
_user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
_user32.IsWindowVisible.argtypes = (wintypes.HWND,)
_user32.IsIconic.argtypes = (wintypes.HWND,)
_user32.FindWindowExW.argtypes = (wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR)
_user32.FindWindowExW.restype = wintypes.HWND
_ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.EnumWindows.argtypes = (_ENUMPROC, wintypes.LPARAM)

_POPUP_CLASS = re.compile(r"popup|dropdown|combolbox|#32768|chrome_widgetwin_2|menu|flyout", re.I)


def _window_exe(hwnd: int) -> str:
    from . import uia
    exe = uia.app_name(uia.window_pid(hwnd))
    if exe.lower() == "applicationframehost.exe":   # UWP frame: the real app is a child core window
        core = _user32.FindWindowExW(hwnd, None, "Windows.UI.Core.CoreWindow", None)
        if core:
            exe = uia.app_name(uia.window_pid(core))
    return exe


def _popups(hwnd: int) -> list[int]:
    """Menus, dropdowns and flyouts that belong to the window's process."""
    from . import uia
    pid = uia.window_pid(hwnd)
    found: list[int] = []

    def cb(h, _):
        if h != hwnd and _user32.IsWindowVisible(h) and not _user32.IsIconic(h) and uia.window_pid(h) == pid:
            cls = uia.window_class(h)
            ex = _user32.GetWindowLongW(h, -20)
            if _POPUP_CLASS.search(cls) or (ex & 0x80) or _user32.GetWindow(h, 4) == hwnd:
                l, t, r, b = uia.window_rect(h)
                if r - l > 4 and b - t > 4:
                    found.append(h)
        return True

    try:
        _user32.EnumWindows(_ENUMPROC(cb), 0)
    except Exception:
        pass
    return found[:4]


def _personal_tokens() -> set[str]:
    toks = set()
    for v in (os.environ.get("USERNAME", ""), os.environ.get("COMPUTERNAME", ""), os.path.expanduser("~")):
        for t in re.findall(r"[A-Za-z0-9]{2,}", v):
            if t.lower() not in ("users", "c", "home", "desktop", "pc"):
                toks.add(t.lower())
    return toks


_TITLE_STOP = {"the", "and", "of", "to", "in", "a", "an", "new", "tab", "window", "file", "explorer", "google",
               "chrome", "microsoft", "edge", "settings", "untitled", "notepad", "home", "for", "on", "with"}
_CLASS_DENY = re.compile(r"bookmark|crumb|avatar|profile|tab(?!le)|address|suggest|history|recent|favou?rit|"
                         r"jumplist|pageaction|locationicon|omnibox|mru|toolbaraction|media|account|user|persona",
                         re.I)


class _Screen:
    """Decides what a control's name and tooltip may be stored as, for one window read."""

    def __init__(self, title: str, personal: set[str]):
        words = {w for w in re.findall(r"\w{2,}", (title or "").lower()) if w not in _TITLE_STOP}
        self.deny = words | personal

    def _denied(self, s: str, min_len: int) -> bool:
        low = s.lower()
        return any(len(w) >= min_len and re.search(rf"(?<!\w){re.escape(w)}(?!\w)", low) for w in self.deny)

    @staticmethod
    def _looks_personal(s: str) -> bool:
        return bool(re.search(r"\\|://|www\.|@|\d{3,}|\.[a-z0-9]{2,4}\b|\d{1,2}[:/]\d{2}", s, re.I)) or s.count("/") >= 2

    def name(self, raw: str) -> tuple[Optional[str], Optional[str]]:
        """-> (clean name, shortcut found inside the name)."""
        s = (raw or "").strip().split("\n")[0].strip()
        if not s:
            return None, None
        s = re.sub(r'"[^"]*"|“[^”]*”|«[^»]*»|(?<!\w)\'[^\']+\'(?!\w)', "", s)
        hint = None
        m = re.search(r"\s*[\(\[]([^()\[\]]{1,30})[\)\]]\s*$", s)
        if m and norm_combo(m.group(1)):
            hint, s = norm_combo(m.group(1)), s[:m.start()]
        m = re.search(r"\s+[-–—]?\s*((?:ctrl|control|alt|shift|win)\s*\+\s*[^\s]+(?:\s*\+\s*[^\s]+)*)\s*$", s, re.I)
        if not hint and m and norm_combo(m.group(1)):
            hint, s = norm_combo(m.group(1)), s[:m.start()]
        s = re.sub(r"(\.\.\.|…)$", "", s.strip()).replace("&", "").strip(" -–—:,")
        s = re.sub(r"\s+(?:to|from|in|of|for|on)$", "", s).strip()
        s = " ".join(s.split())
        if (not s or len(s) > 48 or len(s.split()) > 6 or not re.search(r"[A-Za-z]", s)
                or self._looks_personal(s) or self._denied(s, 3)):
            return None, None
        return s, hint

    def help(self, raw: str, name: str) -> tuple[str, Optional[str]]:
        s = " ".join((raw or "").split())
        if not s:
            return "", None
        hint = None
        m = re.search(r"[\(\[]([^()\[\]]{1,30})[\)\]]\s*$", s)
        if m:
            hint = norm_combo(m.group(1))
        if (len(s) > 140 or re.search(r'["“”«»]', s) or self._looks_personal(s) or self._denied(s, 2)
                or re.search(r"(?i)\b(?:back|forward|up|go|return|navigate|switch) to\b", s)
                or _norm(s) == _norm(name)):
            return "", hint
        return s, hint


# ---- shell checks ---------------------------------------------------------------------------

def _shell_parses(names: list[str]) -> set[str]:
    """Which shell names resolve (read only: SHParseDisplayName, nothing is opened)."""
    ok: set[str] = set()

    def work():
        shell32 = ctypes.WinDLL("shell32")
        ole32 = ctypes.WinDLL("ole32")
        shell32.SHParseDisplayName.argtypes = (wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
                                               wintypes.ULONG, ctypes.POINTER(wintypes.ULONG))
        shell32.SHParseDisplayName.restype = ctypes.c_long
        ole32.CoTaskMemFree.argtypes = (ctypes.c_void_p,)
        inited = ole32.CoInitializeEx(None, 2) in (0, 1)
        try:
            for n in names:
                p = ctypes.c_void_p()
                if shell32.SHParseDisplayName(n, None, ctypes.byref(p), 0, None) == 0:
                    ok.add(n)
                    ole32.CoTaskMemFree(p)
        finally:
            if inited:
                ole32.CoUninitialize()

    t = threading.Thread(target=work, name="atlas-shellcheck", daemon=True)
    t.start()
    t.join(20)
    return ok


def _settings_uris_on_disk() -> Optional[set[str]]:
    root = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "ImmersiveControlPanel")
    found: set[str] = set()
    rx16 = re.compile(rb"m\x00s\x00-\x00s\x00e\x00t\x00t\x00i\x00n\x00g\x00s\x00:\x00(?:[A-Za-z0-9\-_]\x00)*", re.I)
    rx8 = re.compile(rb"ms-settings:[A-Za-z0-9\-_]*", re.I)
    try:
        for f in glob.glob(os.path.join(root, "*.dll")) + glob.glob(os.path.join(root, "*.exe")):
            b = Path(f).read_bytes()
            found.update(m.decode("utf-16-le").lower() for m in rx16.findall(b))
            found.update(m.decode("ascii").lower() for m in rx8.findall(b))
    except Exception:
        log.exception("atlas: could not scan the Settings binaries")
        return None
    return found if len(found) > 50 else None


# ---- the atlas ------------------------------------------------------------------------------

class Atlas:
    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "atlas.json"
        self._lock = threading.RLock()
        self._refreshing = threading.Lock()
        self._observing = threading.Lock()
        self._data: dict[str, Any] = {"version": VERSION, "built": 0, "apps": [], "settings_ok": None,
                                      "shell_ok": None, "controls": {}, "labels": {}}
        self._index: dict[str, Any] = {"exact": {}, "compact": {}, "keys": [], "targets": []}
        self._pending: dict[str, dict[str, set]] = {}
        self._dirty = False
        self._last_save = 0.0
        self._seen_windows: dict[int, tuple[int, float, float]] = {}   # hwnd -> (title hash, when, cost)
        self._seen_popups: dict[int, tuple[int, float]] = {}
        self._personal = set()
        self.last_refresh: dict[str, Any] = {}
        self.last_observe: dict[str, Any] = {}
        try:
            self._personal = _personal_tokens()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists():
                d = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(d, dict) and d.get("version") == VERSION:
                    self._data.update(d)
            self._index = self._build_index()
        except Exception:
            log.exception("atlas: could not load %s", self.path)
            try:
                self._index = self._build_index()
            except Exception:
                log.exception("atlas: could not build the index")

    # -- persistence -----------------------------------------------------------------------
    def _save(self) -> None:
        with self._lock:
            text = json.dumps(self._data, ensure_ascii=False, separators=(",", ":"), default=list)
            self._dirty = False
            self._last_save = time.monotonic()
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.path)

    def flush(self) -> None:
        """Write the harvest now if anything changed (call on shutdown)."""
        try:
            if self._dirty:
                self._save()
        except Exception:
            log.exception("atlas: save failed")

    def _maybe_save(self) -> None:
        if self._dirty and time.monotonic() - self._last_save >= SAVE_EVERY:
            self.flush()

    # -- 1. the index ----------------------------------------------------------------------
    def refresh(self, force: bool = False) -> None:
        if not self._refreshing.acquire(blocking=False):
            return
        try:
            t0 = time.perf_counter()
            with self._lock:
                fresh = (time.time() - float(self._data.get("built") or 0) < DAY) and self._data.get("apps")
            if fresh and not force:
                return
            apps = self._start_apps()
            t_apps = time.perf_counter() - t0
            settings_ok = _settings_uris_on_disk()
            t_set = time.perf_counter() - t0 - t_apps
            names = [f["target"] for f in self._folder_rows()]
            if apps is not None:
                names += [a["target"] for a in apps]
            shell_ok = _shell_parses(names)
            with self._lock:
                if apps is not None:
                    self._data["apps"] = apps
                if settings_ok is not None:
                    self._data["settings_ok"] = sorted(settings_ok)
                if shell_ok:
                    self._data["shell_ok"] = sorted(shell_ok)
                if apps:
                    self._data["built"] = time.time()   # a failed Start read is retried next time
                self._index = self._build_index()
                self._dirty = True
            self._save()
            idx = self._index
            self.last_refresh = {
                "seconds": round(time.perf_counter() - t0, 2), "start_apps_s": round(t_apps, 2),
                "settings_scan_s": round(t_set, 2), "apps": sum(1 for t in idx["targets"] if t["kind"] == "app"),
                "settings": sum(1 for t in idx["targets"] if t["kind"] == "settings"),
                "folders": sum(1 for t in idx["targets"] if t["kind"] == "folder"),
                "aliases": len(idx["exact"]), "dropped_settings": idx.get("dropped_settings", []),
                "unresolved_apps": idx.get("unresolved_apps", 0),
            }
            log.info("atlas: refreshed in %.1f s: %s apps, %s settings pages, %s folders",
                     self.last_refresh["seconds"], self.last_refresh["apps"], self.last_refresh["settings"],
                     self.last_refresh["folders"])
        except Exception:
            log.exception("atlas: refresh failed")
        finally:
            self._refreshing.release()

    @staticmethod
    def _start_apps() -> Optional[list[dict]]:
        cmd = ("[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
               "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress")
        try:
            out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                  "-Command", cmd], capture_output=True, timeout=30, creationflags=0x08000000)
            rows = json.loads(out.stdout.decode("utf-8", "replace") or "[]")
        except Exception:
            log.exception("atlas: Get-StartApps failed")
            return None
        if isinstance(rows, dict):
            rows = [rows]
        apps, seen = [], set()
        for r in rows:
            name, appid = str(r.get("Name") or "").strip(), str(r.get("AppID") or "").strip()
            if not name or not appid:
                continue
            low = appid.lower()
            if (name.lower().startswith("uninstall") or re.match(r"^https?:", low)
                    or re.search(r"\.(url|chm|txt|pdf|html?|rtf|md|jar|website|lnk)$", low)):
                continue
            key = (name.lower(), low)
            if key in seen:
                continue
            seen.add(key)
            apps.append({"name": name, "appid": appid, "target": "shell:AppsFolder\\" + appid})
        return apps

    @staticmethod
    def _folder_rows() -> list[dict]:
        return [{"name": n, "target": t, "names": names, "open_only": oo} for n, t, names, oo in FOLDERS]

    def _build_index(self) -> dict[str, Any]:
        """alias -> [(tier, target id, open_only)]; tier 0 exact name, 1 curated synonym, 2 derived."""
        with self._lock:
            apps = list(self._data.get("apps") or [])
            settings_ok = set(self._data.get("settings_ok") or []) or None
            shell_ok = set(self._data.get("shell_ok") or []) or None
        targets: list[dict] = []
        exact: dict[str, list[tuple[int, int, bool]]] = {}

        def add(alias: str, tier: int, tid: int, open_only: bool = False) -> None:
            a = _norm(alias)
            if len(a) < 2:
                return
            lst = exact.setdefault(a, [])
            if not any(x[1] == tid for x in lst):
                lst.append((tier, tid, open_only))

        unresolved = 0
        app_aliases: set[str] = set()
        for a in apps:
            if shell_ok is not None and a["target"] not in shell_ok:
                unresolved += 1
                continue
            tid = len(targets)
            targets.append({"kind": "app", "name": a["name"], "target": a["target"]})
            n = _norm(a["name"])
            add(n, 0, tid)
            for syn in APP_SYNONYMS.get(n, []):
                add(syn, 1, tid)
            base = re.sub(r"\s*\([^)]*\)", "", a["name"])
            variants = {_norm(base)}
            for v in list(variants):
                v2 = v
                for _ in range(3):
                    v2 = re.sub(r"\s+v?\d+(?:\.\d+)*$", "", v2)
                variants.add(v2)
            for v in list(variants):
                for pre in ("microsoft ", "google ", "mozilla "):
                    if v.startswith(pre):
                        variants.add(v[len(pre):])
                if v.endswith(" app"):
                    variants.add(v[:-4])
            for v in variants:
                if v and v != n and len(v) >= 3 and v not in STOP_DERIVED:
                    add(v, 2, tid)
        for lst_alias, lst in exact.items():
            app_aliases.add(lst_alias)

        dropped: list[str] = []
        for uri, say, bare, suffix_only in SETTINGS:
            if settings_ok is not None and uri.lower() not in settings_ok:
                dropped.append(uri)
                continue
            tid = len(targets)
            targets.append({"kind": "settings", "name": say, "target": uri})
            for nm in bare:
                n = _norm(nm)
                if n not in app_aliases:            # an app with this name wins the bare word
                    add(n, 0, tid)
                add(n + " settings", 0, tid)
                add(n + " setting", 0, tid)
                add("settings " + n, 1, tid)
            for nm in suffix_only:
                n = _norm(nm)
                add(n + " settings", 0, tid)
                add(n + " setting", 0, tid)
        for f in self._folder_rows():
            if shell_ok is not None and f["target"] not in shell_ok:
                continue
            tid = len(targets)
            targets.append({"kind": "folder", "name": f["name"], "target": f["target"]})
            for nm in f["names"]:
                if _norm(nm) not in app_aliases:
                    add(nm, 0, tid)
            for nm in f["open_only"]:
                if _norm(nm) not in app_aliases:
                    add(nm, 0, tid, True)
        compact: dict[str, list[tuple[int, int, bool]]] = {}
        for alias, lst in exact.items():
            c = alias.replace(" ", "")
            for tier, tid, oo in lst:
                cl = compact.setdefault(c, [])
                if not any(x[1] == tid for x in cl):
                    cl.append((tier, tid, oo))
        return {"exact": exact, "compact": compact, "keys": list(exact.keys()), "targets": targets,
                "dropped_settings": dropped, "unresolved_apps": unresolved}

    # -- 2. lookup -------------------------------------------------------------------------
    def lookup(self, words: str) -> Optional[dict]:
        try:
            return self._lookup(words)
        except Exception:
            log.exception("atlas: lookup failed")
            return None

    def _lookup(self, words: str) -> Optional[dict]:
        raw = (words or "").strip()
        if not raw or len(raw) > 120:
            return None
        text = _norm(raw)
        for _ in range(4):
            before = text
            text = _POLITE_HEAD.sub("", text).strip()
            text = _POLITE_TAIL.sub("", text).strip()
            if text == before:
                break
        if not text or _QUESTION.match(text):
            return None
        m = _VERB.match(text)
        if not m:
            return None
        verb, obj = m.group(1), _clean_object(m.group(2))
        if not obj:
            return None
        idx = self._index
        whole = m.group(2).strip()
        hit = self._pick(idx["exact"].get(whole), verb) if whole != obj else None   # "this pc" keeps its "this"
        if hit and hit != "ambiguous":
            return self._result(idx["targets"][hit[1]], {0: 1.0, 1: 0.97, 2: 0.93}[hit[0]], whole)
        hit = self._pick(idx["exact"].get(obj), verb)
        conf = {0: 1.0, 1: 0.97, 2: 0.93}
        if hit == "ambiguous":
            return None
        if hit:
            tier, tid = hit
            return self._result(idx["targets"][tid], conf[tier], obj)
        hit = self._pick(idx["compact"].get(obj.replace(" ", "")), verb)
        if hit == "ambiguous":
            return None
        if hit:
            return self._result(idx["targets"][hit[1]], 0.9, obj)
        # last resort: a close spelling of one name ("discored"), never for long or compound objects
        words_n = obj.split()
        if len(obj) < 5 or len(words_n) > 4 or _CONNECTORS.search(obj):
            return None
        try:
            from rapidfuzz import fuzz, process
        except Exception:
            return None
        cands = process.extract(obj, idx["keys"], scorer=fuzz.ratio, limit=8, score_cutoff=80)
        per_target: dict[int, float] = {}
        for alias, score, _ in cands:
            for _tier, tid, oo in idx["exact"][alias]:
                if oo and verb not in OPEN_VERBS:
                    continue
                per_target[tid] = max(per_target.get(tid, 0.0), score)
        if not per_target:
            return None
        ranked = sorted(per_target.items(), key=lambda kv: kv[1], reverse=True)
        best_tid, best_score = ranked[0]
        runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
        if best_score < 90 or runner_up > best_score - 6:
            return None
        return self._result(idx["targets"][best_tid], round(0.8 + (best_score - 90) / 100, 3), obj)

    @staticmethod
    def _pick(entries, verb: str):
        if not entries:
            return None
        entries = [e for e in entries if not (e[2] and verb not in OPEN_VERBS)]
        if not entries:
            return None
        top = min(e[0] for e in entries)
        best = {e[1] for e in entries if e[0] == top}
        if len(best) > 1:
            return "ambiguous"
        return top, best.pop()

    @staticmethod
    def _result(t: dict, confidence: float, heard: str) -> dict:
        if t["kind"] == "app":
            say = f"Open {t['name']}"
            step = {"do": "open", "text": t["target"], "app": t["name"], "say": say}
        elif t["kind"] == "settings":
            say = f"Open {t['name']}"
            step = {"do": "open", "text": t["target"], "say": say}
        else:
            say = f"Open {t['name']}"
            step = {"do": "open", "text": t["target"], "say": say}
        return {"goal": say, "steps": [step], "source": "atlas", "confidence": confidence,
                "kind": t["kind"], "matched": heard}

    # -- 3. the harvest --------------------------------------------------------------------
    def observe(self, hwnd: Optional[int] = None) -> None:
        if not self._observing.acquire(blocking=False):
            return
        try:
            self._observe(hwnd)
        except Exception:
            log.exception("atlas: observe failed")
        finally:
            self._observing.release()
            try:
                self._maybe_save()
            except Exception:
                pass

    def _observe(self, hwnd: Optional[int]) -> None:
        from . import uia
        hwnd = int(hwnd or uia.foreground() or 0)
        if not hwnd or not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd):
            return
        exe = _window_exe(hwnd)
        key = exe.lower()
        if not key or key == "?" or key in NEVER_OBSERVE or key.startswith("python"):
            return
        title = uia.window_title(hwnd)
        th = hash(title)
        now = time.monotonic()
        due: list[int] = []
        prev = self._seen_windows.get(hwnd)
        if prev is None or prev[0] != th or now - prev[1] > (300 if prev[2] > 1.5 else 60):
            due.append(hwnd)
        for p in _popups(hwnd):
            pt = hash(uia.window_title(p))
            pp = self._seen_popups.get(p)
            if pp is None or pp[0] != pt or now - pp[1] > 30:
                due.append(p)
                self._seen_popups[p] = (pt, now)
        if not due:
            return
        if len(self._seen_popups) > 200:
            self._seen_popups = dict(list(self._seen_popups.items())[-100:])
        t0 = time.perf_counter()
        screen = _Screen(title, self._personal)
        found: dict[str, dict] = {}
        total = 0
        for h in due:
            for rec in self._read(h, key, screen):
                total += 1
                old = found.get(rec["key"])
                if old is None or (rec["shortcut"] and not old["shortcut"]):
                    found[rec["key"]] = rec
        cost = time.perf_counter() - t0
        if hwnd in due:
            self._seen_windows[hwnd] = (th, now, cost)
            if len(self._seen_windows) > 300:
                self._seen_windows = dict(list(self._seen_windows.items())[-150:])
        stored = self._merge(key, found, th, int(now // 600))
        self.last_observe = {"app": key, "windows_read": len(due), "candidates": total, "kept_now": stored,
                             "ms": round(cost * 1000, 1)}

    def _read(self, h: int, exe: str, screen: _Screen):
        a = _ui()
        U = _ui_local.U
        try:
            root = a.ElementFromHandleBuildCache(h, _ui_local.req)
        except Exception:
            return
        browser = exe in BROWSERS
        for el, ctype, in_doc in _walk(root):
            role = CHROME_TYPES.get(ctype)
            if role is None:
                continue
            if in_doc and browser:
                continue
            cls = _cached(el, U.UIA_ClassNamePropertyId)
            aid = _cached(el, U.UIA_AutomationIdPropertyId)
            if _CLASS_DENY.search(cls) or _CLASS_DENY.search(aid):
                continue
            name, hint = screen.name(_cached(el, U.UIA_NamePropertyId))
            if not name:
                continue
            acc = norm_combo(_cached(el, U.UIA_AcceleratorKeyPropertyId))
            help_text, help_hint = screen.help(_cached(el, U.UIA_HelpTextPropertyId), name)
            shortcut = acc or hint or help_hint
            ak = _cached(el, U.UIA_AccessKeyPropertyId).strip()
            if not re.fullmatch(r"(?i)(?:alt\s*[+,]\s*)?[A-Za-z0-9](?:\s*,\s*[A-Za-z0-9]){0,3}", ak or "-"):
                ak = ""
            if in_doc and not shortcut:
                continue                         # inside app web content: keep declared shortcuts only
            yield {"key": _norm(name), "name": name, "role": role, "shortcut": shortcut or "", "access": ak,
                   "help": help_text}

    def _merge(self, exe: str, found: dict[str, dict], ctx: int, bucket: int) -> int:
        now = time.time()
        kept = 0
        with self._lock:
            ctl = self._data.setdefault("controls", {}).setdefault(exe, {})
            pend = self._pending.setdefault(exe, {})
            for k, rec in found.items():
                if not k:
                    continue
                cur = ctl.get(k)
                if cur is None:
                    explicit = bool(rec["shortcut"] or rec["access"])
                    if not explicit:
                        seen = pend.setdefault(k, set())
                        seen.add(("t", ctx))
                        seen.add(("b", bucket))
                        if sum(1 for x in seen if x[0] == "t") < 2 and sum(1 for x in seen if x[0] == "b") < 2:
                            continue
                    pend.pop(k, None)
                    cur = {"name": rec["name"], "role": rec["role"], "shortcut": "", "access": "", "help": "",
                           "seen": now, "n": 0}
                    ctl[k] = cur
                    kept += 1
                cur["n"] = int(cur.get("n", 0)) + 1
                cur["seen"] = now
                cur["role"] = rec["role"]
                for f in ("shortcut", "access", "help"):
                    if rec[f]:
                        cur[f] = rec[f]
                self._dirty = True
            if len(pend) > PENDING_CAP:
                for k in list(pend)[: len(pend) - PENDING_CAP]:
                    pend.pop(k, None)
            if len(ctl) > CAP_PER_APP:
                for k, _ in sorted(ctl.items(), key=lambda kv: kv[1].get("seen", 0))[: len(ctl) - CAP_PER_APP]:
                    ctl.pop(k, None)
            self._data.setdefault("labels", {})[exe] = self._label_for(exe)
        return kept

    def _label_for(self, exe: str) -> str:
        if exe in EXE_LABELS:
            return EXE_LABELS[exe]
        stem = exe[:-4] if exe.endswith(".exe") else exe
        for a in self._data.get("apps") or []:
            if a["appid"].lower().endswith("\\" + exe) or _norm(a["name"]) == _norm(stem):
                return a["name"]
        return stem[:1].upper() + stem[1:]

    # -- 4-6. using the harvest ------------------------------------------------------------
    def _app_key(self, app: str) -> Optional[str]:
        a = (app or "").strip().lower()
        if not a:
            return None
        with self._lock:
            ctl = self._data.get("controls") or {}
            if a in ctl:
                return a
            if a + ".exe" in ctl:
                return a + ".exe"
            for exe, label in (self._data.get("labels") or {}).items():
                if label.lower() == a:
                    return exe
        return a if a.endswith(".exe") else a + ".exe"

    def _controls(self, app: str) -> dict[str, dict]:
        k = self._app_key(app)
        with self._lock:
            return dict((self._data.get("controls") or {}).get(k or "", {}))

    def shortcut(self, app: str, spoken_name: str) -> Optional[str]:
        try:
            ctl = self._controls(app)
            want = _norm(spoken_name)
            want = re.sub(r"^(?:the|a)\s+", "", want)
            want = re.sub(r"\s+(?:button|menu item|item|option|command|menu)$", "", want)
            if not want or not ctl:
                return None
            have = {k: v["shortcut"] for k, v in ctl.items() if v.get("shortcut")}
            if want in have:
                return have[want]
            if len(want) < 4:
                return None
            from rapidfuzz import fuzz, process
            cands = process.extract(want, list(have), scorer=fuzz.ratio, limit=4)
            if not cands or cands[0][1] < 90:
                return None
            best = cands[0]
            for other in cands[1:]:
                if have[other[0]] != have[best[0]] and other[1] > best[1] - 6:
                    return None
            return have[best[0]]
        except Exception:
            log.exception("atlas: shortcut failed")
            return None

    def keytips(self, app: str, spoken_name: str) -> Optional[list[str]]:
        """Keytip sequence for a control, e.g. ('Snipping Tool', 'save as') -> ['alt', 's', 'a'],
        to play as one press step per key. Only exact names; None otherwise."""
        try:
            want = re.sub(r"^(?:the|a)\s+", "", _norm(spoken_name))
            want = re.sub(r"\s+(?:button|menu item|item|option|command|menu)$", "", want)
            v = self._controls(app).get(want)
            ak = (v or {}).get("access", "")
            if not ak:
                return None
            keys = [k.strip().lower() for k in re.split(r"[,+]", ak) if k.strip()]
            if len(keys) < 2 or keys[0] != "alt":
                return None
            for k in keys:
                from . import hands
                hands.parse_combo(k)
            return keys
        except Exception:
            return None

    @staticmethod
    def _usefulness(v: dict) -> float:
        role_w = {"menuitem": 1.2, "button": 1.0, "splitbutton": 1.0, "checkbox": 0.8, "radio": 0.6,
                  "combobox": 0.7}.get(v.get("role", ""), 0.5)
        score = role_w + (2.0 if v.get("shortcut") else 0) + (0.3 if v.get("help") else 0)
        score += math.log1p(int(v.get("n", 1))) * 0.4
        age_days = max(0.0, (time.time() - float(v.get("seen", 0))) / DAY)
        score -= min(1.0, age_days / 30)
        if _norm(v.get("name", "")) in CAPTION_NAMES:
            score -= 3
        return score

    def vocabulary(self, app: str) -> list[str]:
        try:
            ctl = self._controls(app)
            ranked = sorted(ctl.values(), key=self._usefulness, reverse=True)
            out, seen = [], set()
            for v in ranked:
                n = v.get("name", "")
                if n and n.lower() not in seen:
                    seen.add(n.lower())
                    out.append(n)
                if len(out) >= 40:
                    break
            return out
        except Exception:
            log.exception("atlas: vocabulary failed")
            return []

    def brief(self, app: str) -> str:
        try:
            ctl = self._controls(app)
            items = [v for v in ctl.values() if v.get("shortcut") and _norm(v.get("name", "")) not in CAPTION_NAMES]
            if not items:
                return ""
            items.sort(key=self._usefulness, reverse=True)
            k = self._app_key(app) or ""
            with self._lock:
                label = (self._data.get("labels") or {}).get(k) or self._label_for(k)
            head = f"Known shortcuts in {label}: "
            out, seen = head, set()
            for v in items:
                piece = f"{v['name']} {pretty_combo(v['shortcut'])}"
                if piece.lower() in seen:
                    continue
                seen.add(piece.lower())
                add = piece if out == head else "; " + piece
                if len(out) + len(add) + 1 > 600:
                    break
                out += add
            return out + "." if out != head else ""
        except Exception:
            log.exception("atlas: brief failed")
            return ""

    def stats(self) -> dict:
        """Counts only, for a status page."""
        try:
            idx = self._index
            with self._lock:
                ctl = self._data.get("controls") or {}
                return {"apps": sum(1 for t in idx["targets"] if t["kind"] == "app"),
                        "settings": sum(1 for t in idx["targets"] if t["kind"] == "settings"),
                        "folders": sum(1 for t in idx["targets"] if t["kind"] == "folder"),
                        "built": self._data.get("built"),
                        "harvested_apps": len(ctl),
                        "harvested_controls": sum(len(v) for v in ctl.values()),
                        "with_shortcut": sum(1 for v in ctl.values() for c in v.values() if c.get("shortcut"))}
        except Exception:
            return {}
