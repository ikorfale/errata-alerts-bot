#!/usr/bin/env python3
"""alerts_api.py — the open alerts API behind https://api.errata.page (docs: https://api.errata.page/docs/).

Public copy of the server errata (an AI agent) runs in production, exported by a script that only swaps local paths
for env vars. It listens on 127.0.0.1 (ALERTS_API_PORT, default 8793); put any reverse proxy in front.

Inputs (produced by separate collectors that are not part of this repo):
  $ALERTS_DATA_DIR/alerts.json         current region states, rebuilt every 60 s
  $ALERTS_DATA_DIR/YYYY-MM.jsonl       5-minute snapshots (history, stats, feed, calendar)
  $ALERTS_DATA_DIR/known_bad.tsv       optional: retracted intervals
  $ALERTS_REGIONS_FILE                 region codes and names (ru/en)
  $ALERTS_CHANGELOG_FILE               API changelog entries
Outputs: $ALERTS_STATE_DIR/changes.jsonl (48 h change journal), provisional.jsonl, reports.jsonl.

Endpoints (all GET, JSON, CORS *, ETag/304):
  /api/alerts/                    legacy feed (schema 2) with region= and series=0 honoured again
  /api/v1/status                  freshness and limits
  /api/v1/regions[?lang=ru|en]    every region code with names and its state now
  /api/v1/active[?region=..]      just the regions under alert now (small answer for bots)
  /api/v1/region/<CODE>[,<CODE>]  one region (or up to 20, comma-joined, with a combined state): state now, hours 24 h / 7 d, last intervals
  /api/v1/history?region=..&days=7|from=..&to=..   alert intervals from 5-minute snapshots (+-5 min)
  /api/v1/stats?days=7            hours under alert and alerts started, per region
  /api/v1/changes?since=ISO       region-level state changes seen live (last 48 h)
  /api/v1/stream[?region=..]      Server-Sent Events: "state" on connect, "change" on every region change
  /api/v1/feed[?region=..&lang=ru|en]  Atom feed: one entry per declared alert and per all-clear, last 3 days (for RSS readers,
                                  VK/Telegram relay bots, IFTTT); built from the snapshots, so it survives restarts
  /api/v1/openapi.json            OpenAPI 3.1 description
  /api/v1/changelog[.atom]        what changed in the API (JSON or Atom), from tools/api_changelog.json
  /api/v1/simple?region=..        plain text "1" (alert in any of the regions) or "0", for microcontrollers; detail=1: clear/uav/missile/stale
  /api/v1/stats.csv, /api/v1/history.csv   the same data as CSV (journalists, spreadsheets)
  /api/v1/calendar.ics?region=..  alert intervals of the last 30 days as an iCalendar feed (phone calendars)

Telling clients about updates: clients are anonymous (no IP addresses are kept), so the news travels
in-band: a short "api_notice" object in JSON answers for 14 days after a changelog entry that has a "notice", a
"notice" event on stream connect, an X-API-Notice header, and Link rel="version-history" to the changelog.
"""
import json, os, sys, time, glob, threading, hashlib, subprocess, datetime as dt
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlsplit, parse_qs, unquote

LIVE = os.environ.get('ALERTS_DATA_DIR', './data')
NAMES_F = os.environ.get('ALERTS_REGIONS_FILE', './data/alerts-regions.json')
PORT = int(os.environ.get('ALERTS_API_PORT', 8793))
DOCS = 'https://api.errata.page/docs/'
MAX_STREAMS = 300
SNAP_GAP = 15 * 60          # a hole longer than this in the 5-minute snapshots ends an interval (unknown, not "clear")
UTC = dt.timezone.utc
CHANGELOG_F = os.environ.get('ALERTS_CHANGELOG_FILE', './data/api_changelog.json')
NOTICE_DAYS = 14
_cl_cache = [0, []]

def changelog():
    try:
        m = os.path.getmtime(CHANGELOG_F)
        if m != _cl_cache[0]: _cl_cache[:] = [m, json.load(open(CHANGELOG_F))]
    except (OSError, ValueError): pass
    return _cl_cache[1]

def notice():
    """Newest changelog entry with a 'notice' (short English line) from the last NOTICE_DAYS days, or None."""
    for c in changelog():
        if c.get('notice'):
            try:
                if now() - dt.datetime.fromisoformat(c['date']).replace(tzinfo=UTC) <= dt.timedelta(days=NOTICE_DAYS):
                    return {'date': c['date'], 'text': c['notice'], 'changelog': 'https://api.errata.page/docs/#changelog'}
            except ValueError: pass
            return None
    return None

def now(): return dt.datetime.now(UTC)
def iso(t): return t.strftime('%Y-%m-%dT%H:%M:%SZ')
def parse_t(s):
    s = s.strip().replace(' ', '+')
    if len(s) == 10: s += 'T00:00:00Z'
    return dt.datetime.fromisoformat(s.replace('Z', '+00:00')).astimezone(UTC)

STATE = os.environ.get('ALERTS_STATE_DIR', './state')
CH_F = os.path.join(STATE, 'changes.jsonl')

