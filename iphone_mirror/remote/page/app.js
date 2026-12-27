'use strict';
/*core: no page in here, tested by test_core.js*/
const SLOP = 8, HOLD_MS = 450, TAP_MS = 350, STEP = 15; // points, ms, ms, 1/120 of a wheel notch
const COAST = 0.998; // of the speed is left after each ms: what iOS scrolling does
const WHEEL_PER_PX = 120 / 125; // one notch scrolls about 125 pixels in a browser on a 125 % screen
const dist = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);

/** The picture on the glass: scale is points per PC pixel, tx/ty where its corner is. */
class View {
  constructor() { this.pc = {w: 1920, h: 1080}; this.stage = {w: 1, h: 1}; this.fit = this.scale = 1; this.tx = this.ty = 0; }
  layout(w, h, keepFit) {
    const zoom = this.scale / this.fit, mid = this.toPc(this.stage.w / 2, this.stage.h / 2);
    this.stage = {w, h};
    if (keepFit) return this.clamp(); // the keyboard came up: the picture must not shrink
    this.fit = Math.min(w / this.pc.w, h / this.pc.h) || 1;
    this.scale = this.fit * zoom;
    this.tx = w / 2 - mid.x * this.scale; this.ty = h / 2 - mid.y * this.scale;
    this.clamp();
  }
  toPc(x, y) {
    return {x: Math.min(Math.max((x - this.tx) / this.scale, 0), this.pc.w - 1),
            y: Math.min(Math.max((y - this.ty) / this.scale, 0), this.pc.h - 1)};
  }
  clamp() {
    const one = (t, size, room) => size <= room ? (room - size) / 2 : Math.min(0, Math.max(room - size, t));
    this.tx = one(this.tx, this.pc.w * this.scale, this.stage.w);
    this.ty = one(this.ty, this.pc.h * this.scale, this.stage.h);
  }
  get zoomed() { return this.scale > this.fit * 1.02; }
  pan(dx, dy) { this.tx += dx; this.ty += dy; this.clamp(); }
  zoom(by, x, y) {
    const s = Math.min(Math.max(this.scale * by, this.fit), Math.max(3, this.fit)), k = s / this.scale;
    this.tx = x - (x - this.tx) * k; this.ty = y - (y - this.ty) * k; this.scale = s;
    this.clamp();
  }
  reveal(p) { // PC pixel p stays away from the edges of the glass
    const one = (t, at, room) => { const m = room * 0.2, on = t + at; return on < m ? t + m - on : on > room - m ? t + room - m - on : t; };
    this.tx = one(this.tx, p.x * this.scale, this.stage.w); this.ty = one(this.ty, p.y * this.scale, this.stage.h);
    this.clamp();
  }
}

/** Fingers -> what the mouse does. host: view, cursor {x,y} in PC pixels, trackpad, send(...events), shown(kind, x, y), later(fn, ms) -> cancel(),
 *  frame(fn(now)) -> cancel(). Finger positions are points inside the stage; now is in ms. */
class Fingers {
  constructor(host) { this.h = host; this.at = new Map(); this.g = null; this.lastTap = null; this.acc = {x: 0, y: 0}; }

