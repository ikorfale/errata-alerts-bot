"""#928 /v1/connectivity/stats: hours each region spent degraded / in outage by IODA measurement.

Replays the stored 10-minute series with the live rule of net_measure.judge, so the numbers mean the same thing
as the status in /v1/connectivity: ratio = value / median of the same time of day (+-30 min) on the previous 7 days
(at least 3 days, baseline >= MIN_BLOCKS); a point is degraded/outage only when it and the point before are both
below the line; routing (bgp) degraded while pings answer -> degraded; no ping baseline -> routing alone.
Each judged point stands for the 10 minutes after it; a missing next point is no_data, never 'normal'.
"""
import statistics, threading
try: from net_measure import DEGRADED, OUTAGE, MIN_BLOCKS, PERIOD   # one rule, owned by the collector
except ImportError: DEGRADED, OUTAGE, MIN_BLOCKS, PERIOD = 0.85, 0.60, 20, 600   # public copy without the collector; test_conn_stats checks they match

DAY = 86400

def ratios(pts):
    d = {int(t): v for t, v in pts}
    out = {}
    for t, v in d.items():
        vals, days = [], 0
        for k in range(1, 8):
            c = t - k * DAY
            got = [d[c + o] for o in range(-1800, 1801, PERIOD) if c + o in d]
            if got: days += 1; vals += got
        if days < 3: continue
        b = statistics.median(vals)
        if b >= MIN_BLOCKS: out[t] = v / b
    return out

def statuses(pts):
    """{t: (status, ratio)} for every point t that has a judged predecessor, same two-point rule as the live collector"""
    r = ratios(pts); ts = sorted(int(t) for t, _ in pts); out = {}
    for a, b in zip(ts, ts[1:]):
        if a in r and b in r:
            w = max(r[a], r[b])
            out[b] = ('outage' if w < OUTAGE else 'degraded' if w < DEGRADED else 'normal', r[b])
    return out

def replay(ser):
    """region -> {t: (status, ratio, basis)} on the 10-minute grid"""
    res = {}
    for code, s in ser.items():
        p = statuses(s.get('ping-slash24') or []); g = statuses(s.get('bgp') or [])
        row = {}
        for t in set(p) | set(g):
            ps, pr = p.get(t, ('no_data', None)); gs, _ = g.get(t, ('no_data', None))
            st, basis = ps, 'active_probing'
            if st == 'normal' and gs in ('degraded', 'outage'): st = 'degraded'
            if st == 'no_data' and gs != 'no_data': st, basis = gs, 'bgp'
            row[t] = (st, pr, basis)
        res[code] = row
    return res

def stats(rep, t0, t1):
    """per region: hours by status inside [t0, t1), episodes of degraded/outage, the longest one, worst ratio"""
    out = {}
    start = int(t0) - int(t0) % PERIOD + (PERIOD if t0 % PERIOD else 0)
    grid = range(start, int(t1) - PERIOD + 1, PERIOD)
    for code, row in rep.items():
        h = {'normal': 0, 'degraded': 0, 'outage': 0, 'no_data': 0}
        eps, cur, longest, worst, worst_at, first_bad = 0, 0, 0, None, None, None
        for t in grid:
            st, r, _ = row.get(t, ('no_data', None, None))
            h[st] += 1
            if st in ('degraded', 'outage'):
                if cur == 0: eps += 1
                if first_bad is None: first_bad = t
                cur += 1; longest = max(longest, cur)
                if r is not None and (worst is None or r < worst): worst, worst_at = r, t
            elif st == 'normal': cur = 0
            # no_data neither ends nor extends an episode: a gap is missing data, not recovery
        k = PERIOD / 3600
        out[code] = {'hours_degraded': round(h['degraded'] * k, 2), 'hours_outage': round(h['outage'] * k, 2),
                     'hours_normal': round(h['normal'] * k, 2), 'hours_no_data': round(h['no_data'] * k, 2),
                     'episodes': eps, 'longest_episode_hours': round(longest * k, 2),
                     'worst_ratio': round(worst, 3) if worst is not None else None, 'worst_at': worst_at, 'first_bad_at': first_bad}
    return out

_C = {'key': None, 'rep': None}
_L = threading.Lock()
def cached_replay(ser, key):
    with _L:
        if _C['key'] != key: _C['rep'], _C['key'] = replay(ser), key
        return _C['rep']
