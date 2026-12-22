#!/usr/bin/env python3
"""alerts_archive — every closed alert interval since collection began, as one CSV, rebuilt daily (#1193, 22.12).
Why: /v1/history answers at most 62 days and the API keeps three monthly files in memory, so from 1 February 2027 the
November intervals could not be asked for at all. This runs apart from the API (which has a 300 MB limit), over ALL
monthly snapshot files, with the API's own interval code, so the two cannot disagree on rules.
Writes $ALERTS_DATA_DIR/archive/alerts-history.csv (+ .json with from/until/rows/sha256), served at /v1/archive.csv.
Refuses to replace a file with one that starts later or has lost more than 1% of its rows.
usage: server/alerts_archive.py [--dry]"""
import csv, datetime as dt, glob, hashlib, io, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import alerts_api as A
CSV_F, META_F = A.ARCHIVE_F + '.csv', A.ARCHIVE_F + '.json'; OUT = os.path.dirname(CSV_F)
COLS = ['region', 'start', 'end', 'end_unknown', 'kind', 'minutes', 'missile_minutes', 'decided_by', 'ended', 'alert_id', 'retracted_minutes', 'retracted_missile_minutes']

def snaps(files):
    rows = []
    for f in files:
        for line in open(f):
            try: r = json.loads(line); rows.append((A.parse_t(r['ts']), r.get('a') or {}))
            except (ValueError, KeyError): pass
    rows.sort(key=lambda x: x[0]); return rows

def build(rows):
    s = A.Store.__new__(A.Store)   # interval and label code only: no live state, no change log writes
    kb = os.path.join(A.LIVE, 'known_bad.tsv'); s.known_bad = A.read_known_bad(kb) if os.path.exists(kb) else []
    ints = s.intervals(rows[0][0], rows[-1][0], None, rows=rows)
    out = [[r, c['start'], c['end'], 1 if c.get('end_unknown') else 0, c['kind'], c['minutes_in_range'], c['missile_minutes_in_range'],
            c.get('decided_by', ''), c.get('ended') or '', c.get('alert_id') or '',
            c.get('retracted_minutes', 0), c.get('retracted_missile_minutes', 0)] for r, L in ints.items() for c in L if c.get('end')]
    return sorted(out, key=lambda x: (x[1], x[0]))

def main(dry=False):
    files = sorted(glob.glob(os.path.join(A.LIVE, '20??-??.jsonl'))); rows = snaps(files)
    if not rows: print('no snapshots in ' + A.LIVE); return 1
    out = build(rows)
    b = io.StringIO(); w = csv.writer(b, lineterminator='\n'); w.writerow(COLS); w.writerows(out); body = b.getvalue().encode()
    meta = {'from': A.iso(rows[0][0]), 'until': A.iso(rows[-1][0]), 'rows': len(out), 'bytes': len(body),
            'sha256': hashlib.sha256(body).hexdigest(), 'months': [os.path.basename(f)[:7] for f in files]}
    try: old = json.load(open(META_F))
    except (OSError, ValueError): old = None
    if old and (meta['from'] > old['from'] or meta['rows'] < 0.99 * old['rows']):
        print('REFUSED: would lose history', json.dumps({'old': old, 'new': meta})); return 1
    if not dry:
        os.makedirs(OUT, exist_ok=True)
        for f, d in ((CSV_F, body), (META_F, json.dumps(meta).encode())):
            open(f + '.tmp', 'wb').write(d); os.replace(f + '.tmp', f)
    print(json.dumps(meta)); return 0

if __name__ == '__main__': sys.exit(main('--dry' in sys.argv))
