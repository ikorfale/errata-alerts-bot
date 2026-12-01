#!/usr/bin/env python3
"""One day of alerts-API clients: per program requests, distinct UA strings, median gap, gap mode, hour profile,
legacy vs v1, query params used. Usage: apiday.py YYYY-MM-DD [--json out.json]. Reads the nginx access log only;
there are no IPs behind the tunnel, so a program = UA product token (several installs share one)."""
import sys, re, json, statistics as st, datetime as dt, collections as C
sys.path.insert(0, 'tools')
import api_stats as A
LINE = re.compile(r'\S+ \S+ \S+ \[(\d\d)/(\w{3})/(\d{4}):(\d\d):(\d\d):(\d\d) [^\]]+\] "(\S+) (\S+) [^"]*" (\d{3}) (\d+|-) "[^"]*" "([^"]*)"')
day = dt.date.fromisoformat(sys.argv[1])
P = C.defaultdict(lambda: {'t': [], 'uas': set(), 'ep': C.Counter(), 'q': C.Counter(), 'st': C.Counter()})
for ln in open(A.LOG, errors='replace'):
    m = LINE.match(ln)
    if not m: continue
    d = dt.date(int(m[3]), A.MON[m[2]], int(m[1]))
    if d != day: continue
    path, code, ua = m[8], int(m[9]), m[11]
    if path.startswith('/v1/'): path = '/api' + path
    if not path.startswith(('/api/alerts', '/api/v1')): continue
    name, kind = A.client(ua)
    if kind != 'program': continue
    r = P[name]; r['st'][code // 100 * 100] += 1
    if code >= 300: continue
    r['t'].append(int(m[4]) * 3600 + int(m[5]) * 60 + int(m[6])); r['uas'].add(ua)
    r['ep']['legacy' if path.startswith('/api/alerts') else A.endpoint(path)] += 1
    for k in re.findall(r'[?&]([a-z_]+)=', path): r['q'][k] += 1
out = []
for name, r in sorted(P.items(), key=lambda kv: -len(kv[1]['t'])):
    t = sorted(r['t']); g = [b - a for a, b in zip(t, t[1:])]
    hours = C.Counter(x // 3600 for x in t)
    mode = C.Counter(round(x / 5) * 5 for x in g if x > 0).most_common(1)
    out.append({'program': name, 'requests': len(t), 'ua_strings': len(r['uas']), 'first': t and '%02d:%02d' % divmod(t[0] // 60, 60),
                'last': t and '%02d:%02d' % divmod(t[-1] // 60, 60), 'active_hours': len(hours),
                'median_gap_s': st.median(g) if g else None, 'gap_mode_s': mode[0][0] if mode else None,
                'same_second_share': round(sum(1 for x in g if x == 0) / len(g), 2) if g else None,
                'endpoints': dict(r['ep']), 'params': dict(r['q']), 'status': dict(r['st'])})
for o in out:
    print(f"{o['program'][:24]:24} {o['requests']:6} ua={o['ua_strings']:2} {o['first']}-{o['last']} h={o['active_hours']:2} "
          f"med={o['median_gap_s']} mode={o['gap_mode_s']} same={o['same_second_share']} {o['params']} {o['endpoints']}")
if '--json' in sys.argv: json.dump({'day': str(day), 'programs': out}, open(sys.argv[sys.argv.index('--json') + 1], 'w'), indent=1)
