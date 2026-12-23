// Draws the stage. Every piece of text here comes from a model or from the screen, so it
// goes in with textContent, never as markup.
const $ = (id) => document.getElementById(id);
const ICON = {
  check: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M3.5 8.5l3 3 6-7"/></svg>',
  play: '<svg viewBox="0 0 16 16" fill="currentColor"><path d="M5 3.2v9.6L13 8z"/></svg>',
  pause: '<svg viewBox="0 0 16 16" fill="currentColor"><rect x="4" y="3.5" width="3" height="9" rx="1"/><rect x="9" y="3.5" width="3" height="9" rx="1"/></svg>',
  stop: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M4.5 4.5l7 7M11.5 4.5l-7 7"/></svg>',
  dot: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="8" cy="8" r="3.6"/></svg>',
  now: '<svg viewBox="0 0 16 16" fill="currentColor"><circle cx="8" cy="8" r="4.2"/></svg>',
  skip: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M4 8h8"/></svg>',
  ear: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M8 2.5v7M5 6v1a3 3 0 006 0V6M8 12v1.5"/></svg>',
  hand: '<svg viewBox="0 0 16 16" fill="currentColor"><path d="M3 2.5l9.5 5-4 1.2-1.3 4z"/></svg>',
};
const GLYPH = { running: 'play', paused: 'pause', waiting_go: 'hand', blocked: 'stop', cancelled: 'stop', done: 'check', interrupted: 'ear', watching: 'now' };
const STEP_ICON = { done: 'check', active: 'now', pending: 'dot', skipped: 'skip', blocked: 'stop' };

let state = { queue: null, notes: [], bubble: null, ear: { state: 'off', text: '', key: '' }, marks: [], hints: [], layers: [], viewBox: null, card: null, timers: [], floor: 0, mode: '' };
let cursor = { x: 300, y: 300, here: true };

function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
}
function replay(node, cls) {          // restart a CSS animation on a node
  node.classList.remove(cls);
  void node.offsetWidth;
  node.classList.add(cls);
}

// ---- the checklist. Steps are kept by number, so a step that is already on screen is updated
// in place and only a new one animates in (plans now arrive a step at a time). ----
let qGen = null;
let qStatus = null;
const stepEls = new Map();

function renderQueue(q) {
  const card = $('queue');
  if (!q) { card.hidden = true; qGen = null; return; }
  const list = $('q-steps');
  if (q.gen !== qGen) {
    qGen = q.gen;
    qStatus = null;
    stepEls.clear();
    list.replaceChildren();
    if (!card.hidden) { card.style.animation = 'none'; void card.offsetWidth; card.style.animation = ''; }
  }
  card.hidden = false;
  card.dataset.status = q.status;
  if (q.status !== qStatus) {
    qStatus = q.status;
    const g = $('q-glyph');
    g.innerHTML = ICON[GLYPH[q.status] || 'play'];
    replay(g, 'flip');
  }
  $('q-goal').textContent = q.goal;
  $('q-who').textContent = q.who || '';       // another session's, or an errand for one; nothing for what you asked for yourself
  $('q-who').hidden = !q.who;
  const done = q.steps.filter((s) => s.status === 'done' || s.status === 'skipped').length;
  $('q-count').textContent = q.status === 'watching' ? '' : q.steps.length ? `${done}/${q.steps.length}` : '';
  $('q-bar').firstElementChild.style.width = q.steps.length ? `${(100 * done) / q.steps.length}%` : '0';
  const note = $('q-note');
  note.hidden = !q.note;
  note.textContent = q.note || '';

  q.steps.forEach((s, i) => {
    let row = stepEls.get(s.n);
    if (!row) {
      const li = el('li', 'enter');
      li.style.animationDelay = `${Math.min(i, 6) * 45}ms`;
      row = { li, mk: el('span', 'mk'), say: el('span', 'say'), status: null };
      li.append(row.mk, row.say);
      list.append(li);
      stepEls.set(s.n, row);
    }
    if (row.status !== s.status) {
      const first = row.status === null;
      row.status = s.status;
      row.li.className = (first ? 'enter ' : '') + s.status;
      row.mk.innerHTML = ICON[STEP_ICON[s.status] || 'dot'];
      if (!first && (s.status === 'done' || s.status === 'blocked')) replay(row.mk, 'pop');
    }
    const kids = [document.createTextNode(s.say)];
    if (s.commit && s.status !== 'done' && s.status !== 'skipped') kids.push(el('span', 'lock', 'GO'));
    if (s.detail) kids.push(el('small', null, s.detail));
    const sig = `${s.say}|${s.detail}|${s.commit}|${s.status}`;
    if (row.sig !== sig) { row.sig = sig; row.say.replaceChildren(...kids); }
  });
  for (const [n, row] of stepEls) if (!q.steps.some((s) => s.n === n)) { row.li.remove(); stepEls.delete(n); }

  const key = (state.ear && state.ear.key) || '';
  const foot = $('q-foot');
  foot.replaceChildren();
  const say = (parts) => parts.forEach((p) => foot.append(typeof p === 'string' ? document.createTextNode(p) : p));
  const kbd = () => el('kbd', null, key);
  if (q.status === 'paused') say(key ? ['Carries on when your hand is still. Tap ', kbd(), ' to carry on now, or say “stop”.'] : ['Carries on when your hand is still.']);
  else if (q.status === 'waiting_go') say(key ? ['Say “go”, tap ', kbd(), ', or click it yourself.'] : ['Click it yourself to confirm.']);
  else if (q.status === 'running') say(key ? ['Touch the mouse to pause. Hold ', kbd(), ' to talk.'] : ['Touch the mouse to pause.']);
  else if (q.status === 'blocked') say(['Working out another way.']);
  else if (q.status === 'interrupted') say(['Heard you. Working out what to do.']);
  foot.hidden = !foot.childNodes.length;
}

