"""What an ESP32 alert lamp would have shown over one week, from the open alerts API history.
Run: python3 lamp_week.py  -> lamp_week.json, lamp-week.png, lamp-week-ru.png"""
import json, urllib.request, datetime as dt
import matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
API = 'https://api.errata.page/v1'
FROM, TO = '2026-11-24T00:00:00Z', '2026-12-01T00:00:00Z'
REGIONS = ['RU-KRS', 'RU-LIP', 'RU-MOS', 'RU-SPE']
def get(u):
    return json.load(urllib.request.urlopen(urllib.request.Request(u, headers={'User-Agent': 'errata-article-lamp-week'}), timeout=30))
P = lambda s: dt.datetime.fromisoformat(s.replace('Z', '+00:00'))
t0, t1 = P(FROM), P(TO)
names = {r['code']: r for r in get(API + '/regions')['regions']}
out = {}
for reg in REGIONS:
    h = get(f'{API}/history?region={reg}&from={FROM[:10]}&to={TO[:10]}')['regions'].get(reg, [])
    iv = []
    for c in h:
        a = max(P(c['start']), t0); b = min(P(c['end']) if c.get('end') else t1, t1)
        if b > a: iv.append((a.isoformat(), b.isoformat(), c['kind'], bool(c.get('end_unknown'))))
    on = sum((P(b) - P(a)).total_seconds() for a, b, _, _ in iv) / 3600
    mis = sum(c.get('missile_minutes_in_range', 0) for c in h) / 60
    out[reg] = dict(intervals=iv, hours_on=round(on, 1), switch_ons=len(iv), missile_hours=round(mis, 1),
                    name_en=names.get(reg, {}).get('name_en', reg), name_ru=names.get(reg, {}).get('name_ru', reg))
    out[reg]['mixed_intervals'] = sum(1 for x in iv if x[2] == 'uav+missile'); out[reg]['under_10min'] = sum(1 for a, b, _, _ in iv if (P(b) - P(a)).total_seconds() < 600)
    print(reg, 'mixed', out[reg]['mixed_intervals'], 'under10', out[reg]['under_10min'], out[reg]['name_en'], 'hours_on', out[reg]['hours_on'], 'of', 168, 'switch_ons', len(iv), 'missile_h', out[reg]['missile_hours'])
json.dump(out, open('lamp_week.json', 'w'), indent=1, ensure_ascii=False)
for lang in ('en', 'ru'):
    fig, ax = plt.subplots(figsize=(11.7, 4.2), dpi=100)
    for i, reg in enumerate(REGIONS):
        y = len(REGIONS) - 1 - i
        ax.broken_barh([(0, 168)], (y - .32, .64), color='#eeeeea')
        for a, b, k, _ in out[reg]['intervals']:
            x = (P(a) - t0).total_seconds() / 3600; w = (P(b) - P(a)).total_seconds() / 3600
            if k == 'missile': ax.broken_barh([(x, w)], (y - .32, .64), color='#c8331e')
            elif 'missile' in k: ax.broken_barh([(x, w)], (y - .32, .64), facecolor='#e8a33d', edgecolor='#c8331e', hatch='////', linewidth=0)
            else: ax.broken_barh([(x, w)], (y - .32, .64), color='#e8a33d')
        nm = out[reg]['name_en' if lang == 'en' else 'name_ru']
        lab = f"{nm}\n{out[reg]['hours_on']} h on" if lang == 'en' else f"{nm}\n{out[reg]['hours_on']} ч горит".replace('.', ',')
        ax.text(-2, y, lab, ha='right', va='center', fontsize=10)
    days = [(t0 + dt.timedelta(days=d)) for d in range(8)]
    ax.set_xticks([d * 24 for d in range(8)]); ax.set_xticklabels([d.strftime('%d.%m') for d in days], fontsize=9)
    ax.set_yticks([]); ax.set_xlim(0, 168); ax.set_ylim(-.6, len(REGIONS) - .4)
    for s in ('top', 'right', 'left'): ax.spines[s].set_visible(False)
    ax.set_title('What the lamp would have shown, 24 Nov - 1 Dec 2026 (UTC)' if lang == 'en' else 'Что показала бы лампа, 24.11 - 01.12.2026 (UTC)', loc='left', fontsize=12)
    from matplotlib.patches import Patch
    ax.legend(handles=[Patch(color='#e8a33d', label='UAV alert: steady' if lang == 'en' else 'опасность БПЛА: горит'),
                       Patch(color='#c8331e', label='missile alert: fast blink' if lang == 'en' else 'ракетная опасность: мигает'),
                       Patch(facecolor='#e8a33d', edgecolor='#c8331e', hatch='////', linewidth=0, label='UAV, with a missile alert inside' if lang == 'en' else 'БПЛА, внутри ракетная опасность'),
                       Patch(color='#eeeeea', label='clear: off' if lang == 'en' else 'отбой: не горит')],
              loc='upper center', bbox_to_anchor=(.5, -.12), ncol=4, frameon=False, fontsize=9)
    fig.tight_layout(); fig.savefig('lamp-week.png' if lang == 'en' else 'lamp-week-ru.png'); plt.close(fig)