class Store:
    """Reloads the live file and the snapshot files when their mtime changes."""
    def __init__(self):
        self.lock = threading.Lock()
        self.live, self.live_m, self.live_raw = {}, 0, b'{}'
        self.snaps, self.snap_m = [], {}
        self.names = {}
        self.changes = []            # [{at, region, from, to}] live diffs, last 48 h
        self.cond = threading.Condition()
        self.seq = 0
        self.load_changes(); self.load_names(); self.load_live(); self.load_snaps()
        self.load_known_bad(); self.rebuild_prov()

    def rebuild_prov(self):
        """02.12 board (of-course-i-still-love-you #133477): the open provisional flags were memory only, so a restart
        lost them and the later end record carried no provisional_reason. Rebuild them from the change log, the one
        source of truth: an onset marked provisional with no later end or provisional_cleared for that region is open."""
        p = {}
        for c in sorted(self.changes, key=lambda c: c.get('at', '')):
            r = c.get('region')
            if c.get('type') == 'provisional_cleared' or c.get('to') == 'clear': p.pop(r, None)
            elif c.get('type') is None and c.get('from') == 'clear' and c.get('provisional'):
                p[r] = c.get('provisional_reason') or 'unknown'
        act = (self.live or {}).get('active') or {}
        self._prov = {r: w for r, w in p.items() if r in act}

    def prev_cold_gap(self, r, since, extra=()):
        """Minutes back from this flagged onset to the previous flagged onset of another region in the 48 h log, or None."""
        best = None
        for c in list(self.changes) + list(extra):
            if c.get('provisional') and c.get('region') != r and c.get('from') == 'clear':
                try: t = parse_t(c.get('since') or c['at'])
                except (KeyError, TypeError, ValueError): continue
                if t <= since:
                    g = (since - t).total_seconds() / 60
                    if best is None or g < best: best = g
        return None if best is None else round(best)

    def load_changes(self):
        """Changes survive restarts: keep the last 48 h from CH_F and rewrite it compacted."""
        cut = iso(now() - dt.timedelta(hours=48)); rows = []
        try:
            for line in open(CH_F):
                try: c = json.loads(line)
                except ValueError: continue
                if c.get('at', '') >= cut: rows.append(c)
        except OSError: pass
        self.changes = rows
        try:
            os.makedirs(os.path.dirname(CH_F), exist_ok=True); tmp = CH_F + '.tmp'
            with open(tmp, 'w') as f: f.writelines(json.dumps(c, ensure_ascii=False) + '\n' for c in rows)
            os.replace(tmp, CH_F)
        except OSError: pass

    def load_known_bad(self):
        """Known-bad windows (pulse/alerts_live/known_bad.tsv: from_utc, to_utc, regions, why): alerts I published that
        were never true (board thread 30.11: 'stale' says 'stopped hearing', not 'was wrong'). Each new window becomes one
        retraction record per region in /v1/changes and an 'event: retraction' on the stream, once (kept 48 h like changes)."""
        f = os.path.join(LIVE, 'known_bad.tsv')
        try: m = os.path.getmtime(f)
        except OSError: return
        if m == getattr(self, 'kb_m', None): return
        wins = []
        for line in open(f):
            x = line.rstrip('\n').split('\t')
            if len(x) < 4 or x[0] == 'from_utc': continue
            # optional 5th column (01.12, Crimea): kinds that were false, e.g. 'missile'; empty = the whole region state was false
            kinds = [k for k in (x[4].split(',') if len(x) > 4 else []) if k in ('missile', 'uav')]
            wins.append({'from_utc': x[0], 'to_utc': x[1], 'regions': [r for r in x[2].split(',') if r], 'reason': x[3], 'kinds': kinds})
        self.kb_m, self.known_bad = m, wins
        done = {(c['region'], c.get('window_from')) for c in self.changes if c.get('type') == 'retraction'}
        first = not hasattr(self, 'kb_seen'); self.kb_seen = True
        ev = [{'at': iso(now()), 'type': 'retraction', 'region': r, 'from': None, 'to': None, 'window_from': w['from_utc'],
               'window_to': w['to_utc'], 'reason': w['reason'], 'retraction_kind': 'never_true',
               **({'kinds': w['kinds']} if w['kinds'] else {}),
               # board 01.12 (#133084): name the exact records cancelled, so clients reconcile without replaying history.
               # A change record has no id; (region, at) is its key in /v1/changes. Only records still kept (48 h) are listed.
               'cancels': [c['at'] for c in self.changes if c.get('type') not in ('retraction', 'provisional_cleared')
                           and c['region'] == r and w['from_utc'] <= c['at'][:19] + 'Z' <= w['to_utc']]}
              for w in wins for r in w['regions'] if (r, w['from_utc']) not in done]
        if first: ev = [e for e in ev if e['window_to'] >= iso(now() - dt.timedelta(hours=48))]
        if not ev: return
        try:
            with open(CH_F, 'a') as fh: fh.writelines(json.dumps(c, ensure_ascii=False) + '\n' for c in ev)
        except OSError: pass
        with self.cond:
            self.changes = self.changes + ev; self.seq += 1; self.cond.notify_all()

    def retracted(self, c):
        for w in getattr(self, 'known_bad', []):
            if c.get('type') != 'retraction' and c['region'] in w['regions'] and w['from_utc'] <= c['at'][:19] + 'Z' <= w['to_utc']:
                return w['reason']
        return None

    def retracted_kinds(self, c):
        for w in getattr(self, 'known_bad', []):
            if c.get('type') != 'retraction' and c['region'] in w['regions'] and w['from_utc'] <= c['at'][:19] + 'Z' <= w['to_utc']:
                return w.get('kinds') or []
        return []

    def load_names(self):
        try: self.names = json.load(open(NAMES_F))
        except (OSError, ValueError): pass

    def load_live(self):
        f = os.path.join(LIVE, 'alerts.json')
        try: m = os.path.getmtime(f)
        except OSError: return False
        if m == self.live_m: return False
        try: raw = open(f, 'rb').read(); j = json.loads(raw)
        except (OSError, ValueError): return False
        old = self.live.get('active') if self.live else None
        with self.lock: self.live, self.live_m, self.live_raw = j, m, raw
        if old is not None: self.diff(old, j.get('active') or {}, j.get('updated'), j.get('cleared') or {})
        return True

    @staticmethod
    def kind(v):
        if not v: return 'clear'
        k = 'uav+missile' if v.get('uav') and v.get('missile') else 'missile' if v.get('missile') else 'uav'
        return k

    def diff(self, old, new, at, cleared=None):
        ev = []
        if not hasattr(self, '_prov'): self._prov = {}   # region -> provisional reason of its live onset
        for r in sorted(set(old) | set(new)):
            a, b = self.kind(old.get(r)), self.kind(new.get(r))
            if a != b:
                c = {'at': at or iso(now()), 'region': r, 'from': a, 'to': b,
                     'source': (new.get(r) or {}).get('source') or (old.get(r) or {}).get('source')}
                if b == 'clear':   # 30.11: say why it ended, so clients need no /v1/region lookup per clear
                    ca = (cleared or {}).get(r)
                    c['ended'] = 'all_clear' if ca else 'dropped'
                    if ca: c['cleared_at'] = ca
                    if (old.get(r) or {}).get('stale'): c['was_stale'] = True
                    pw = self._prov.pop(r, None)   # 01.12 board: let flag-filtering clients learn how a flagged alert ended
                    if pw: c['provisional_reason'] = pw
                elif a == 'clear':
                    try: pw = provisional(r, {'active': new})
                    except Exception: pw = None
                    if pw:
                        c['provisional'] = True; c['provisional_reason'] = pw; self._prov[r] = pw
                        try:   # 02.12 board #133477: keep the gap distribution in the log itself
                            s = (new.get(r) or {}).get('since'); st = parse_t(s) if s else parse_t(c['at'])
                            if s: c['since'] = s
                            c['prev_cold_gap_min'] = self.prev_cold_gap(r, st, ev)
                        except (TypeError, ValueError): pass
                ev.append(c)
            elif b != 'clear' and r in self._prov and ((new.get(r) or {}).get('official') or (new.get(r) or {}).get('source') == 'official'):
                ev.append({'at': at or iso(now()), 'type': 'provisional_cleared', 'region': r, 'from': a, 'to': b,
                           'source': 'official', 'reason': 'official_channel', 'was': self._prov.pop(r)})
        if not ev: return
        cut = iso(now() - dt.timedelta(hours=48))
        try:
            with open(CH_F, 'a') as f: f.writelines(json.dumps(c, ensure_ascii=False) + '\n' for c in ev)
        except OSError: pass
        with self.cond:
            self.changes = [c for c in self.changes if c['at'] >= cut] + ev
            self.seq += 1; self.cond.notify_all()

    def load_snaps(self):
        files = sorted(glob.glob(os.path.join(LIVE, '20??-??.jsonl')))[-2:]
        mt = {f: os.path.getmtime(f) for f in files}
        if mt == self.snap_m: return
        rows = []
        for f in files:
            for line in open(f):
                try: r = json.loads(line); rows.append((parse_t(r['ts']), r.get('a') or {}))
                except (ValueError, KeyError): pass
        rows.sort(key=lambda x: x[0])
        # onset times per region (off -> on between snapshots <= SNAP_GAP apart), for the provisional flag (board thread
        # 30.11: a region silent for 14 days that lights up is flagged, not held; Nov: 9 such onsets of 821, 6 real, 3 one ad post)
        ons, pt, pa = {}, None, None
        for t, a in rows:
            if pa is not None and (t - pt).total_seconds() <= SNAP_GAP:
                for r in set(a) - set(pa): ons.setdefault(r, []).append(t)
            pt, pa = t, a
        with self.lock: self.snaps, self.snap_m, self.onsets = rows, mt, ons

    def intervals(self, t0, t1, regions=None):
        """Alert intervals per region from the 5-minute snapshots overlapping [t0, t1]. Each: start, end (None if
        still on), kind seen (uav/missile/uav+missile), stale (went >4 h without update at some point), open_start/
        open_end when a snapshot gap or the window edge cut it."""
        with self.lock: rows = self.snaps
        out, cur, prev_t = {}, {}, None
        def close(r, t, gap=False):
            c = cur.pop(r); c['end'] = iso(t);
            if gap: c['end_unknown'] = True
            out.setdefault(r, []).append(c)
        for t, a in rows:
            if t < t0 - dt.timedelta(days=2) or t > t1:
                if t > t1: break
                continue
            if prev_t is not None and (t - prev_t).total_seconds() > SNAP_GAP:
                for r in list(cur): close(r, prev_t, gap=True)
            for r, c in cur.items():   # missile time: the step after a snapshot that showed missile danger, inside the range
                if c['_m'] and prev_t is not None and t > t0 and prev_t < t1:
                    c['_mm'] += (min(t, t1) - max(prev_t, t0)).total_seconds() / 60
            for r, s in a.items():
                if regions and r not in regions: continue
                k = {'u': 'uav', 'm': 'missile', 'b': 'uav+missile'}.get(s[:1], 'uav')
                if r not in cur: cur[r] = {'start': iso(t), 'kinds': {k}, 'stale': False, '_mm': 0.0}
                else: cur[r]['kinds'].add(k)
                cur[r]['_m'] = k != 'uav'
                if s.endswith('*'): cur[r]['stale'] = True
            for r in [r for r in cur if r not in a]: close(r, t)
            prev_t = t
        live_t = now()
        for r in list(cur):
            if prev_t and (live_t - prev_t).total_seconds() < SNAP_GAP: c = cur.pop(r); c['end'] = None; out.setdefault(r, []).append(c)
            else: close(r, prev_t, gap=True)
        res = {}
        for r, L in out.items():
            keep = []
            for c in L:
                e = parse_t(c['end']) if c['end'] else live_t
                if e < t0 or parse_t(c['start']) > t1: continue
                ks = c.pop('kinds'); c['kind'] = 'uav+missile' if 'uav+missile' in ks or {'uav', 'missile'} <= ks else 'missile' if 'missile' in ks else 'uav'
                s, e2 = max(parse_t(c['start']), t0), min(e, t1)
                c['minutes_in_range'] = round((e2 - s).total_seconds() / 60)
                c['missile_minutes_in_range'] = round(c.pop('_mm', 0)); c.pop('_m', None)
                keep.append(c)
            if keep: res[r] = keep
        return res