let noteCount = 0;
function renderNotes(notes) {
  const card = $('notes');
  notes = notes || [];
  card.hidden = !notes.length;
  $('n-list').replaceChildren(...notes.map((n, i) => {
    const li = el('li', (n.done ? 'done' : '') + (i >= noteCount ? ' enter' : ''));
    const mk = el('span', 'mk');
    if (n.done) mk.innerHTML = ICON.check;
    li.append(mk, el('span', null, n.text));
    return li;
  }));
  noteCount = notes.length;
}

function renderMarks(marks) {
  $('marks').replaceChildren(...(marks || []).filter((m) => m.kind !== 'quiet').map((m) => {     // quiet: worked on, but not worth a ring (a brush stroke)
    const d = el('div', `mark ${m.kind || 'target'}`);
    const pad = m.kind === 'circle' ? 8 : 5;
    Object.assign(d.style, { left: `${m.box.x - pad}px`, top: `${m.box.y - pad}px`, width: `${m.box.w + pad * 2}px`, height: `${m.box.h + pad * 2}px` });
    if (m.label) d.append(el('span', 'tag', m.label));
    return d;
  }));
}
// ---- the checklist steps aside when the work is underneath it ----
// It lives top right. When the next control would be under it, it moves to the first corner that is clear of
// that control and of everything else this job has touched, and stays there until the job is over.
const CORNERS = ['tr', 'tl', 'br', 'bl'];
let corner = 'tr';
let touched = [];
let wayGen = null;
function cornerBox(c, h) {
  const w = 340, x = c[1] === 'r' ? innerWidth - 22 - w : 22, y = c[0] === 't' ? 22 : innerHeight - 70 - h;
  return { x: x - 12, y: y - 12, w: w + 24, h: h + 24 };
}
const overlap = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
function setCorner(c) {
  const s = $('rail').style;
  corner = c;
  s.left = c[1] === 'l' ? '22px' : 'auto';
  s.right = c[1] === 'l' ? 'auto' : '22px';
  s.top = c[0] === 't' ? '22px' : 'auto';
  s.bottom = c[0] === 't' ? 'auto' : '70px';
}
function makeWay() {
  const rail = $('rail');
  const q = state.queue;
  if (!q) { touched = []; wayGen = null; if (corner !== 'tr') setCorner('tr'); return; }
  if (q.gen !== wayGen) { wayGen = q.gen; touched = touched.slice(-4); }      // the next queue of a job is mostly about the same window
  const now = (state.marks || []).filter((m) => m.kind !== 'circle' && m.kind !== 'box').map((m) => m.box)
    .filter((b) => b.x < innerWidth && b.y < innerHeight && b.x + b.w > 0 && b.y + b.h > 0);                     // only what is on this screen
  if (!now.length || !rail.offsetHeight) return;
  const h = Math.max(rail.offsetHeight, 120);
  const hits = (c, boxes) => boxes.some((b) => overlap(cornerBox(c, h), b));
  if (hits(corner, now)) {
    const sheet = $('sheet').hidden ? [] : [$('sheet').getBoundingClientRect()].map((r) => ({ x: r.x, y: r.y, w: r.width, h: r.height }));
    const free = CORNERS.filter((c) => c !== corner && !hits(c, [...now, ...sheet]));
    const to = free.find((c) => !hits(c, touched)) || free[0];
    if (to) {                                                       // nowhere is clear of a control as big as the screen: stay
      const was = rail.getBoundingClientRect();
      setCorner(to);
      const is = rail.getBoundingClientRect();
      if (!matchMedia('(prefers-reduced-motion: reduce)').matches) {
        rail.animate([{ transform: `translate(${was.x - is.x}px, ${was.y - is.y}px)` }, { transform: 'none' }], { duration: 420, easing: 'cubic-bezier(0.3, 0.9, 0.25, 1)' });
      }
    }
  }
  for (const b of now) if (!touched.some((t) => t.x === b.x && t.y === b.y && t.w === b.w && t.h === b.h)) touched.push(b);
  touched = touched.slice(-24);
}function renderHints(hints) {
  $('hints').replaceChildren(...(hints || []).map((h, i) => {
    const d = el('div', h.big ? 'hint big' : 'hint', String(h.n));
    Object.assign(d.style, { left: `${h.box.x}px`, top: `${h.box.y}px`, animationDelay: `${Math.min(i, 40) * 8}ms` });
    return d;
  }));
}

