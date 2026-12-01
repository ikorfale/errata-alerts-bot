// regimes.js — how long officially declared air-danger regimes last on regional MAX channels.
// Usage: node regimes.js <alerts.js> <posts.jsonl> > regimes.json
// A regime = a "set" post of a kind (uav/missile/...) by the channel rule in alerts.js, until a "clear" of that kind.
// Words of a kind = its set posts and kind-less "сохраняется" posts (per-kind age, as the map uses since 01.12).
const [, , ALERTS, POSTS] = process.argv;
const A = require(ALERTS), fs = require('fs');
const all = fs.readFileSync(POSTS, 'utf8').trim().split('\n').map(JSON.parse);
const END = Math.max(...all.map(p => Date.parse(p.ts))), START = Math.min(...all.map(p => Date.parse(p.ts)));
const rows = [], regions = [];
for (const [iso, R] of Object.entries(A.OFFICIAL)) {
  if (R.src !== 'max') continue;
  const posts = all.filter(p => p.url === 'https://max.ru/' + R.ch).map(p => ({ id: p.id, ts: Date.parse(p.ts), text: p.text }));
  if (!posts.length) continue;
  regions.push({ iso, posts: posts.length, first: new Date(Math.min(...posts.map(p => p.ts))).toISOString() });
  const ev = A.officialEvents(R, posts), open = {};
  for (const e of ev) {
    if (e.act === 'keep') { for (const k in open) open[k].words.push(e.ts); continue; }
    if (e.act === 'set') for (const k of e.kinds) { if (open[k]) open[k].words.push(e.ts); else open[k] = { start: e.ts, words: [e.ts] }; }
    if (e.act === 'clear') for (const k of e.kinds) if (open[k]) {
      const o = open[k]; rows.push({ iso, kind: k, start: new Date(o.start).toISOString(), end: new Date(e.ts).toISOString(),
        hours: (e.ts - o.start) / 3600e3, max_silence_h: gap(o.words.concat(e.ts)), cleared: true }); delete open[k];
    }
  }
  for (const [k, o] of Object.entries(open)) rows.push({ iso, kind: k, start: new Date(o.start).toISOString(), end: null,
    hours: (END - o.start) / 3600e3, max_silence_h: (END - Math.max(...o.words)) / 3600e3, cleared: false });
}
function gap(ts) { ts = [...new Set(ts)].sort((a, b) => a - b); let g = 0; for (let i = 1; i < ts.length; i++) g = Math.max(g, ts[i] - ts[i - 1]); return g / 3600e3; }
console.log(JSON.stringify({ archive_start: new Date(START).toISOString(), archive_end: new Date(END).toISOString(), regions, regimes: rows }, null, 1));