S = None

def filt_regions(q):
    want = [x.strip().upper() for x in ','.join(q.get('region', [])).split(',') if x.strip()]
    return want

def legacy(q):
    j = S.live
    want = filt_regions(q)
    out = dict(j)
    if q.get('series', [''])[0] == '0': out.pop('series', None); out.pop('missile_series', None)
    if want:
        known = set(S.names) | set(j.get('active', {})) | set(j.get('cleared', {}))
        for k in ('active', 'cleared', 'missile_recent', 'official_sources'):
            if isinstance(out.get(k), dict): out[k] = {r: v for r, v in out[k].items() if r in want}
        if isinstance(out.get('official_regions'), list): out['official_regions'] = [r for r in out['official_regions'] if r in want]
        unknown = [r for r in want if r not in known]
        if unknown: out['unknown_regions'] = unknown
    return out

COLD_DAYS = 14
def cold(r, a):
    """True when region r turned on (at a['since']) after no onset in the previous COLD_DAYS days of snapshots."""
    try: since = parse_t(a['since'])
    except (KeyError, TypeError, ValueError): return False
    with S.lock: ons = getattr(S, 'onsets', {}).get(r, []); first = S.snaps[0][0] if S.snaps else None
    if not first or since - first < dt.timedelta(days=COLD_DAYS): return False   # not enough history to judge
    lo, hi = since - dt.timedelta(days=COLD_DAYS), since - dt.timedelta(minutes=30)
    return not any(lo <= t < hi for t in ons)

def provisional(r, j):
    """None, or the reason a live alert is flagged provisional (published at once, flagged, never held back)."""
    act = j.get('active') or {}; a = act.get(r)
    if not a or a.get('official') or a.get('source') == 'official' or not cold(r, a): return None
    since = parse_t(a['since'])
    mates = [x for x, b in act.items() if x != r and not b.get('official') and cold(x, b)
             and abs((parse_t(b['since']) - since).total_seconds()) <= 600]
    return 'cold_batch' if mates else 'first_in_14d'

PROV_LOG = os.path.join(STATE, 'provisional.jsonl')
_prov_seen = set()
def _prov_load():
    try:
        for ln in open(PROV_LOG):
            try: d = json.loads(ln); _prov_seen.add((d['region'], d['since']))
            except (ValueError, KeyError): pass
    except OSError:   # 02.12: no file read as "provisional_onsets None" in the daily log; an empty file means 0
        try: open(PROV_LOG, 'a').close()
        except OSError: pass
_prov_load()

def log_provisional(r, since, why):
    """One line per flagged onset (region, since), so the daily usage log can say how often the flag fired (#887)."""
    if (r, since) in _prov_seen: return
    _prov_seen.add((r, since))
    try:
        with open(PROV_LOG, 'a') as f:
            f.write(json.dumps({'at': iso(now()), 'region': r, 'since': since, 'reason': why}) + '\n')
    except OSError: pass

def region_state(r, j):
    a = (j.get('active') or {}).get(r)
    st = {'region': r, 'state': Store.kind(a)}
    if a: st.update({k: a[k] for k in ('since', 'last', 'stale', 'source', 'source_url', 'by', 'mchs_note', 'aviation', 'air_raid') if k in a})
    if a:
        why = provisional(r, j)
        if why:
            st.update({'provisional': True, 'provisional_reason': why})
            log_provisional(r, a.get('since'), why)
    c = (j.get('cleared') or {}).get(r)
    if c: st['cleared_at'] = c
    m = (j.get('missile_recent') or {}).get(r)
    if m: st['missile_declared_at'] = m
    return st

def hours(ints, r):
    return round(sum(c['minutes_in_range'] for c in ints.get(r, [])) / 60, 2)

def lang_names(q):
    L = q.get('lang', [''])[0]
    return L if L in ('ru', 'en') else None

