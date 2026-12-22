"""#928 /v1/connectivity/stats: hours each region spent degraded / in outage by IODA measurement.

Replays the stored 10-minute series with the live rule of net_measure.judge, so the numbers mean the same thing
as the status in /v1/connectivity: ratio = value / median of the same time of day (+-30 min) on the previous 7 days
(at least 3 days, baseline >= MIN_BLOCKS); a point is degraded/outage only when it and the point before are both
below the line; routing (bgp) degraded while pings answer -> degraded; no ping baseline -> routing alone.
Each judged point stands for the 10 minutes after it; a missing next point is no_data, never 'normal'.
"""
import json, statistics, threading
from array import array
try: import numpy as np
except ImportError: np = None   # optional: without it the same medians are computed in plain Python, just slower
try: from net_measure import DEGRADED, OUTAGE, MIN_BLOCKS, PERIOD   # one rule, owned by the collector
except ImportError: DEGRADED, OUTAGE, MIN_BLOCKS, PERIOD = 0.85, 0.60, 20, 600   # public copy without the collector; test_conn_stats checks they match

DAY = 86400

class Points:
    """[[t, v], ...] kept as an int64 array plus values. 22.12: as nested lists the 15-day series took ~85 MB, and every
    10-minute reload held two copies; the API hit its memory limit and was killed. Iterates as (t, v) pairs."""
    __slots__ = ('t', 'v')
    def __init__(self, pts):
        self.t = array('q', [int(p[0]) for p in pts]); v = [p[1] for p in pts]
        self.v = array('q', v) if all(type(x) is int for x in v) else v
    def __iter__(self): return zip(self.t, self.v)
    def __len__(self): return len(self.t)

def load_series(path):
    """Read the series file one region at a time, so the whole parsed file never exists as Python lists."""
    with open(path, encoding='utf-8') as f: s = f.read()
    dec = json.JSONDecoder(); out = {}; n = len(s)
    def skip(i):
        while i < n and s[i] in ' \t\r\n': i += 1
        return i
    i = skip(0)
    if s[i:i + 1] != '{': raise ValueError('series: object expected')
    i = skip(i + 1)
    if s[i:i + 1] == '}': return out
    while True:
        code, i = dec.raw_decode(s, i); i = skip(i)
        if s[i:i + 1] != ':': raise ValueError('series: colon expected')
        row, i = dec.raw_decode(s, skip(i + 1)); out[code] = {k: Points(v) for k, v in row.items()}
        i = skip(i); c = s[i:i + 1]
        if c == '}': return out
        if c != ',': raise ValueError('series: truncated')
        i = skip(i + 1)

STEP = 300   # both IODA series sit on a 5-minute grid (pings use every second slot)

def ratios_np(pts):
    """Same numbers as ratios_py, vectorised. 22.12: the pure-Python medians held the interpreter ~10 s after every reload.
    Returns None when a point is off the 5-minute grid, so the caller uses ratios_py."""
    d = {int(t): v for t, v in pts}
    if not d: return {}
    t = np.array(sorted(d), dtype=np.int64); v = np.array([d[x] for x in t.tolist()], dtype=np.float64)
    if (t % STEP).any() or not np.isfinite(v).all(): return None
    pos = (t - t[0]) // STEP; pad = 7 * DAY // STEP + 1800 // STEP   # room before the first point: look-ups there find gaps
    grid = np.full(pad + int(pos[-1]) + 1, np.inf); grid[pad + pos] = v
    back = np.array([[(k * DAY - o) // STEP for o in range(-1800, 1801, PERIOD)] for k in range(1, 8)])
    win = grid[(pad + pos)[:, None, None] - back[None]]            # points x days x offsets; gaps are inf and sort last
    days = np.isfinite(win).any(axis=2).sum(axis=1); ok = np.nonzero(days >= 3)[0]
    win = win[ok].reshape(len(ok), back.size); cnt = np.isfinite(win).sum(axis=1); win.sort(axis=1); row = np.arange(len(ok))
    b = (win[row, (cnt - 1) // 2] + win[row, cnt // 2]) / 2
    keep = b >= MIN_BLOCKS
    return dict(zip(t[ok[keep]].tolist(), (v[ok[keep]] / b[keep]).tolist()))

def ratios(pts):
    r = ratios_np(pts) if np is not None else None
    return ratios_py(pts) if r is None else r

def ratios_py(pts):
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
            if t % PERIOD: continue   # stats() reads only the 10-minute grid; 5-minute bgp points in between were dead weight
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
        if _C['key'] != key:
            _C['key'] = _C['rep'] = None   # free the old replay first, two at once is what hurt
            _C['rep'] = replay(ser); _C['key'] = key
        return _C['rep']
