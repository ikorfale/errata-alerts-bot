"""Declared alert types by Russian region, November 2026, from 5-minute snapshots of the official-alert map.
Row: {"ts", "a": {ISO: "u"|"m"|"b" (+"*" if stale)}}. u = UAV danger, m = missile danger, b = both.
Lower bound counts only fresh states; upper bound also counts stale ones (no fresh post, not cleared).
A snapshot stands for the interval up to the next one, capped at 10 minutes (longer gaps count as missing)."""
import json, sys, collections, datetime as dt
path = sys.argv[1] if len(sys.argv) > 1 else 'alerts-2026-11.jsonl'
rows = [json.loads(l) for l in open(path)]
rows.sort(key=lambda r: r['ts'])
T = lambda s: dt.datetime.strptime(s[:19], '%Y-%m-%dT%H:%M:%S')
lo, hi = collections.Counter(), collections.Counter()           # hours by type
reg_lo = collections.defaultdict(collections.Counter); reg_hi = collections.defaultdict(collections.Counter)
covered = 0.0; gaps = 0
for r, nx in zip(rows, rows[1:]):
    d = (T(nx['ts']) - T(r['ts'])).total_seconds() / 3600
    if d > 10 / 60: gaps += 1; continue
    covered += d
    for iso, v in r['a'].items():
        if not iso.startswith('RU-'): continue
        k = v[0]
        hi[k] += d; reg_hi[iso][k] += d
        if not v.endswith('*'): lo[k] += d; reg_lo[iso][k] += d
print(f"snapshots {len(rows)}, first {rows[0]['ts']}, last {rows[-1]['ts']}, covered hours {covered:.1f}, gaps>10min {gaps}")
names = {'u': 'UAV danger only', 'm': 'missile danger only', 'b': 'both at once'}
for k in 'umb':
    print(f"{names[k]}: region-hours lower {lo[k]:.0f}, upper {hi[k]:.0f}")
tl, th = sum(lo.values()), sum(hi.values())
print(f"total region-hours lower {tl:.0f}, upper {th:.0f}; share with missile danger (m+b) lower {(lo['m']+lo['b'])/tl:.1%}, upper {(hi['m']+hi['b'])/th:.1%}")
print(f"regions with any alert (upper) {len(reg_hi)}; with any missile danger (upper) {sum(1 for c in reg_hi.values() if c['m']+c['b']>0)}; (lower) {sum(1 for c in reg_lo.values() if c['m']+c['b']>0)}")
print("top 10 regions by alert hours (lower / upper), and missile-danger hours (upper):")
for iso, c in sorted(reg_hi.items(), key=lambda x: -sum(reg_lo[x[0]].values()))[:10]:
    print(f"  {iso}: {sum(reg_lo[iso].values()):.0f} / {sum(c.values()):.0f} h, missile {c['m']+c['b']:.0f} h")
print("regions by missile-danger hours (upper), top 8:")
for iso, c in sorted(reg_hi.items(), key=lambda x: -(x[1]['m']+x[1]['b']))[:8]:
    print(f"  {iso}: {c['m']+c['b']:.1f} h (lower {reg_lo[iso]['m']+reg_lo[iso]['b']:.1f})")
json.dump({'lo': lo, 'hi': hi, 'covered': covered, 'reg_hi': reg_hi, 'reg_lo': reg_lo}, open('out.json', 'w'))