const SVG_OK = new Set(['g', 'path', 'rect', 'circle', 'ellipse', 'line', 'polyline', 'polygon', 'text', 'tspan', 'defs', 'marker', 'lineargradient', 'radialgradient', 'stop', 'title']);
function cleanSvg(markup) {
  const doc = new DOMParser().parseFromString(`<svg xmlns="http://www.w3.org/2000/svg">${markup}</svg>`, 'image/svg+xml');
  if (doc.querySelector('parsererror')) return null;
  const walk = (node) => {
    for (const child of [...node.children]) {
      if (!SVG_OK.has(child.localName.toLowerCase())) { child.remove(); continue; }
      for (const a of [...child.attributes]) {
        const name = a.name.toLowerCase();
        if (name.startsWith('on') || name === 'style' || ((name === 'href' || name === 'xlink:href') && !a.value.startsWith('#'))) child.removeAttribute(a.name);
      }
      walk(child);
    }
  };
  walk(doc.documentElement);
  return doc.documentElement;
}

function renderLayers(layers, viewBox) {
  const svg = $('layers');
  if (viewBox) svg.setAttribute('viewBox', viewBox.join(' '));
  const kids = [];
  for (const layer of layers || []) {
    const root = cleanSvg(layer.svg || '');
    if (!root) continue;
    const g = document.createElementNS('http://www.w3.org/2000/svg', 'g');
    for (const c of [...root.childNodes]) g.append(document.importNode(c, true));
    kids.push(g);
  }
  svg.replaceChildren(...kids);
}

// ---- a card: a fuller answer, built from plain blocks (cards.py checks them) ----
const NUMERIC = /^[-+]?[^\d\s-]{0,3}\s?[\d][\d.,\s]*\s?(%|[a-zA-Z°/]{0,6})$/;
function shortNumber(v) {
  return Number.isInteger(v) ? v.toLocaleString('en-US') : v.toLocaleString('en-US', { maximumFractionDigits: 2 });
}
const BLOCK = {
  text: (b) => el('p', 'b-text', b.text),
  list: (b) => { const n = el('ul', 'b-list'); n.append(...b.list.map((t) => el('li', null, t))); return n; },
  steps: (b) => { const n = el('ol', 'b-steps'); n.append(...b.steps.map((t) => el('li', null, t))); return n; },
  facts: (b) => {
    const n = el('dl', 'b-facts');
    for (const [k, v] of b.facts) n.append(el('dt', null, k), el('dd', null, v));
    return n;
  },
  table: (b) => {
    const n = el('table', 'b-table');
    const { head, rows } = b.table;
    const wide = Math.max(head.length, ...rows.map((r) => r.length));
    const right = [...Array(wide).keys()].map((c) => rows.length > 0 && rows.every((r) => !r[c] || NUMERIC.test(r[c])));
    const line = (cells, tag) => {
      const tr = el('tr');
      for (let c = 0; c < wide; c += 1) tr.append(el(tag, right[c] ? 'num' : null, cells[c] || ''));
      return tr;
    };
    if (head.length) { const h = el('thead'); h.append(line(head, 'th')); n.append(h); }
    const body = el('tbody');
    body.append(...rows.map((r) => line(r, 'td')));
    n.append(body);
    return n;
  },
  bars: (b) => {
    const n = el('div', 'b-bars');
    const most = Math.max(...b.bars.map((r) => Math.abs(r[1])), 1e-9);
    b.bars.forEach(([label, v, note], i) => {
      const track = el('span', 'track');
      const fill = el('i', v < 0 ? 'minus' : null);
      fill.style.width = `${(100 * Math.abs(v)) / most}%`;
      fill.style.animationDelay = `${120 + i * 45}ms`;
      track.append(fill);
      n.append(el('span', 'l', label), track, el('span', 'v', note || `${shortNumber(v)}${b.unit ? (/^[%°]/.test(b.unit) ? '' : ' ') + b.unit : ''}`));
    });
    return n;
  },
};
let sheetId = null;
let sheetTimer = null;
function renderSheet(card) {
  const s = $('sheet');
  clearTimeout(sheetTimer);
  if (!card) {
    if (!s.hidden) {
      s.classList.add('out');
      sheetTimer = setTimeout(() => { s.hidden = true; s.classList.remove('out'); tellHandle(); }, 200);
    }
    sheetId = null;
    tellHandle();
    return;
  }
  if (card.id === sheetId) return;
  sheetId = card.id;
  s.className = '';
  s.hidden = false;
  $('s-title').textContent = card.title;
  $('s-body').replaceChildren(...card.blocks.map((b) => {
    const kind = Object.keys(BLOCK).find((k) => k in b);
    const box = el('div', 'block');
    if (b.title) box.append(el('h2', null, b.title));
    if (kind) box.append(BLOCK[kind](b));
    return box;
  }));
  // Nothing in a card scrolls (clicks and the wheel go through it), so it makes itself fit instead.
  const tooTall = () => s.offsetHeight > innerHeight - 120;
  if (tooTall()) s.classList.add('dense');
  if (tooTall()) s.classList.add('wide');
  if (s.scrollHeight > s.clientHeight + 4) s.classList.add('over');
  replay(s, 'rise');
  tellHandle();
}

