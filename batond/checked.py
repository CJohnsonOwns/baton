"""Opt-in checked queues and local procedure hints. Never auto-play a hint."""
from pathlib import Path
import json
import re
import threading
from . import uia, views
from .executor import build_steps, Halt

_path = Path(__file__).resolve().parents[1] / 'data' / 'procedures.json'
_lock = threading.Lock()


def procedure(name, action='show', it=None, result=None):
    if not re.fullmatch('[a-zA-Z][a-zA-Z0-9_-]{0,47}', name):
        raise ValueError('Use a short procedure label with letters, digits, hyphens or underscores')
    with _lock:
        data = json.loads(_path.read_text('utf8')) if _path.exists() else {}
        if action == 'show':
            return json.dumps(data.get(name, 'No such procedure'), ensure_ascii=False)
        if action == 'forget':
            data.pop(name, None)
        elif action == 'record':
            record = data.setdefault(name, dict(stops=[], steps=[], successes=0))
            bad = next((s for s in it.steps if s.status != 'done'), None)
            if bad or result['status'] != 'done' or it.amendments:
                record['stops'] = (record['stops'] + [dict(step=bad.n if bad else None,
                       status=result['status'], intervention=bool(it.amendments))])[-8:]
            else:
                outline = []
                for s in it.steps:
                    item = dict(action=s.do, checks=list(s.expect or {}), review=bool(s.commit or s.by_user))
                    if s.seen:
                        item['role'] = s.seen['role']
                        # Only retain short, simple UI labels. Never store inputs or raw receipts.
                        label = s.seen['name']
                        if item['role'] in ('button','menuitem','checkbox','radio') and re.fullmatch(
                                r'[A-Za-z][A-Za-z -]{0,39}', label or ''):
                            item['label'] = label
                    outline.append(item)
                record['steps'] = outline
                record['successes'] += 1
        else:
            raise ValueError('action must be show or forget')
        tmp = _path.with_suffix('.tmp')
        tmp.write_text(json.dumps(data, indent=2), 'utf8')
        tmp.replace(_path)
        return 'OK'


def execute(ex, goal, steps, view, changes_only, wait_for_stable, timeout, remember, **more):
    _, pin, (scope, interactive), _ = views.baseline(view)
    if not 0.4 <= timeout <= 30:
        raise ValueError('settling timeout must be between 0.4 and 30 seconds')
    if remember:
        procedure(remember)
    for step in build_steps(steps):
        if step.do in ('open', 'focus') or any(loc and loc.point for loc in (step.target, step.to)):
            raise ValueError('Use ordinary run for open, focus or coordinates, then refresh look')
    windows = {h for h, _, _ in uia.top_windows()}

    def observe(it, result):
        def guard():
            ex._check_pin()
            if ex._abort():
                raise Halt('blocked', 'observation interrupted')
        lines = []
        try:
            guard()
            stable = True
            if wait_for_stable and result['status'] == 'done':
                snap, stable = views.settle(pin[0], timeout, guard)
            else:
                snap = uia.snapshot(pin[0])
            guard()
            if more.get('sight') is not None:
                more['sight'].show(snap)
            if not stable:
                lines.append('Settling timed out. Recheck before continuing.')
            lines.append(views.render(snap, scope, interactive, view, changes=changes_only))
        except Halt as exc:
            lines.append(str(exc.reason))
            stable = False
        for h, title, app in uia.top_windows():
            if h not in windows:
                lines.append(f'New window: {title[:90]} ({app}) #{h}. Inspect with look before targeting.')
        result['observation'] = '\n'.join(lines)
        if remember:
            procedure(remember, 'record', it, result if stable else dict(status='unsettled'))
    return ex.run(goal, steps, pin=pin, observe=observe, **more)

