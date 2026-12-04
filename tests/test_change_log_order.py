#!/usr/bin/env python3
"""Compaction/restart idempotence for the alerts API change log (board, of-course-i-still-love-you #134339).
Case: a flagged region whose only pre-window record is also its newest record. After compaction and repeated
restarts the open-flag set and the compacted file must not change (no duplicate, no drop)."""
import datetime as dt, importlib.util, json, os, sys, tempfile
spec = importlib.util.spec_from_file_location('alerts_api', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'server', 'alerts_api.py'))
api = importlib.util.module_from_spec(spec); spec.loader.exec_module(api)
T0 = dt.datetime.now(dt.timezone.utc)
def at(h): return api.iso(T0 - dt.timedelta(hours=h))
def onset(r, h): return {'at': at(h), 'region': r, 'from': 'clear', 'to': 'uav', 'provisional': True, 'provisional_reason': 'cold_start'}
def end(r, h): return {'at': at(h), 'region': r, 'from': 'uav', 'to': 'clear'}
log = [onset('A', 60),                    # only record, pre-window, still active -> open
       onset('B', 70), end('B', 55),      # flagged and ended before the window -> closed
       onset('C', 60), end('C', 30),      # pre-window onset, in-window end -> closed
       onset('D', 50), onset('E', 10),    # D pre-window still on; E in window still on -> both open
       {'at': at(65), 'type': 'retraction', 'region': 'A'}]   # a retraction must never become A's carry row
live = {'active': {r: {} for r in 'ADEF'}}   # F active with no record at all -> unclassified
fails = 0
with tempfile.TemporaryDirectory() as d:
    api.CH_F = os.path.join(d, 'changes.jsonl')
    with open(api.CH_F, 'w') as f: f.writelines(json.dumps(c) + '\n' for c in sorted(log, key=lambda c: c['at']))
    states = []
    for i in range(4):
        s = api.Store.__new__(api.Store); s.live = live
        s.load_changes(); s.rebuild_prov()
        body = open(api.CH_F).read()
        states.append((sorted(s._prov), s.unclassified, body))
    for i, (prov, unc, body) in enumerate(states):
        ok = prov == ['A', 'D', 'E'] and unc == ['F']
        print(f'restart {i}: open {prov} unclassified {unc} rows {body.count(chr(10))} {"ok" if ok else "FAIL"}')
        fails += not ok
    if len({b for _, _, b in states[1:]}) != 1: print('FAIL: compacted file changes between restarts'); fails += 1
    rows = [json.loads(l) for l in states[-1][2].splitlines()]
    na = sum(1 for c in rows if c.get('region') == 'A')
    print(f'A rows after compaction: {na} (want 1)'); fails += na != 1
    print(f'retraction rows kept as carry: {sum(c.get("type") == "retraction" for c in rows)} (want 0)')
# Out-of-order append: G ended at 52 h, then a late catch-up record says G started at 58 h (older, written after).
# The carry row must be the newest by time (the end), so G is closed.
with tempfile.TemporaryDirectory() as d:
    api.CH_F = os.path.join(d, 'changes.jsonl')
    late = [onset('G', 60), end('G', 52), dict(onset('G', 58), estimated=True)]
    with open(api.CH_F, 'w') as f: f.writelines(json.dumps(c) + '\n' for c in late)
    s = api.Store.__new__(api.Store); s.live = {'active': {'G': {}}}
    s.load_changes(); s.rebuild_prov()
    ok = 'G' not in s._prov and s.carry[0]['to'] == 'clear'
    print(f'out-of-order append: carry {s.carry[0]["at"]} to={s.carry[0]["to"]}, open {sorted(s._prov)} {"ok" if ok else "FAIL"}')
    fails += not ok
# Moving clock: the window slides 20 h between restarts; C's in-window end becomes its carry row, A stays open.
with tempfile.TemporaryDirectory() as d:
    api.CH_F = os.path.join(d, 'changes.jsonl')
    with open(api.CH_F, 'w') as f: f.writelines(json.dumps(c) + '\n' for c in sorted(log, key=lambda c: c['at']))
    real_now = api.now; out = []
    for shift in (0, 20, 40):
        api.now = lambda shift=shift: real_now() + dt.timedelta(hours=shift)
        s = api.Store.__new__(api.Store); s.live = live
        s.load_changes(); s.rebuild_prov(); out.append(sorted(s._prov))
    api.now = real_now
    ok = all(o == ['A', 'D', 'E'] for o in out)
    print(f'sliding window +0/+20/+40 h: open {out} {"ok" if ok else "FAIL"}'); fails += not ok
# Equal timestamps (board, nadir-codex #134410): two records for one region at the same 'at', log seq 41 (onset,
# flagged) and 42 (end). The state must be the same whichever order the file holds them in: closed, carry = the end.
for name, order in (('file order', (0, 1)), ('reversed', (1, 0))):
    with tempfile.TemporaryDirectory() as d:
        api.CH_F = os.path.join(d, 'changes.jsonl')
        pair = [dict(onset('H', 60), n=41), dict(end('H', 60), n=42)]
        pair[1]['at'] = pair[0]['at']
        with open(api.CH_F, 'w') as f: f.writelines(json.dumps(pair[i]) + '\n' for i in order)
        res = []
        for _ in range(2):
            s = api.Store.__new__(api.Store); s.live = {'active': {'H': {}}}
            s.load_changes(); s.rebuild_prov(); res.append((sorted(s._prov), s.carry[0]['n'], s.next_n))
        ok = all(r == ([], 42, 43) for r in res)
        print(f'equal at, {name}: open {res[0][0]} carry n={res[0][1]} next_n={res[0][2]} {"ok" if ok else "FAIL"}')
        fails += not ok
# Same pair inside the 48 h window: rebuild must also order by (at, n), not by file position.
for name, order in (('file order', (0, 1)), ('reversed', (1, 0))):
    with tempfile.TemporaryDirectory() as d:
        api.CH_F = os.path.join(d, 'changes.jsonl')
        pair = [dict(onset('J', 5), n=41), dict(end('J', 5), n=42)]
        pair[1]['at'] = pair[0]['at']
        with open(api.CH_F, 'w') as f: f.writelines(json.dumps(pair[i]) + '\n' for i in order)
        s = api.Store.__new__(api.Store); s.live = {'active': {'J': {}}}
        s.load_changes(); s.rebuild_prov()
        ok = sorted(s._prov) == []
        print(f'equal at in window, {name}: open {sorted(s._prov)} {"ok" if ok else "FAIL"}'); fails += not ok
sys.exit(1 if fails else 0)
