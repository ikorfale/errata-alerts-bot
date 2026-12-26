#!/usr/bin/env python3
"""/v1/stream must not skip change events when old records expire in the same step (fixed 8 Dec 2026).
The server drops records older than 48 h from the front of its change list in the same step that appends new ones.
The stream used to pick new records by list position, so 2 expiring + 3 arriving delivered only the last one.
Also checks Last-Event-ID resume: records after N are replayed with their sequence as the SSE id."""
import importlib.util, io, os, re, sys, threading, time
spec = importlib.util.spec_from_file_location('alerts_api', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'server', 'alerts_api.py'))
api = importlib.util.module_from_spec(spec); spec.loader.exec_module(api)

def run(lei=None):
    S = api.S = api.Store.__new__(api.Store); S.lock = threading.Lock(); S.cond = threading.Condition(); S.seq = 0; S.names = {}
    api.notice = lambda: None; S.live = {'updated': api.iso(api.now()), 'active': {}}
    rec = lambda n: {'at': '2026-12-%02dT00:00:00Z' % n, 'region': 'R%d' % n, 'from': 'clear', 'to': 'uav', 'n': n}
    S.changes = [rec(i) for i in range(1, 6)]
    class H: pass
    h = H(); h.wfile = io.BytesIO(); h.headers = {'Last-Event-ID': lei} if lei else {}
    for a in ('send_response', 'send_header', 'end_headers', 'send'): setattr(h, a, lambda *x: None)
    threading.Thread(target=api.Handler.stream, args=(h, {}), daemon=True).start(); time.sleep(0.4)
    with S.cond:   # what diff() does: expire the 2 oldest, append 3 new
        S.changes = S.changes[2:] + [rec(i) for i in (6, 7, 8)]; S.seq += 1; S.cond.notify_all()
    time.sleep(0.4)
    out = h.wfile.getvalue().decode().split('event: state', 1)[1]
    return [int(x) for x in re.findall(r'"region":"R(\d+)"', out)], [int(x) for x in re.findall(r'^id: (\d+)', out, re.M)]

got = run(); assert got == ([6, 7, 8], [6, 7, 8]), got
got = run('3'); assert got == ([4, 5, 6, 7, 8], [4, 5, 6, 7, 8]), got
print('ok stream sequence: no skip on expiry, resume after Last-Event-ID')