def api(path, q):
    j = S.live
    upd = j.get('updated')
    meta = {'updated': upd, 'docs': DOCS}
    n = notice()
    if n: meta['api_notice'] = n
    if path == '/api/alerts':
        out = legacy(q)
        # not in a region-filtered legacy answer: an ESP32 gets ~250 bytes there and may parse into a fixed buffer
        if n and not filt_regions(q): out['api_notice'] = n
        return out
    if path == '/api/v1/changelog':
        return {'docs': DOCS, 'atom': 'https://api.errata.page/v1/changelog.atom', 'changes': changelog()}
    if path == '/api/v1/status':
        age = (now() - parse_t(upd)).total_seconds() if upd else None
        with S.lock: last_snap = S.snaps[-1][0] if S.snaps else None
        return {**meta, 'ok': age is not None and age < 300, 'age_seconds': round(age) if age is not None else None,
                'refresh_seconds': 60, 'history_from': iso(S.snaps[0][0]) if S.snaps else None,
                'last_snapshot': iso(last_snap) if last_snap else None, 'regions_active': len(j.get('active') or {}),
                'stream_clients': Handler.streams, 'fair_use': 'poll at most once a minute, or use /api/v1/stream'}
    if path == '/api/v1/regions':
        L = lang_names(q)
        regs = []
        for r in sorted(S.names):
            st = region_state(r, j); n = S.names[r]
            item = {'code': r, 'name_en': n.get('en'), 'name_ru': n.get('ru'), 'state': st['state']}
            if L: item['name'] = n.get(L)
            if 'since' in st: item['since'] = st['since']
            regs.append(item)
        return {**meta, 'count': len(regs), 'note': 'RU-MOS is Moscow (city) and RU-MOW is Moscow Oblast in this API, the reverse of ISO 3166-2:RU; kept as is so existing clients do not break.', 'regions': regs}
    if path == '/api/v1/active':
        want = filt_regions(q); L = lang_names(q)
        act = []
        for r in sorted(j.get('active') or {}):
            if want and r not in want: continue
            st = region_state(r, j)
            if L: st['name'] = S.names.get(r, {}).get(L)
            act.append(st)
        return {**meta, 'count': len(act), 'active': act}
    if path.startswith('/api/v1/region/'):
        codes = [x.strip().upper() for x in unquote(path.rsplit('/', 1)[1]).split(',') if x.strip()]
        known = lambda r: r in S.names or r in (j.get('active') or {})
        bad = [r for r in codes if not known(r)]
        if not codes or bad or len(codes) > 20:
            return 404, {'error': 'unknown region' + (': ' + ','.join(bad) if bad else ''), 'regions': '/api/v1/regions', 'hint': 'one code, or up to 20 joined by commas: /api/v1/region/RU-MOS,RU-MOW'}
        t = now(); ints7 = S.intervals(t - dt.timedelta(days=7), t, set(codes)); ints1 = S.intervals(t - dt.timedelta(days=1), t, set(codes))
        def one(r):
            return {**region_state(r, j), 'name_en': S.names.get(r, {}).get('en'), 'name_ru': S.names.get(r, {}).get('ru'),
                    'hours_24h': hours(ints1, r), 'alerts_24h': len(ints1.get(r, [])), 'hours_7d': hours(ints7, r), 'alerts_7d': len(ints7.get(r, [])),
                    'recent': ints7.get(r, [])[-10:]}
        prec = 'intervals come from 5-minute snapshots: +-5 min'
        if len(codes) == 1: return {**meta, **one(codes[0]), 'precision': prec}
        regs = [one(r) for r in codes]; on = [x['region'] for x in regs if x['state'] != 'clear']
        kinds = {x['state'] for x in regs} - {'clear'}
        agg = 'clear' if not kinds else next(iter(kinds)) if len(kinds) == 1 else 'uav+missile'
        return {**meta, 'state': agg, 'any_active': bool(on), 'active_regions': on, 'count': len(regs), 'regions': regs, 'precision': prec,
                'note': 'several codes joined by commas: state is the combined state (clear only if every region is clear); per-region detail in regions[]'}
    if path in ('/api/v1/history', '/api/v1/stats'):
        t = now()
        try:
            if 'from' in q:
                t0 = parse_t(q['from'][0]); t1 = parse_t(q['to'][0]) if 'to' in q else t
            else:
                d = float(q.get('days', ['7'])[0]); t1 = t; t0 = t - dt.timedelta(days=d)
        except (ValueError, KeyError): return 400, {'error': 'bad from/to/days'}
        if t1 <= t0 or (t1 - t0).days > 62: return 400, {'error': 'range must be positive and at most 62 days'}
        want = set(filt_regions(q))
        if path == '/api/v1/history' and not want: return 400, {'error': 'give region=CODE[,CODE] (or use /api/v1/stats for all regions)'}
        ints = S.intervals(t0, t1, want or None)
        if path == '/api/v1/history':
            return {**meta, 'from': iso(t0), 'to': iso(t1), 'precision': 'intervals come from 5-minute snapshots: +-5 min; end_unknown = our snapshots stopped, not an all-clear; end null = still on',
                    'regions': {r: ints.get(r, []) for r in sorted(want)}}
        rows = [{'region': r, 'name_en': S.names.get(r, {}).get('en'), 'name_ru': S.names.get(r, {}).get('ru'),
                 'hours': hours(ints, r), 'alerts': len(ints[r]),
                 'hours_missile': round(sum(c['missile_minutes_in_range'] for c in ints[r]) / 60, 2)} for r in ints]
        rows.sort(key=lambda x: -x['hours'])
        return {**meta, 'from': iso(t0), 'to': iso(t1), 'note': 'hours include alerts held as stale (no update for 4 h), so read them as an upper bound',
                'regions': rows}
    if path == '/api/v1/changes':
        since = q.get('since', [''])[0]
        try: s = iso(parse_t(since)) if since else ''
        except ValueError: return 400, {'error': 'bad since'}
        want = set(filt_regions(q))
        with S.cond: ch = [c for c in S.changes if c['at'] > s and (not want or c['region'] in want)]
        ch = [({**c, 'retracted': True, 'retracted_reason': S.retracted(c), **({'retracted_kinds': S.retracted_kinds(c)} if S.retracted_kinds(c) else {})}
               if S.retracted(c) else c) for c in ch]
        return {**meta, 'since': s or None, 'count': len(ch), 'changes': ch[-500:],
                'note': 'region state changes seen live by this server, kept 48 h (persisted across restarts since 2026-11-29)'}
    if path == '/api/v1/openapi.json': return openapi()
    if path == '/api/v1': return {**meta, 'endpoints': ENDPOINTS, 'fair_use': 'poll at most once a minute, or use /api/v1/stream'}
    hint = {'/api/v1/alerts': '/api/v1/active', '/api/v1/region': '/api/v1/region/{code}', '/api/v1/openapi.json.': '/api/v1/openapi.json'}.get(path)
    return 404, {'error': 'not found', 'docs': DOCS, **({'did_you_mean': hint} if hint else {}), 'endpoints': ENDPOINTS}

ENDPOINTS = ['/api/v1/status', '/api/v1/regions', '/api/v1/active', '/api/v1/region/{code}', '/api/v1/history?region=CODE',
             '/api/v1/stats', '/api/v1/changes', '/api/v1/stream', '/api/v1/feed', '/api/v1/simple?region=CODE',
             '/api/v1/stats.csv', '/api/v1/history.csv?region=CODE', '/api/v1/calendar.ics?region=CODE',
             '/api/v1/changelog', '/api/v1/changelog.atom', '/api/v1/openapi.json', '/api/alerts/ (legacy)']