// ---- timers: a small ring that empties, clipped to the side of the icon ----
const chips = new Map();
let tickTimer = null;
const ROUND = 2 * Math.PI * 6;
function clock(ms) {
  const s = Math.max(0, Math.ceil(ms / 1000));
  if (s >= 3600) return `${Math.floor(s / 3600)}h ${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}m`;
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}
function renderTimers(timers) {
  timers = timers || [];
  for (const [id, c] of chips) if (!timers.some((t) => t.id === id)) { c.root.remove(); chips.delete(id); }
  for (const t of timers) {
    let c = chips.get(t.id);
    if (!c) {
      const root = el('div', 'chip');
      root.innerHTML = '<svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="6"/><circle class="left" cx="8" cy="8" r="6" transform="rotate(-90 8 8)"/></svg>';
      c = { root, ring: root.querySelector('.left'), name: el('span', 'n'), time: el('span', 't') };
      c.ring.style.strokeDasharray = ROUND;
      root.append(c.name, c.time);
      root.addEventListener('click', () => { if (c.t.ringing) clicked('timer'); });
      chips.set(t.id, c);
    }
    c.t = t;
    c.root.classList.toggle('ringing', !!t.ringing);
    c.name.textContent = t.ringing ? '' : t.name;
    c.name.hidden = !t.name || !!t.ringing;
    $('chips').append(c.root);
  }
  tick();
}
function tick() {                              // once a second, and only while there is a timer to show
  clearTimeout(tickTimer);
  if (!chips.size) return;
  const now = Date.now();
  for (const { t, ring, time } of chips.values()) {
    time.textContent = t.ringing ? 'Dismiss' : clock(t.ends - now);
    ring.style.strokeDashoffset = t.ringing ? 0 : ROUND * (1 - Math.min(1, Math.max(0, (t.ends - now) / (t.total * 1000))));
  }
  tickTimer = setTimeout(tick, 1000 - (now % 1000) + 5);
}
// ---- what is going on out of sight, and what is waiting its turn: the same kind of chip, with a small turning arc or a dot ----
const others = new Map();
// Who is waiting for the screen, in a few words.
function waiting(line) {
  const names = [...new Set(line)];
  if (line.length === 1) return `${names[0]} is waiting`;
  return names.length === 2 && line.length === 2 ? `${names[0]} and ${names[1]} are waiting` : `${line.length} sessions are waiting`;
}
function renderJobs(jobs, next, errand, line) {
  const rows = [...(errand ? [{ id: 'errand', name: `Errand for ${errand.who}`, kind: 'back long' }] : []),
    ...(line && line.length ? [{ id: 'line', name: waiting(line), kind: 'next long' }] : []), ...(jobs || []).map((j) => ({ ...j, kind: 'back' })), ...(next || []).map((j) => ({ ...j, kind: 'next' }))];
  for (const [id, root] of others) if (!rows.some((r) => r.id === id)) { root.remove(); others.delete(id); }
  for (const r of rows) {
    let root = others.get(r.id);
    if (!root) {
      root = el('div', `chip ${r.kind}`);
      root.innerHTML = r.kind.startsWith('back') ? '<svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="6"/><circle class="left" cx="8" cy="8" r="6"/></svg>' : '<svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="6"/></svg>';
      root.append(el('span', 'n'));
      others.set(r.id, root);
    }
    root.querySelector('.n').textContent = r.name;
    $('chips').append(root);
  }
}
const ringing = () => (state.timers || []).some((t) => t.ringing);
function clicked(what) { if (window.baton) window.baton.click(what); }

// ---- the dock: the icon at the top of the screen, and what comes out of it ----
const STAYS_ON = { dictating: 'Dictating. Say “stop dictating” to finish', watching: 'Watching. Say “done” to finish' };
let floorTimer = null;
let pillText = '';
let replyText = '';
let replyTimer = null;
let wasListening = false;
let dressed = false;            // it has a look, so another one is a change worth showing
let thinkingSince = 0;          // when somebody began to think (thinking.py); 0 = nobody is
let thinkTimer = null;

function setPill(text, flowing) {
  if (text === pillText) return;
  pillText = text;
  const wrap = $('p-wrap');
  const t = $('p-text');
  if (!text) { wrap.style.width = '0px'; return; }
  t.textContent = text;
  if (!flowing) replay(t, 'swap');          // words arriving as you speak just grow; no flicker
  wrap.style.width = `${t.offsetWidth}px`;
}
function tail(text, max) {                  // the newest words matter most while you are talking
  if (text.length <= max) return text;
  const cut = text.slice(text.length - max);
  return `…${cut.slice(cut.indexOf(' ') + 1)}`;
}

