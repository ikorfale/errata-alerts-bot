"""table.py compare.json alerts.json — per-region numbers for the article table and the list of official sources."""
import json, sys
d = json.load(open(sys.argv[1])); a = json.load(open(sys.argv[2]))
h = lambda m: round(m / 60, 1)
T = {'over': 0, 'early': 0, 'miss': 0, 'reg': 0, 'hrs': 0}
for k, v in sorted(d.items(), key=lambda kv: -sum(kv[1]['minutes'].values())):
    m = v['minutes']; o, e, mi = m['overstay'], m['map_only'] + m['early_start'], m['missed'] + m['early_clear'] + m['late_start']
    T['over'] += o; T['early'] += e; T['miss'] += mi; T['reg'] += v['regimes']; T['hrs'] += v['official_hours']
    print(f"{k:7} from {v['compare_from'][5:16]} kinds {''.join(v['kinds'])} regimes {v['regimes']} official_h {v['official_hours']} overstay_h {h(o)} map_on_unofficial_h {h(e)} official_not_shown_h {h(mi)} missile_not_shown_min {v['missile_minutes_official_not_on_map']}")
print('TOTAL regimes', T['reg'], 'official_h', round(T['hrs'], 1), 'overstay_h', h(T['over']), 'map_on_unofficial_h', h(T['early']), 'official_not_shown_h', h(T['miss']))
print('official sources', len(a['official_sources']))
for k, v in a['official_sources'].items(): print(' ', k, v['url'], ','.join(v.get('kinds', ['uav', 'missile'])))