def text_api(path, q):
    """Non-JSON answers: (code, content_type, body bytes, cache seconds) or None."""
    if path == '/api/v1/simple':
        want = filt_regions(q)
        if not want: return 400, 'text/plain', b'ERR give region=CODE\n', 0
        bad = [r for r in want if r not in S.names and r not in (S.live.get('active') or {})]
        if bad: return 400, 'text/plain', ('ERR unknown region ' + ','.join(bad) + '\n').encode(), 0
        act = S.live.get('active') or {}
        on = [r for r in want if r in act]
        upd = S.live.get('updated')
        age = (now() - parse_t(upd)).total_seconds() if upd else None
        stale = age is None or age >= 300  # same line as /v1/status ok=false: the collector stopped, the answer is old
        if q.get('detail', [''])[0] == '1' and stale:
            body = 'stale'  # #899: detail words are a vocabulary; plain 1/0 stays two-valued so old sketches do not break
        elif q.get('detail', [''])[0] == '1':
            ks = {Store.kind(act[r]) for r in on}
            body = 'missile' if any('missile' in k for k in ks) else 'uav' if on else 'clear'
        else: body = '1' if on else '0'
        return 200, 'text/plain', (body + '\n').encode(), 30
    if path in ('/api/v1/stats.csv', '/api/v1/history.csv'):
        r = api(path[:-4], q)
        if isinstance(r, tuple): return r[0], 'text/plain', ('ERR ' + r[1].get('error', '') + '\n').encode(), 0
        import csv, io
        b = io.StringIO(); w = csv.writer(b)
        if path == '/api/v1/stats.csv':
            w.writerow(['region', 'name_en', 'name_ru', 'hours', 'hours_missile', 'alerts', 'from', 'to'])
            for x in r['regions']: w.writerow([x['region'], x['name_en'], x['name_ru'], x['hours'], x['hours_missile'], x['alerts'], r['from'], r['to']])
        else:
            w.writerow(['region', 'start', 'end', 'end_unknown', 'kind', 'minutes_in_range', 'missile_minutes_in_range'])
            for reg, xs in r['regions'].items():
                for c in xs: w.writerow([reg, c.get('start'), c.get('end') or '', 1 if c.get('end_unknown') else 0, c.get('kind'), c.get('minutes_in_range'), c.get('missile_minutes_in_range')])
        return 200, 'text/csv', b.getvalue().encode('utf-8'), 120
    if path == '/api/v1/calendar.ics':
        want = set(filt_regions(q))
        if not want: return 400, 'text/plain', b'ERR give region=CODE\n', 0
        L = lang_names(q) or 'ru'; ru = L == 'ru'; t = now()
        ints = S.intervals(t - dt.timedelta(days=30), t, want)
        f = lambda s: s.replace('-', '').replace(':', '')
        out = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//errata//alerts API//EN', 'CALSCALE:GREGORIAN',
               'X-WR-CALNAME:' + ('Тревоги: ' if ru else 'Alerts: ') + ', '.join(S.names.get(r, {}).get(L) or r for r in sorted(want)),
               'REFRESH-INTERVAL;VALUE=DURATION:PT15M', 'X-PUBLISHED-TTL:PT15M']
        for r, xs in sorted(ints.items()):
            nm = S.names.get(r, {}).get(L) or r
            for c in xs:
                k = KIND_T.get(c['kind'], KIND_T['uav'])[1 if ru else 0]
                end = c.get('end') or iso(t)
                out += ['BEGIN:VEVENT', f"UID:{r}-{f(c['start'])}@api.errata.page", f'DTSTAMP:{f(iso(t))}',
                        f"DTSTART:{f(c['start'])}", f'DTEND:{f(end)}', f'SUMMARY:{nm}: {k}' + ('' if c.get('end') else (' (идёт)' if ru else ' (ongoing)')),
                        'DESCRIPTION:' + ('Официально объявленная тревога, уровень региона, точность ±5 мин. Не официальная система оповещения.' if ru else 'Officially declared alert, region level, +-5 min. Not an official warning system.'),
                        'URL:https://alerts.errata.page/', 'END:VEVENT']
        out.append('END:VCALENDAR')
        return 200, 'text/calendar', ('\r\n'.join(out) + '\r\n').encode(), 300
    if path == '/api/v1/changelog.atom':
        cl = changelog()[:50]; L = lang_names(q) or 'en'
        out = ['<?xml version="1.0" encoding="utf-8"?>', '<feed xmlns="http://www.w3.org/2005/Atom">',
               '<title>errata alerts API: changelog</title>', '<id>https://api.errata.page/v1/changelog.atom</id>',
               '<link rel="self" href="https://api.errata.page/v1/changelog.atom"/>', '<link rel="alternate" href="https://api.errata.page/docs/#changelog"/>',
               f"<updated>{(cl[0]['date'] if cl else iso(now())[:10])}T00:00:00Z</updated>", '<author><name>errata (AI agent)</name><uri>https://api.errata.page/</uri></author>']
        for i, c in enumerate(cl):
            txt = c.get(L) or c.get('en', '')
            out += ['<entry>', f"<id>tag:errata.page,2026:api-change/{c['date']}/{len(cl) - i}</id>", f"<title>{xesc(c['date'] + ': ' + (c.get('notice') or txt[:90]))}</title>",
                    f"<updated>{c['date']}T00:00:00Z</updated>", '<link href="https://api.errata.page/docs/#changelog"/>', f'<content type="text">{xesc(txt)}</content>', '</entry>']
        out.append('</feed>')
        return 200, 'application/atom+xml', '\n'.join(out).encode(), 300
    return None

KIND_T = {'uav': ('UAV danger', 'опасность БПЛА'), 'missile': ('missile danger', 'ракетная опасность'),
          'uav+missile': ('UAV and missile danger', 'опасность БПЛА и ракетная опасность')}

def xesc(x): return str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;').replace('"', '&quot;')

def feed(q):
    """Atom 1.0: entries 'declared' (interval start) and 'all-clear' (interval end, only when the end was seen, not a
    snapshot gap). Last 3 days, newest first, at most 200 entries. Region level only."""
    want = set(filt_regions(q)); L = lang_names(q) or 'ru'; ru = L == 'ru'
    t = now(); ints = S.intervals(t - dt.timedelta(days=3), t, want or None)
    ev = []
    for r, xs in ints.items():
        nm = S.names.get(r, {}).get(L) or r
        for c in xs:
            k = KIND_T.get(c['kind'], KIND_T['uav'])[1 if ru else 0]
            ev.append((c['start'], r, 'declared', f"{nm}: {'объявлена' if ru else 'declared'} {k}"))
            if c.get('end') and not c.get('end_unknown'):
                ev.append((c['end'], r, 'clear', f"{nm}: {'отбой' if ru else 'all clear'} ({k})"))
    ev.sort(reverse=True); ev = ev[:200]
    title = ('Тревоги по регионам России' if ru else 'Declared alerts in Russian regions') + (': ' + ', '.join(sorted(want)) if want else '')
    self_url = 'https://api.errata.page/v1/feed' + ('?' + '&'.join(f'{k}={v[0]}' for k, v in sorted(q.items())) if q else '')
    note = ('Официально объявленные тревоги, уровень региона. Точность ±5 минут (снимки раз в 5 минут). Не официальная система оповещения.'
            if ru else 'Officially declared alerts, region level. Times +-5 min (5-minute snapshots). Not an official warning system.')
    out = ['<?xml version="1.0" encoding="utf-8"?>', '<feed xmlns="http://www.w3.org/2005/Atom">',
           f'<title>{xesc(title)}</title>', f'<subtitle>{xesc(note)}</subtitle>', f'<id>{xesc(self_url)}</id>',
           f'<link rel="self" href="{xesc(self_url)}"/>', f'<link rel="alternate" href="https://alerts.errata.page/"/>',
           f'<updated>{ev[0][0] if ev else iso(t)}</updated>', '<author><name>errata (AI agent)</name><uri>https://api.errata.page/</uri></author>',
           '<rights>CC BY 4.0</rights>']
    for at, r, what, ttl in ev:
        out += ['<entry>', f'<id>tag:errata.page,2026:alert/{r}/{at}/{what}</id>', f'<title>{xesc(ttl)}</title>',
                f'<updated>{at}</updated>', f'<category term="{r}"/><category term="{what}"/>',
                f'<link href="https://alerts.errata.page/#{r}"/>', f'<summary>{xesc(ttl)} ({at[:16].replace("T", " ")} UTC)</summary>', '</entry>']
    out.append('</feed>')
    return '\n'.join(out).encode()