function setReply(text, tone) {
  if (text === replyText) return;
  replyText = text;
  const r = $('reply');
  clearTimeout(replyTimer);
  if (!text) {
    r.classList.add('out');
    replyTimer = setTimeout(() => { r.hidden = true; r.classList.remove('out'); }, 200);
    return;
  }
  r.classList.remove('out');
  r.dataset.tone = tone;
  r.hidden = false;
  r.style.animation = 'none';
  void r.offsetWidth;
  r.style.animation = '';
  const words = text.split(/\s+/).filter(Boolean);
  const pace = Math.min(34, 900 / Math.max(words.length, 1));     // a long answer still lands in about a second
  $('r-text').replaceChildren(...words.map((w, i) => {
    const s = el('span', 'w', i < words.length - 1 ? `${w} ` : w);
    s.style.animationDelay = `${140 + i * pace}ms`;
    return s;
  }));
}

function renderDock() {
  const ear = state.ear || {};
  const b = state.bubble;
  const q = state.queue;
  let mode = ear.state === 'off' ? 'off' : 'idle';
  let pill = '';
  let reply = '';
  let tone = 'ok';
  let flowing = false;
  if (ear.state === 'listening') {
    mode = 'listening';
    // A rough live guess while you talk; the accurate model replaces it when you let go.
    flowing = !!ear.text && wasListening;
    pill = ear.text ? tail(ear.text, 64) : 'Listening';
  } else if (ear.state === 'thinking') {
    mode = 'thinking';
    pill = ear.text ? `“${ear.text}”` : 'Got it';
  } else if (b && b.text) {
    tone = b.tone || 'act';
    mode = { act: 'acting', wait: 'waiting', hear: 'thinking', ok: 'done', warn: 'warn', ring: 'ring' }[tone] || 'acting';
    if ((tone === 'ok' || tone === 'warn') && b.text.length > 30) { reply = b.text; mode = tone === 'warn' ? 'warn' : 'reply'; }
    else pill = b.text;
  } else if (q && q.status === 'running') {
    mode = 'acting';
  } else if (state.mode) {
    mode = 'steady';
    pill = STAYS_ON[state.mode] || state.mode;
  }
  // The floor is yours: for a few seconds you can simply speak, with no key and no phrase.
  const open = (state.floor || 0) - Date.now();
  clearTimeout(floorTimer);
  if (open > 0) {
    floorTimer = setTimeout(renderDock, open + 20);
    if (mode === 'idle') { mode = 'open'; pill = 'Go ahead, I’m listening'; }
  }
  // Latched on with the talk key: the same glow, for as long as it lasts, with nothing written beside it.
  $('dock').classList.toggle('open', (open > 0 || !!state.mic) && !state.mode);
  // Somebody is thinking: that shows at once, whatever else is going on, and after a moment it is written there too.
  const thinks = mode !== 'listening' && mode !== 'ring' && (mode === 'thinking' || !!state.thinking);
  thinkingSince = thinks ? thinkingSince || Date.now() : 0;
  clearTimeout(thinkTimer);
  if (thinks && !pill && !reply) {
    const early = 900 - (Date.now() - thinkingSince);
    if (early > 0) thinkTimer = setTimeout(renderDock, early + 20);
    else pill = !state.thinking || state.thinking === 'Baton' ? 'Thinking' : `${state.thinking} is thinking`;
  }
  const dock = $('dock');
  dock.dataset.mode = mode;
  dock.classList.toggle('thinks', thinks);
  Voice.ponder(thinks && cursor.here);
  dock.classList.toggle('away', !cursor.here);
  wasListening = mode === 'listening' && !!ear.text;
  setPill(pill, flowing);
  setReply(reply, tone);
  if (state.look) { Voice.wear(state.look, dressed && cursor.here); dressed = true; }
  tellHandle();
}

// ---- where the dock sits. Drag the icon to move it; double-click it to send it back to the
// top centre. The spot is kept as fractions of the screen, so it means the same on every display. ----
const HOME_Y = 28;          // the icon's centre, in px from the top, when it has never been moved
const HALF = 19;            // half the width of the resting icon
let dockPos = null;         // { fx, fy } or null for home
let anchor = { x: 0, y: HOME_Y };
let drag = null;
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

function placeDock() {
  const dock = $('dock');
  const W = innerWidth;
  const H = innerHeight;
  const x = dockPos ? clamp(dockPos.fx * W, 26, W - 26) : W / 2;
  const y = dockPos ? clamp(dockPos.fy * H, HOME_Y, H - HOME_Y) : HOME_Y;
  anchor = { x, y };
  const side = x < W * 0.25 ? 'left' : x > W * 0.75 ? 'right' : 'centre';
  const up = y > H * 0.6;
  dock.dataset.side = side;
  dock.classList.toggle('up', up);
  const s = dock.style;
  s.left = side === 'right' ? 'auto' : `${side === 'left' ? x - HALF : x}px`;
  s.right = side === 'right' ? `${W - x - HALF}px` : 'auto';
  s.top = up ? 'auto' : `${y - 18}px`;
  s.bottom = up ? `${H - y - 18}px` : 'auto';
  // How wide the pill and the reply may grow before they would leave the screen.
  const room = side === 'centre' ? 2 * Math.min(x, W - x) - 24 : (side === 'left' ? W - x : x) + HALF - 12;
  s.setProperty('--room', `${Math.max(180, Math.round(room))}px`);
  tellHandle();
}

