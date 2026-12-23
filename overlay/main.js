// Baton overlay: one see-through, click-through window per display. It only draws what the
// daemon's stage says. It never takes focus, and clicks go straight through it except on a few
// small spots: the icon's grab handle (to drag it), a card's X, and a timer that is ringing.
const { app, BrowserWindow, screen, ipcMain } = require('electron');
const path = require('path');
const fs = require('fs');
const http = require('http');

const DAEMON = process.env.BATON_URL || 'http://127.0.0.1:8377';
const HIDE_FROM_CAPTURE = process.env.BATON_HIDE_FROM_CAPTURE === '1';

// The overlay must never put a dialog in the user's face. Anything unexpected is logged and
// survived; if it is truly broken the daemon restarts it.
process.on('uncaughtException', (err) => { console.error('overlay error:', err && err.stack ? err.stack : err); });
process.on('unhandledRejection', (err) => { console.error('overlay rejection:', err); });

app.commandLine.appendSwitch('disable-renderer-backgrounding');
app.commandLine.appendSwitch('disable-background-timer-throttling');
if (!app.requestSingleInstanceLock()) app.quit();

const wins = new Map(); // display.id -> { win, display, ready }
let lastState = null;
let queueDisplayId = null;
let queueGen = null;
let cardDisplayId = null;
let cardId = null;
let failures = 0;

function makeWindow(display) {
  const b = display.bounds;
  const win = new BrowserWindow({
    x: b.x, y: b.y, width: b.width, height: b.height - 1, // 1px short, so Windows never treats us as a fullscreen app
    transparent: true, frame: false, resizable: false, movable: false, minimizable: false, maximizable: false,
    skipTaskbar: true, focusable: false, hasShadow: false, show: false, alwaysOnTop: true,
    backgroundColor: '#00000000',
    webPreferences: { preload: path.join(__dirname, 'preload.js'), backgroundThrottling: false },
  });
  win.setAlwaysOnTop(true, 'screen-saver');
  win.setIgnoreMouseEvents(true);
  win.setVisibleOnAllWorkspaces(true);
  if (HIDE_FROM_CAPTURE) win.setContentProtection(true);
  const entry = { win, display, ready: false, handles: [], hot: false };
  win.loadFile(path.join(__dirname, 'index.html'));
  win.webContents.once('did-finish-load', () => {
    if (win.isDestroyed()) return; // the displays changed while this page was still loading
    entry.ready = true;
    win.showInactive();
    win.webContents.send('dock-pos', dockPos);
    push(entry);
    sendCursor(true);
  });
  win.on('closed', () => { entry.ready = false; });
  wins.set(display.id, entry);
}

// Windows reports display changes in bursts (and for things as small as the taskbar moving).
// Only rebuild when the layout really differs, and only once per burst.
let layoutKey = '';
let rebuildTimer = null;
function currentLayout() {
  return screen.getAllDisplays().map((d) => `${d.id}:${d.bounds.x},${d.bounds.y},${d.bounds.width},${d.bounds.height},${d.scaleFactor}`).join('|');
}
function rebuild() {
  layoutKey = currentLayout();
  for (const { win } of wins.values()) if (!win.isDestroyed()) win.destroy();
  wins.clear();
  for (const d of screen.getAllDisplays()) makeWindow(d);
}
function rebuildSoon() {
  clearTimeout(rebuildTimer);
  rebuildTimer = setTimeout(() => { if (currentLayout() !== layoutKey) rebuild(); }, 400);
}

// The daemon speaks in physical screen pixels (what Windows UI Automation reports).
// Electron lays out in scaled units, so convert each rectangle for the window it lands in.
function toLocal(rect, display) {
  const dip = screen.screenToDipRect(null, { x: rect[0], y: rect[1], width: rect[2] - rect[0], height: rect[3] - rect[1] });
  return { x: dip.x - display.bounds.x, y: dip.y - display.bounds.y, w: dip.width, h: dip.height };
}

function push(entry) {
  if (!entry.ready || !lastState || entry.win.isDestroyed()) return;
  const d = entry.display;
  const px = screen.dipToScreenRect(null, d.bounds);
  const s = lastState;
  entry.win.webContents.send('state', {
    rev: s.rev,
    queue: queueDisplayId === d.id ? s.queue : null,
    notes: queueDisplayId === d.id || (queueDisplayId === null && d.id === screen.getPrimaryDisplay().id) ? s.notes : [],
    bubble: s.bubble,
    ear: s.ear,
    marks: (s.marks || []).map((m) => ({ ...m, box: toLocal(m.rect, d) })),
    hints: (s.hints || []).map((h) => ({ ...h, box: toLocal(h.rect, d) })),
    layers: s.layers || [],
    card: cardDisplayId === d.id ? s.card : null,
    timers: s.timers || [],
    jobs: s.jobs || [],
    next: s.next || [],
    errand: s.errand || null,
    line: s.line || [],
    thinking: s.thinking || '',
    floor: s.floor || 0,
    mic: !!s.mic,
    mode: s.mode || '',
    look: s.look || '',
    viewBox: [px.x, px.y, px.width, px.height],
  });
}

function onState(s) {
  lastState = s;
  const gen = s.queue ? s.queue.gen : null;
  if (gen !== queueGen) {
    queueGen = gen;
    if (gen !== null) queueDisplayId = screen.getDisplayNearestPoint(screen.getCursorScreenPoint()).id;
  }
  const card = s.card ? s.card.id : null;       // a card opens on the screen you are using, and stays there
  if (card !== cardId) {
    cardId = card;
    if (card !== null) cardDisplayId = screen.getDisplayNearestPoint(screen.getCursorScreenPoint()).id;
  }
  if (!wins.has(cardDisplayId)) cardDisplayId = screen.getPrimaryDisplay().id;     // its screen was unplugged
  if (queueDisplayId !== null && !wins.has(queueDisplayId)) queueDisplayId = null;
  if (queueDisplayId === null) queueDisplayId = screen.getDisplayNearestPoint(screen.getCursorScreenPoint()).id;
  for (const e of wins.values()) push(e);
}