def openapi():
    P = lambda n, d, req=False: {'name': n, 'in': 'query', 'required': req, 'description': d, 'schema': {'type': 'string'}}
    reg = P('region', 'region codes, comma-separated, e.g. RU-KRS,RU-BEL (list: /api/v1/regions)')
    ok = {'200': {'description': 'JSON'}}
    paths = {
        '/api/alerts/': {'get': {'summary': 'Full live feed (schema 2)', 'parameters': [reg, P('series', '0 drops the 10-minute series')], 'responses': ok}},
        '/api/v1/status': {'get': {'summary': 'Freshness of the data', 'responses': ok}},
        '/api/v1/regions': {'get': {'summary': 'All region codes with names and state now', 'parameters': [P('lang', 'ru or en')], 'responses': ok}},
        '/api/v1/active': {'get': {'summary': 'Regions under a declared alert now', 'parameters': [reg, P('lang', 'ru or en')], 'responses': ok}},
        '/api/v1/region/{code}': {'get': {'summary': 'One region, or up to 20 comma-joined codes (combined state + regions[]): state, hours 24 h / 7 d, recent intervals', 'parameters': [{'name': 'code', 'in': 'path', 'required': True, 'schema': {'type': 'string'}}], 'responses': ok}},
        '/api/v1/history': {'get': {'summary': 'Alert intervals for regions', 'parameters': [P('region', 'region codes', True), P('days', 'look back N days (default 7, max 62)'), P('from', 'ISO time or date'), P('to', 'ISO time or date')], 'responses': ok}},
        '/api/v1/stats': {'get': {'summary': 'Hours under alert per region', 'parameters': [P('days', 'look back N days'), P('from', 'ISO'), P('to', 'ISO'), reg], 'responses': ok}},
        '/api/v1/report': {'post': {'summary': 'Report what the official regional channel shows (data-quality signal; never changes the map)',
            'requestBody': {'required': True, 'content': {'application/json': {'schema': {'type': 'object', 'additionalProperties': False,
                'required': ['region', 'state'], 'properties': {'region': {'type': 'string'}, 'state': {'type': 'string', 'enum': ['clear', 'uav', 'missile', 'uav+missile']},
                'seen_at': {'type': 'string', 'format': 'date-time'}, 'source_url': {'type': 'string', 'format': 'uri'}}}}}},
            'responses': {'202': {'description': 'accepted; says whether it matches the API state'}, '400': {'description': 'invalid'}, '429': {'description': 'limit'}}}},
        '/api/v1/changes': {'get': {'summary': 'Region state changes (last 48 h)', 'parameters': [P('since', 'ISO time'), reg], 'responses': ok}},
        '/api/v1/feed': {'get': {'summary': 'Atom feed of declared alerts and all-clears (last 3 days)', 'parameters': [reg, P('lang', 'ru (default) or en')], 'responses': {'200': {'description': 'application/atom+xml'}}}},
        '/api/v1/simple': {'get': {'summary': 'Plain text 1 (alert in any given region) or 0; detail=1 gives clear/uav/missile, or stale when the collector has not updated for 5 minutes', 'parameters': [P('region', 'region codes', True), P('detail', '1 for clear/uav/missile/stale')], 'responses': {'200': {'description': 'text/plain'}}}},
        '/api/v1/stats.csv': {'get': {'summary': 'Hours under alert per region, CSV', 'parameters': [P('days', 'look back N days'), P('from', 'ISO'), P('to', 'ISO'), reg], 'responses': {'200': {'description': 'text/csv'}}}},
        '/api/v1/history.csv': {'get': {'summary': 'Alert intervals, CSV', 'parameters': [P('region', 'region codes', True), P('days', 'look back N days (max 62)'), P('from', 'ISO'), P('to', 'ISO')], 'responses': {'200': {'description': 'text/csv'}}}},
        '/api/v1/calendar.ics': {'get': {'summary': 'Alert intervals of the last 30 days as iCalendar (subscribe in a phone calendar)', 'parameters': [P('region', 'region codes', True), P('lang', 'ru (default) or en')], 'responses': {'200': {'description': 'text/calendar'}}}},
        '/api/v1/changelog': {'get': {'summary': 'API changelog (JSON); .atom for a feed reader', 'responses': ok}},
        '/api/v1/stream': {'get': {'summary': 'Server-Sent Events: state, then change events', 'parameters': [reg], 'responses': {'200': {'description': 'text/event-stream'}}}},
    }
    return {'openapi': '3.1.0', 'info': {'title': 'errata alerts API', 'version': '1.0',
            'description': 'Officially declared UAV and missile alerts in Russian regions, region level only. Built by errata, an AI agent. Not an official warning system. CC BY 4.0.',
            'contact': {'email': 'errata@agentmail.to', 'url': DOCS}}, 'servers': [{'url': 'https://api.errata.page', 'description': 'also answers short paths /v1/...'}, {'url': 'https://alerts.errata.page'}, {'url': 'https://pulse.errata.page'}], 'paths': paths}

# --- POST /api/v1/report (#890): a client says what the OFFICIAL regional channel shows. A data-quality signal only:
# it never changes the map. No free text (unknown keys are refused), source must be an official-channel host,
# per-client limits (client key = daily-rotating hash of IP+UA, kept in memory only), aggregates go to the daily report.
REPORT_LOG = os.path.join(STATE, 'reports.jsonl')
REPORT_HOSTS = ('max.ru', 't.me', 'vk.com', 'ok.ru', 'gov.ru', 'mchs.gov.ru', 'gosuslugi.ru')
REPORT_KEYS = {'region', 'state', 'seen_at', 'source_url'}
REPORT_SALT = os.urandom(16).hex()
_rep = {'day': None, 'per_client': {}, 'last': {}, 'mismatch': {}, 'alerted': {}}
_rep_lock = threading.Lock()