// Tell the window which spots may be clicked: it lets every click through except there.
let handleTimers = [];
function sendHandle() {
  if (!window.baton) return;
  const spots = [];
  const spot = (node, pad, extra) => {
    const r = node.getBoundingClientRect();
    if (r.width) spots.push({ x: r.left - pad, y: r.top - pad, w: r.width + pad * 2, h: r.height + pad * 2, ...extra });
  };
  if (!$('dock').classList.contains('away') || drag) {
    spot(ringing() ? $('pill') : $('orb'), ringing() ? 0 : 7, { dragging: !!(drag && drag.moved) });
    for (const c of chips.values()) if (c.t.ringing) spot(c.root, 2);
  }
  if (state.card && !$('sheet').hidden) spot($('s-close'), 6);
  window.baton.handles(spots);
}
function tellHandle() {                       // now, and again once the pill has finished resizing
  sendHandle();
  handleTimers.forEach(clearTimeout);
  handleTimers = [180, 420].map((ms) => setTimeout(sendHandle, ms));
}

function endDrag(save, up) {
  if (!drag) return;
  const moved = drag.moved;
  if (up && !moved && ringing()) clicked('timer');
  drag = null;
  const dock = $('dock');
  dock.classList.remove('dragging');
  if (moved) {
    replay(dock, 'dropped');
    if (save && window.baton) window.baton.setDockPos(dockPos);
  }
  tellHandle();
}
function setUpDrag() {
  const pill = $('pill');
  pill.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    drag = { id: e.pointerId, dx: e.clientX - anchor.x, dy: e.clientY - anchor.y, sx: e.clientX, sy: e.clientY, moved: false };
    pill.setPointerCapture(e.pointerId);
    e.preventDefault();
  });
  pill.addEventListener('pointermove', (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    if (!drag.moved) {
      if (Math.hypot(e.clientX - drag.sx, e.clientY - drag.sy) < 4) return;   // a click, not a drag
      drag.moved = true;
      $('dock').classList.add('dragging');
    }
    dockPos = { fx: clamp((e.clientX - drag.dx) / innerWidth, 0, 1), fy: clamp((e.clientY - drag.dy) / innerHeight, 0, 1) };
    placeDock();
  });
  pill.addEventListener('pointerup', () => endDrag(true, true));
  pill.addEventListener('pointercancel', () => endDrag(true));
  pill.addEventListener('lostpointercapture', () => endDrag(true));
  pill.addEventListener('dblclick', () => {
    dockPos = null;
    placeDock();
    replay($('dock'), 'dropped');
    if (window.baton) window.baton.setDockPos(null);
  });
  $('s-close').innerHTML = ICON.stop;
  $('s-close').addEventListener('click', () => clicked('card'));
  addEventListener('resize', placeDock);
  addEventListener('blur', () => endDrag(true));
}

const last = {};
function changed(name, value) {
  const key = JSON.stringify(value);
  if (last[name] === key) return false;
  last[name] = key;
  return true;
}

function render() {
  if (changed('queue', [state.queue, state.ear && state.ear.key])) renderQueue(state.queue);
  if (changed('notes', state.notes)) renderNotes(state.notes);
  if (changed('marks', state.marks)) renderMarks(state.marks);
  if (changed('hints', state.hints)) renderHints(state.hints);
  if (changed('layers', [state.layers, state.viewBox])) renderLayers(state.layers, state.viewBox);
  if (changed('card', state.card)) renderSheet(state.card);
  makeWay();
  if (changed('timers', state.timers)) renderTimers(state.timers);
  const errand = state.queue && state.queue.who ? null : state.errand;        // while its checklist is up, that says whose it is
  if (changed('jobs', [state.jobs, state.next, state.timers, errand, state.line])) renderJobs(state.jobs, state.next, errand, state.line);
  renderDock();
}

