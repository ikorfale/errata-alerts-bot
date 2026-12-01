"""stats.py: numbers and the chart for the article. Usage: python3 stats.py regimes.json"""
import json, sys, statistics as S, collections
import matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
d = json.load(open(sys.argv[1])); R = d['regimes']
cl = [r for r in R if r['cleared']]
KN = {'u': 'UAV', 'm': 'missile', 'a': 'aviation', 'r': 'air raid'}
print('regimes', len(R), 'cleared', len(cl), 'open/never cleared', [(r['iso'], r['kind'], r['start'][:16], round(r['hours'], 1)) for r in R if not r['cleared']])
print('first regime', min(r['start'] for r in R)[:16], 'last end', max(r['end'] or '' for r in R)[:16])
print('regions with >=1 regime', len({r['iso'] for r in R}), 'of', len(d['regions']), 'channels in archive')
def q(a, p): a = sorted(a); return a[min(len(a) - 1, int(p * len(a)))]
for k in sorted({r['kind'] for r in cl}):
    h = [r['hours'] for r in cl if r['kind'] == k]
    print(f"kind {KN[k]}: n={len(h)} median {S.median(h):.2f} h p90 {q(h,.9):.2f} max {max(h):.2f}; under 1 h {sum(x<1 for x in h)}")
h = [r['hours'] for r in cl]
print(f"all cleared: median {S.median(h):.2f} p90 {q(h,.9):.2f} p95 {q(h,.95):.2f} max {max(h):.2f}; >8 h {sum(x>8 for x in h)}; >12 h {sum(x>12 for x in h)}")
for H in (4, 8, 12, 16):
    print(f"silence > {H} h within a regime that later got its all-clear: {sum(r['max_silence_h']>H for r in cl)}/{len(cl)}")
by = collections.defaultdict(list)
for r in cl:
    if r['kind'] == 'u': by[r['iso']].append(r['hours'])
print('UAV regimes by region (n, median h, max h):')
for iso, v in sorted(by.items(), key=lambda x: -S.median(x[1])): print(f"  {iso} {len(v)} {S.median(v):.2f} {max(v):.2f}")
# start hour, Moscow time
st = collections.Counter((int(r['start'][11:13]) + 3) % 24 for r in R)
print('starts by Moscow hour:', dict(sorted(st.items())))
# chart: one dot per cleared UAV regime, regions with >=3, sorted by median
regs = [k for k, v in sorted(by.items(), key=lambda x: S.median(x[1])) if len(v) >= 3]
fig, ax = plt.subplots(figsize=(10, 0.42 * len(regs) + 1.6))
for i, iso in enumerate(regs):
    v = by[iso]; ax.scatter(v, [i] * len(v), s=26, color='#2a6f97', alpha=.75, zorder=3)
    ax.plot([S.median(v)] * 2, [i - .3, i + .3], color='#1b1b1b', lw=2, zorder=4)
ax.axvline(8, color='#c9792b', ls='--', lw=1); ax.text(8.1, -0.85, 'map hatches as stale\nafter 8 h silence', fontsize=8, color='#c9792b', va='bottom')
ax.axvline(16, color='#a33', ls=':', lw=1); ax.text(16.1, -0.85, 'dropped after 16 h\n(unless relays show it)', fontsize=8, color='#a33', va='bottom')
NM = {'RU-KLU': 'Kaluga', 'RU-TAM': 'Tambov', 'RU-NIZ': 'Nizhny Novgorod', 'RU-VLA': 'Vladimir', 'RU-LIP': 'Lipetsk', 'RU-PSK': 'Pskov', 'RU-NGR': 'Novgorod', 'RU-KL': 'Karelia', 'RU-ULY': 'Ulyanovsk', 'RU-SAM': 'Samara', 'RU-AST': 'Astrakhan', 'RU-LEN': 'Leningrad oblast', 'RU-RYA': 'Ryazan', 'UA-43': 'Crimea'}
ax.set_yticks(range(len(regs))); ax.set_yticklabels([f'{NM.get(x, x)} ({len(by[x])})' for x in regs]); ax.set_xlim(0, 19); ax.set_ylim(-1, len(regs) - .4)
ax.set_xlabel('hours from the official declaration to the official all-clear')
ax.set_title(f'Officially declared UAV-danger regimes, {min(r["start"] for r in R)[:10]} to {d["archive_end"][:10]} (dot = one regime, bar = median)', fontsize=10, loc='left')
ax.grid(axis='x', color='#ddd', zorder=0); ax.spines[['top', 'right']].set_visible(False)
fig.tight_layout(); fig.savefig('uav-regime-duration.png', dpi=130)
print('regions in chart', len(regs))
# Russian twin of the chart
RU = {'Kaluga': 'Калужская', 'Tambov': 'Тамбовская', 'Nizhny Novgorod': 'Нижегородская', 'Vladimir': 'Владимирская', 'Lipetsk': 'Липецкая', 'Pskov': 'Псковская', 'Novgorod': 'Новгородская', 'Karelia': 'Карелия', 'Ulyanovsk': 'Ульяновская', 'Samara': 'Самарская', 'Astrakhan': 'Астраханская', 'Leningrad oblast': 'Ленинградская', 'Ryazan': 'Рязанская', 'Crimea': 'Крым'}
ax.set_yticklabels([f'{RU[NM[x]]} ({len(by[x])})' for x in regs])
ax.texts[0].set_text('карта штрихует как\nустаревшую после 8 ч'); ax.texts[1].set_text('снимается после 16 ч\n(если ретрансляторы молчат)')
ax.set_xlabel('часы от официального объявления до официального отбоя')
ax.set_title('Режимы беспилотной опасности по официальным каналам, 23.11–01.12.2026 (точка = режим, черта = медиана)', fontsize=10, loc='left')
fig.tight_layout(); fig.savefig('uav-regime-duration-ru.png', dpi=130)