  start(id, x, y, now) {
    const coasting = this.stopCoasting();
    this.at.set(id, {x, y});
    if (this.at.size === 1) {
      const p = {x, y}, l = this.lastTap;
      this.g = {kind: 'wait', from: p, last: p, t: now, trail: [], swallow: coasting,
                second: !coasting && !!l && now - l.t < TAP_MS && dist(l, p) < 30};
      this.cancelHold = this.h.later(() => this.hold(), HOLD_MS);
    } else if (this.at.size === 2 && !['drag', 'held', 'done'].includes(this.g.kind)) {
      this.cancelHold();
      const p = this.pair();
      this.g = {kind: 'two', from: p, last: p, t: now, trail: [], swallow: coasting};
    } else if (this.at.size > 2) { this.drop(); this.g.kind = 'done'; }
  }
  pair() {
    const [a, b] = [...this.at.values()];
    return {x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, spread: Math.max(dist(a, b), 1)};
  }
  hold() {
    if (this.g?.kind !== 'wait') return;
    this.g.kind = 'held';
    this.h.shown('hold', this.g.from.x, this.g.from.y);
  }
  /** points: [[id, x, y], ...] of the fingers that moved together */
  move(points, now) {
    for (const [id, x, y] of points) if (this.at.has(id)) this.at.set(id, {x, y});
    const g = this.g, h = this.h;
    if (!g || g.kind === 'done') return;
    if (g.kind === 'two') {
      const p = this.pair(), apart = Math.abs(p.spread - g.from.spread), along = dist(p, g.from);
      if (Math.max(apart, along) < SLOP) return;
      g.kind = apart > along ? 'pinch' : 'wheel';
      this.lockAxis(g, p); g.last = p; g.time = now; this.aim(g);
      return;
    }
    if (g.kind === 'pinch') {
      const p = this.pair();
      h.view.pan(p.x - g.last.x, p.y - g.last.y);
      h.view.zoom(p.spread / g.last.spread, p.x, p.y);
      g.last = p; h.shown('view');
      return;
    }
    const p = this.at.size > 1 && g.kind === 'wheel' ? this.pair() : this.at.values().next().value;
    if (g.kind === 'wait') {
      if (dist(p, g.from) < (h.trackpad ? SLOP / 2 : SLOP)) return;
      this.cancelHold();
      if (g.second) this.beginDrag(p, true);
      else g.kind = h.trackpad ? 'cursor' : h.view.zoomed ? 'pan' : 'wheel';
      this.lockAxis(g, p); g.last = p; g.time = now; this.aim(g);
      return;
    }
    if (g.kind === 'held') {
      if (dist(p, g.from) < SLOP) return;
      this.beginDrag(p, false);
    }
    const dx = p.x - g.last.x, dy = p.y - g.last.y, dt = Math.max(now - (g.time ?? now), 1);
    g.last = p; g.time = now;
    if (g.kind === 'pan') { h.view.pan(dx, dy); h.shown('view'); }
    else if (g.kind === 'wheel') {
      g.trail.push({dx, dy, now});
      this.wheel(g.axis === 'y' ? 0 : -dx, g.axis === 'x' ? 0 : -dy);
    } else if (h.trackpad) this.nudge(dx, dy, dt);
    else if (g.kind === 'drag') this.goto(h.view.toPc(p.x, p.y));
  }
  /** Windows scrolls what is under the pointer: that has to be what is under the finger. */
  aim(g) { if (g.kind === 'wheel' && !this.h.trackpad) this.goto(this.h.view.toPc(g.from.x, g.from.y)); }
  lockAxis(g, p) {
    const dx = Math.abs(p.x - g.from.x), dy = Math.abs(p.y - g.from.y);
    g.axis = dy > dx * 2 ? 'y' : dx > dy * 2 ? 'x' : null;
  }
  nudge(dx, dy, dt) { // slow is exact, fast goes far, and alike at every zoom
    const v = Math.hypot(dx, dy) / dt, gain = (0.6 + 1.6 * Math.min(Math.max((v - 0.1) / 1.1, 0), 1)) / this.h.view.scale;
    const {pc} = this.h.view, c = this.h.cursor;
    this.goto({x: Math.min(Math.max(c.x + dx * gain, 0), pc.w - 1), y: Math.min(Math.max(c.y + dy * gain, 0), pc.h - 1)});
    this.h.view.reveal(this.h.cursor); this.h.shown('view');
  }
  goto(p) {
    const {pc} = this.h.view;
    this.h.cursor = p; this.h.send(['m', (p.x + 0.5) / pc.w, (p.y + 0.5) / pc.h]); this.h.shown('cursor');
  }
  beginDrag(p, second) {
    const g = this.g, h = this.h;
    g.kind = 'drag';
    let start = h.trackpad ? h.cursor : second ? this.lastTap.pc : h.view.toPc(g.from.x, g.from.y);
    // Windows would see tap + press as a double click (maximise, open): 8 pixels on, it does not
    if (second) start = {x: Math.min(Math.max(start.x + 8 * (Math.sign(p.x - g.from.x) || 1), 0), h.view.pc.w - 1), y: start.y};
    this.goto(start);
    h.send(['d', 0]);
    h.shown('drag', g.from.x, g.from.y);
  }
  click(button, x, y, again) {
    const h = this.h, pc = h.trackpad ? h.cursor : again ? this.lastTap.pc : h.view.toPc(x, y);
    this.goto(pc);
    h.send(['d', button], ['u', button]);
    h.shown('tap', x, y);
    return pc;
  }
  end(id, now) {
    if (!this.at.has(id)) return;
    const g = this.g, last = this.at.get(id);
    this.at.delete(id);
    this.cancelHold();
    if (g.kind === 'wait' && !g.swallow) this.lastTap = {...g.from, t: now, pc: this.click(0, g.from.x, g.from.y, g.second)};
    else if (g.kind === 'held') this.click(1, g.from.x, g.from.y);
    else if (g.kind === 'drag') { if (this.at.size) return; this.drop(); }
    else if (g.kind === 'two' && !g.swallow && now - g.t < 400) this.click(1, g.from.x, g.from.y);
    else if (g.kind === 'wheel') this.coast(g, now);
    if (g.kind !== 'wait') this.lastTap = null;
    g.kind = 'done';
    this.h.shown('end');
  }
  drop() { this.cancelHold?.(); if (this.g?.kind === 'drag') this.h.send(['u', 0]); }
  cancel() { this.drop(); this.stopCoasting(); this.at.clear(); this.g = null; this.lastTap = null; this.h.shown('end'); }