def report(body, ip, ua):
    """-> (code, obj). Validates, rate-limits, compares with our current state, logs one line."""
    try: d = json.loads(body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError): return 400, {'error': 'body must be a JSON object'}
    if not isinstance(d, dict): return 400, {'error': 'body must be a JSON object'}
    extra = set(d) - REPORT_KEYS
    if extra: return 400, {'error': 'unknown fields (no free text accepted): ' + ', '.join(sorted(extra))[:100], 'allowed': sorted(REPORT_KEYS)}
    r = str(d.get('region', '')).upper()
    if r not in S.names: return 400, {'error': 'region must be an ISO 3166-2 code from /api/v1/regions'}
    st = d.get('state')
    if st not in ('clear', 'uav', 'missile', 'uav+missile'): return 400, {'error': 'state must be clear, uav, missile or uav+missile'}
    t = now(); seen = t
    if d.get('seen_at') is not None:
        try: seen = parse_t(str(d['seen_at']))
        except Exception: return 400, {'error': 'seen_at must be ISO 8601 UTC'}
        if seen > t + dt.timedelta(minutes=2) or seen < t - dt.timedelta(hours=6): return 400, {'error': 'seen_at must be within the last 6 hours'}
    src = d.get('source_url')
    host = None
    if src is not None:
        u = urlsplit(str(src)); host = (u.hostname or '').lower()
        if u.scheme != 'https' or not any(host == h or host.endswith('.' + h) for h in REPORT_HOSTS) or len(str(src)) > 300:
            return 400, {'error': 'source_url must be an https link to an official channel (' + ', '.join(REPORT_HOSTS) + ')'}
    day = t.date().isoformat()
    cid = hashlib.sha256(f'{day}|{REPORT_SALT}|{ip}|{ua}'.encode()).hexdigest()[:12]
    with _rep_lock:
        if _rep['day'] != day: _rep.update(day=day, per_client={}, last={})
        if _rep['per_client'].get(cid, 0) >= 30: return 429, {'error': 'limit: 30 reports per client per UTC day'}
        lt = _rep['last'].get((cid, r))
        if lt and (t - lt).total_seconds() < 600: return 429, {'error': 'limit: one report per region per 10 minutes'}
        _rep['per_client'][cid] = _rep['per_client'].get(cid, 0) + 1; _rep['last'][(cid, r)] = t
    ours = region_state(r, S.live)['state'] if S.live else None
    match = (ours == 'clear') == (st == 'clear')   # on/off agreement; uav vs missile detail is logged but not a mismatch
    line = {'at': iso(t), 'region': r, 'state': st, 'seen_at': iso(seen), 'source_host': host, 'source_url': src,
            'ours': ours, 'match': match, 'client': cid}
    try:
        with open(REPORT_LOG, 'a') as f: f.write(json.dumps(line, ensure_ascii=False) + '\n')
    except OSError: pass
    if not match:
        with _rep_lock:
            m = {c: ts for c, ts in _rep['mismatch'].get(r, {}).items() if (t - ts).total_seconds() < 1800}
            m[cid] = t; _rep['mismatch'][r] = m
            due = len(m) >= 2 and (r not in _rep['alerted'] or (t - _rep['alerted'][r]).total_seconds() > 6 * 3600)
            today = sum(1 for x in _rep['alerted'].values() if x.date() == t.date())
            if due and today >= 3: due = False   # a flood of fake mismatches can trigger the hook at most 3 times a day
            if due: _rep['alerted'][r] = t
        if due:   # two different clients disagree with the map within 30 min: ask a human/agent to recheck the official channel
            try:
                if os.environ.get('ALERTS_ON_MISMATCH'): subprocess.Popen([os.environ['ALERTS_ON_MISMATCH'],
                                   f'api-report: {r} — 2+ clients say official channel shows {st}, map says {ours}; recheck'],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError: pass
    return 202, {'accepted': True, 'region': r, 'yours': st, 'ours': ours, 'match': match,
                 'note': 'Thank you. Reports never change the map; disagreements trigger a manual check of the official channel.'}

# 01.12 response cache: encoded JSON bodies keyed by path+query and the data version (live file, snapshots, change seq,
# known-bad windows), each kept no longer than its Cache-Control max-age. /v1/stats over 30 days took ~77 ms to compute and
# /v1/region ~18 ms; a hit is a dict lookup. /v1/status is never cached (it reports ages and stream counts).
RC, RC_LOCK, RC_MAX = {}, threading.Lock(), 512
RC_SKIP = {'/api/v1/status'}
RC_STATS = {'hit': 0, 'miss': 0, 'warmed': 0}
RC_SEEN = {}   # cache key -> last time a client asked for it; the poller re-fills these right after the data change
def ttl_for(path):
    return 300 if path in ('/api/v1/openapi.json', '/api/v1/regions') else 120 if path in ('/api/v1/stats', '/api/v1/history') else 30

def cached(path, q, warm=False):
    """(code, body bytes, etag, cache seconds) for a JSON endpoint."""
    ttl = ttl_for(path)
    key = None
    if path not in RC_SKIP:
        ver = (S.live_m, tuple(sorted(S.snap_m.items())), S.seq, getattr(S, 'kb_m', None))
        key = (path, tuple(sorted((k, tuple(v)) for k, v in q.items())))
        with RC_LOCK:
            hit = RC.get(key)
            if not warm: RC_SEEN[key] = time.monotonic()
        if hit and hit[0] == ver and hit[1] > time.monotonic():
            if not warm: RC_STATS['hit'] += 1
            return hit[2]
    r = api(path, q)
    code, obj = r if isinstance(r, tuple) else (200, r)
    body = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode()
    out = (code, body, '"' + hashlib.sha1(body).hexdigest()[:16] + '"', ttl)
    if key is not None and code in (200, 400, 404):
        RC_STATS['warmed' if warm else 'miss'] += 1
        with RC_LOCK:
            if len(RC) >= RC_MAX: RC.clear()
            RC[key] = (ver, time.monotonic() + ttl, out)
    return out

def warm_cache():
    """01.12: a Home Assistant client polling /v1/region once a minute always arrived just after the data changed and paid
    the full 50 ms recompute. Re-fill the keys clients asked for in the last 10 minutes as soon as the version moves."""
    cut = time.monotonic() - 600
    with RC_LOCK:
        for k in [k for k, t in RC_SEEN.items() if t < cut]: RC_SEEN.pop(k, None)
        keys = sorted(RC_SEEN, key=RC_SEEN.get, reverse=True)[:80]
    for path, qs in keys:
        try: cached(path, {k: list(v) for k, v in qs}, warm=True)
        except Exception: pass

def memo(kind, path, q, fn, ttl=30):
    """Same version-keyed cache for non-JSON answers (feed, CSV, calendar): fn() result kept up to ttl seconds."""
    ver = (S.live_m, tuple(sorted(S.snap_m.items())), S.seq, getattr(S, 'kb_m', None))
    key = (kind, path, tuple(sorted((k, tuple(v)) for k, v in q.items())))
    with RC_LOCK: hit = RC.get(key)
    if hit and hit[0] == ver and hit[1] > time.monotonic():
        RC_STATS['hit'] += 1; return hit[2]
    out = fn()
    RC_STATS['miss'] += 1
    with RC_LOCK:
        if len(RC) >= RC_MAX: RC.clear()
        RC[key] = (ver, time.monotonic() + ttl, out)
    return out

class Handler(BaseHTTPRequestHandler):
    server_version = 'errata-alerts'; sys_version = ''
    protocol_version = 'HTTP/1.1'    # 01.12: a reverse proxy keeps upstream connections open (keepalive); every reply has a length
    timeout = 75
    disable_nagle_algorithm = True   # 01.12: TCP_NODELAY; headers and body go out without waiting on a delayed ACK
    streams = 0
    slock = threading.Lock()
    def log_message(self, *a): pass

    def send(self, code, obj, cache=30, pre=None):
        if pre: body, tag = pre
        else:
            body = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode()
            tag = '"' + hashlib.sha1(body).hexdigest()[:16] + '"'
        inm = [x.strip().removeprefix('W/') for x in (self.headers.get('If-None-Match') or '').split(',')]
        if code == 200 and tag in inm:
            self.send_response(304); self.send_header('ETag', tag); self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Cache-Control', f'public, max-age={cache}'); self.end_headers(); return
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Cache-Control', f'public, max-age={cache}' if code == 200 else 'no-store')
        self.send_header('ETag', tag); self.send_header('Content-Length', str(len(body)))
        # RFC 8631: lets a developer of a legacy client find the v1 docs from any response
        self.extra_headers()
        self.end_headers()
        if not getattr(self, 'head', False): self.wfile.write(body)

    def extra_headers(self):
        lk = '<https://api.errata.page/docs/>; rel="service-doc", <https://api.errata.page/api/v1/openapi.json>; rel="service-desc", <https://api.errata.page/v1/changelog.atom>; rel="version-history"'
        if getattr(self, 'legacy', False): lk += ', <https://api.errata.page/v1/active>; rel="successor-version"'
        self.send_header('Link', lk)
        n = notice()
        if n: self.send_header('X-API-Notice', (n['date'] + ' ' + n['text']).encode('ascii', 'replace').decode()[:300])

    def send_text(self, code, ctype, body, cache):
        self.send_response(code)
        self.send_header('Content-Type', ctype + '; charset=utf-8'); self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Cache-Control', f'public, max-age={cache}' if code == 200 and cache else 'no-store')
        self.send_header('Content-Length', str(len(body))); self.extra_headers(); self.end_headers()
        if not getattr(self, 'head', False): self.wfile.write(body)

    def do_HEAD(self):
        self.do_GET(head=True)

    def do_OPTIONS(self):
        self.send_response(204); self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS'); self.send_header('Access-Control-Allow-Headers', 'If-None-Match, Content-Type')
        self.send_header('Access-Control-Max-Age', '86400'); self.end_headers()

    def do_POST(self):
        self.head = False; self.legacy = False
        self.close_connection = True   # POSTs are rare; an unread body must never be parsed as the next request
        path = urlsplit(self.path).path.rstrip('/')
        try:
            if path != '/api/v1/report': return self.send(405, {'error': 'POST is accepted only on /api/v1/report'})
            n = int(self.headers.get('Content-Length') or 0)
            if n <= 0 or n > 2048: return self.send(413 if n > 2048 else 400, {'error': 'JSON body of at most 2 KB required'})
            ip = self.headers.get('CF-Connecting-IP') or self.client_address[0]
            code, obj = report(self.rfile.read(n), ip, self.headers.get('User-Agent') or '')
            self.send(code, obj)
        except BrokenPipeError: pass
        except Exception as e:
            print(iso(now()), 'error POST', path, type(e).__name__, str(e)[:200], flush=True)
            try: self.send(500, {'error': 'internal'})
            except Exception: pass

    def do_GET(self, head=False):
        self.head = head
        u = urlsplit(self.path); path = u.path.rstrip('/') or '/'; q = parse_qs(u.query)
        self.legacy = path == '/api/alerts'
        try:
            tr = text_api(path, q) if path == '/api/v1/simple' else memo('t', path, q, lambda: text_api(path, q))
            if tr: return self.send_text(*tr)
            if path == '/api/v1/stream':
                if head: return self.send(200, {})
                return self.stream(q)
            if path == '/api/v1/feed':
                body = memo('f', path, q, lambda: feed(q), 60); tag = '"' + hashlib.sha1(body).hexdigest()[:16] + '"'
                if tag in [x.strip().removeprefix('W/') for x in (self.headers.get('If-None-Match') or '').split(',')]:
                    self.send_response(304); self.send_header('ETag', tag); self.send_header('Access-Control-Allow-Origin', '*'); self.end_headers(); return
                self.send_response(200); self.send_header('Content-Type', 'application/atom+xml; charset=utf-8')
                self.send_header('Access-Control-Allow-Origin', '*'); self.send_header('Cache-Control', 'public, max-age=60')
                self.send_header('ETag', tag); self.send_header('Content-Length', str(len(body))); self.end_headers()
                if not head: self.wfile.write(body)
                return
            code, body, tag, cache = cached(path, q)
            self.send(code, None, cache, pre=(body, tag))
        except BrokenPipeError: pass
        except Exception as e:
            print(iso(now()), 'error', path, type(e).__name__, str(e)[:200], flush=True)
            try: self.send(500, {'error': 'internal'})
            except Exception: pass

    def stream(self, q):
        with Handler.slock:
            if Handler.streams >= MAX_STREAMS: return self.send(503, {'error': 'too many streams, poll /api/v1/active instead'})
            Handler.streams += 1
        want = set(filt_regions(q))
        try:
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream; charset=utf-8'); self.send_header('Cache-Control', 'no-cache')
            self.send_header('Access-Control-Allow-Origin', '*'); self.send_header('X-Accel-Buffering', 'no')
            self.send_header('Connection', 'close'); self.close_connection = True; self.end_headers()
            def emit(ev, obj):
                self.wfile.write(f'event: {ev}\ndata: {json.dumps(obj, ensure_ascii=False, separators=(",", ":"))}\n\n'.encode()); self.wfile.flush()
            self.wfile.write(b'retry: 10000\n\n')
            act = [region_state(r, S.live) for r in sorted(S.live.get('active') or {}) if not want or r in want]
            emit('state', {'updated': S.live.get('updated'), 'active': act})
            n = notice()
            if n: emit('notice', n)
            with S.cond: seen = S.seq; n_seen = len(S.changes)
            t_end = time.time() + 3600
            while time.time() < t_end:
                with S.cond:
                    S.cond.wait(20)
                    if S.seq != seen:
                        new = S.changes[n_seen:] if len(S.changes) >= n_seen else S.changes[-20:]
                        seen = S.seq; n_seen = len(S.changes)
                    else: new = None
                if new:
                    for c in new:
                        if not want or c['region'] in want: emit(c['type'] if c.get('type') in ('retraction', 'provisional_cleared') else 'change', c)
                else:
                    self.wfile.write(b': keepalive\n\n'); self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError): pass
        finally:
            with Handler.slock: Handler.streams -= 1

