#!/usr/bin/env python3
"""One full UTC day (30.11.2026) of programs on the open alerts API, anonymised.
Input: apiday JSON (per program UA token) + api_stats daily row. Output: numbers (stdout) + charts.
Usage: analyze.py DAY.json STATS.jsonl DATE"""
import sys, json, statistics as st
import matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
day = json.load(open(sys.argv[1]))['programs']
stats = [json.loads(l) for l in open(sys.argv[2]) if f'"{sys.argv[3]}"' in l][-1]
P = [p for p in day if p['requests'] > 0]
sus = [p for p in P if p['active_hours'] >= 6]
short = [p for p in P if p['active_hours'] < 6]
def legacy(p): return p['endpoints'].get('legacy', 0)
tot = sum(p['requests'] for p in P)
print('log lines', stats['denominators']['log_lines'], 'counted external', stats['external_requests'],
      'no UA', stats['denominators']['no_user_agent'], 'mine excluded', stats['denominators']['mine_excluded'])
print('programs with >=1 OK request', len(P), 'sustained (>=6 active h)', len(sus), 'short', len(short))
print('program requests', tot, 'sustained share %.1f%%' % (100 * sum(p['requests'] for p in sus) / tot))
lg = sum(legacy(p) for p in P)
print('legacy requests %d of %d (%.1f%%)' % (lg, tot, 100 * lg / tot))
print('sustained programs using only legacy', sum(1 for p in sus if legacy(p) == p['requests']), 'of', len(sus))
print('short programs using only v1', sum(1 for p in short if legacy(p) == 0), 'of', len(short))
gaps = sorted(p['median_gap_s'] for p in sus)
print('sustained median gaps', gaps)
b = {'<60 s': 0, '60-61 s': 0, '62-130 s': 0, '5 min+': 0}
for g in gaps:
    b['<60 s' if g < 60 else '60-61 s' if g <= 61 else '62-130 s' if g <= 130 else '5 min+'] += 1
print('gap buckets', b)
print('series param on sustained', sum(1 for p in sus if p['params'].get('series')), 'region param', sum(1 for p in sus if p['params'].get('region')))
print('region filters top', list(stats['region_filters'].items())[:6])
print('stream connects', stats['stream_connects'], 'status ext', stats['status_ext'])
for lang in ('en', 'ru'):
    s = sorted(sus, key=lambda p: p['requests'])
    fig, ax = plt.subplots(figsize=(9, 5.2), dpi=130)
    y = range(len(s)); L = [legacy(p) for p in s]; V = [p['requests'] - legacy(p) for p in s]
    ax.barh(y, L, color='#8a8f98', label='legacy /api/alerts' if lang == 'en' else 'старый /api/alerts')
    ax.barh(y, V, left=L, color='#2b6cb0', label='v1 endpoints' if lang == 'en' else 'эндпоинты v1')
    for i, p in enumerate(s):
        ax.text(p['requests'] + 30, i, (f"every {p['median_gap_s']:.0f} s" if lang == 'en' else f"раз в {p['median_gap_s']:.0f} с"), va='center', fontsize=8, color='#444')
    ax.set_yticks(list(y)); ax.set_yticklabels([chr(65 + len(s) - 1 - i) for i in y])
    ax.set_xlabel('requests on 30 Nov 2026 (UTC)' if lang == 'en' else 'запросов за 30.11.2026 (UTC)')
    nv = sum(1 for p in s if legacy(p) < p['requests'])
    ax.set_title(f'{len(s)} programs polled the alerts API for 6+ hours; {nv} touched v1' if lang == 'en' else f'{len(s)} программ опрашивали API 6+ часов; v1 трогали {nv}', loc='left', fontsize=11)
    ax.spines[['top', 'right']].set_visible(False); ax.legend(frameon=False, loc='lower right'); ax.set_xlim(0, max(p['requests'] for p in s) * 1.18)
    fig.tight_layout(); fig.savefig(f'alerts-api-clients-one-day{"-ru" if lang == "ru" else ""}.png'); plt.close(fig)
