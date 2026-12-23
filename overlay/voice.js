// The icon moves with the voice. Thirteen numbers arrive fifty times a second while someone is talking to
// Baton (voice/glow.py: loudness, then twelve bands from chest to hiss) and become light around the icon.
// Three looks (batond/looks.py): "eclipse", "ribbon" and "ripples". And while somebody is thinking, a spark runs around
// its rim. Nothing runs here while it is quiet.
const Voice = (() => {
  const PAD = 48;                                  // room around the icon for the light, in px
  const REACH = 27;                                // the furthest it can throw
  const LOOKS = ['eclipse', 'ribbon', 'ripples'];
  const ORANGE = '255, 106, 19';
  const WARM = '255, 176, 120';
  const canvas = document.getElementById('aura');
  const g = canvas.getContext('2d');
  const pill = document.getElementById('pill');
  const bars = [...document.querySelectorAll('#orb i')];
  const calm = matchMedia('(prefers-reduced-motion: reduce)');

  let look = LOOKS[0];
  let target = new Float32Array(13);
  const v = new Float32Array(13);                  // what is drawn: jumps up with the voice, falls back softly
  let slow = 0;                                    // loudness a moment ago: a jump above it is a new syllable
  let since = 1;                                   // seconds since the last one
  let heard = 0;
  let raf = 0;
  let last = 0;
  let t = 0;
  let waves = [];
  let showing = 0;                                 // the timer of a demonstration
  let minding = false;                             // somebody is thinking
  let mind = 0;                                    // how much of that shows: it comes and goes softly
  let orbit = 0;                                   // where the spark is, in rounds
  let posed = false;                               // it is held still, to be looked at

  function hear(levels) {                          // the real voice: it cuts a demonstration short
    clearInterval(showing);
    feel(levels);
  }
  function feel(levels) {
    for (let i = 0; i < 13; i += 1) target[i] = ((levels[i] || 0) / 100) ** 1.7;
    heard = performance.now();
    if (!raf && target.some((x) => x > 0)) { last = heard; raf = requestAnimationFrame(frame); }
  }

  // Somebody has begun to think, or has stopped.
  function ponder(on) {
    if (on && !minding && mind < 0.02) orbit = 0.5;                            // it sets off from the top
    minding = on;
    if (on && !raf) { last = performance.now(); raf = requestAnimationFrame(frame); }
  }
  const speaking = () => v[0] > 0.004 || waves.length > 0 || target[0] > 0;

  function frame(ms) {
    if (ms - last < (speaking() ? 6.5 : 14)) { raf = requestAnimationFrame(frame); return; }       // 120 pictures a second are plenty, whatever the screen can do
    const dt = Math.min(0.05, (ms - last) / 1000);
    last = ms;
    if (ms - heard > 250) target.fill(0);          // the voice stopped arriving
    step(dt);
    draw();
    if (speaking() || minding || mind > 0.02) raf = requestAnimationFrame(frame);
    else rest();
  }
  function rest() {
    raf = 0;
    v.fill(0);
    slow = 0;
    mind = 0;
    g.clearRect(0, 0, canvas.width, canvas.height);
    hush();
  }
  let loud = false;                                // the bars are the voice right now
  function hush() {
    loud = false;
    document.getElementById('dock').classList.remove('voiced');
    pill.style.removeProperty('--heat');
    for (const b of bars) b.style.height = '';
  }

  function step(dt) {
    t += dt;
    since += dt;
    mind += ((minding && !speaking() ? 1 : 0) - mind) * (1 - Math.exp(-dt / 0.12));
    orbit += dt / (1.15 * Math.sqrt(pill.offsetWidth / 36) ** 0.8);             // a longer way round takes a little longer
    const up = 1 - Math.exp(-dt / 0.022);
    const down = 1 - Math.exp(-dt / 0.13);
    for (let i = 0; i < 13; i += 1) v[i] += (target[i] - v[i]) * (target[i] > v[i] ? up : down);
    slow += (v[0] - slow) * (1 - Math.exp(-dt / 0.16));
    if (v[0] - slow > 0.13 && since > 0.13) {      // a syllable begins
      since = 0;
      waves.push({ age: 0, power: Math.min(1, 0.35 + v[0]), shape: Float32Array.from(v) });
    }
    for (const w of waves) w.age += dt;
    waves = waves.filter((w) => w.age < 0.75);
  }

  // ---- the outline of the icon, as points with the direction that leads away from it. `s` runs from 0 at
  // the bottom up both sides to 1 at the top, so the deep bands hang below and the hiss sits on top. ----
  let outline = null;
  function around(w, h) {
    if (outline && Math.abs(outline.w - w) < 0.5) return outline.pts;
    const r = h / 2;
    const flat = Math.max(0, w - h);
    const total = 2 * flat + 2 * Math.PI * r;
    const n = Math.round(total / 1.6 / 2) * 2;
    const pts = [];
    for (let i = 0; i < n; i += 1) {
      let d = (i / n) * total;                     // clockwise from the bottom centre
      const s = 1 - Math.abs(1 - (2 * d) / total);
      let p;
      if (d < flat / 2) p = [w / 2 - d, h, 0, 1];
      else if ((d -= flat / 2) < Math.PI * r) { const a = Math.PI / 2 + d / r; p = [r + r * Math.cos(a), r + r * Math.sin(a), Math.cos(a), Math.sin(a)]; }
      else if ((d -= Math.PI * r) < flat) p = [r + d, 0, 0, -1];
      else if ((d -= flat) < Math.PI * r) { const a = -Math.PI / 2 + d / r; p = [w - r + r * Math.cos(a), r + r * Math.sin(a), Math.cos(a), Math.sin(a)]; }
      else { d -= Math.PI * r; p = [w - r - d, h, 0, 1]; }
      pts.push({ x: p[0], y: p[1], nx: p[2], ny: p[3], s, seed: (Math.sin(i * 127.1) * 43758.5) % 1 });
    }
    outline = { w, pts };
    return pts;
  }
  function band(from, s) {                         // the spectrum, read smoothly
    const x = 1 + s * 10.999;
    const i = Math.floor(x);
    const f = x - i;
    const k = f * f * (3 - 2 * f);
    return from[i] * (1 - k) + from[i + 1] * k;
  }
  function trace(pts, off) {                       // a soft closed line through the points
    g.beginPath();
    const n = pts.length;
    let ax = pts[n - 1].x + pts[n - 1].nx * off[n - 1];
    let ay = pts[n - 1].y + pts[n - 1].ny * off[n - 1];
    for (let i = 0; i <= n; i += 1) {
      const p = pts[i % n];
      const bx = p.x + p.nx * off[i % n];
      const by = p.y + p.ny * off[i % n];
      if (i === 0) g.moveTo((ax + bx) / 2, (ay + by) / 2);
      else g.quadraticCurveTo(ax, ay, (ax + bx) / 2, (ay + by) / 2);
      ax = bx;
      ay = by;
    }
    g.closePath();
  }

  function draw() {
    const top = canvas.parentNode.getBoundingClientRect();
    const r = pill.getBoundingClientRect();
    const dpr = devicePixelRatio || 1;
    const w = Math.ceil((r.width + 2 * PAD) / 64) * 64;
    const h = Math.ceil(r.height + 2 * PAD);
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
      canvas.style.width = `${w}px`;
      canvas.style.height = `${h}px`;
    }
    canvas.style.left = `${r.left - top.left - PAD}px`;
    canvas.style.top = `${r.top - top.top - PAD}px`;
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, w, h);
    if (speaking()) {
      loud = true;
      document.getElementById('dock').classList.add('voiced');
      pill.style.setProperty('--heat', `${Math.round(75 * v[0])}%`);
      [[1, 4], [5, 8], [9, 12]].forEach(([a, b], i) => {
        let sum = 0;
        for (let k = a; k <= b; k += 1) sum += v[k];
        bars[i].style.height = `${4 + 17 * Math.min(1, (sum / (b - a + 1)) * [1, 1.25, 1.5][i])}px`;
      });
    } else if (loud) hush();
    if (calm.matches && !posed) return;
    g.translate(PAD, PAD);
    const pts = around(r.width, r.height);
    // It may not leave the screen: near an edge the light is squeezed instead of cut off.
    const room = pts.map((p) => {
      let m = REACH;
      if (p.ny < -0.05) m = Math.min(m, (r.top + p.y) / -p.ny);
      if (p.ny > 0.05) m = Math.min(m, (innerHeight - r.top - p.y) / p.ny);
      if (p.nx < -0.05) m = Math.min(m, (r.left + p.x) / -p.nx);
      if (p.nx > 0.05) m = Math.min(m, (innerWidth - r.left - p.x) / p.nx);
      return Math.max(4, m - 1);
    });
    const fit = (d, i) => room[i] * Math.tanh(d / room[i]);
    const wide = Math.min(1, 0.62 + 24 / r.width);       // around a long sentence it keeps lower
    if (speaking()) ({ eclipse, ribbon, ripples })[look](pts, fit, wide);
    if (mind > 0.02) spark(pts, fit);
    g.globalCompositeOperation = 'destination-out';      // nothing shows through the icon itself
    trace(pts, pts.map(() => -0.5));
    g.fill();
    g.globalCompositeOperation = 'source-over';
  }

  function blur(size, colour) {                    // only the glow of the traced shape, not the shape itself
    const far = 4000;
    g.save();
    g.shadowBlur = size * (devicePixelRatio || 1);
    g.shadowColor = colour;
    g.shadowOffsetX = far * (devicePixelRatio || 1);
    g.fillStyle = '#000';
    g.fill();
    g.restore();
  }
  function halo(pts, fit, size, wide) {            // a dark breath so it reads on a white page, then the glow
    const off = pts.map((p, i) => fit((1 + size * (0.35 * v[0] + 0.65 * band(v, p.s))) * wide, i) - 4000);
    const far = pts.map((p, i) => ({ x: p.x, y: p.y, nx: p.nx, ny: p.ny, d: off[i] + 4000 }));
    trace(far.map((p) => ({ x: p.x + p.nx * p.d - 4000, y: p.y + p.ny * p.d, nx: 0, ny: 0 })), off);
    blur(9, `rgba(0, 0, 0, ${0.42 * v[0]})`);
    blur(22, `rgba(${ORANGE}, ${0.85 * v[0]})`);
    blur(9, `rgba(${ORANGE}, ${0.75 * v[0]})`);
  }

  // Thinking: one spark with a long tail, round and round just outside the rim, like a planet around the black disc.
  function spark(pts, fit) {
    const n = pts.length;
    const at = (x, off) => {                       // a point on the way round, in between two points if need be
      const i = Math.floor(x);
      const f = x - i;
      const a = ((i % n) + n) % n;
      const b = (a + 1) % n;
      const da = fit(off, a);
      const db = fit(off, b);
      return [(pts[a].x + pts[a].nx * da) * (1 - f) + (pts[b].x + pts[b].nx * db) * f, (pts[a].y + pts[a].ny * da) * (1 - f) + (pts[b].y + pts[b].ny * db) * f];
    };
    const head = (orbit % 1) * n;
    const tail = Math.round(n * 0.66);
    const OUT = 3.6;
    trace(pts, pts.map((p, i) => fit(OUT, i)));    // the way it goes, faintly, with a dark breath so it reads on a white page
    g.lineWidth = 3.4;
    g.strokeStyle = `rgba(0, 0, 0, ${0.16 * mind})`;
    g.stroke();
    g.lineWidth = 1.2;
    g.strokeStyle = `rgba(${ORANGE}, ${0.34 * mind})`;
    g.stroke();
    g.lineCap = 'round';
    for (const [grow, dim] of [[5, 0.32], [0, 1]]) {                          // its glow, then the spark itself
      for (let k = tail; k > 0; k -= 1) {
        const f = 1 - k / tail;                    // 0 at the end of the tail, 1 at the head
        const [x0, y0] = at(head - k, OUT);
        const [x1, y1] = at(head - k + 1, OUT);
        const hot = dim < 1 ? 0 : Math.max(0, (f - 0.84) / 0.16);
        g.beginPath();
        g.moveTo(x0, y0);
        g.lineTo(x1, y1);
        g.lineWidth = 0.9 + (2.7 + grow) * f * f;
        g.strokeStyle = `rgba(255, ${Math.round(106 + 134 * hot)}, ${Math.round(19 + 205 * hot)}, ${f ** 1.25 * mind * dim})`;
        g.stroke();
      }
    }
    const [x, y] = at(head, OUT);
    const light = g.createRadialGradient(x, y, 0, x, y, 15);
    light.addColorStop(0, `rgba(255, 250, 245, ${mind})`);
    light.addColorStop(0.1, `rgba(255, 238, 222, ${mind})`);
    light.addColorStop(0.2, `rgba(255, 132, 48, ${0.95 * mind})`);
    light.addColorStop(0.42, `rgba(${ORANGE}, ${0.5 * mind})`);
    light.addColorStop(1, `rgba(${ORANGE}, 0)`);
    g.fillStyle = light;
    g.fillRect(x - 15, y - 15, 30, 30);
  }

  // The icon is the black disc; the voice is the corona streaming out from behind it.
  function eclipse(pts, fit, wide) {
    halo(pts, fit, 9, wide);
    const len = pts.map((p, i) => {
      const drift = Math.sin(p.x * 0.17 + p.y * 0.13 - t * 5) + Math.sin(p.x * 0.11 - p.y * 0.29 + t * 7.5) + Math.sin(p.x * 0.41 + p.y * 0.37 + t * 11);
      const streamer = ((drift + 3) / 6) ** 1.6;                          // a few long ones, many short ones
      const fine = 0.55 + 0.45 * Math.sin(p.seed * 60 + t * (8 + 7 * p.seed));
      return fit((Math.min(1.5, 30 * v[0]) + (7 * v[0] + 40 * band(v, p.s)) * (0.16 + 0.84 * streamer) * fine) * wide, i);
    });
    const rays = (from, to, width, colour) => {
      g.beginPath();
      pts.forEach((p, i) => {
        g.moveTo(p.x + p.nx * len[i] * from, p.y + p.ny * len[i] * from);
        g.lineTo(p.x + p.nx * len[i] * to, p.y + p.ny * len[i] * to);
      });
      g.lineWidth = width;
      g.strokeStyle = colour;
      g.stroke();
    };
    g.lineCap = 'butt';
    rays(0.72, 1, 0.7, `rgba(${ORANGE}, 0.45)`);
    rays(0.42, 0.74, 0.85, `rgba(${ORANGE}, 0.8)`);
    rays(0.2, 0.44, 1, `rgba(255, 140, 66, 0.95)`);
    rays(0, 0.22, 1.1, `rgba(255, 226, 205, 0.95)`);
  }

  // At rest one ring; the voice fans it out into a ribbon of threads that sways around the icon.
  const THREADS = 8;
  function ribbon(pts, fit, wide) {
    halo(pts, fit, 5, wide);
    const low = (v[1] + v[2] + v[3] + v[4]) / 4;
    const mid = (v[5] + v[6] + v[7] + v[8]) / 4;
    const high = (v[9] + v[10] + v[11] + v[12]) / 4;
    g.lineJoin = 'round';
    for (let n = 0; n < THREADS; n += 1) {
      const q = n / (THREADS - 1);                 // 0 = the innermost, brightest thread
      const off = pts.map((p, i) => {
        const d = (4 + 9 * q) * low * Math.sin(p.x * 0.085 + p.y * 0.07 - t * 3.6 + q * 1.5)
          + (2 + 8 * q) * mid * Math.sin(p.x * 0.15 - p.y * 0.19 + t * 5.6 + q * 2.3)
          + (1 + 4 * q) * high * Math.sin(p.x * 0.37 + p.y * 0.33 + t * 12 + q * 3);
        return fit(Math.max(-3, (1 + (3 + 9 * q) * v[0] + d) * wide), i);
      });
      trace(pts, off);
      g.lineWidth = 1.5 - 0.75 * q;
      g.strokeStyle = n === 0 ? 'rgba(255, 240, 228, 0.98)' : n === 1 ? `rgba(${WARM}, 0.95)` : `rgba(${ORANGE}, ${1 - 0.62 * q})`;
      g.stroke();
    }
  }

  // Every syllable leaves the icon as a ring that carries the shape of its own sound.
  function ripples(pts, fit, wide) {
    halo(pts, fit, 6, wide);
    for (const w of waves) {
      const f = w.age / 0.75;
      const out = 1 - (1 - f) ** 2.2;
      trace(pts, pts.map((p, i) => fit((1 + 27 * out + 13 * (band(w.shape, p.s) - 0.45) * (1 - 0.6 * f)) * wide, i)));
      g.lineWidth = 0.7 + 2.2 * (1 - f) * w.power;
      g.strokeStyle = `rgba(255, ${Math.round(106 + 130 * Math.max(0, 1 - f * 4))}, ${Math.round(19 + 190 * Math.max(0, 1 - f * 4))}, ${Math.min(1, (1 - f) * 1.25 * w.power)})`;
      g.stroke();
    }
    trace(pts, pts.map((p, i) => fit((0.5 + 8 * band(v, p.s)) * wide, i)));
    g.lineWidth = 1.6;
    g.strokeStyle = `rgba(${ORANGE}, 0.95)`;
    g.stroke();
  }

  // Another look. It shows itself off for a moment, so you can see it without saying anything.
  function wear(name, show) {
    if (!LOOKS.includes(name) || name === look) return;
    look = name;
    clearInterval(showing);
    if (!show) return;
    const began = performance.now();
    showing = setInterval(() => {
      const s = (performance.now() - began) / 1000;
      if (s > 2.4) clearInterval(showing);
      feel(s > 2.4 ? new Array(13).fill(0) : pretend(s));
    }, 20);
  }
  function pretend(s) {                            // four made-up syllables a second
    const beat = Math.max(0, Math.sin(s * Math.PI * 4.2)) ** 0.7 * (0.75 + 0.25 * Math.sin(s * 5));
    return Array.from({ length: 13 }, (_, i) => 100 * beat * (i === 0 ? 1 : 0.55 + 0.45 * Math.sin(i * 0.9 + Math.floor(s * 4.2) * 2.4)));
  }

  // For looking at one moment of it (?demo=talking&at=1.3): the same maths, then it holds still.
  function hold(rows, at) {
    for (let i = 0; i < Math.round(at / 0.02); i += 1) {
      const row = rows[i % rows.length];
      for (let k = 0; k < 13; k += 1) target[k] = (row[k] / 100) ** 1.7;
      step(0.01);
      step(0.01);
    }
    draw();
    setInterval(draw, 100);                        // the icon may still be growing
  }
  function pose(where) {                           // the spark, held still at one part of its round
    cancelAnimationFrame(raf);
    raf = -1;                                      // (nothing else may start it)
    mind = 1;
    posed = true;
    orbit = where;
    draw();
    setInterval(draw, 100);
  }
  return { hear, wear, hold, ponder, pose, LOOKS, get mind() { return mind; }, get look() { return look; }, get awake() { return raf !== 0; }, get level() { return v[0]; } };
})();