// How the voice sounds this instant, many times a second: only to the screen the icon is on.
function onVoice(levels) {
  const e = wins.get(cursorDisplay);
  if (e && e.ready && !e.win.isDestroyed()) e.win.webContents.send('voice', levels);
}

async function follow() {
  for (;;) {
    try {
      const res = await fetch(`${DAEMON}/stage`, { headers: { accept: 'text/event-stream' } });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      failures = 0;
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let i;
        while ((i = buf.indexOf('\n\n')) >= 0) {
          const chunk = buf.slice(0, i);
          buf = buf.slice(i + 2);
          const line = chunk.split('\n').find((l) => l.startsWith('data:'));
          if (!line) continue;
          try {
            const m = JSON.parse(line.slice(5));
            if (m.voice) onVoice(m.voice); else onState(m);
          } catch { /* skip a bad frame */ }
        }
      }
    } catch { /* daemon not up yet, or gone */ }
    failures += 1;
    if (failures > 20) { app.quit(); return; } // the daemon is gone; don't linger as an orphan
    await new Promise((r) => setTimeout(r, 1000));
  }
}

// The icon sits on whichever display the cursor is on.
let cursorDisplay = null;
function sendCursor(force, point) {
  const here = screen.getDisplayNearestPoint(point || screen.getCursorScreenPoint()).id;
  if (here === cursorDisplay && !force) return;
  cursorDisplay = here;
  for (const [id, e] of wins) {
    if (!e.ready || e.win.isDestroyed()) continue;
    e.win.webContents.send('cursor', { here: id === here });
  }
}

// The whole overlay lets clicks through to whatever is underneath, except on the few spots the page
// reports as clickable. Instead of sitting in the path of every mouse movement (a hook), we
// glance at where the cursor is: lazily when it is far from them, every frame when it is close.
// While Baton itself is driving the mouse they are all off, so its clicks can never land on one.
function watchHandle(p) {
  const driving = !!(lastState && lastState.queue && lastState.queue.status === 'running');
  let near = false;
  for (const e of wins.values()) {
    if (!e.ready || e.win.isDestroyed()) continue;
    let hot = false;
    for (const r of e.handles) {
      const x = p.x - e.display.bounds.x;
      const y = p.y - e.display.bounds.y;
      const dx = Math.max(r.x - x, 0, x - (r.x + r.w));
      const dy = Math.max(r.y - y, 0, y - (r.y + r.h));
      hot = hot || !!r.dragging || (!driving && dx === 0 && dy === 0);
      if (r.dragging || (dx < 200 && dy < 200)) near = true;
    }
    if (hot !== e.hot) {
      e.hot = hot;
      e.win.setIgnoreMouseEvents(!hot);
    }
  }
  return near;
}
function trackCursor() {
  const tick = () => {
    let near = false;
    try {
      const p = screen.getCursorScreenPoint();
      sendCursor(false, p);
      near = watchHandle(p);
    } catch (err) { console.error('cursor watch:', err); }
    setTimeout(tick, near ? 16 : 70);
  };
  tick();
}

// Where the user dropped the icon, as fractions of the screen; null = top centre.
const POS_FILE = path.join(process.env.BATON_HOME || path.join(__dirname, '..'), 'data', 'dock.json');
let dockPos = null;
try {
  const p = JSON.parse(fs.readFileSync(POS_FILE, 'utf8'));
  if (p && Number.isFinite(p.fx) && Number.isFinite(p.fy)) dockPos = { fx: p.fx, fy: p.fy };
} catch { /* never moved */ }
ipcMain.on('dock-pos', (ev, pos) => {
  dockPos = pos && Number.isFinite(pos.fx) && Number.isFinite(pos.fy)
    ? { fx: Math.min(1, Math.max(0, pos.fx)), fy: Math.min(1, Math.max(0, pos.fy)) } : null;
  try { fs.writeFileSync(POS_FILE, JSON.stringify(dockPos)); } catch (err) { console.error('dock position not saved:', err); }
  for (const e of wins.values()) {
    if (e.ready && !e.win.isDestroyed() && e.win.webContents !== ev.sender) e.win.webContents.send('dock-pos', dockPos);
  }
});
ipcMain.on('handles', (ev, rects) => {
  for (const e of wins.values()) {
    if (!e.win.isDestroyed() && e.win.webContents === ev.sender) {
      e.handles = (Array.isArray(rects) ? rects : []).filter((r) => r && [r.x, r.y, r.w, r.h].every(Number.isFinite));
    }
  }
});
ipcMain.on('overlay-click', (_ev, what) => {
  const body = JSON.stringify({ click: String(what) });
  const req = http.request(`${DAEMON}/overlay`, { method: 'POST', headers: { 'content-type': 'application/json', 'content-length': Buffer.byteLength(body) } });
  req.on('response', (res) => res.resume());
  req.on('error', (err) => console.error('click not delivered:', err.message));
  req.end(body);
});

app.whenReady().then(() => {
  rebuild();
  screen.on('display-added', rebuildSoon);
  screen.on('display-removed', rebuildSoon);
  screen.on('display-metrics-changed', rebuildSoon);
  // Some fullscreen apps push topmost windows down; reassert our place now and then.
  setInterval(() => { for (const { win } of wins.values()) if (!win.isDestroyed()) win.setAlwaysOnTop(true, 'screen-saver'); }, 4000);
  trackCursor();
  follow();
});
app.on('window-all-closed', () => {});
