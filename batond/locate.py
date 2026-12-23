"""Locators: say which control you mean the way Playwright does (role and name), and get exactly
one control back, a short list of twins to choose between, or the nearest misses."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

from rapidfuzz import fuzz

from .uia import El, Snapshot

ROLE_ALIASES = {
    "edit": "textbox", "input": "textbox", "field": "textbox", "textfield": "textbox", "searchbox": "textbox",
    "toggle": "switch", "check": "checkbox", "option": "listitem", "item": "listitem", "entry": "listitem",
    "dropdown": "combobox", "select": "combobox", "hyperlink": "link", "radiobutton": "radio",
    "menu item": "menuitem", "tabitem": "tab", "file": "listitem", "folder": "listitem",
}
# Roles a caller may mean by another name: a Settings toggle is a button to UI Automation.
ROLE_FAMILY = {
    "button": {"button", "switch", "menuitem", "link", "tab"},
    "switch": {"switch", "checkbox", "button"},
    "checkbox": {"checkbox", "switch"},
    "listitem": {"listitem", "treeitem", "row", "menuitem"},
    "textbox": {"textbox", "combobox", "document"},
    "link": {"link", "button"},
    "tab": {"tab", "listitem", "button"},
    "menuitem": {"menuitem", "button", "listitem"},
}


@dataclass
class Locator:
    ref: Optional[int] = None
    role: Optional[str] = None
    name: Optional[str] = None
    exact: bool = False
    nth: Optional[int] = None        # 1-based pick among equal matches
    within: Optional[str] = None     # name of a containing group, list or pane
    point: Optional[tuple[int, int]] = None

    def describe(self) -> str:
        if self.point:
            return f"point {self.point[0]},{self.point[1]}"
        if self.ref is not None and not self.name:
            return f"[{self.ref}]"
        bits = [self.role or "control", f'"{self.name}"' if self.name else ""]
        if self.within:
            bits.append(f'in "{self.within}"')
        if self.nth:
            bits.append(f"#{self.nth}")
        return " ".join(b for b in bits if b)


@dataclass
class Found:
    el: Optional[El] = None
    twins: list[El] = field(default_factory=list)   # equally good matches: ambiguity
    near: list[El] = field(default_factory=list)    # close misses, to help the caller recover
    score: float = 0.0

    @property
    def ok(self) -> bool:
        return self.el is not None


_STR = re.compile(r'^\s*(?:\[?(?P<ref>\d+)\]?|(?:(?P<role>[a-z ]+?)\s+)?"(?P<name>.*)")\s*$', re.I)


def parse(target: Any) -> Locator:
    """Accepts 41, "[41]", 'button "Save"', "Save", or {"role":..., "name":..., "ref":..., "nth":..., "within":...}."""
    if isinstance(target, Locator):
        return target
    if isinstance(target, int):
        return Locator(ref=target)
    if isinstance(target, dict):
        if "px" in target and "py" in target:       # a spot in the last picture handed out by `see`
            from .eyes import to_screen
            return Locator(point=to_screen(float(target["px"]), float(target["py"])))
        if "x" in target and "y" in target:
            return Locator(point=(int(target["x"]), int(target["y"])))
        role = target.get("role")
        ref = target.get("ref")
        return Locator(ref=int(ref) if ref is not None else None,
                       role=_role(role) if role else None,
                       name=target.get("name") or target.get("text"),
                       exact=bool(target.get("exact", False)),
                       nth=int(target["nth"]) if target.get("nth") else None,
                       within=target.get("within"))
    if isinstance(target, (list, tuple)) and len(target) == 2 and all(isinstance(x, str) for x in target):
        return Locator(role=_role(target[0]), name=target[1])       # ["button", "Save"]
    s = str(target).strip()
    m = _STR.match(s)
    if m and m.group("ref"):
        return Locator(ref=int(m.group("ref")))
    if m and m.group("name") is not None:
        return Locator(role=_role(m.group("role")) if m.group("role") else None, name=m.group("name"))
    return Locator(name=s)


def _role(r: str) -> str:
    r = r.strip().lower()
    return ROLE_ALIASES.get(r, r)


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", (s or "").lower()).split())


def name_score(want: str, have: str, exact: bool = False) -> float:
    w, h = _norm(want), _norm(have)
    if not w or not h:
        return 0.0
    if w == h:
        return 1.0
    if exact:
        return 0.0
    if h.startswith(w + " ") or h.endswith(" " + w):
        return 0.92
    if re.search(rf"\b{re.escape(w)}\b", h):
        return 0.86 - min(0.2, (len(h) - len(w)) / 400)
    if w in h:
        return 0.78
    r = fuzz.WRatio(w, h) / 100.0
    if r < 0.8:
        return 0.0
    # WRatio also likes a short name that is a piece of a long one: "Back" for "Background". Words have to match words.
    short, long = sorted((w.split(), h.split()), key=lambda ws: sum(map(len, ws)))
    if sum(map(len, long)) > 1.4 * sum(map(len, short)) and not all(max(fuzz.ratio(a, b) for b in long) >= 80 for a in short):
        return 0.0
    return r * 0.9


def says(want: str, have: str) -> bool:
    """Is this text in there? For a check on what is written, where a long document is as good as a short label.
    (`name_score` is for names: it marks a match down for every extra word around it, and it takes the button "Save" for
    the message "Saved". A check has to mean what it says.)"""
    w, h = _norm(want), _norm(have)
    if not w or not h:
        return bool(want.strip()) and want.strip() in (have or "")
    # (Not in the middle of a word or a number: "saved" is not in "unsaved", nor 47 in 4711.)
    if re.search(rf"(?<![a-z0-9]){re.escape(w)}" + (r"(?!\d)" if w[-1].isdigit() else "") if len(w) >= 3 else rf"\b{re.escape(w)}\b", h):
        return True
    # "Order saved" is also there when it says "Your order has been saved", but not when it says that it was not.
    words = h.split()
    if len(h) > 200 or len(w) < 3 or _NO.search(h) and not _NO.search(w):
        return False
    at = 0
    for x in w.split():
        at = next((i + 1 for i in range(at, len(words)) if _same_word(x, words[i])), -1)
        if at < 0:
            return False
    return True


_NO = re.compile(r"\b(?:not|no|never|un\w+ed|cannot|\w+n t|fail\w*|without|error)\b")


def _same_word(want: str, have: str) -> bool:
    """The same, or a long word with a slip in it (small print is not always read right)."""
    return want == have or (len(want) > 6 and len(have) > 6 and want.isalpha() and not (want.startswith(have) or have.startswith(want))
                            and fuzz.ratio(want, have) >= 88)


def find(snap: Snapshot, loc: Locator) -> Found:
    if loc.point:
        return Found(el=El(ref=0, role="point", name="", rect=(loc.point[0], loc.point[1], loc.point[0] + 1, loc.point[1] + 1)),
                     score=1.0)
    if loc.ref is not None and not loc.name:
        el = snap.by_ref(loc.ref)
        return Found(el=el, score=1.0 if el else 0.0)

    family = ROLE_FAMILY.get(loc.role, {loc.role}) if loc.role else None
    if not loc.name:
        # "the text box": fine when there is only one, or when one of them has the keyboard.
        same = [e for e in snap.els if e.role == loc.role and not e.offscreen and e.enabled and e.rect[2] > e.rect[0]
                and not (loc.within and name_score(loc.within, e.group) < 0.75)]
        same.sort(key=lambda e: (e.rect[1], e.rect[0]))
        focused = [e for e in same if e.focused]
        if loc.nth:
            return Found(el=same[loc.nth - 1], score=0.9) if loc.nth <= len(same) else Found(near=same[:5])
        if len(same) == 1 or len(focused) == 1:
            return Found(el=(focused or same)[0], score=0.9)
        return Found(twins=same[:9], score=0.9)
    scored: list[tuple[float, El]] = []
    for e in snap.els:
        if not e.name and not (e.value and loc.name):
            continue
        s = name_score(loc.name or "", e.name, loc.exact)
        if s == 0.0 and e.value and e.role in ("textbox", "combobox"):
            s = name_score(loc.name or "", e.value, loc.exact) * 0.8
        if s == 0.0:
            continue
        if family:
            if e.role == loc.role:
                s += 0.06
            elif e.role in family:
                s += 0.02
            else:
                continue
        elif e.interactive:
            s += 0.05          # no role given: a button named Save beats a label named Save
        elif e.role in ("pane", "window", "group", "custom", "titlebar"):
            s -= 0.2
        if loc.within and name_score(loc.within, e.group) < 0.75:
            continue
        if e.offscreen:
            s -= 0.12
        if not e.enabled:
            s -= 0.05
        w, h = e.rect[2] - e.rect[0], e.rect[3] - e.rect[1]
        if w <= 0 or h <= 0:
            s -= 0.3
        scored.append((s, e))
    if not scored:
        return Found(near=_nearest(snap, loc))
    scored.sort(key=lambda p: -p[0])
    top = scored[0][0]
    if top < 0.6:
        return Found(near=[e for _, e in scored[:5]])
    twins = [e for s, e in scored if top - s < 0.035]
    twins = _dedupe_nested(twins)
    if loc.nth:
        twins.sort(key=lambda e: (e.rect[1], e.rect[0]))
        if 1 <= loc.nth <= len(twins):
            return Found(el=twins[loc.nth - 1], score=top)
        return Found(twins=twins, score=top)
    if len(twins) == 1:
        return Found(el=twins[0], score=top)
    twins.sort(key=lambda e: (e.rect[1], e.rect[0]))
    return Found(twins=twins[:9], score=top)


def _dedupe_nested(els: list[El]) -> list[El]:
    """A list item and the text inside it share a name; they are one target, not twins.
    Keep the interactive (or the outer) one when one rectangle contains the other."""
    keep: list[El] = []
    for e in els:
        merged = False
        for i, k in enumerate(keep):
            if _contains(k.rect, e.rect) or _contains(e.rect, k.rect):
                better = e if (e.interactive and not k.interactive) else k
                keep[i] = better
                merged = True
                break
        if not merged:
            keep.append(e)
    return keep


def _contains(a, b, slack: int = 3) -> bool:
    return a[0] - slack <= b[0] and a[1] - slack <= b[1] and a[2] + slack >= b[2] and a[3] + slack >= b[3]


def _nearest(snap: Snapshot, loc: Locator) -> list[El]:
    want = _norm(loc.name or "")
    if not want:
        return []
    pool = [(fuzz.partial_ratio(want, _norm(e.name)), e) for e in snap.els if e.name and e.interactive and not e.offscreen]
    pool.sort(key=lambda p: -p[0])
    return [e for s, e in pool[:5] if s >= 55]