  wheel(dx, dy) {
    const k = WHEEL_PER_PX / this.h.view.scale;
    this.acc.x += dx * k; this.acc.y += dy * k;
    const x = Math.abs(this.acc.x) >= STEP ? Math.trunc(this.acc.x) : 0, y = Math.abs(this.acc.y) >= STEP ? Math.trunc(this.acc.y) : 0;
    this.acc.x -= x; this.acc.y -= y;
    if (x || y) this.h.send(['w', x, y]);
  }
  coast(g, now) {
    const trail = g.trail.filter(s => now - s.now < 100);
    if (trail.length < 2) return;
    const span = Math.max(now - trail[0].now, 16);
    let vx = -trail.reduce((s, t) => s + t.dx, 0) / span, vy = -trail.reduce((s, t) => s + t.dy, 0) / span; // points per ms
    if (g.axis === 'y') vx = 0; if (g.axis === 'x') vy = 0;
    let before = now;
    const go = t => {
      const dt = Math.min(Math.max(t - before, 0), 50), k = COAST ** dt; before = t;
      this.wheel(vx * dt, vy * dt); vx *= k; vy *= k;
      this.stop = Math.hypot(vx, vy) > 0.03 ? this.h.frame(go) : null;
    };
    if (Math.hypot(vx, vy) > 0.1) this.stop = this.h.frame(go);
  }
  stopCoasting() { const on = !!this.stop; this.stop?.(); this.stop = null; if (on) this.acc = {x: 0, y: 0}; return on; }
}

/** What turns prev into next, for a PC whose caret is at the end: so many backspaces, then this text. */
const plain = s => s.normalize('NFC').replace(/[\u201c\u201d]/g, '"').replace(/[\u2018\u2019]/g, "'").replace(/\u00a0/g, ' ');
function textChange(prev, next) {
  const a = [...plain(prev)], b = [...plain(next)];
  let i = 0;
  while (i < a.length && i < b.length && a[i] === b[i]) i++;
  return {back: a.length - i, text: b.slice(i).join('')};
}

/** Encryption like gate.Channel: one key and one counter for each direction. */
const S = globalThis.crypto?.subtle, utf8 = new TextEncoder();
const join = (...a) => { const r = new Uint8Array(a.reduce((n, x) => n + x.length, 0)); let o = 0; for (const x of a) { r.set(x, o); o += x.length; } return r; };
const prove = async (secret, ...parts) => new Uint8Array(await S.sign('HMAC', await S.importKey('raw', secret, {name: 'HMAC', hash: 'SHA-256'}, false, ['sign']), join(...parts)));
async function openChannel(secret, nonces) {
  const raw = new Uint8Array(await S.deriveBits({name: 'HKDF', hash: 'SHA-256', salt: nonces, info: utf8.encode('pocketpane v1')},
    await S.importKey('raw', secret, 'HKDF', false, ['deriveBits']), 512));
  const key = (part, use) => S.importKey('raw', part, 'AES-GCM', false, [use]);
  const outKey = await key(raw.slice(0, 32), 'encrypt'), inKey = await key(raw.slice(32), 'decrypt');
  let sent = 0, got = 0;
  const iv = n => { const v = new DataView(new ArrayBuffer(12)); v.setBigUint64(4, BigInt(n)); return v.buffer; };
  return {seal: data => S.encrypt({name: 'AES-GCM', iv: iv(++sent)}, outKey, data), open: data => S.decrypt({name: 'AES-GCM', iv: iv(++got)}, inKey, data)};
}

/** Joins what one message can say: of several moves in a row only the last counts, wheel steps add up. */
function pushEvent(queue, e) {
  const l = queue[queue.length - 1];
  if (l && e[0] === l[0] && (e[0] === 'm' || e[0] === 'pm')) queue[queue.length - 1] = e;
  else if (l && e[0] === 'w' && l[0] === 'w' && e.length === 3) queue[queue.length - 1] = ['w', l[1] + e[1], l[2] + e[2]];
  else if (l && e[0] === 'w' && l[0] === 'w') queue[queue.length - 1] = ['w', e[1], e[2], l[3] + e[3]];
  else queue.push(e);
}
/*end of core*/

