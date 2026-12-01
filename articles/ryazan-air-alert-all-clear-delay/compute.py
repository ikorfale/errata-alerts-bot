#!/usr/bin/env python3
"""Ryazan region, 24.11-01.12.2026: official UAV regimes posted by MChS Ryazan on MAX vs the alert map's 5-minute snapshots
(relay feeds decided Ryazan until 01.12 06:20 UTC). Usage: python3 compute.py POSTS.jsonl SNAP1.jsonl [SNAP2.jsonl ...]
POSTS: one MAX post per line {url, ts, text}; SNAP: {ts, a: {ISO: 'u'|'m'|'b' (+'*' stale)}}. Writes result.json and chart PNGs."""
import json, re, sys, datetime as D
CH = 'https://max.ru/id6234010196_gos'
T0, T1 = '2026-11-24T18:00', '2026-12-01T06:20'      # archive starts 24.11; the official rule went live 01.12 06:20Z
P = lambda s: D.datetime.fromisoformat(s.replace('Z', '+00:00'))
SET = re.compile(r'^[^а-я]*(сохраняется\s+)?беспилотная опасность\s+на территории рязанской области\s+(\d\d):(\d\d)')
CLR = re.compile(r'^[^а-я]*отбой\s+беспилотной опасности\s+на территории рязанской области\s+(\d\d):(\d\d)')
def stated(ts, hh, mm):   # the post states Moscow time (UTC+3); take the UTC moment nearest to the post time
    msk = ts + D.timedelta(hours=3); c = msk.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
    best = min((c + D.timedelta(days=k) for k in (-1, 0, 1)), key=lambda x: abs(x - msk))
    return best - D.timedelta(hours=3)
posts, seen = [], set()
for l in open(sys.argv[1]):
    p = json.loads(l)
    if p['url'] != CH or p['id'] in seen or not (T0 <= p['ts'] < T1): continue
    seen.add(p['id']); posts.append(p)
posts.sort(key=lambda p: p['ts'])
regimes, cur = [], None
for p in posts:
    t = p['text'].lower().replace('ё', 'е'); ts = P(p['ts'])
    m = SET.search(t); c = CLR.search(t)
    if m and not m.group(1) and cur is None: cur = {'start': stated(ts, m.group(2), m.group(3)), 'start_post': ts}
    elif c and cur: cur.update(end=stated(ts, c.group(1), c.group(2)), end_post=ts); regimes.append(cur); cur = None
rows = []
for f in sys.argv[2:]:
    for l in open(f):
        try: r = json.loads(l)
        except ValueError: continue
        if T0 <= r['ts'] < T1: rows.append((P(r['ts']), 'RU-RYA' in r.get('a', {})))
rows.sort(); eps, on = [], None
for t, a in rows:
    if a and on is None: on = t
    if not a and on is not None: eps.append((on, t)); on = None
if on: eps.append((on, rows[-1][0]))
h = lambda d: round(d.total_seconds() / 3600, 2)
out = {'regimes': [], 'map_only': [], 'snapshots': len(rows), 'posts': len(posts)}
used = set()
for g in regimes:
    ov = [i for i, (a, b) in enumerate(eps) if a < g['end'] + D.timedelta(hours=5) and b > g['start']]
    used.update(ov)
    a = min(eps[i][0] for i in ov) if ov else None; b = max(eps[i][1] for i in ov) if ov else None
    out['regimes'].append({'official_start': g['start'].isoformat(), 'official_end': g['end'].isoformat(),
        'official_h': h(g['end'] - g['start']), 'post_delay_min': round((g['end_post'] - g['end']).total_seconds() / 60, 1),
        'map_start': a and a.isoformat(), 'map_end': b and b.isoformat(),
        'start_diff_min': a and round((a - g['start']).total_seconds() / 60), 'end_late_h': b and h(b - g['end'])})
for i, (a, b) in enumerate(eps):
    if i not in used: out['map_only'].append({'start': a.isoformat(), 'end': b.isoformat(), 'h': h(b - a)})
lat = [r['end_late_h'] for r in out['regimes'] if r['end_late_h'] is not None]
out['official_hours'] = round(sum(r['official_h'] for r in out['regimes']), 2)
out['map_hours'] = round(sum(h(b - a) for a, b in eps), 2)
out['late_hours_total'] = round(sum(x for x in lat if x > 0), 2)
out['late_over_1h'] = sum(1 for x in lat if x > 1)
json.dump(out, open('result.json', 'w'), indent=1, default=str); print(json.dumps(out, indent=1, default=str))
# chart: one row per night, official regime vs map, hours UTC
import matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
for lang in ('en', 'ru'):
    fig, ax = plt.subplots(figsize=(11.7, 4.6), dpi=100)
    day0 = P(T0[:10] + 'T00:00Z')
    for g in regimes + [{'start': P(x['start']), 'end': P(x['end']), 'only': 1} for x in out['map_only']]: pass
    allint = [(a, b, 'map' if i in used else 'mo') for i, (a, b) in enumerate(eps)] + [(g['start'], g['end'], 'off') for g in regimes]
    for a, b, k in allint:
        x0 = (a - day0).total_seconds() / 86400; x1 = (b - day0).total_seconds() / 86400
        y = 1 if k == 'off' else 0
        ax.barh(y, x1 - x0, left=x0, height=0.55, color={'off': '#2a6f97', 'map': '#e07a1f', 'mo': '#b3261e'}[k])
    ax.set_yticks([0, 1]); ax.set_yticklabels(['Map (relay feeds)', 'MChS Ryazan (official)'] if lang == 'en' else ['Карта (ретрансляторы)', 'МЧС Рязанской обл. (официально)'])
    ticks = list(range(0, 8)); ax.set_xticks(ticks)
    ax.set_xticklabels([(day0 + D.timedelta(days=k)).strftime('%d.%m') for k in ticks])
    ax.set_xlim(0.7, (P(T1 + 'Z') - day0).total_seconds() / 86400 + 0.02); ax.set_ylim(-0.6, 1.6)
    for s in ('top', 'right', 'left'): ax.spines[s].set_visible(False)
    ax.grid(axis='x', color='#ddd', lw=0.6); ax.set_axisbelow(True); ax.tick_params(axis='y', length=0)
    ax.set_title('Ryazan region, UAV danger: official regime vs the map, 24.11-01.12.2026 (UTC)' if lang == 'en' else
                 'Рязанская область, беспилотная опасность: официальный режим и карта, 24.11-01.12.2026 (UTC)', loc='left', fontsize=12)
    plt.tight_layout(); plt.savefig('ryazan-official-vs-map%s.png' % ('' if lang == 'en' else '-ru')); plt.close()
