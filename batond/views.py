"""Compact observations. Keep only fingerprints between calls, never UIA handles."""
import secrets
import threading
import time
import re
from collections import Counter, OrderedDict
from hashlib import blake2b
from . import uia

_lock = threading.Lock()
_history = OrderedDict()


def controls(snap, scope, interactive):
    if scope not in ('document', 'window'):
        raise ValueError("scope must be document or window")
    depth = None
    for e in snap.els:
        if depth is not None and e.depth <= depth:
            depth = None
        if e.role == 'document' and not e.offscreen:
            depth = e.depth
        if scope == 'document' and depth is None:
            continue
        if e.offscreen or e.role == 'window':
            continue
        if e.interactive or (not interactive and e.name and
                             (e.role in uia.CONTAINERS or e.role == 'text')):
            yield e


def loading(snap):
    return any(not e.offscreen and
               (e.role == 'progressbar' and e.value not in ('100', '100%')
                or re.match(r'^(loading|please wait|working)(?:[.…\s]*$|[.…])| loading$', e.name, re.I)
                or e.name.lower().endswith(' loading'))
               for e in snap.els)


def identity(hwnd):
    return hwnd, uia.window_pid(hwnd)


def baseline(token):
    with _lock:
        entry = _history.get(token)
        if not entry or time.monotonic() - entry[0] > 900:
            raise ValueError('unknown or expired view, call look again')
        return entry


def render(snap, scope='window', interactive=False, since='', limit=150, changes=False):
    key = identity(snap.hwnd)
    mode = scope, interactive
    old = Counter()
    if since:
        _, other, previous, counts = baseline(since)
        if key != other or previous != mode:
            raise ValueError('view window or filters changed, request a fresh look')
        if changes:
            old = counts.copy()
    elif changes:
        raise ValueError('changes_only requires since=<view token>')
    token = secrets.token_hex(12)
    counts = Counter()
    lines = [f'window "{snap.title[:90]}" ({snap.app}) view={token}']
    added = 0
    for e in controls(snap, scope, interactive):
        data = (e.role, e.name, e.group, e.value, e.focused, e.enabled, e.state)
        digest = blake2b(repr(data).encode('utf8', 'replace'), digest_size=16).digest()
        counts[digest] += 1
        if old[digest]:
            old[digest] -= 1
            continue
        added += 1
        if added <= limit:
            lines.append(e.line())
    if changes:
        lines.append(f'{added} new or changed, {sum(old.values())} removed or replaced')
    if not counts and scope == 'document':
        lines.append('No matching document controls. Try scope=window.')
    if added > limit or snap.truncated:
        lines.append('Observation truncated. Use narrower filters or everything=true.')
    with _lock:
        _history[token] = time.monotonic(), key, mode, counts
        while len(_history) > 48:
            _history.popitem(last=False)
    return '\n'.join(lines)


def settle(hwnd, timeout, guard):
    end = time.monotonic() + timeout
    last = start = None
    while True:
        guard()
        snap = uia.snapshot(hwnd)
        now = time.monotonic()
        sig = (snap.title, tuple((e.role, e.name, e.state, e.enabled, e.value, e.focused)
                                 for e in snap.els if not e.offscreen))
        if not snap.els or loading(snap) or sig != last:
            start = now
            last = sig
        elif now - start >= .35:
            return snap, True
        if now >= end:
            return snap, False
        time.sleep(.12)