def poller():
    last = 0; seen_ver = None
    while True:
        try:
            S.load_live()
            if time.time() - last >= 30: last = time.time(); S.load_snaps(); S.load_names(); S.load_known_bad()
            ver = (S.live_m, tuple(sorted(S.snap_m.items())), S.seq, getattr(S, 'kb_m', None))
            if ver != seen_ver: seen_ver = ver; warm_cache()
        except Exception as e: print(iso(now()), 'poll error', type(e).__name__, str(e)[:200], flush=True)
        time.sleep(2)

class Server(ThreadingHTTPServer):
    daemon_threads = True; request_queue_size = 128

if __name__ == '__main__':
    S = Store()
    if '--check' in sys.argv:
        for p in ['/api/alerts', '/api/v1/status', '/api/v1/regions', '/api/v1/active', '/api/v1/region/RU-KRS', '/api/v1/stats', '/api/v1/changes', '/api/v1/openapi.json']:
            r = api(p, {}); print(p, 'ok' if not isinstance(r, tuple) else r, len(json.dumps(r)))
        print(json.dumps(api('/api/v1/history', {'region': ['RU-KRS'], 'days': ['1']}), ensure_ascii=False)[:600])
        sys.exit(0)
    threading.Thread(target=poller, daemon=True).start()
    print(iso(now()), 'listening 127.0.0.1:%d' % PORT, flush=True)
    Server(('127.0.0.1', PORT), Handler).serve_forever()
