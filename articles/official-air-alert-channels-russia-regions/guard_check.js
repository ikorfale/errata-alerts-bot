const A = require(process.argv[2] || '../../api/alerts.js'), fs = require('fs');
const posts = fs.readFileSync(process.argv[3] || 'posts.jsonl', 'utf8').trim().split('\n').map(JSON.parse);
const N_DANGER = /((?<!без)опасност|бпла|беспилот|ракетн|тревог)/i, N_INFO = /напомина|правил|урок|памятк|как действовать|что делать/;
const N_LOCAL = /(^|[^а-я])(район|округ|город|муниципал|населенн|поселен|сел[оае]([^а-я]|$)|в част|мо([^а-я]|$)|г\. ?[а-я])/;      // a district-level clear is no regional all-clear
const NEW = /беспилот|бпла|бвс|ракетн|воздушн[а-я]*\s*[«"]?\s*(тревог|опасност)/;
for (const [iso, r] of Object.entries(A.OFFICIAL)) {
  if (!r.strict) continue;
  const ps = posts.filter(p => p.url === 'https://max.ru/' + r.ch).map(p => ({ ts: Date.parse(p.ts), text: p.text }));
  const ev = A.officialEvents(r, ps), evts = new Set(ev.map(e => e.ts));
  let o = 0, n = 0; const ex = [];
  for (const p of ps) { if (evts.has(p.ts)) continue; const t = p.text.toLowerCase().replace(/ё/g, 'е');
    if (N_DANGER.test(t) && !N_INFO.test(t) && !N_LOCAL.test(t)) o++;
    const h = t.slice(0, 150); if (NEW.test(h) && !N_INFO.test(t) && !N_LOCAL.test(t)) { n++; ex.push(h.slice(0, 90).replace(/\n/g, ' ')); } }
  console.log(iso.padEnd(7), 'posts', String(ps.length).padStart(3), 'old guard hits', String(o).padStart(3), 'new', n, ex.slice(0, 3).join(' || '));
}
