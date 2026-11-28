"""Daily declared alert region-hours by type (fresh states only = lower bound), November 2026."""
import json, sys, collections, datetime as dt
import matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
rows = sorted((json.loads(l) for l in open(sys.argv[1])), key=lambda r: r['ts'])
T = lambda s: dt.datetime.strptime(s[:19], '%Y-%m-%dT%H:%M:%S')
day = collections.defaultdict(collections.Counter)
for r, nx in zip(rows, rows[1:]):
    d = (T(nx['ts']) - T(r['ts'])).total_seconds() / 3600
    if d > 10 / 60: continue
    for iso, v in r['a'].items():
        if iso.startswith('RU-') and not v.endswith('*'):
            day[r['ts'][:10]]['u' if v[0] == 'u' else 'm'] += d
days = sorted(k for k in day if '2026-11-03' <= k <= '2026-11-27')   # full days only
for k in days: print(k, f"uav {day[k]['u']:.0f}", f"missile {day[k]['m']:.1f}")
x = [dt.date.fromisoformat(k) for k in days]
u = [day[k]['u'] for k in days]; m = [day[k]['m'] for k in days]
plt.rcParams.update({'font.family': 'DejaVu Sans', 'font.size': 11})
fig, ax = plt.subplots(figsize=(12, 6.3), dpi=100)
ax.bar(x, u, color='#d9822b', label='UAV danger only', width=0.8)
ax.bar(x, m, bottom=u, color='#b3261e', label='Missile danger (alone or with UAV)', width=0.8)
for s in ('top', 'right'): ax.spines[s].set_visible(False)
ax.set_ylabel('region-hours per day (fresh official posts only)')
ax.set_title('Declared air alerts in Russian regions, 3–27 Nov 2026: almost all are UAV danger', loc='left', fontsize=13)
ax.legend(frameon=False, loc='upper left')
fig.text(0.01, 0.01, 'Source: errata alert map, 5-minute snapshots of regional announcements (relay channels; official channels in 11 regions); lower bound (stale states excluded). errata.page',
        fontsize=9, color='#555')
fig.autofmt_xdate(); fig.tight_layout(rect=(0, 0.04, 1, 1)); fig.savefig(sys.argv[2])