if (typeof document !== 'undefined') {
const $ = id => document.getElementById(id), stage = $('stage'), canvas = $('screen'), text = $('text');
const ctx = canvas.getContext('2d', {alpha: false});
const view = new View();
const mods = {ctrl: 0, alt: 0, shift: 0}; // 0 off, 1 for the next key or tap, 2 held down
let line = null, what = 'pc', noteTimer, trackpad = false;
const sender = {push: (...events) => line?.push(events)};
try { trackpad = localStorage.mode === 'trackpad'; } catch {}

const note = (words, ms) => { clearTimeout(noteTimer); $('note').textContent = words; if (ms) noteTimer = setTimeout(() => note(''), ms); };
const cursor = $('cursor');
/** The PC draws its own arrow into the picture; this one is ahead of it while a finger moves it. */
function showCursor() { cursor.style.display = trackpad && what === 'pc' ? '' : 'none'; }
function paint() {
  canvas.style.transform = `translate(${view.tx}px,${view.ty}px) scale(${view.scale})`;
  cursor.style.transform = `translate(${view.tx + fingers.h.cursor.x * view.scale}px,${view.ty + fingers.h.cursor.y * view.scale}px) scale(.7)`;
}
/** Runs fn with the keys that were tapped on the bar held around it. */
function withMods(fn) {
  const once = Object.keys(mods).filter(m => mods[m] === 1);
  sender.push(...once.map(m => ['kd', m])); fn(); sender.push(...once.reverse().map(m => ['ku', m]));
  for (const m of once) setMod(m, 0);
}
function setMod(m, state) {
  if (state === 2) sender.push(['kd', m]); else if (mods[m] === 2) sender.push(['ku', m]);
  mods[m] = state;
  const b = document.querySelector(`[data-mod=${m}]`);
  if (!b) return;
  b.setAttribute('aria-pressed', state > 0); b.toggleAttribute('data-lock', state === 2);
}
const fingers = new Fingers({
  view, cursor: {x: 960, y: 540}, get trackpad() { return trackpad; },
  send(...events) {
    const press = events.some(e => e[0] === 'd');
    if (press) resetText(); // the caret goes elsewhere: earlier words must not be corrected there
    if (press && events.some(e => e[0] === 'u')) withMods(() => sender.push(...events)); else sender.push(...events);
  },
  shown(kind, x, y) {
    const r = $('ring');
    if (kind === 'view' || kind === 'cursor') return paint();
    r.className = '';
    if (kind === 'end' || kind === 'drag') return;
    r.style.left = x + 'px'; r.style.top = y + 'px';
    void r.offsetWidth; // starts the animation again
    r.className = kind;
  },
  later(fn, ms) { const t = setTimeout(fn, ms); return () => clearTimeout(t); },
  frame(fn) { const t = requestAnimationFrame(fn); return () => cancelAnimationFrame(t); },
});
const direct = {at: null}; // the finger or mouse button on the iPhone's picture
const spot = e => { const r = canvas.getBoundingClientRect(), f = (v, a, n) => Math.min(Math.max((v - a) / n, 0), 1); return [f(e.clientX, r.left, r.width), f(e.clientY, r.top, r.height)]; };
// beside the picture is no tap. Close to it is one at its edge: iOS has gestures that start there
const beside = e => { const r = canvas.getBoundingClientRect(), n = 24; return e.clientX < r.left - n || e.clientX > r.right + n || e.clientY < r.top - n || e.clientY > r.bottom + n; };
const place = t => { const r = stage.getBoundingClientRect(); return [t.identifier, t.clientX - r.left, t.clientY - r.top]; };
const on = (name, fn) => stage.addEventListener(name, e => { if (e.target.closest('#ask')) return; e.preventDefault(); if (what === 'pc') fn([...e.changedTouches], performance.now()); }, {passive: false});
on('touchstart', (list, now) => list.forEach(t => fingers.start(...place(t), now)));
on('touchmove', (list, now) => fingers.move(list.map(place), now));
on('touchend', (list, now) => list.forEach(t => fingers.end(t.identifier, now)));
on('touchcancel', () => fingers.cancel());
// a mouse on either picture, a finger on the iPhone's
const BUTTON = {0: 0, 1: 2, 2: 1}; // the browser's number -> ours
stage.addEventListener('pointerdown', e => {
  if (!line?.on || (what === 'pc' && e.pointerType !== 'mouse') || beside(e)) return;
  if (what === 'pc') { if (!(e.button in BUTTON)) return; resetText(); sender.push(['m', ...spot(e)], ['d', BUTTON[e.button]]); }
  else { if (direct.at !== null || e.button) return; direct.at = e.pointerId; const [x, y] = spot(e); fingers.h.cursor = {x: x * view.pc.w, y: y * view.pc.h}; sender.push(['pd', x, y]); } // the keyboard leaves this place in sight
  try { stage.setPointerCapture(e.pointerId); } catch {}
});
stage.addEventListener('pointermove', e => {
  if (what === 'pc') { if (e.pointerType === 'mouse') sender.push(['m', ...spot(e)]); }
  else if (direct.at === e.pointerId) sender.push(['pm', ...spot(e)]);
});
const lift = e => {
  if (what === 'pc') { if (e.pointerType === 'mouse' && e.button in BUTTON) sender.push(['u', BUTTON[e.button]]); }
  else if (direct.at === e.pointerId) { direct.at = null; sender.push(['pu', ...spot(e)]); }
};
stage.addEventListener('pointerup', lift); stage.addEventListener('pointercancel', lift);
stage.addEventListener('wheel', e => {
  e.preventDefault();
  const unit = e.deltaMode ? 40 : 1;
  if (what === 'pc') sender.push(['w', Math.round(e.deltaX * unit), Math.round(e.deltaY * unit)]);
  else sender.push(['w', ...spot(e), -e.deltaY * unit / 850]);
}, {passive: false});
for (const name of ['gesturestart', 'contextmenu', 'dblclick']) document.addEventListener(name, e => e.preventDefault(), {passive: false});
document.addEventListener('touchmove', e => { if (!e.target.closest('#bar, #ask')) e.preventDefault(); }, {passive: false});

// ---- keyboard. The iPhone composes Vietnamese by replacing what it typed; each change is sent as backspaces + new text.
const PAD = ' '.repeat(24); // so that the backspace key has something to delete
let before = PAD;
function resetText() { if (!text.composing) { text.value = before = PAD; text.setSelectionRange(PAD.length, PAD.length); } }
text.addEventListener('compositionstart', () => { text.composing = true; });
text.addEventListener('compositionend', () => { text.composing = false; });
text.addEventListener('beforeinput', e => {
  if (!text.composing && e.inputType.startsWith('delete') && text.value.length <= PAD.length && e.cancelable) {
    e.preventDefault(); withMods(() => sender.push(['b', 1]));
  }
});
text.addEventListener('input', () => {
  const {back, text: added} = textChange(before, text.value);
  before = text.value;
  if (Object.values(mods).some(Boolean) && !back && /^[!-~]$/.test(added)) { withMods(() => sender.push(['k', added.toLowerCase()])); return resetText(); }
  if (back) sender.push(['b', back]);
  if (added) sender.push(['t', added]);
  if (added.endsWith('\n') || (before.length > 2000 && added.endsWith(' ')) || text.value.length < 4) resetText();
});
document.addEventListener('selectionchange', () => { // moving the caret here would not move it on the PC
  const end = text.value.length;
  if (document.activeElement === text && !text.composing && text.selectionStart === text.selectionEnd && text.selectionEnd !== end) text.setSelectionRange(end, end);
});
const NAMED = {Escape: 'esc', Tab: 'tab', ArrowLeft: 'left', ArrowRight: 'right', ArrowUp: 'up', ArrowDown: 'down', Home: 'home', End: 'end', PageUp: 'pageup', PageDown: 'pagedown', Delete: 'delete', Insert: 'insert'};
const WITH_MODS = {Enter: 'enter', Backspace: 'backspace'}; // alone they are text
document.addEventListener('keydown', e => { // a real keyboard
  if (what !== 'pc' || !line?.on || text.composing || e.target.closest?.('#ask')) return;
  const mods = [e.ctrlKey && 'ctrl', e.altKey && 'alt', e.shiftKey && 'shift', e.metaKey && 'win'].filter(Boolean);
  const key = NAMED[e.key] || (mods.length && WITH_MODS[e.key]) || (/^F([1-9]|1[0-2])$/.test(e.key) ? e.key.toLowerCase() : (e.ctrlKey || e.altKey) && !e.getModifierState('AltGraph') && /^[!-~]$/.test(e.key) ? e.key.toLowerCase() : null);
  if (key) { e.preventDefault(); sender.push(['k', [...mods, key].join('+')]); resetText(); }
  else if (document.activeElement !== text && (e.key.length === 1 || e.key === 'Backspace' || e.key === 'Enter')) text.focus({preventScroll: true});
});
text.addEventListener('focus', () => { resetText(); $('kb').setAttribute('aria-pressed', true); });
text.addEventListener('blur', () => $('kb').setAttribute('aria-pressed', false));

// ---- the bar
const PC_KEYS = [['⌨︎', 'Bàn phím', 'kb'], ['', 'Đổi cách điều khiển', 'mode'], ['Esc', 'Esc', 'esc'], ['Tab', 'Tab', 'tab'], ['Ctrl', 'Ctrl', '*ctrl'], ['Alt', 'Alt', '*alt'],
  ['Shift', 'Shift', '*shift'], ['Win', 'Phím Windows', 'win'], ['←', 'Trái', 'left'], ['↑', 'Lên', 'up'], ['↓', 'Xuống', 'down'], ['→', 'Phải', 'right'],
  ['Chép', 'Ctrl+C', 'ctrl+c'], ['Dán', 'Ctrl+V', 'ctrl+v'], ['Hoàn tác', 'Ctrl+Z', 'ctrl+z'], ['Đổi cửa sổ', 'Alt+Tab', 'alt+tab'], ['Màn hình nền', 'Win+D', 'win+d'],
  ['Xóa', 'Delete', 'delete'], ['Quản lý tác vụ', 'Task Manager', 'ctrl+shift+esc']];
const PHONE_KEYS = [['⌨︎', 'Bàn phím', 'kb'], ['Home', 'Màn hình chính', '!home'], ['Đổi app', 'Đổi ứng dụng', '!app_switcher'], ['Trung tâm', 'Trung tâm điều khiển', '!control_center'],
  ['Thông báo', 'Trung tâm thông báo', '!notification_center'], ['Âm −', 'Giảm âm lượng', '!volumeDown'], ['Âm +', 'Tăng âm lượng', '!volumeUp'], ['Khóa', 'Khóa màn hình', '!lock']];
const showMode = () => { if (!$('mode')) return; $('mode').textContent = trackpad ? 'Bàn di' : 'Chạm'; showCursor(); paint(); };
function makeBar() {
$('bar').textContent = '';
for (const [label, name, key] of what === 'pc' ? PC_KEYS : PHONE_KEYS) {
  const b = document.createElement('button');
  b.textContent = label; b.setAttribute('aria-label', name); b.type = 'button';
  b.onmousedown = e => e.preventDefault(); // the keyboard stays open
  if (key === 'kb') { b.id = key; b.setAttribute('aria-pressed', false); b.onclick = () => document.activeElement === text ? text.blur() : text.focus({preventScroll: true}); }
  else if (key === 'mode') {
    b.id = key;
    b.onclick = () => { trackpad = !trackpad; try { localStorage.mode = trackpad ? 'trackpad' : 'touch'; } catch {} showMode();
      note(trackpad ? 'Bàn di: kéo một ngón để đưa con trỏ, chạm để bấm.' : 'Chạm: chạm vào đâu bấm vào đó, vuốt để cuộn, giữ để bấm chuột phải.', 3500); };
  } else if (key[0] === '!') b.onclick = () => sender.push(['h', key.slice(1)]);
  else if (key[0] === '*') { const m = key.slice(1); b.dataset.mod = m; b.setAttribute('aria-pressed', false); b.onclick = () => setMod(m, (mods[m] + 1) % 3); }
  else {
    const press = () => { withMods(() => sender.push(['k', key])); resetText(); };
    let timer = 0, repeated = false;
    const stop = () => clearTimeout(timer);
    b.onclick = () => { if (!repeated) press(); };
    b.onpointerdown = () => { repeated = false; if (/^(left|right|up|down|delete)$/.test(key)) timer = setTimeout(function again() { repeated = true; press(); timer = setTimeout(again, 60); }, 400); };
    b.onpointerup = b.onpointercancel = b.onpointerleave = stop;
  }
  $('bar').append(b);
}
$('bar').hidden = false; showMode();
}

// ---- the glass
const tallest = {}; // height without the keyboard, by width: innerHeight is not reliable for this on iOS
function layout() {
  const v = window.visualViewport, app = $('app');
  const width = Math.round(v.width), full = tallest[width] = Math.max(tallest[width] || 0, v.height);
  const open = v.height < full * 0.8 && document.activeElement === text;
  app.style.height = v.height + 'px'; app.style.transform = `translateY(${v.offsetTop}px)`;
  app.classList.toggle('keys', open);
  view.layout(stage.clientWidth, stage.clientHeight, open);
  if (open) view.reveal(fingers.h.cursor);
  paint();
}
visualViewport.addEventListener('resize', layout); visualViewport.addEventListener('scroll', layout); addEventListener('resize', layout);
let lock = null;
async function stayAwake() { try { if (!lock || lock.released) lock = await navigator.wakeLock.request('screen'); } catch {} }
document.addEventListener('touchend', stayAwake, {passive: true}); // allowed after a touch, and again after coming back

// ---- picture
let decoder = null, format = null, ready = false, screenTurn = 0, asked = 0;
function draw(frame) {
  const w = frame.displayWidth, h = frame.displayHeight, side = screenTurn % 180 !== 0;
  const cw = side ? h : w, ch = side ? w : h;
  if (canvas.width !== cw || canvas.height !== ch) { canvas.width = cw; canvas.height = ch; }
  if (screenTurn) { ctx.save(); ctx.translate(cw / 2, ch / 2); ctx.rotate(screenTurn * Math.PI / 180); ctx.drawImage(frame, -w / 2, -h / 2); ctx.restore(); }
  else ctx.drawImage(frame, 0, 0);
  frame.close();
}
function newDecoder() {
  try { decoder?.close(); } catch {}
  const mine = decoder = new VideoDecoder({output: draw, error() { if (mine === decoder) askKey(); }});
  decoder.configure({codec: format.codec, optimizeForLatency: true}); // Annex B: every key frame carries its settings
}
function askKey() { ready = false; const now = performance.now(); if (now - asked > 400) { asked = now; line?.say({k: 1}); } }
function picture(key, data) {
  const number = new DataView(data.buffer, data.byteOffset, 4).getUint32(0);
  line.shown = number; line.soon();
  if (!format) return;
  if (key && (!ready || decoder?.state !== 'configured')) { newDecoder(); ready = true; }
  if (!ready) return askKey();
  try { decoder.decode(new EncodedVideoChunk({type: key ? 'key' : 'delta', timestamp: number * 16667, data: data.subarray(4)})); } catch { askKey(); }
}
const [KEY, DELTA, FORMAT, STATE, NOTE, CURSOR, BEAT] = [0, 1, 2, 3, 4, 5, 6];
const NOTES = {admin: 'Cửa sổ đang mở chạy bằng quyền quản trị nên không nhận điều khiển từ đây.',
  locked: 'Máy tính đang khóa hoặc đang hỏi quyền quản trị. Hãy thao tác tại máy.', phone: 'Máy tính đang tìm lại iPhone…'};
function take(kind, data) {
  if (kind === KEY || kind === DELTA) return picture(kind === KEY, data);
  if (kind === BEAT) return;
  const m = JSON.parse(new TextDecoder().decode(data));
  if (kind === FORMAT) {
    const side = m.turn % 180 !== 0, w = side ? m.h : m.w, h = side ? m.w : m.h;
    const k = view.pc.w / w, other = Math.abs(view.pc.h / h / k - 1) > .01;
    canvas.hidden = false; format = m; ready = false; screenTurn = m.turn;
    view.pc = {w, h}; canvas.style.width = w + 'px'; canvas.style.height = h + 'px';
    if (other) { view.scale = view.fit; layout(); view.scale = view.fit; view.clamp(); paint(); }
    else if (k !== 1) { view.scale *= k; view.fit *= k; const c = fingers.h.cursor; fingers.h.cursor = {x: c.x / k, y: c.y / k}; paint(); } // sharper or not: the same place stays
    if (!line.note) note('');
  } else if (kind === NOTE) { line.note = NOTES[m.note] || ''; note(line.note); }
  else if (kind === CURSOR && !fingers.at.size) { fingers.h.cursor = {x: m.x * view.pc.w, y: m.y * view.pc.h}; paint(); }
  else if (kind === STATE) state(m);
}
function state(m) {
  const ask = $('ask');
  if (m.state === 'ask') {
    ask.hidden = false; $('pin').hidden = $('go').hidden = true; $('code').hidden = false; note('');
    $('words').textContent = 'Bấm cho phép trên máy tính. Số ở đó phải giống số này:'; $('code').textContent = m.code;
  } else if (m.state === 'pin') {
    ask.hidden = false; $('pin').hidden = $('go').hidden = false; $('code').hidden = true; note(''); $('pin').value = '';
    $('words').textContent = m.left ? `Mã chưa đúng, còn ${m.left} lần thử.` : 'Nhập mã PIN 6 số hiện trên máy tính.';
    $('pin').focus();
  } else if (m.state === 'end') { line.refused = line.ended = true; line.close(); }
  else if (m.state === 'no') { line.refused = true; ask.hidden = true; note('Máy tính không cho phép kết nối này.'); }
  else if (m.state === 'key') { keep('device', m.key); }
  else if (m.state === 'in') { ask.hidden = true; $('pin').blur(); what = m.what; line.on = true; document.title = what === 'pc' ? 'Máy tính' : 'iPhone'; makeBar(); layout(); note('Đang mở màn hình…'); }
}
$('ask').addEventListener('submit', e => { e.preventDefault(); if ($('pin').value) line?.say({pin: $('pin').value.trim()}); });

// ---- connection
let kept = null; // {kind: 'link' | 'device', secret: hex}
const keep = (kind, secret) => { kept = {kind, secret}; try { sessionStorage.kept = JSON.stringify(kept); } catch {} };
const bytes = hex => Uint8Array.from(hex.match(/../g) || [], x => parseInt(x, 16));
/** A WebSocket through the tunnel; on the same network, where the address has a port, fetch: Safari opens no
 * WebSocket to a certificate that this PC made itself. onMessage(Uint8Array), onOver(refused). -> {send, close} */
function openLine(onMessage, onOver) {
  let id = null, over = false;
  if (!location.port) {
    const ws = new WebSocket('wss://' + location.host + '/ws');
    ws.binaryType = 'arraybuffer';
    ws.onmessage = e => onMessage(new Uint8Array(e.data));
    const end = refused => { if (!over) { over = true; ws.close(); onOver(refused); } }; // a dead line does not answer a close
    ws.onclose = e => end(e.code === 4001);
    return {send: async data => { if (ws.readyState === 1) ws.send(data); }, close: () => end(false)};
  }
  const stop = new AbortController();
  const end = refused => { if (!over) { over = true; stop.abort(); onOver(refused); } };
  (async () => {
    const answer = await fetch('/down', {method: 'POST', signal: stop.signal});
    if (!answer.ok) return end(false);
    const reader = answer.body.getReader();
    let parts = [], have = 0;
    for (;;) {
      const {done, value} = await reader.read();
      if (done || over) return end(false);
      parts.push(value); have += value.length;
      while (have >= 4) {
        if (parts[0].length < 4) parts = [join(...parts)];
        const size = new DataView(parts[0].buffer, parts[0].byteOffset).getUint32(0);
        if (!size) return end(true);
        if (have < 4 + size) break;
        const all = parts.length > 1 ? join(...parts) : parts[0];
        const message = all.slice(4, 4 + size), rest = all.subarray(4 + size);
        parts = rest.length ? [rest] : []; have = rest.length;
        if (id === null) { id = [...message.subarray(0, 16)].map(b => b.toString(16).padStart(2, '0')).join(''); onMessage(message.slice(16)); }
        else onMessage(message);
      }
    }
  })().catch(() => end(false));
  return {close: () => end(false), async send(data) {
    const r = await fetch('/up', {method: 'POST', body: data, headers: {'X-Line': id}, signal: stop.signal});
    if (!r.ok) end(false);
  }};
}
/** Resolves when the connection is over: 'refused' when the link is not good (any more). */
function connect() {
  return new Promise(over => {
    const queue = [];
    let channel = null, sending = Promise.resolve(), busy = 0, reading = Promise.resolve(), waiting = false, heard = performance.now();
    // one after the other: the encryption counts the messages. What comes up meanwhile is joined into the next one
    const send = make => { busy++; sending = sending.then(make).then(d => wire.send(d)).catch(() => wire.close()).then(() => { if (!--busy && waiting) mine.flush(); }); };
    const mine = line = {on: false, shown: 0, told: 0, note: '', refused: false,
      say(m) { if (channel) send(() => channel.seal(utf8.encode(JSON.stringify(m)))); },
      push(events) { if (mine.on) { for (const e of events) pushEvent(queue, e); mine.soon(); } },
      soon() { if (!waiting) { waiting = true; if (!busy) setTimeout(mine.flush, 0); } },
      flush() { if (busy) return; waiting = false; const m = {}; if (queue.length) m.e = queue.splice(0, 200); if (mine.shown !== mine.told) m.a = mine.told = mine.shown; mine.say(m); if (queue.length) waiting = true; },
      close() { wire.close(); }};
    const beat = setInterval(() => { if (performance.now() - heard > (channel ? 8000 : 15000)) wire.close(); // the PC says something every second
 mine.flush(); }, 1000);
    const wire = openLine(data => {
      heard = performance.now();
      reading = reading.then(async () => {
        if (!channel) {
          const mineNonce = crypto.getRandomValues(new Uint8Array(32)), secret = bytes(kept.secret);
          const proof = await prove(secret, utf8.encode('hello'), data, mineNonce);
          const made = await openChannel(secret, join(data, mineNonce));
          send(() => join([kept.kind === 'device' ? 1 : 0], mineNonce, proof)); channel = made;
          return;
        }
        const plainText = new Uint8Array(await channel.open(data));
        if (mine === line) take(plainText[0], plainText.subarray(1));
      }).catch(err => { console.warn('connection ended:', err?.name); wire.close(); });
    }, refused => { clearInterval(beat); mine.on = false; over(mine.ended ? 'ended' : refused || mine.refused ? 'refused' : mine.shown ? 'was in' : ''); });
  });
}
async function run() {
  const scanned = location.hash.slice(1);
  history.replaceState(null, '', '/'); // the secret does not stay in the address bar
  if (/^[\w-]{22}$/.test(scanned)) keep('link', [...atob(scanned.replace(/-/g, '+').replace(/_/g, '/'))].map(c => c.charCodeAt(0).toString(16).padStart(2, '0')).join(''));
  else try { kept = JSON.parse(sessionStorage.kept); } catch {}
  if (!kept) return note('Hãy quét mã QR trên máy tính để mở trang này.');
  if (!S || !window.VideoDecoder) return note('Trình duyệt này chưa xem được. Hãy dùng Safari trên iOS 16.4 trở lên, Chrome hoặc Edge bản mới.');
  for (let wait = 300; ; wait = Math.min(wait * 1.6, 5000)) {
    if (document.hidden) await new Promise(r => document.addEventListener('visibilitychange', r, {once: true}));
    format = null; ready = false; fingers.cancel(); direct.at = null;
    const end = await connect();
    line = null; $('ask').hidden = true;
    for (const m in mods) if (mods[m]) setMod(m, 0);
    if (end === 'ended') { try { sessionStorage.removeItem('kept'); } catch {} canvas.hidden = true; return note('Đã kết thúc trên máy tính.'); }
    if (end === 'refused') { try { sessionStorage.removeItem('kept'); } catch {} note('Liên kết này không dùng được nữa hoặc máy tính đã từ chối. Hãy lấy mã QR mới trên máy tính.'); return; }
    if (end) wait = 300;
    note('Mất kết nối, đang thử lại…');
    await new Promise(r => setTimeout(r, wait));
  }
}
document.addEventListener('visibilitychange', () => { if (document.hidden) { fingers.cancel(); line?.close(); } });
showCursor(); layout(); run();
}
