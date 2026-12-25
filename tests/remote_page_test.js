const fs = require('fs'), assert = require('assert');
const src = fs.readFileSync(__dirname + '/../iphone_mirror/remote/page/app.js', 'utf8').match(/\/\*core[\s\S]*?\*\/([\s\S]*?)\/\*end of core\*\//)[1];
const {View, Fingers, textChange, pushEvent, openChannel, prove, join} = new Function(src + ';return {View,Fingers,textChange,pushEvent,openChannel,prove,join}')();

function rig(trackpad = false) {
  const view = new View(); view.layout(700, 394); view.scale = view.fit; view.clamp();
  let now = 1000, jobs = []; const out = [];
  const add = (fn, at) => { const j = {fn, at}; jobs.push(j); return () => { jobs = jobs.filter(x => x !== j); }; };
  const host = {view, trackpad, cursor: {x: 960, y: 540}, send: (...e) => out.push(...e), shown() {}, later: (f, ms) => add(f, now + ms), frame: f => add(() => f(now), now + 16)};
  const f = new Fingers(host);
  const pass = ms => { const end = now + ms; for (;;) { const j = jobs.filter(j => j.at <= end).sort((a, b) => a.at - b.at)[0]; if (!j) break; jobs = jobs.filter(x => x !== j); now = Math.max(now, j.at); j.fn(); } now = end; };
  const glide = (moves, steps = 10, ms = 12) => { for (let i = 1; i <= steps; i++) { pass(ms); f.move(moves.map(([id, x0, y0, x1, y1]) => [id, x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps]), now); } };
  return {f, host, view, out, pass, glide, down: (id, x, y) => f.start(id, x, y, now), up: id => f.end(id, now), take: () => out.splice(0), kinds: () => out.splice(0).map(e => e[0] + (e[0] === 'd' || e[0] === 'u' ? e[1] : '')).join(' ')};
}
let r = rig();
// tap, double tap (same pixel both times)
r.down(1, 350, 197); r.pass(60); r.up(1); r.pass(120); r.down(1, 356, 201); r.pass(50); r.up(1);
let o = r.take(); assert.equal(o.map(e => e[0]).join(''), 'mdumdu'); assert.deepEqual(o[0], o[3]); assert(Math.abs(o[0][1] - .5) < .01);
// hold = right click, and nothing before the finger leaves
r.pass(1000); r.down(1, 100, 100); r.pass(600); assert.equal(r.out.length, 0); r.up(1); assert.equal(r.kinds(), 'm d1 u1');
// hold then move = drag from where the finger was put
r.pass(1000); r.down(1, 100, 100); r.pass(600); r.glide([[1, 100, 100, 200, 150]]); r.up(1);
o = r.take(); assert.equal(o[0][0] + o[1][0] + o[1][1], 'md0'); assert.equal(o.at(-1).join(), 'u,0'); assert(Math.abs(o[0][1] * 700 - 100) < 1); assert(Math.abs(o.at(-2)[1] * 700 - 200) < 1);
// tap, then drag: pressed 8 pixels away, else Windows sees a double click
r.pass(1000); r.down(1, 300, 100); r.pass(40); r.up(1); r.pass(100); const tap = r.take()[0]; r.down(1, 301, 101); r.glide([[1, 301, 101, 400, 101]]); r.up(1);
o = r.take(); assert.equal(o.filter(e => e[0] === 'd').length, 1); assert(Math.abs((o[0][1] - tap[1]) * 1920 - 8) < .01, 'offset'); assert.equal(o.at(-1).join(), 'u,0');
// one finger scrolls, coasts, and a touch stops it without clicking
r.pass(1000); r.down(1, 350, 300); r.glide([[1, 350, 300, 352, 200]]); r.up(1); o = r.take(); const aim = o.shift(); assert(aim[0] === 'm' && Math.abs(aim[1] * 700 - 350) < 1, 'scrolls what is under the finger'); const during = o.reduce((s, e) => s + e[2], 0);
assert(o.every(e => e[0] === 'w' && e[1] === 0 && e[2] > 0)); assert(Math.abs(during - 90 * 1920 / 700 * .96) < 30, 'distance ' + during);
r.pass(300); const coast = r.take().reduce((s, e) => s + e[2], 0); assert(coast > 100, 'coast'); r.down(1, 350, 300); r.pass(50); r.up(1); r.pass(2000); assert.equal(r.out.length, 0, 'stopped');
// finger rests before it leaves: no coasting
r.down(1, 350, 300); r.glide([[1, 350, 300, 350, 200]]); r.pass(200); r.up(1); r.take(); r.pass(1000); assert.equal(r.out.length, 0);
// two-finger tap, scroll, pinch
r.pass(1000); r.down(1, 300, 200); r.pass(20); r.down(2, 360, 200); r.pass(80); r.up(1); r.pass(10); r.up(2); assert.equal(r.kinds(), 'm d1 u1');
r.pass(1000); r.down(1, 300, 200); r.down(2, 360, 200); r.glide([[1, 300, 200, 300, 260], [2, 360, 200, 360, 260]]); r.up(1); r.up(2); o = r.take(); assert.equal(o.shift()[0], 'm'); assert(o.length && o.every(e => e[0] === 'w' && e[2] < 0));
r.pass(5000); r.take(); const under = r.view.toPc(330, 200); r.down(1, 310, 200); r.down(2, 350, 200); r.glide([[1, 310, 200, 210, 200], [2, 350, 200, 450, 200]]); r.up(1); r.up(2);
assert.equal(r.out.length, 0); assert(r.view.scale / r.view.fit > 3, 'zoom'); const still = r.view.toPc(330, 200); assert(Math.abs(still.x - under.x) < 3 && Math.abs(still.y - under.y) < 3, 'the same pixel stays under the fingers');
// zoomed in: one finger moves the picture, tap hits the right pixel, two fingers scroll
const tx = r.view.tx; r.pass(1000); r.down(1, 300, 200); r.glide([[1, 300, 200, 360, 200]]); r.up(1); assert.equal(r.out.length, 0); assert(r.view.tx > tx + 40);
const want = r.view.toPc(200, 100); r.pass(1000); r.down(1, 200, 100); r.up(1); o = r.take(); assert(Math.abs(o[0][1] * 1920 - .5 - want.x) < 1e-6);
r.down(1, 1, 1); r.down(2, 60, 60); r.down(3, 90, 90); r.up(1); r.up(2); r.up(3); assert.equal(r.kinds(), '', 'three fingers do nothing');
// cancel while dragging lets go
r = rig(); r.down(1, 100, 100); r.pass(600); r.glide([[1, 100, 100, 200, 150]]); r.take(); r.f.cancel(); assert.equal(r.kinds(), 'u0');
r.down(1, 100, 100); r.pass(600); r.glide([[1, 100, 100, 200, 150]]); r.down(2, 5, 5); r.down(3, 9, 9); r.up(1); r.up(2); r.up(3); assert.equal(r.kinds().split(' ').filter(k => /[du]/.test(k)).join(' '), 'd0 u0');
// trackpad: moves the cursor relatively, slow is finer than fast, taps at the cursor
r = rig(true); r.down(1, 100, 300); r.glide([[1, 100, 300, 200, 300]], 10, 200); r.up(1); const slow = r.host.cursor.x - 960; r.take();
r.host.cursor = {x: 960, y: 540}; r.pass(1000); r.down(1, 100, 300); r.glide([[1, 100, 300, 200, 300]], 10, 8); r.up(1); const fast = r.host.cursor.x - 960; assert(fast > 2.5 * slow && slow > 100, `${slow} ${fast}`);
r.take(); r.pass(1000); r.down(1, 10, 10); r.pass(50); r.up(1); o = r.take(); assert(Math.abs(o[0][1] * 1920 - .5 - r.host.cursor.x) < 1e-6); assert.equal(o.length, 3);
// random fingers: never leaves the button pressed
for (let s = 0; s < 3000; s++) { r = rig(s % 2 === 0); let x = s + 1; const rnd = n => (x = (x * 1103515245 + 12345) & 0x7fffffff, (x >> 8) % n), live = new Set();
  for (let i = 0; i < 40; i++) { const id = rnd(4), a = rnd(4); if (a === 0 && !live.has(id)) { live.add(id); r.down(id, rnd(700), rnd(390)); } else if (a === 1 && live.has(id)) { live.delete(id); r.up(id); } else if (a === 2) r.f.move([[id, rnd(700), rnd(390)]], 0); else r.pass(rnd(600)); }
  for (const id of live) r.up(id); r.pass(5000);
  for (const b of [0, 1]) { let held = 0; for (const e of r.out) { if (e[0] === 'd' && e[1] === b) held++; if (e[0] === 'u' && e[1] === b) held--; assert(held === 0 || held === 1); } assert.equal(held, 0); }
  assert(r.out.every(e => e.slice(1).every(Number.isFinite))); }

// the keyboard comes up in landscape: same size, and the place that was tapped is in sight; goes away: as before
r = rig(); const s0 = r.view.scale, y0 = r.view.ty; r.view.layout(700, 120, true); r.view.reveal({x: 900, y: 1000}); assert.equal(r.view.scale, s0);
const row = r.view.ty + 1000 * s0; assert(row > 0 && row < 120, 'row ' + row); r.view.layout(700, 394); assert(Math.abs(r.view.scale - s0) < 1e-9 && Math.abs(r.view.ty - y0) < 1e-6);
// Telex on the iPhone: each state the field goes through; the PC must end the same
function pc(states) { let field = '', prev = ''; for (const s of states) { const c = textChange(prev, s); field = [...field].slice(0, [...field].length - c.back).join('') + c.text; prev = s; } return field; }
assert.deepEqual(textChange('tie', 'tiê'), {back: 1, text: 'ê'}); assert.deepEqual(textChange('tiêng', 'tiếng'), {back: 3, text: 'ếng'});
assert.equal(pc(['t', 'ti', 'tie', 'tiê', 'tiên', 'tiêng', 'tiếng', 'tiếng ', 'tiếng V', 'tiếng Vi', 'tiếng Vie', 'tiếng Viê', 'tiếng Viêt', 'tiếng Việt']), 'tiếng Việt');
assert.equal(pc(['d', 'đ', 'đu', 'đuo', 'đuơ', 'đươ', 'đươn', 'đương', 'đường', 'đườn', 'đườ']), 'đườ');
assert.equal(pc(['hoà', 'hòa', 'hòa 😀', 'hòa ', 'hòa “a”']), 'hòa "a"'); assert.deepEqual(textChange('a\u0065\u0302', 'aê'), {back: 0, text: ''});

// what one message holds: the last of several moves, the sum of wheel steps, never across a click
const q = []; for (const e of [['m', 1, 1], ['m', 2, 2], ['d', 0], ['m', 3, 3], ['w', 0, 5], ['w', 1, 6], ['w', .5, .5, .1], ['pd', 0, 0], ['pm', 1, 1], ['pm', 2, 2], ['pu', 2, 2]]) if (e.length !== 4) pushEvent(q, e);
assert.deepEqual(q, [['m', 2, 2], ['d', 0], ['m', 3, 3], ['w', 1, 11], ['pd', 0, 0], ['pm', 2, 2], ['pu', 2, 2]]);
const g = []; pushEvent(g, ['w', .5, .5, .1]); pushEvent(g, ['w', .6, .5, .2]); assert.equal(g.length, 1); assert(Math.abs(g[0][3] - .3) < 1e-9 && g[0][1] === .6);

// the same keys as Python (gate.py): test_remote.py gives the numbers
(async () => {
  if (process.argv[2]) {
    const {secret, nonce, mine, sealed} = JSON.parse(process.argv[2]), u = h => Uint8Array.from(Buffer.from(h, 'hex')), hex = b => Buffer.from(b).toString('hex');
    const c = await openChannel(u(secret), join(u(nonce), u(mine)));
    const opened = []; for (const m of sealed) opened.push(hex(await c.open(u(m))));
    const out = [await c.seal(Buffer.from('one')), await c.seal(Buffer.from('two'))].map(hex);
    await assert.rejects(c.open(u(sealed[0])), 'a repeated message');
    console.log(JSON.stringify({opened, out, proof: hex(await prove(u(secret), Buffer.from('hello'), u(nonce), u(mine)))}));
  } else console.log('ok');
})();
