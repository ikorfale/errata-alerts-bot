// compare.js — for regions whose official MAX channel was adopted on 01.12, replay that channel (the deployed rule in
// api/alerts.js) against the alert map's own 5-minute snapshots, 24.11 to 01.12 09:25 UTC, before the first of them was adopted (09:29).
// Usage: node compare.js <alerts.js> <posts.jsonl> <snapshots dir>  > compare.json
// Each disagreement run is classified: overstay (map still on after the official all-clear), late_start (map came on after
// the official start), early_start (map on before the official start), missed (an official regime the map never showed),
// map_only (map on with no official regime), early_clear (map off before the official all-clear).
const [, , ALERTS, POSTS, SNAPS] = process.argv;
const A = require(ALERTS), fs = require('fs'), path = require('path');
const REGIONS = ['RU-VLA', 'RU-NIZ', 'RU-ULY', 'RU-SAM', 'RU-TAM', 'RU-PSK', 'RU-KL', 'RU-BA', 'RU-CU', 'RU-NGR', 'RU-AST', 'RU-LEN'];
const END = Date.parse('2026-12-01T09:25:00Z'), STEP = 5;
const allPosts = fs.readFileSync(POSTS, 'utf8').trim().split('\n').map(JSON.parse);
const snaps = fs.readdirSync(SNAPS).filter(f => /^2026-1[12]\.jsonl$/.test(f)).sort()
  .flatMap(f => fs.readFileSync(path.join(SNAPS, f), 'utf8').trim().split('\n').map(l => { try { return JSON.parse(l); } catch (e) { return null; } }).filter(Boolean));
const out = {};
for (const iso of REGIONS) {
  const R = A.OFFICIAL[iso], only = R.only || ['u', 'm'];
  const posts = allPosts.filter(p => p.url === 'https://max.ru/' + R.ch).map(p => ({ id: p.id, ts: Date.parse(p.ts), text: p.text }));
  // compare only from the first archived regime post: before it, a regime may have fallen off the 10-post page unread
  const ev = A.officialEvents(R, posts), start = Math.max(ev.length ? ev[0].ts : END, Date.parse('2026-11-24T00:00:00Z'));
  const seq = [];
  for (const s of snaps) {
    const t = Date.parse(s.ts); if (t < start || t >= END) continue;
    const st = A.officialState(ev.filter(e => e.ts <= t), t);
    const on = st ? Object.keys(st.on) : [];
    const o = on.some(k => only.includes(k)), fk = (s.a[iso] || '').replace(/[^um]/g, '');
    const f = [...fk].some(k => only.includes(k) || (k === 'm' && only.includes('m')));
    seq.push({ t, o, f, om: on.includes('m'), fm: fk.includes('m') });
  }
  const runs = []; let i = 0;
  while (i < seq.length) {
    if (seq[i].o === seq[i].f) { i++; continue; }
    let j = i; while (j + 1 < seq.length && seq[j + 1].o === seq[i].o && seq[j + 1].f === seq[i].f) j++;
    const before = seq[i - 1], after = seq[j + 1], min = (j - i + 1) * STEP;
    let kind;
    if (seq[i].f) kind = before && before.o && before.f ? 'overstay' : after && after.o && after.f ? 'early_start' : 'map_only';
    else kind = after && after.o && after.f ? 'late_start' : before && before.o && before.f ? 'early_clear' : 'missed';
    runs.push({ kind, from: new Date(seq[i].t).toISOString().slice(0, 16) + 'Z', minutes: min });
    i = j + 1;
  }
  const regimes = [], reg = []; let cur = null;   // official regimes (decided kinds) from events
  for (const s of seq) { if (s.o && !cur) cur = { from: s.t }; if (!s.o && cur) { cur.to = s.t; regimes.push(cur); cur = null; } }
  if (cur) { cur.to = END; regimes.push(cur); }
  const sum = k => runs.filter(r => r.kind === k).reduce((a, r) => a + r.minutes, 0);
  out[iso] = { channel: 'https://max.ru/' + R.ch, kinds: only, compare_from: new Date(start).toISOString().slice(0, 16) + 'Z',
    snapshots: seq.length, regimes: regimes.length, official_hours: +(regimes.reduce((a, r) => a + (r.to - r.from), 0) / 3600e3).toFixed(1),
    missile_minutes_official_not_on_map: seq.filter(s => s.om && !s.fm).length * STEP,
    minutes: Object.fromEntries(['overstay', 'map_only', 'missed', 'late_start', 'early_start', 'early_clear'].map(k => [k, sum(k)])), runs };
}
console.log(JSON.stringify(out, null, 1));