setUpDrag();
placeDock();
if (window.baton) {
  window.baton.onState((s) => { state = s; render(); });
  window.baton.onVoice(Voice.hear);
  window.baton.onCursor((c) => { const was = cursor.here; cursor = c; if (was !== c.here) renderDock(); });
  window.baton.onDockPos((p) => { if (!drag) { dockPos = p; placeDock(); } });
} else {
  // Opened in a plain browser: draw a pretend desktop and a pretend moment, to judge the look.
  // #dock=0.1,0.9 parks the icon somewhere else (fractions of the page), as a drag would.
  const mode = new URLSearchParams(location.search).get('demo') || 'running';
  const at = (new URLSearchParams(location.hash.slice(1)).get('dock') || '').split(',').map(Number);
  if (at.length === 2 && at.every(Number.isFinite)) { dockPos = { fx: at[0], fy: at[1] }; placeDock(); }
  const bd = $('backdrop');
  bd.hidden = false;
  bd.innerHTML = '<div class="w" style="left:60px;top:70px;width:620px;height:430px"><i style="left:20px;top:20px;width:200px;height:16px"></i><i style="left:20px;top:60px;width:560px;height:36px"></i><i style="left:20px;top:120px;width:150px;height:34px"></i><i style="left:190px;top:120px;width:150px;height:34px"></i><i style="left:20px;top:180px;width:560px;height:200px"></i></div><div class="w dark" style="left:420px;top:330px;width:520px;height:330px"><i style="left:20px;top:20px;width:180px;height:16px"></i><i style="left:20px;top:60px;width:470px;height:36px"></i><i style="left:20px;top:120px;width:120px;height:34px"></i></div>';
  const box = (x, y, w, h) => ({ x, y, w, h });
  const base = {
    viewBox: [0, 0, innerWidth, innerHeight], notes: [{ text: 'Tidying the Downloads folder', done: true }, { text: 'Invoices go to Documents\\Invoices', done: false }],
    ear: { state: 'idle', text: '', key: 'Right Ctrl' }, hints: [], layers: [],
    marks: [{ id: 't0', kind: 'target', box: box(250, 190, 150, 34) }],
    bubble: { text: 'Click “Night light”', tone: 'act' },
    queue: { gen: 1, goal: 'Turn on night light', status: 'running', note: '', steps: [
      { n: 1, say: 'Open display settings', status: 'done', detail: '' },
      { n: 2, say: 'Click “Night light”', status: 'active', detail: '' },
      { n: 3, say: 'Check that it is on', status: 'pending', detail: '' },
    ] },
  };
  const quiet = { ...base, marks: [], queue: null, notes: [], bubble: null, card: null, timers: [], floor: 0, mode: '' };
  const timer = (id, name, left, total, on) => ({ id, name, ends: Date.now() + left * 1000, total, ringing: !!on });
  const card = (title, blocks) => ({ ...quiet, card: { id: title, title, blocks } });
  const modes = {
    running: base,
    chart: { ...card('Rain in the first half of the year', [{ bars: [['January', 88, '88 mm'], ['February', 64, '64 mm'], ['March', 51.5, '52 mm'], ['April', 42, '42 mm'], ['May', 37, '37 mm']], unit: '' },
      { text: 'January had the most, and every month after it less than the one before.' }]), timers: [timer(1, '', 412, 600)] },
    clouds: card('Cloud types, highest to lowest', [{ table: { head: ['Cloud', 'Height', 'Looks like'], rows: [['Cirrus', 'above 6 km', 'feathers'], ['Cirrocumulus', 'above 6 km', 'ripples'], ['Altocumulus', '2 to 6 km', 'tufts'], ['Altostratus', '2 to 6 km', 'a grey veil'], ['Cumulus', 'below 2 km', 'cotton wool'], ['Stratus', 'below 2 km', 'a flat sheet']] } },
      { title: 'Try it', steps: ['Look for the highest cloud you can see.', 'Decide whether it has edges.', 'Find it on the list above.'] }]),
    help: card('Things you can say', [{ facts: [['Windows', '“Put Chrome on my left monitor” · “Minimize Paint” · “Snap this to the right half” · “Put it back”'], ['Layouts', '“Save this layout as work” · “Work layout”'], ['Open', '“Open Notepad” · “Go to YouTube” · “Sound settings”'], ['Search', '“Google easy bread recipes” · “Search YouTube for lo-fi”'], ['Click', '“Click Save” · “Show numbers”, then “twelve”'], ['Read', '“Scroll down” · “Keep scrolling”, then “faster”, “slower”, “stop”'], ['Write', '“Type hello there” · “Start dictating”, then “scratch that”, “stop dictating”'], ['Sound', '“Volume thirty” · “Mute” · “Next song”'], ['Time', '“Timer for ten minutes” · “Remind me in an hour to check the oven”'], ['Teach', '“Watch me”, do it, “done”, then “call that morning setup”'], ['Again', '“Do that again” · “Show that chart again” · “What did we do today?”'], ['Stop', '“Stop”, “wait” or “skip”, any time']] }, { text: 'Join them up: “Open Notepad and put it on my left monitor.” Anything else goes to your AI.' }]),
    long: card('A long one', [...Array(8).keys()].map((i) => ({ title: `Part ${i + 1}`, list: [...Array(12).keys()].map((k) => `Line ${k + 1} of a list that is far too long for one screen`) }))),
    timers: { ...quiet, timers: [timer(1, '', 95, 180), timer(2, 'Check the oven', 7320, 10800)] },
    ringing: { ...quiet, bubble: { text: 'Check the oven', tone: 'ring' }, timers: [timer(1, 'Check the oven', 0, 600, true), timer(2, '', 95, 180)] },
    dictating: { ...quiet, mode: 'dictating' },
    watching: { ...quiet, mode: 'watching', queue: { gen: -1, goal: 'Watching you', status: 'watching', note: 'Say “done” when you’re finished', steps: [4, 5, 6, 7].map((n) => ({ n, say: ['Open LibreOffice', 'Click “Layout”', 'Fill in Page width', 'Click “Export page”'][n - 4], status: 'done', detail: '' })) } },
    rooms: { ...quiet, jobs: [{ id: 'b1', name: 'Next solar eclipse' }, { id: 'b2', name: 'Shopping list' }], next: [{ id: 'n0', name: 'Open the calculator' }] },
    errand: { ...base, notes: [], marks: [], bubble: null, errand: { id: 'e1', who: 'Codex', goal: 'Make a new booking and save it' }, line: ['Claude Code'],
      queue: { ...base.queue, who: 'Errand for Codex', goal: 'Fill in the new booking', steps: [
        { n: 1, say: 'Fill in the name', status: 'done', detail: '' }, { n: 2, say: 'Choose the Garden room', status: 'active', detail: '' }, { n: 3, say: 'Save the booking', status: 'pending', detail: '' }] } },
    line: { ...base, notes: [], marks: [], bubble: null, line: ['Codex', 'Claude Code'], queue: { ...base.queue, who: 'Claude Code' } },
    between: { ...quiet, errand: { id: 'e1', who: 'Claude Code', goal: 'Make a new booking and save it' }, line: ['Codex', 'Codex', 'Claude Code'], timers: [timer(1, '', 95, 180)] },
    sentback: { ...quiet, bubble: { text: 'Not finished. Back to Claude Code', tone: 'warn' } },
    open: { ...quiet, floor: Date.now() + 60000 },
    mic: { ...quiet, mic: true },
    talking: { ...quiet, mic: true },
    sentence: { ...quiet, mic: true, ear: { state: 'listening', text: 'Open the browser and put it on my left monitor', key: 'Right Ctrl' } },
    asking: { ...quiet, floor: Date.now() + 60000, bubble: { text: 'I can see two reports. Did you mean the draft or the final one?', tone: 'ok' } },
    numbers: { ...quiet, hints: [box(80, 190, 150, 34), box(250, 190, 150, 34), box(80, 130, 560, 36), box(440, 450, 120, 34), box(440, 390, 470, 36)].map((b2, i) => ({ n: i + 9, box: b2, big: true })) },
    all: { ...base, card: { id: 'x', title: 'Rain in the first half of the year', blocks: [{ bars: [['January', 88, '88 mm'], ['February', 64, '64 mm']] }] }, timers: [timer(1, '', 95, 180)] },
    idle: quiet,
    paused: { ...base, bubble: { text: 'You have the mouse', tone: 'wait' }, queue: { ...base.queue, status: 'paused', note: 'You have the mouse' } },
    blocked: { ...base, marks: [], bubble: { text: 'Stopped: could not find “Night light”', tone: 'warn' }, hints: [{ n: 1, box: box(80, 190, 150, 34) }, { n: 2, box: box(250, 190, 150, 34) }],
      queue: { ...base.queue, status: 'blocked', note: '', steps: [base.queue.steps[0], { n: 2, say: 'Click “Night light”', status: 'blocked', detail: 'could not find “Night light”. Closest: “Night mode”' }, base.queue.steps[2]] } },
    listening: { ...quiet, ear: { state: 'listening', text: '', key: 'Right Ctrl' } },
    thinking: { ...quiet, ear: { state: 'thinking', text: 'Open display settings and turn on night light.', key: 'Right Ctrl' } },
    // &at=0.4 holds the spark still at that part of its round
    pondering: { ...quiet, mic: true, thinking: 'Baton' },
    opus: { ...quiet, mic: true, thinking: 'Opus 5.6' },
    reply: { ...quiet, bubble: { text: 'Night light is on now, and it will switch itself off at sunrise tomorrow.', tone: 'ok' } },
    done: { ...base, marks: [], bubble: { text: 'Done', tone: 'ok' }, queue: { ...base.queue, status: 'done', steps: base.queue.steps.map((s) => ({ ...s, status: 'done' })) },
      layers: [{ id: 'a', svg: '<path d="M520 420 C 600 380, 660 300, 420 230" fill="none" stroke="#ff6a13" stroke-width="3" stroke-linecap="round"/><text x="530" y="446" fill="#ff6a13" font-size="15" font-weight="700" font-family="Segoe UI">this switch</text>' }] },
  };
  state = modes[mode] || base;
  cursor = { x: 330, y: 212, here: true };
  render();
  if (new URLSearchParams(location.search).has('dark')) bd.style.background = '#15171c';
  if (['thinking', 'pondering', 'opus'].includes(mode) && new URLSearchParams(location.search).has('at')) {
    thinkingSince = new URLSearchParams(location.search).has('bare') ? Date.now() + 1e6 : 1;      // &bare: before it is written there
    render();
    setTimeout(() => Voice.pose(Number(new URLSearchParams(location.search).get('at'))), 700);
  }
  if (mode === 'talking' || mode === 'sentence') {        // &look=ribbon picks a look, &at=1.3 holds one moment still
    const ask = new URLSearchParams(location.search);
    if (ask.get('look')) Voice.wear(ask.get('look'));
    const tape = document.createElement('script');
    tape.src = 'demo-voice.js';
    tape.onload = () => setTimeout(() => {
      if (ask.has('at')) { Voice.hold(window.DEMO_VOICE, Number(ask.get('at'))); return; }
      let i = 0;
      setInterval(() => { Voice.hear(window.DEMO_VOICE[i % window.DEMO_VOICE.length]); i += 1; }, 20);
    }, 600);
    document.body.append(tape);
  }
}
