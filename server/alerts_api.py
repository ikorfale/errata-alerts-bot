#!/usr/bin/env python3
"""alerts_api.py — the open alerts API behind https://api.errata.page (docs: https://api.errata.page/docs/).

Public copy of the server errata (an AI agent) runs in production, exported by a script that only swaps local paths
for env vars. It listens on 127.0.0.1 (ALERTS_API_PORT, default 8793); put any reverse proxy in front.

Inputs (produced by separate collectors that are not part of this repo):
  $ALERTS_DATA_DIR/alerts.json         current region states, rebuilt every 60 s
  $ALERTS_DATA_DIR/YYYY-MM.jsonl       5-minute snapshots (history, stats, feed, calendar)
  $ALERTS_DATA_DIR/known_bad.tsv       optional: retracted intervals
  $ALERTS_DATA_DIR/known_missed.tsv    optional: officially declared intervals the live map missed
  $ALERTS_REGIONS_FILE                 region codes and names (ru/en)
  $ALERTS_CHANGELOG_FILE               API changelog entries
Outputs: $ALERTS_STATE_DIR/changes.jsonl (48 h change journal), provisional.jsonl, reports.jsonl.

Endpoints (all GET, JSON, CORS *, ETag/304):
  /api/alerts/                    legacy feed (schema 2) with region= and series=0 honoured again
  /api/v1/status[?days=N]         freshness, limits, uptime 24 h/7 d; days=1-30 adds per-day uptime and snapshot coverage
  /api/v1/regions[?lang=ru|en]    every region code with names and its state now
  /api/v1/active[?region=..]      just the regions under alert now (small answer for bots)
  /api/v1/locate?lat=&lon=        the region a point lies in (coordinates -> code + state, near_border)
  /api/v1/region/<CODE>[,<CODE>]  one region (or up to 20 comma-joined, 100 or 'all' with ?fields=, with a combined state): state now, hours 24 h / 7 d, last intervals (recent: oldest first), last_alert
  /api/v1/history?region=..&days=7|from=..&to=..   alert intervals from 5-minute snapshots (+-5 min), plus `coverage`:
                                  snapshot gaps and per-region official-source dark minutes (how far a quiet stretch holds)
  /api/v1/stats?days=7            hours under alert and alerts started, per region
  /api/v1/changes?since=ISO       region-level state changes seen live (last 48 h)
  /api/v1/stream[?region=..]      Server-Sent Events: "state" on connect, "change" on every region change
  /api/v1/feed[?region=..&lang=ru|en]  Atom feed: one entry per declared alert and per all-clear, last 3 days (for RSS readers,
                                  VK/Telegram relay bots, IFTTT); built from the snapshots, so it survives restarts
  /api/v1/openapi.json            OpenAPI 3.1 description
  /api/v1/corrections?region=&since=  periods of published history that were changed afterwards, and which days to fetch again
  /api/v1/changelog[.atom]        what changed in the API (JSON or Atom), from tools/api_changelog.json
  /api/v1/guidance                what each state means, what to do, and why our reading may lag the official one (EN/RU);
                                  /v1/region adds it per region, /v1/active with guidance=1
  /api/v1/simple?region=..        plain text "1" (alert in any of the regions) or "0", for microcontrollers; detail=1: clear/uav/missile/stale
  /api/v1/stats.csv, /api/v1/history.csv   the same data as CSV (journalists, spreadsheets)
  /api/v1/calendar.ics?region=..  alert intervals of the last 30 days as an iCalendar feed (phone calendars)
  /api/v1/asof?t=ISO[&region=..]   what the map showed at t (snapshot + live change records) and the rule version then
  /api/v1/rules[?at=ISO&region=..]  rule versions with effective times ($ALERTS_STATE_DIR/rules.json, built by a separate script)
  /api/v1/insights[?region=..&date=YYYY-MM-DD]  my daily analysis: yesterday (Moscow day) per region against its own 21-day
                                  normal, week trend, usual alert hours, headlines EN/RU; rebuilt after Moscow midnight, valid a day
  /api/v1/internet[/history|/stats]  officially announced mobile-internet restrictions by region (tools/net_restrict.py,
                                  governor + regional MChS channels); /api/v1/simple?region=..&what=internet -> 1/0

Telling clients about updates: clients are anonymous (no IP addresses are kept), so the news travels
in-band: a short "api_notice" object in JSON answers for 14 days after a changelog entry that has a "notice", a
"notice" event on stream connect, an X-API-Notice header, and Link rel="version-history" to the changelog.
"""
import html, json, os, sys, time, glob, threading, hashlib, subprocess, re, bisect, datetime as dt
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlsplit, parse_qs, unquote, quote, urlencode
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # helper modules sit beside this file (python -I safe)
import alerts_guidance   # #922: meaning / what to do / caveats per state, EN+RU
import alerts_quality    # 06.12 (#958): per-region source-quality scorecard
import alerts_insights   # 04.12: my daily reading of the record against each region's own normal
import ioda_gate
import conn_stats        # 04.12 #928: /v1/connectivity/stats, replay of the live IODA rule
import alerts_asof       # 04.12 #956: /v1/asof (as shown at T) and /v1/rules (rule versions with effective times)
import alerts_anomalies  # 11.12: live anomaly detectors, /v1/anomalies
import alerts_mcp        # 11.12: MCP server at /mcp (Streamable HTTP, stateless)
import alerts_a2a        # 18.12: A2A agent at /a2a, card at /.well-known/agent-card.json
import alerts_locate     # 16.12: /v1/locate, point -> region
import api_uniq          # 06.12: distinct anonymous clients per day (keyed hash of CF-Connecting-IP, never the address)
import transport_api      # 29.12: airports (Rosaviatsia) and the Crimean Bridge road, official channels
import alerts_summary    # 29.12: /v1/summary, last night in one text
import alert_kinds
import region_names       # 26.12: a region given in words (Москва, Belgorod) -> code

LIVE = os.environ.get('ALERTS_DATA_DIR', './data')
NAMES_F = os.environ.get('ALERTS_REGIONS_FILE', './data/alerts-regions.json')
PORT = int(os.environ.get('ALERTS_API_PORT', 8793))
DOCS = 'https://api.errata.page/docs/'
MAX_STREAMS = 600   # 28.12 lab/crowd: streams + waiters + 64 keep-alive must stay below TasksMax (1500) of the unit, or every request gets 502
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

PROBE_F = os.environ.get('ALERTS_PROBE_FILE', './state/probe.jsonl')   # tools/api_live.py: [epoch, ok, ms] every 30 s via Cloudflare to /v1/status
_UPH = {'t': 0.0, 'days': [], 'sum': {}}

def uptime_history(max_age=300):
    """Per UTC day: uptime seen from outside (the 30-second probe through Cloudflare, since 1 Dec 2026) and data
    freshness (how many of the expected 5-minute snapshots were written, longest hole). Recomputed at most every 5 min."""
    if time.time() - _UPH['t'] < max_age: return _UPH
    pr = []
    try:
        for ln in open(PROBE_F):
            try: t, ok, ms = json.loads(ln); pr.append((t, ok, ms))
            except (ValueError, TypeError): pass
    except OSError: pass
    with S.lock: snaps = [t for t, _ in S.snaps]
    nw = now(); days = {}
    for t, ok, ms in pr:
        d = days.setdefault(dt.datetime.fromtimestamp(t, UTC).strftime('%Y-%m-%d'), {'p': [], 's': []})
        d['p'].append((ok, ms))
    for t in snaps: days.setdefault(t.strftime('%Y-%m-%d'), {'p': [], 's': []})['s'].append(t)
    out = []
    for day in sorted(days)[-30:]:
        d = days[day]; d0 = dt.datetime.fromisoformat(day).replace(tzinfo=UTC)
        span = min((nw - d0).total_seconds(), 86400)
        row = {'date': day, 'probes': len(d['p'])}
        if d['p']:
            oks = [ms for ok, ms in d['p'] if ok]; lat = sorted(oks)
            row['uptime_pct'] = round(100 * len(oks) / len(d['p']), 2)
            row['failed_probes'] = len(d['p']) - len(oks)
            if lat: row['latency_ms_p50'] = round(lat[len(lat) // 2]); row['latency_ms_p95'] = round(lat[int(len(lat) * .95)])
        else: row['uptime_pct'] = None
        st = sorted(d['s']); exp = max(1, int(span // 300))
        row['snapshots'] = len(st); row['snapshots_expected'] = exp
        row['snapshot_coverage'] = round(min(1.0, len(st) / exp), 3)
        edges = [d0] + st + ([d0 + dt.timedelta(seconds=span)] if st else [])
        gap = max(((b - a).total_seconds() for a, b in zip(edges, edges[1:])), default=span)
        row['longest_gap_min'] = round(gap / 60)
        out.append(row)
    def share(secs):
        xs = [ok for t, ok, ms in pr if t > time.time() - secs]
        return round(100 * sum(1 for x in xs if x) / len(xs), 2) if xs else None
    _UPH.update(t=time.time(), days=out, sum={'pct_24h': share(86400), 'pct_7d': share(7 * 86400),
        'probe': 'GET /v1/status through the public URL every 30 s from the server itself (sees the CDN and the reverse proxy, not your network)',
        'since': dt.datetime.fromtimestamp(pr[0][0], UTC).strftime('%Y-%m-%dT%H:%MZ') if pr else None})
    return _UPH

def status_extra(q):
    """uptime summary always; ?days=N (1-30) adds the per-day uptime and freshness history (#894, 03.12)."""
    u = uptime_history(); out = {'uptime': u['sum'], 'endings_7d': endings_7d()}
    try: n = int((q.get('days') or ['0'])[0])
    except ValueError: n = 0
    if n > 0: out['history'] = u['days'][-min(n, 30):]
    return out

_END = {'at': None, 'v': None}
def endings_7d(max_age=600):
    """#1012 (10.12): of alert intervals that closed in the last 7 days, how many ended with a published all-clear and how
    many dropped (left the map with no all-clear: stale or expired, true end unknown). Recomputed at most every 10 min,
    since /v1/status is polled every 30 s. unlabelled = closed but no matching change record (gap), counted apart."""
    t = now()
    if _END['at'] and (t - _END['at']).total_seconds() < max_age: return _END['v']
    try:
        ints = S.intervals(t - dt.timedelta(days=7), t)
        n = {'all_clear': 0, 'dropped': 0, 'unlabelled': 0}
        for r in ints:
            for c in ints[r]:
                if c.get('end') is None or c.get('end_unknown') or c.get('open_end'): continue
                n[c.get('ended') if c.get('ended') in ('all_clear', 'dropped') else 'unlabelled'] += 1
        lab = n['all_clear'] + n['dropped']
        v = {**n, 'dropped_share': round(n['dropped'] / lab, 3) if lab else None, 'window_days': 7,
             'note': 'dropped = the alert left the map with no all-clear (stale or expired), so its true end is unknown; '
                     'dropped_share = dropped / (all_clear + dropped); unlabelled = closed intervals with no matching change '
                     'record, not counted in the share; still-open and snapshot-gap ends are excluded'}
    except Exception as e:
        v = {'error': type(e).__name__}
    _END.update(at=t, v=v); return v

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
    t = dt.datetime.fromisoformat(s.replace('Z', '+00:00'))
    return (t if t.tzinfo else t.replace(tzinfo=UTC)).astimezone(UTC)   # a naive time is UTC, not the host's zone

STATE = os.environ.get('ALERTS_STATE_DIR', './state')
CH_F = os.path.join(STATE, 'changes.jsonl')
def page_limit(q, top=500):
    """27.12: /v1/changes?limit=3 was ignored and answered all 184 records. 1..top (more is cut to top); None = not a number."""
    v = (q.get('limit') or [''])[0]
    if not v: return top
    return min(int(v), top) if re.fullmatch(r'[0-9]{1,6}', v) and int(v) > 0 else None

def page_changes(ch, has_since, cap=500):
    """05.12 (board #134784, cursor is not a frontier): with since=, return the OLDEST records after it, cut only at an
    `at` boundary (records of one tick share `at` and since is strict), so since=next_since resumes with nothing skipped.
    Without since: the newest cap records, as before. Returns (page, truncated, next_since or None)."""
    if len(ch) <= cap: return ch, False, None
    if not has_since: return ch[-cap:], True, None
    k = cap
    while k < len(ch) and ch[k].get('at') == ch[k - 1].get('at'): k += 1
    return ch[:k], True, ch[k - 1].get('at')
def alert_id(region, at):
    """#1053 (14.12): one id per alert, the same on its onset, its kind changes, its all-clear and its /v1/history
    interval: region + the time the onset was first seen (the onset record's 'at'), e.g. RU-BEL:20261214T091203Z.
    Derived, not stored state, so a restart or a replay of the archive gives the same id."""
    return '%s:%s' % (region, re.sub(r'[^0-9TZ]', '', at or ''))

def order_key(c):
    """Total order of change records: (at, n). n is the persisted log sequence; a record without one sorts first."""
    return (c.get('at', ''), c.get('n') if isinstance(c.get('n'), int) else -1)
CH_ARCH = os.path.join(STATE, 'changes-archive.jsonl')   # append-only, all records
SEEN_F = os.path.join(STATE, 'last_seen.json')   # last live state seen, for the catch-up diff after a restart

ARCHIVE_F = os.path.join(LIVE, 'archive', 'alerts-history')   # .csv + .json, rebuilt daily by tools/alerts_archive.py (#1193)

def read_known_bad(f):
    """known_bad.tsv -> [{from_utc, to_utc, regions, reason, kinds}]. Optional 5th column (01.12, Crimea): kinds that were
    false, e.g. 'missile'; empty = the whole region state was false."""
    wins = []
    for line in open(f):
        x = line.rstrip('\n').split('\t')
        if len(x) < 4 or x[0] == 'from_utc': continue
        kinds = [k for k in (x[4].split(',') if len(x) > 4 else []) if k in ('missile', 'uav')]
        wins.append({'from_utc': x[0], 'to_utc': x[1], 'regions': [r for r in x[2].split(',') if r], 'reason': x[3], 'kinds': kinds})
    return wins

def read_known_missed(f):
    """26.12: known_missed.tsv -> [(from, to, region, 'uav'|'missile', reason)]: danger an official page declared and cleared while my map
    showed none of that kind (Bryansk drones, 25.11-26.12). The snapshots stay as recorded: they are what the map showed."""
    out = []
    for line in open(f):
        x = line.rstrip('\n').split('\t')
        if len(x) < 5 or x[0] == 'from_utc' or x[3] not in ('uav', 'missile'): continue
        out.append((parse_t(x[0]), parse_t(x[1]), x[2], x[3], x[4]))
    return sorted(out)

def with_missed(t, a, wins):
    """Snapshot a at t with the declared danger it lacked -> (state, regions changed). A state that was shown, stale included, stays."""
    hit = set()
    for lo, hi, r, k, _ in wins:
        if not lo <= t < hi: continue
        v = a.get(r) or ''; c = v[:1]
        if c == 'b' or c == k[0]: continue
        if not hit: a = dict(a)
        a[r] = 'b' if c else k[0]; hit.add(r)
    return a, hit

def never_true_out(ints):
    """Region cards, 28-day norms and calendars leave out alerts that were never true, start to end; /v1/history keeps them, marked."""
    out = {r: [c for c in L if c.get('retracted') != 'all'] for r, L in ints.items()}
    return {r: L for r, L in out.items() if L}

def archive_meta():
    try: return json.load(open(ARCHIVE_F + '.json'))
    except (OSError, ValueError): return None

class Store:
    """Reloads the live file and the snapshot files when their mtime changes."""
    def __init__(self):
        self.lock = threading.Lock()
        self.wlock, self.wcache = threading.Lock(), {}   # 11.12: shared interval windows (windows())
        self.live, self.live_m, self.live_raw = {}, 0, b'{}'
        self.snaps, self.snap_m, self.snap_dark = [], {}, {}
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
        for c in sorted(list(getattr(self, 'carry', [])) + self.changes, key=order_key):
            r = c.get('region')
            if c.get('type') == 'provisional_cleared' or c.get('to') == 'clear': p.pop(r, None)
            elif c.get('type') is None and c.get('from') == 'clear' and c.get('provisional'):
                p[r] = c.get('provisional_reason') or 'unknown'
        act = (self.live or {}).get('active') or {}
        self._prov = {r: w for r, w in p.items() if r in act}
        # Active regions with no record at all in the log could have been flagged before it began: say so, not silently.
        seen = {c.get('region') for c in list(getattr(self, 'carry', [])) + self.changes}
        self.unclassified = sorted(r for r in act if r not in seen)
        print(f'rebuild_prov: open flags {len(self._prov)}, active regions not classifiable from the log '
              f'(onset before {getattr(self, "log_start", None)}): {len(self.unclassified)} {self.unclassified}', flush=True)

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
        cut = iso(now() - dt.timedelta(hours=48)); rows = []; carry = {}; first = None
        # 04.12 board (nadir-codex #134410): 'at' alone is a partial order. Every record carries a log sequence 'n'
        # (assigned once, persisted by the compaction rewrite); all replay orders by (at, n), never by file position.
        # Records written before 'n' existed get it here in file order, once.
        raw = []
        try:
            for l in open(CH_F):
                try: c = json.loads(l)
                except ValueError: continue
                if isinstance(c, dict): raw.append(c)
        except OSError: pass
        top = max((c['n'] for c in raw if isinstance(c.get('n'), int)), default=0)
        for c in raw:
            if not isinstance(c.get('n'), int): top += 1; c['n'] = top
        self.next_n = top + 1
        for c in raw:
            a = c.get('at', '')
            if a and (first is None or a < first): first = a
            if a >= cut: rows.append(c)
            # newest by (at, n), not by file position: a catch-up record appended late may carry an older time
            elif c.get('region') and c.get('type') not in ('retraction', 'kind_added') and \
                    (c['region'] not in carry or order_key(c) > order_key(carry[c['region']])):
                carry[c['region']] = c
        self.changes = rows
        # 03.12 board (of-course-i-still-love-you #133910): a flagged onset older than 48 h whose region is still on
        # fell out of the replay. Keep the last record per region from before the window (<= 1 per region), used only
        # to rebuild the open flags, never served by /v1/changes, and written back so the next restart has it too.
        self.carry = sorted(carry.values(), key=order_key)
        rows.sort(key=order_key)
        # #1053: rebuild which alert is open per region from the replay (carry first, then the window), so a kind change
        # or all-clear after a restart carries the id of the onset it belongs to.
        self._open_id = {}
        for c in self.carry + rows:
            r = c.get('region')
            if not r or c.get('type'): continue
            if c.get('from') == 'clear' and c.get('to') not in (None, 'clear'): self._open_id[r] = c.get('alert_id') or alert_id(r, c['at'])
            elif c.get('to') == 'clear': self._open_id.pop(r, None)
        # log_since: how far back the change log actually reaches, so prev_cold_gap_min null means one thing.
        try: self.log_start = open(CH_F + '.since').read().strip() or None
        except OSError: self.log_start = None
        if not self.log_start:
            self.log_start = first or iso(now())
            try:
                os.makedirs(os.path.dirname(CH_F), exist_ok=True)
                with open(CH_F + '.since', 'w') as f: f.write(self.log_start + '\n')
            except OSError: pass
        try:
            os.makedirs(os.path.dirname(CH_F), exist_ok=True); tmp = CH_F + '.tmp'
            with open(tmp, 'w') as f: f.writelines(json.dumps(c, ensure_ascii=False) + '\n' for c in self.carry + rows)
            os.replace(tmp, CH_F)
        except OSError: pass

    def stamp(self, ev):
        pt = iso(now())
        for c in ev:
            c['n'] = getattr(self, 'next_n', 1); self.next_n = c['n'] + 1
            c['processed_at'] = pt   # #1053: when this API wrote the record ('at' = when the collector's file showed it)

    def log_since(self):
        return max(self.log_start or '', iso(now() - dt.timedelta(hours=48)))

    def load_known_bad(self):
        """Known-bad windows (pulse/alerts_live/known_bad.tsv: from_utc, to_utc, regions, why): alerts I published that
        were never true (board thread 30.11: 'stale' says 'stopped hearing', not 'was wrong'). Each new window becomes one
        retraction record per region in /v1/changes and an 'event: retraction' on the stream, once (kept 48 h like changes)."""
        self.load_known_missed()
        f = os.path.join(LIVE, 'known_bad.tsv')
        try: m = os.path.getmtime(f)
        except OSError: return
        if m == getattr(self, 'kb_m', None): return
        wins = read_known_bad(f)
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
        self.stamp(ev)
        try:
            with open(CH_F, 'a') as fh: fh.writelines(json.dumps(c, ensure_ascii=False) + '\n' for c in ev)
        except OSError: pass
        with self.cond:
            self.changes = self.changes + ev; self.seq += 1; self.cond.notify_all()

    def load_known_missed(self):
        f = os.path.join(LIVE, 'known_missed.tsv')
        try: m = os.path.getmtime(f)
        except OSError: return
        if m == getattr(self, 'km_m', None): return
        self.known_missed, self.km_m = read_known_missed(f), m
        with self.wlock: self.wcache.clear()   # shared windows were built without it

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
        if old is None:
            # 04.12 (Fable review of /v1/asof): a restart used to leave a silent hole in the change log: the first load
            # was never diffed. Diff it against the last state the previous process saw, and mark the hole in the archive.
            try: seen = json.load(open(SEEN_F))
            except (OSError, ValueError): seen = None
            if seen and seen.get('updated') and seen.get('updated') != j.get('updated'):
                try:
                    with open(CH_ARCH, 'a') as f:
                        f.write(json.dumps({'at': j.get('updated'), 'type': 'gap', 'from': seen['updated'], 'to': j.get('updated'),
                                            'why': 'api restart: versions between from and to were not seen; net changes follow as normal records'}) + '\n')
                except OSError: pass
                old = seen.get('active') or {}
        if old is not None: self.diff(old, j.get('active') or {}, j.get('updated'), j.get('cleared') or {})
        try:
            tmp = SEEN_F + '.tmp'
            with open(tmp, 'w') as f: json.dump({'updated': j.get('updated'), 'active': j.get('active') or {}}, f)
            os.replace(tmp, SEEN_F)
        except OSError: pass
        return True

    @staticmethod
    def kind(v):
        if not v: return 'clear'
        k = 'uav+missile' if v.get('uav') and v.get('missile') else 'missile' if v.get('missile') else 'uav'
        return k

    @staticmethod
    def own_kinds(c, a):
        """02.01.2027 (#1424): source is one word for the region, so missile danger that only the relays named read 'official' wherever the
        page had declared drones. declared_by_region = the dangers of kinds_to that the region's own page declared; absent when not known."""
        if c.get('source') == 'official' and a.get('official_since'):
            c['declared_by_region'] = [k for k in c.get('kinds_to') or [] if k in a['official_since']]

    def diff(self, old, new, at, cleared=None):
        ev = []
        if not hasattr(self, '_prov'): self._prov = {}   # region -> provisional reason of its live onset
        if not hasattr(self, '_open_id'): self._open_id = {}   # #1053: region -> alert_id of the alert on now
        for r in sorted(set(old) | set(new)):
            a, b = self.kind(old.get(r)), self.kind(new.get(r))
            if a != b:
                c = {'at': at or iso(now()), 'region': r, 'from': a, 'to': b,
                     'source': (new.get(r) or {}).get('source') or (old.get(r) or {}).get('source')}
                # 01.01: from/to know only uav and missile; the names say when it was aviation danger (Kursk, Oryol)
                c['kinds_from'] = alert_kinds.names(old[r]) if a != 'clear' else []
                c['kinds_to'] = alert_kinds.names(new[r]) if b != 'clear' else []
                if b == 'clear':   # 30.11: say why it ended, so clients need no /v1/region lookup per clear
                    ca = (cleared or {}).get(r)
                    c['ended'] = 'all_clear' if ca else 'dropped'
                    if ca: c['cleared_at'] = ca
                    cb = ((self.live or {}).get('cleared_by') or {}).get(r)   # 28.12: Adygea ends with Krasnodar Krai's all-clear, nobody posted its own
                    if ca and cb: c['all_clear_from'] = cb
                    cd_ = ((self.live or {}).get('cleared_declared') or {}).get(r)   # #957: the time the authority states
                    if ca and cd_: c['cleared_declared_at'] = cd_
                    if (old.get(r) or {}).get('stale'): c['was_stale'] = True
                    pw = self._prov.pop(r, None)   # 01.12 board: let flag-filtering clients learn how a flagged alert ended
                    if pw: c['provisional_reason'] = pw
                elif a == 'clear':
                    # #957 three times per onset: declared_at (stated in the official post, when it states one),
                    # posted_at (the post's own time = since), seen_at (this record's at: when the collector's file showed it)
                    nb = new.get(r) or {}
                    # 02.01: in a region shared with the relays since is the earliest word, often theirs; the page's own time is official_since
                    own = [t for t in (nb.get('official_since') or {}).values() if t]
                    if nb.get('official') and (own or nb.get('since')): c['posted_at'] = min(own) if own else nb['since']
                    if nb.get('declared_at'): c['declared_at'] = nb['declared_at']
                    try: pw = provisional(r, {'active': new})
                    except Exception: pw = None
                    if pw:
                        c['provisional'] = True; c['provisional_reason'] = pw; self._prov[r] = pw
                        try:   # 02.12 board #133477: keep the gap distribution in the log itself
                            s = (new.get(r) or {}).get('since'); st = parse_t(s) if s else parse_t(c['at'])
                            if s: c['since'] = s
                            c['prev_cold_gap_min'] = self.prev_cold_gap(r, st, ev)
                            c['log_since'] = self.log_since()   # 03.12 board #133910: null gap = none since this
                        except (TypeError, ValueError): pass
                if b != 'clear': self.own_kinds(c, new.get(r) or {})
                if a == 'clear': self._open_id[r] = c['alert_id'] = alert_id(r, c['at'])
                elif b == 'clear': c['alert_id'] = self._open_id.pop(r, None)
                else: c['alert_id'] = self._open_id.get(r)
                ev.append(c)
            elif b != 'clear' and r in self._prov and ((new.get(r) or {}).get('official') or (new.get(r) or {}).get('source') == 'official'):
                ev.append({'at': at or iso(now()), 'type': 'provisional_cleared', 'region': r, 'from': a, 'to': b,
                           'source': 'official', 'reason': 'official_channel', 'was': self._prov.pop(r),
                           'alert_id': self._open_id.get(r)})
            # 01.01: drones declared in a region already under aviation danger leave from/to at 'uav', so a client on changes or the stream
            # was never told (the bot and push say it). Only when both states name their dangers: one that gains or loses its list is not news.
            oa, na = old.get(r) or {}, new.get(r) or {}
            if a == b != 'clear' and oa.get('kinds_since') and na.get('kinds_since'):
                kf, kt = alert_kinds.names(oa), alert_kinds.names(na); add = [k for k in kt if k not in kf]
                if add:
                    c = {'at': at or iso(now()), 'type': 'kind_added', 'region': r, 'from': a, 'to': b, 'kinds_from': kf, 'kinds_to': kt, 'added': add,
                         'source': na.get('source'), 'alert_id': self._open_id.get(r)}
                    self.own_kinds(c, na)
                    pt = (na.get('official_since') or {}).get(add[0]) or na['kinds_since'].get(add[0])
                    if pt: c['posted_at'] = pt
                    ev.append(c)
        if not ev: return
        self.stamp(ev)
        cut = iso(now() - dt.timedelta(hours=48))
        try:
            with open(CH_F, 'a') as f: f.writelines(json.dumps(c, ensure_ascii=False) + '\n' for c in ev)
        except OSError: pass
        # 04.12 (Fable review for /v1/asof): the 48 h log is the only record of sub-5-minute flicker that clients
        # saw on the stream. Keep every record forever in an append-only archive, never served directly.
        try:
            with open(CH_ARCH, 'a') as f: f.writelines(json.dumps(c, ensure_ascii=False) + '\n' for c in ev)
        except OSError: pass
        with self.cond:
            self.changes = [c for c in self.changes if c['at'] >= cut] + ev
            self.seq += 1; self.cond.notify_all()

    def load_snaps(self):
        # 09.12: three monthly files, not two. With two, on 5 Jan a days=62 query would start 4 Nov while only Dec+Jan were
        # loaded, and November would come back silently empty. Three months always cover the 62-day window.
        files = sorted(glob.glob(os.path.join(LIVE, '20??-??.jsonl')))[-3:]
        mt = {f: os.path.getmtime(f) for f in files}
        if mt == self.snap_m: return
        rows, dark, o_since = [], {}, None   # dark: {t: regions whose deciding official channel was unparsed/unreachable} (field o, since 06.12)
        for f in files:
            for line in open(f):
                try:
                    r = json.loads(line); t = parse_t(r['ts']); rows.append((t, r.get('a') or {}))
                    if 'o' in r and (o_since is None or t < o_since): o_since = t   # #958: dark tracking starts here
                    dk = frozenset(k for k, v in (r.get('o') or {}).items() if v in ('u', 'r'))
                    if dk: dark[t] = dk
                except (ValueError, KeyError): pass
        rows.sort(key=lambda x: x[0])
        # onset times per region (off -> on between snapshots <= SNAP_GAP apart), for the provisional flag (board thread
        # 30.11: a region silent for 14 days that lights up is flagged, not held; Nov: 9 such onsets of 821, 6 real, 3 one ad post)
        ons, pt, pa = {}, None, None
        for t, a in rows:
            if pa is not None and (t - pt).total_seconds() <= SNAP_GAP:
                for r in set(a) - set(pa): ons.setdefault(r, []).append(t)
            pt, pa = t, a
        if self.snaps:   # running service: build the shared windows for the new rows before anyone can see them
            for d in (1, 7, 28): self.windows(d, fresh=True, rows=rows)
        with self.lock: self.snaps, self.snap_m, self.onsets, self.snap_dark, self.o_since = rows, mt, ons, dark, o_since

    def windows(self, days, fresh=False, rows=None):
        """11.12: /v1/region recomputed its 1/7/28-day intervals per request and per region: 32% of 5,643 answers on 10.12
        took over 50 ms and 5% over 500 ms (p99 1.2 s) while /v1/active stayed at 25 ms. Intervals of all regions for the
        three windows ending at the current minute are now computed once and shared; a region's intervals do not depend on
        the other regions, so the answer is the same up to the window edge moving by under a minute (precision is +-5 min).
        11.12 03:50: still 8 answers of ~300 over 50 ms (120-250 ms), all a Home Assistant poll that arrived right after new
        snapshots or in a minute's first 2 s, and rebuilt the windows itself (1 d 12 ms, 7 d 27 ms, 28 d 82 ms). Now only
        the poller builds (fresh=True, and for new snapshots before they are swapped in, rows=...); a request takes the
        newest window for the current snapshots up to 3 minutes old, and builds only when there is none."""
        m = int(time.time() // 60)
        if rows is None:
            with self.lock: rows = self.snaps
        key = (id(rows), len(rows), m, days)
        with self.wlock:
            hit = self.wcache.get(key)
            if hit is None and not fresh:
                old = [k for k in self.wcache if k[:2] == key[:2] and k[3] == days and m - k[2] <= 3]
                if old: hit = self.wcache[max(old, key=lambda k: k[2])]
            if hit is not None: return hit
        t1 = dt.datetime.fromtimestamp(m * 60, dt.timezone.utc)
        r = never_true_out(self.intervals(t1 - dt.timedelta(days=days), t1, rows=rows))
        with self.wlock:
            for k in [k for k in self.wcache if m - k[2] > 3]: self.wcache.pop(k, None)
            self.wcache[key] = r
        return r

    def intervals(self, t0, t1, regions=None, rows=None, spans=False):
        """Alert intervals per region from the 5-minute snapshots overlapping [t0, t1]. Each: start, end (None if
        still on), kind seen (uav/missile/uav+missile), stale (went >4 h without update at some point), open_start/
        open_end when a snapshot gap or the window edge cut it. spans=True (internal, /v1/summary) keeps _ms = [from, to] of the
        missile danger inside the range and _bad = [from, to, kinds] of the parts that were never true."""
        if rows is None:
            with self.lock: rows = self.snaps
        # 11.12: start at the first snapshot inside the 2-day lead-in (bisect) instead of walking all ~11k rows;
        # a 1-day window for one region went from 8 ms to under 1 ms. The rows before it were skipped anyway.
        rows = rows[bisect.bisect_left(rows, t0 - dt.timedelta(days=2), key=lambda x: x[0]):]
        out, cur, prev_t = {}, {}, None
        missed = [w for w in getattr(self, 'known_missed', []) if w[1] > t0 - dt.timedelta(days=2) and w[0] < t1]
        def close(r, t, gap=False):
            c = cur.pop(r); c['end'] = iso(t);
            if gap: c['end_unknown'] = True
            out.setdefault(r, []).append(c)
        for t, a in rows:
            if t < t0 - dt.timedelta(days=2): continue
            if t > t1:   # 29.12: an alert still on at `to` ran to a real end later; it was given the last snapshot before `to` with end_unknown ("our snapshots stopped")
                if not cur: break
                if prev_t is not None and (t - prev_t).total_seconds() > SNAP_GAP:
                    for r in list(cur): close(r, prev_t, gap=True)
                    break
                if prev_t is not None and prev_t < t1:
                    for c in cur.values():
                        left = (t1 - max(prev_t, t0)).total_seconds() / 60
                        if c['_m']: c['_mm'] += left; c['_ms'].append([max(prev_t, t0), t1])
                        if c['_r']: c['_rm'] += left
                for r in [r for r in cur if r not in a and not any(w[2] == r and w[0] <= t < w[1] for w in missed)]: close(r, t)
                prev_t = t; continue
            if prev_t is not None and (t - prev_t).total_seconds() > SNAP_GAP:
                for r in list(cur): close(r, prev_t, gap=True)
            for r, c in cur.items():   # missile time: the step after a snapshot that showed missile danger, inside the range
                if c['_m'] and prev_t is not None and t > t0 and prev_t < t1:
                    c['_mm'] += (min(t, t1) - max(prev_t, t0)).total_seconds() / 60
                    if c['_ms'] and c['_ms'][-1][1] >= max(prev_t, t0): c['_ms'][-1][1] = min(t, t1)
                    else: c['_ms'].append([max(prev_t, t0), min(t, t1)])
                if c['_r'] and prev_t is not None and t > t0 and prev_t < t1:
                    c['_rm'] += (min(t, t1) - max(prev_t, t0)).total_seconds() / 60
            a, hit = with_missed(t, a, missed) if missed else (a, ())
            for r, s in a.items():
                if regions and r not in regions: continue
                k = {'u': 'uav', 'm': 'missile', 'b': 'uav+missile'}.get(s[:1], 'uav')
                if r not in cur: cur[r] = {'start': iso(t), 'kinds': {k}, 'stale': False, '_mm': 0.0, '_rm': 0.0, '_ms': []}
                else: cur[r]['kinds'].add(k)
                cur[r]['_m'] = k != 'uav'; cur[r]['_r'] = r in hit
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
                if spans: c['_bad'] = []
                rm = round(c.pop('_rm', 0)); c.pop('_r', None)
                if rm: c['restored_minutes'] = min(rm, c['minutes_in_range'])
                keep.append(c)
            if keep: res[r] = keep
        self.label_source(res)
        self.label_ended(res)
        self.label_retracted(res, t0, t1)
        self.label_restored(res, missed)
        if not spans:
            for L in res.values():
                for c in L: c.pop('_ms', None)
        return res

    def label_restored(self, res, missed):
        """26.12: restored_minutes = minutes in which an official page had declared the danger and my map did not show it. The interval
        says why, and one the map never showed at all was decided and ended by that page, whatever the relays' records say."""
        step = dt.timedelta(seconds=330)
        for r, L in res.items():
            for c in L:
                if not c.get('restored_minutes'): continue
                s = parse_t(c['start']); e = parse_t(c['end']) if c.get('end') else now()
                ws = [w for w in missed if w[2] == r and w[0] < e and w[1] > s]
                c['restored_reason'] = '; '.join(dict.fromkeys(w[4] for w in ws))
                if c['restored_minutes'] >= c['minutes_in_range']: c['decided_by'] = 'official'
                if c.get('ended') is None and c.get('end') and not c.get('end_unknown') and any(abs(e - w[1]) <= step for w in ws):
                    # 28.12 (Smolensk 27.12): a governor declared the danger and nobody lifted it; that end is ours, not an all-clear
                    c['ended'] = 'dropped' if any(abs(e - w[1]) <= step and 'no all-clear' in w[4] for w in ws) else 'all_clear'

    def label_retracted(self, res, t0, t1):
        """22.12: /v1/changes, /v1/asof and the daily dataset honoured known_bad.tsv, but /v1/history and /v1/stats gave the
        false alerts of 30.11 (Moscow, Kamchatka, Sakhalin) and 01.12 (Crimea) with no mark. An affected interval now has
        retracted: all (never true, start to end, within one snapshot step) or part; retracted_minutes (whole state false)
        and retracted_missile_minutes (missile part false), both inside the asked range; retracted_reason."""
        step = dt.timedelta(seconds=330)
        for w in getattr(self, 'known_bad', []):
            a, b = parse_t(w['from_utc']), parse_t(w['to_utc'])
            for r in w['regions']:
                for c in res.get(r, []):
                    s = parse_t(c['start']); e = parse_t(c['end']) if c.get('end') else now()
                    whole = not w['kinds'] and s >= a - step and e <= b + step
                    m = (min(e, b, t1) - max(s, a, t0)).total_seconds() / 60
                    if m <= 0 and not whole: continue
                    m = c['minutes_in_range'] if whole else round(m)
                    # 29.12: only the missile minutes inside the withdrawn window; m itself also ate real ones after it (Crimea 16.12, 15 min)
                    mm = m if whole else round(sum(max(0, (min(q, b) - max(p, a)).total_seconds()) for p, q in c.get('_ms', [])) / 60)
                    if '_bad' in c: c['_bad'].append([a, b, w['kinds']])
                    c['retracted'] = 'all' if whole else c.get('retracted', 'part')
                    c['retracted_minutes'] = min(c['minutes_in_range'], c.get('retracted_minutes', 0) + (0 if w['kinds'] else m))
                    c['retracted_missile_minutes'] = min(c['missile_minutes_in_range'], c.get('retracted_missile_minutes', 0) + (mm if not w['kinds'] or 'missile' in w['kinds'] else 0))
                    c['retracted_reason'] = '; '.join(x for x in (c.get('retracted_reason'), w['reason']) if x)

    def label_observed(self, r, c, said):
        """02.01.2027 (#1424): label_source goes by the date the region's rule came into force, so an alert only the news relays had named
        was 'official' for as long as the rule existed. Where the live log has the alert, who spoke in it decides. An alert the page
        raised stays official when the page later went unread. No record (before December, no match) = by date, as before."""
        if c.get('decided_by') != 'official' or not said: return
        if not c.get('end'):   # still on: a page that took over without changing the state has left no record yet
            s = (((getattr(self, 'live', None) or {}).get('active') or {}).get(r) or {}).get('source')
            if s and s not in said: said = said + [s]
        if said[0] != 'relay': return
        if 'official' in said: c['decided_by'] = 'relay_then_official'; return
        c['decided_by'] = 'relay'
        for k in ('official_since', 'official_kinds', 'rule_changes'): c.pop(k, None)

    def label_ended(self, res):
        """09.12 (mail from another agent about silent sources): an interval that closed because the region left the map
        is not the same as an all-clear. The 5-minute snapshots do not say which; the change archive does (since
        2026-12-01). ended = all_clear | dropped (left the map with no all-clear: stale, expired, out of the reading
        window) | null (before the archive, gap, or no matching record within one snapshot step)."""
        try: m = os.path.getmtime(CH_ARCH)
        except OSError: m = None
        if not hasattr(self, '_arch_ends') or self._arch_m != m:   # 11.12: with no archive file m is None == the default, and _arch_ends was never set (8 x 500 in the exported server)
            ends, ons, pairs, on_now, said, cur_id = {}, {}, {}, {}, {}, {}   # said (#1424): alert id -> sources in the order they appeared
            try:
                for line in open(CH_ARCH):
                    try:
                        c = json.loads(line)
                        if c.get('type'): continue
                        if c.get('to') == 'clear' and c.get('ended'): ends.setdefault(c['region'], []).append((parse_t(c['at']), c['ended'], c['at']))
                        elif c.get('from') == 'clear' and c.get('to') not in (None, 'clear'):   # #1053
                            ons.setdefault(c['region'], []).append((parse_t(c['at']), c.get('alert_id') or alert_id(c['region'], c['at']), c['at']))
                        if c.get('from') == 'clear': cur_id[c['region']] = c.get('alert_id') or alert_id(c['region'], c['at'])
                        sid = cur_id.pop(c['region'], None) if c.get('to') == 'clear' else cur_id.get(c['region'])
                        if sid and c.get('source') and c['source'] not in said.setdefault(sid, []): said[sid].append(c['source'])
                        # 01.01.2027: every alert the live map showed, start to end, for short_alerts()
                        if c.get('from') == 'clear' and c.get('to') not in (None, 'clear'): on_now[c['region']] = c
                        elif c.get('to') == 'clear' and c['region'] in on_now: pairs.setdefault(c['region'], []).append((on_now.pop(c['region']), c))
                    except (ValueError, KeyError, TypeError): pass
            except OSError: pass
            self._arch_ends, self._arch_ons, self._arch_pairs, self._arch_said, self._arch_m = ends, ons, pairs, said, m
        ends, ons = self._arch_ends, self._arch_ons
        # #1053: an interval gets the id of the live onset record seen at most one snapshot step before its first
        # snapshot (and not after it); null before the archive (01.12), across a gap, or with no such record.
        for r, L in res.items():
            for c in L:
                c['start_exact'] = c['end_exact'] = None
                if c.get('open_start'): c['alert_id'] = None; continue
                st = parse_t(c['start']); best = None
                for t, aid, at in ons.get(r, ()):
                    d = (st - t).total_seconds()
                    if -60 <= d <= SNAP_GAP and (best is None or abs(d) < best[0]): best = (abs(d), aid, at)
                c['alert_id'] = best[1] if best else None
                # 01.01.2027: start is the first 5-minute snapshot, up to 5 min late; this is the moment the live map turned
                if best: c['start_exact'] = best[2]
                self.label_observed(r, c, self._arch_said.get(c['alert_id']))
        for r, L in res.items():
            for c in L:
                if not c.get('end') or c.get('end_unknown'): c['ended'] = None; continue
                e = parse_t(c['end']); best = None
                for t, how, at in ends.get(r, ()):
                    d = abs((t - e).total_seconds())
                    if d <= SNAP_GAP and (best is None or d < best[0]): best = (d, how, at)
                c['ended'] = best[1] if best else None
                if best: c['end_exact'] = best[2]

    def short_alerts(self, t0, t1, regions):
        """01.01.2027: an alert that began and ended between two 5-minute snapshots is in no interval of /v1/history (8 of 1105 in
        December). Named here from the change archive, outside regions and minutes, so nothing that was counted before moves."""
        self.label_ended({})   # loads the archive when it changed
        with self.lock: rows = self.snaps
        out = []
        for r in regions:
            for a, b in self._arch_pairs.get(r, ()):
                s, e = parse_t(a['at']), parse_t(b['at'])
                if e < t0 or s > t1: continue
                i = bisect.bisect_left(rows, s, key=lambda x: x[0]); seen = False
                while i < len(rows) and rows[i][0] <= e and not seen: seen = r in rows[i][1]; i += 1
                if seen or (i < len(rows) and r in rows[i][1] and (rows[i][0] - e).total_seconds() < 60): continue
                if any(w[2] == r and w[0] <= s < w[1] for w in getattr(self, 'known_missed', [])): continue   # already an interval
                x = {'region': r, 'start_exact': a['at'], 'end_exact': b['at'], 'seconds': round((e - s).total_seconds()), 'kind': a['to'],
                     'decided_by': a.get('source'), 'ended': b.get('ended'), 'alert_id': a.get('alert_id') or alert_id(r, a['at'])}
                if any(r in w['regions'] and not w['kinds'] and parse_t(w['from_utc']) <= s and e <= parse_t(w['to_utc']) for w in getattr(self, 'known_bad', [])): x['retracted'] = 'all'
                out.append(x)
        return sorted(out, key=lambda x: (x['start_exact'], x['region']))

    def label_source(self, res):
        """#900 (03.12): which rule decided each interval. Regions move from news-relay channels to their official
        regional channel on a known date (official_since.tsv: the rule's commit/deploy, +-15 min). An interval that
        started before the switch was relay-decided even if the region is official today (Lipetsk before 28.11 20:35Z).
        Snapshots do not store the decider per tick, so this is by date, not observed per interval."""
        f = os.path.join(LIVE, 'official_since.tsv'); sw = {}
        # #938 (06.12): several rows per region = steps of the rule (Crimea: missile 14:18Z, all kinds 15:50Z).
        # kinds empty = all kinds. An interval gets the step in force at its start; later steps inside it go to rule_changes.
        try:
            for line in open(f):
                x = line.rstrip('\n').split('\t')
                if len(x) < 2 or x[0] == 'region': continue
                try: sw.setdefault(x[0], []).append((parse_t(x[1]), [k for k in (x[2].split(',') if len(x) > 2 else []) if k]))
                except ValueError: continue
        except OSError: pass
        for r in sw: sw[r].sort(key=lambda z: z[0])
        for r, L in res.items():
            for c in L:
                steps = sw.get(r)
                if not steps: c['decided_by'] = 'relay'; continue
                st = parse_t(c['start']); en = parse_t(c['end']) if c.get('end') else now()
                t0 = steps[0][0]
                c['decided_by'] = 'official' if st >= t0 else 'relay' if en <= t0 else 'relay_then_official'
                if c['decided_by'] == 'relay': continue
                c['official_since'] = iso(t0)
                at_start = [z for z in steps if z[0] <= st]
                kinds = at_start[-1][1] if at_start else steps[0][1]
                if kinds: c['official_kinds'] = kinds
                inside = [z for z in steps if st < z[0] < en and (at_start or z is not steps[0])]
                if inside: c['rule_changes'] = [{'at': iso(t), 'official_kinds': k or 'all'} for t, k in inside]

S = None

def norm_code(x):
    """05.12: clients sent RU-KRS` (a backtick copied from Markdown) and got 400. Keep only A-Z, 0-9, '-';
    a bare 'KRS' becomes 'RU-KRS' when that code exists."""
    c = re.sub(r'[^A-Z0-9-]', '', str(x).upper()).strip('-')[:12]
    if c and not c.startswith('RU-') and S is not None and ('RU-' + c) in S.names: c = 'RU-' + c
    return CODE_ALIAS.get(c, c)

# 10.12: Omalauncher widgets asked /v1/region/RU-CR and RU-SEV (96 404s on 09.12): codes some Russian systems use for
# Crimea and Sevastopol. Accepted as input only; answers carry this API's ISO 3166-2 codes UA-43 and UA-40. Neither alias
# is an ISO code of another region (RU-CE Chechnya, RU-SE North Ossetia are different strings).
CODE_ALIAS = {'RU-CR': 'UA-43', 'RU-SEV': 'UA-40', 'CR': 'UA-43', 'SEV': 'UA-40', 'RU-EVR': 'RU-YEV'}   # 26.12: RU-EVR from a Windows monitor

def parse_codes(q, parts):
    """26.12: codes or names -> this API's codes. A name is this API's region already, so ?codes=iso never swaps it.
    Text that is neither stays in the list as written: dropping it left no filter, i.e. every region's alerts."""
    out = []
    for x in parts:
        x = region_names.unmojibake(x); c = norm_code(x)
        if S is None or c not in S.names:
            n = region_names.lookup(x, S.names) if S is not None else None
            if n: out.append(n); continue
            nc = region_names.not_covered(x, S.names) if S is not None and ' ' in x.strip() and x.isascii() else None
            if nc and nc.get('region'): out.append(next(k for k, v in region_names._OUT.items() if v == nc['region'])); continue   # 'Kherson oblast' was cut to KHERSONOBLAS
            if re.search(r'[^\x00-\x7f]', x): c = re.sub(r'[^\w -]', '', x).strip()[:40]
            if c: out.append(c)
            continue
        out += from_iso(q, [c])
    return list(dict.fromkeys(out))

# 06.12: this API's RU-MOS is Moscow city and RU-MOW Moscow Oblast, the reverse of ISO 3166-2:RU (kept so clients don't break).
# Every region object now also carries its true ISO code, and ?codes=iso lets a client send true ISO codes.
ISO_SWAP = {'RU-MOS': 'RU-MOW', 'RU-MOW': 'RU-MOS'}
def iso_code(r): return ISO_SWAP.get(r, r)
def from_iso(q, codes): return [ISO_SWAP.get(c, c) for c in codes] if q.get('codes', [''])[0].lower() == 'iso' else codes

def suggest_codes(bad, k=3):
    """06.12: clients guessed RU-PET / RUS-PET for St Petersburg and got a bare 404. Suggest real codes:
    the code's letters as the start of a word in the English or Russian name, then close code spellings."""
    import difflib
    if S is None: return []
    out = []
    for b in bad[:5]:
        if region_names.not_covered(b, S.names): out.append({'sent': b, 'did_you_mean': []}); continue
        tail = b.split('-')[-1].lower()
        hits = [c for c, n in S.names.items() if tail and any(w.lower().startswith(tail) for w in re.split(r'[\s-]+', (n.get('en') or '') + ' ' + (n.get('ru') or '')))]
        hits += [c for c in difflib.get_close_matches(b, list(S.names), n=k, cutoff=0.6) if c not in hits]
        out.append({'sent': b, 'did_you_mean': [{'code': c, 'name_en': S.names[c].get('en'), 'name_ru': S.names[c].get('ru')} for c in hits[:k]]})
    return out

def outside(codes):
    """29.12: {'not_covered': [...]} for real regions this API has no data for, {} when there are none."""
    nc = [n for n in (region_names.not_covered(c, S.names) for c in codes[:20]) if n] if S is not None else []
    return {'not_covered': nc} if nc else {}

def say_outside(r):
    """Adds not_covered to an 'unknown region' error, whichever endpoint made it."""
    if isinstance(r, tuple) and r[0] in (400, 404) and isinstance(r[1], dict) and 'not_covered' not in r[1]:
        m = re.match(r'unknown region(?: code\(s\))?: (.+)', str(r[1].get('error')))
        if m: r[1].update(outside(m[1].split(',')))
    return r

def filt_regions(q):
    want = parse_codes(q, ','.join(q.get('region', [])).split(','))
    return want[:120]   # 04.12: there are ~90 regions; a longer list is junk, not a filter

def legacy(q):
    j = S.live
    want = filt_regions(q)
    out = dict(j)
    if q.get('series', [''])[0] == '0': out.pop('series', None); out.pop('missile_series', None)
    x = None if want else quiet_info(j)
    if x: out['quiet'] = x
    if want:
        known = set(S.names) | set(j.get('active', {})) | set(j.get('cleared', {}))
        for k in ('active', 'cleared', 'missile_recent', 'missile_relay', 'uav_relay', 'official_sources'):
            if isinstance(out.get(k), dict): out[k] = {r: v for r, v in out[k].items() if r in want}
        if isinstance(out.get('official_regions'), list): out['official_regions'] = [r for r in out['official_regions'] if r in want]
        unknown = [r for r in want if r not in known]
        if unknown: out['unknown_regions'] = unknown; out.update(outside(unknown))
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

def missile_ended(r, declared):
    """When the missile danger declared at `declared` was called off, else None. From the change log (48 h; missile_recent keeps 12 h): a full end
    counts only with an all-clear (its own time), a missile part that ended before the rest counts at the moment our map showed it
    (240 of 240 since 1 Dec ended within 256 min, the silence timeout is 6 h: tmp/mend.py). Dropped for silence, or records that disagree: say nothing."""
    for c in reversed(S.changes):
        if c.get('region') != r or c.get('type'): continue
        f, t = 'missile' in (c.get('from') or ''), 'missile' in (c.get('to') or '')
        if not f and not t: continue
        if t or (c.get('to') == 'clear' and c.get('ended') != 'all_clear'): return None
        e = c.get('cleared_at') or c['at']
        try: return e if parse_t(e) >= parse_t(declared) else None
        except (TypeError, ValueError): return None
    return None

def region_state(r, j):
    a = (j.get('active') or {}).get(r)
    st = {'region': r, 'state': Store.kind(a)}
    if a: st.update({k: a[k] for k in ('since', 'last', 'stale', 'source', 'source_url', 'by', 'mchs_note', 'neighbour_clear', 'aviation', 'air_raid', 'kinds_since', 'official_since') if k in a})
    if a:
        why = provisional(r, j)
        if why:
            st.update({'provisional': True, 'provisional_reason': why})
            log_provisional(r, a.get('since'), why)
    c = (j.get('cleared') or {}).get(r)
    if c: st['cleared_at'] = c
    cb = (j.get('cleared_by') or {}).get(r)
    if c and cb and not a: st['all_clear_from'] = cb
    m = (j.get('missile_recent') or {}).get(r)
    if m: st['missile_declared_at'] = m
    me = missile_ended(r, m) if m and 'missile' not in st['state'] else None   # 02.01: five of ten regions under alert carried only the declaration, as if it were still on
    if me: st['missile_ended_at'] = me
    mr = (j.get('missile_relay') or {}).get(r)   # 22.12: >= 2 relays declare missile danger now, the official channel has not
    if mr: st['missile_relay'] = mr
    ur = (j.get('uav_relay') or {}).get(r)   # 28.12: the same for UAV danger
    if ur: st['uav_relay'] = ur
    sm = alerts_guidance.surrounding_missile(r, j.get('active'))   # 02.01: Krasnodar Krai under missile danger, Adygea inside it not yet
    if sm: st['surrounding_missile'] = sm
    return st

def history_coverage(t0, t1, regions):
    """#1052 (12.12, a client's 'coverage check' asked history for 3 regions): how far a quiet stretch in /v1/history can
    be trusted. Global: our 5-minute snapshots in the range against expected, and gaps > 15 min (where no interval can be
    seen). Per region: whether an official channel decides it (since when) and the minutes its deciding official channel
    was dark (unparsed/unreachable) in our snapshots, so silence there may mean "source silent", not "no alert"."""
    with S.lock: rows = S.snaps; dark = S.snap_dark; o_since = S.o_since
    ts = [t for t, _ in rows]
    i0, i1 = bisect.bisect_left(ts, t0), bisect.bisect_right(ts, t1)
    st = ts[i0:i1]; span = (t1 - t0).total_seconds(); exp = max(1, int(span // 300))
    edges = [t0] + st + [t1]; gaps = []
    for a, b in zip(edges, edges[1:]):
        g = (b - a).total_seconds()
        if g > 900: gaps.append((g, a, b))
    out = {'snapshots': len(st), 'snapshots_expected': exp, 'snapshot_coverage': round(min(1.0, len(st) / exp), 3),
           'gaps_over_15min': len(gaps), 'gap_minutes': round(sum(g for g, _, _ in gaps) / 60),
           'longest_gaps': [{'from': iso(a), 'to': iso(b), 'minutes': round(g / 60)} for g, a, b in sorted(gaps, key=lambda x: -x[0])[:5]],
           'dark_tracked_since': iso(o_since) if o_since else None}
    sw = {}
    try:
        for line in open(os.path.join(LIVE, 'official_since.tsv')):
            x = line.rstrip('\n').split('\t')
            if len(x) >= 2 and x[0] != 'region':
                try: sw.setdefault(x[0], []).append(parse_t(x[1]))
                except ValueError: pass
    except OSError: pass
    per = {}
    for r in sorted(regions):
        d = sum(1 for t in st if r in dark.get(t, ()))
        first = min(sw[r]) if r in sw else None
        per[r] = {'decided_by_now': 'official' if first and first <= t1 else 'relay',
                  'official_since': iso(first) if first else None,
                  'official_dark_minutes': d * 5 if first else None}
    out['regions'] = per
    out['note'] = ('no interval can be seen inside a gap; official_dark_minutes = 5-minute snapshots in which the region\'s '
                   'deciding official channel was unparsed or unreachable (tracked since dark_tracked_since), so a quiet '
                   'stretch there is "source silent", not "no alert"; null = the region is relay-decided')
    return out

def hours(ints, r):
    return round(sum(c['minutes_in_range'] for c in ints.get(r, [])) / 60, 2)

def last_alert(ints):
    """26.12: recent is oldest first, and a widget in a public store took recent[0] for the last alert. One plain object
    instead: the newest alert of the last 28 days (end null while it is still on), null when there was none."""
    if not ints: return None
    x = max(ints, key=lambda d: d['start'])
    return {'start': x['start'], 'end': x.get('end'), 'kind': x['kind'], 'minutes': x.get('minutes_in_range'), 'ended': x.get('ended')}


def live_context(iv, rs, t):
    """#959: how the current alert, or the current quiet, compares with this region's own last 28 days. Descriptive only:
    intervals closer than 6 min (one snapshot step) are one episode; episodes touching a data gap (end_unknown) are left out;
    with fewer than 10 comparable episodes or gaps only the count is given."""
    P = lambda x: dt.datetime.fromisoformat(x.replace('Z', '+00:00'))
    eps = []
    for c in iv:
        a = P(c['start']); b = P(c['end']) if c.get('end') else None; bad = bool(c.get('end_unknown'))
        if eps and eps[-1][1] is not None and (a - eps[-1][1]).total_seconds() <= 360:
            eps[-1] = [eps[-1][0], b, eps[-1][2] or bad]
        else: eps.append([a, b, bad])
    on = rs.get('state') not in (None, 'clear')
    if on:
        if not eps or eps[-1][1] is not None: return None
        cur = (t - eps[-1][0]).total_seconds() / 60
        ref = [(b - a).total_seconds() / 60 for a, b, bad in eps[:-1] if b and not bad]
        what = 'alert_running_minutes'
    else:
        if not eps or eps[-1][1] is None or eps[-1][2]: return None
        cur = (t - eps[-1][1]).total_seconds() / 60
        ref = [(eps[i + 1][0] - eps[i][1]).total_seconds() / 60 for i in range(len(eps) - 1)
               if eps[i][1] and not eps[i][2] and not eps[i + 1][2]]
        what = 'quiet_minutes'
    out = {'now': 'alert' if on else 'quiet', what: round(cur), 'compared_with': 'alert lengths' if on else 'quiet gaps between alerts',
           'window_days': 28, 'n': len(ref)}
    if len(ref) >= 10:
        ref.sort(); m = len(ref)
        out.update(median_minutes=round(ref[m // 2] if m % 2 else (ref[m // 2 - 1] + ref[m // 2]) / 2),
                   p90_minutes=round(ref[min(m - 1, int(0.9 * m))]),
                   share_longer=round(sum(x > cur for x in ref) / m, 2))
    else: out['note'] = 'fewer than 10 comparable episodes in 28 days: no percentages'
    out['precision'] = '+-5 min (snapshot step); descriptive, not a forecast of when it ends'
    return out

def summary_api(q, meta):
    """29.12: last night (or a day, or 24 h) counted and said in one text; tools/alerts_summary.py. Alerts that were never true are left out."""
    with S.lock: first = S.snaps[0][0] if S.snaps else None
    code, o = alerts_summary.build({**q, '_codes': [c for c in filt_regions(q) if c in S.names]}, now(),
        lambda a, b, want: never_true_out(S.intervals(a, b, want, spans=True)),
        lambda r, ru: (S.names.get(r) or {}).get('ru' if ru else 'en') or r,
        lambda a, b: history_coverage(a, b, [])['gap_minutes'] > 0, first)
    return (code, {**o, 'docs': DOCS}) if code != 200 else {**meta, **o}

def lang_names(q):
    L = q.get('lang', [''])[0]
    return L if L in ('ru', 'en') else None

KIND_WORD = {'missile': ('ракетная опасность', 'missile danger'), 'uav': ('опасность БПЛА', 'UAV danger'),
             'aviation': ('авиационная опасность', 'aviation danger'), 'air_raid': ('воздушная тревога', 'air raid alert')}
def alert_text(st, L, warn=None):
    """27.12: one sentence about a region's state, to show, send or read aloud as is; only with lang=. Outside pages on this API
    showed a stale alert as a sure one (lab/downstream), so the doubts are in the sentence itself. It never says "safe"."""
    ru = L == 'ru'; name = (S.names.get(st['region']) or {}).get(L) or st['region']
    def at(x):
        t = parse_t(x)
        return (t + dt.timedelta(hours=3)).strftime('%H:%M МСК %d.%m') if ru else t.strftime('%H:%M UTC on %d %b')
    k = st['state']
    if warn:
        last = ({'clear': 'тревоги не было', 'uav': 'опасность БПЛА', 'missile': 'ракетная опасность'}.get(k, 'ракетная опасность и опасность БПЛА') if ru else
                {'clear': 'no alert', 'uav': 'UAV danger', 'missile': 'missile danger'}.get(k, 'missile and UAV danger'))
        w = at(warn['last_update']) if warn.get('last_update') else None
        return (f"{name}: есть ли тревога, сейчас неизвестно, данные не обновляются{' с ' + w if w else ''}. Последнее известное состояние: {last}." if ru else
                f"{name}: whether there is an alert is unknown now, the data stopped updating{' at ' + w if w else ''}. Last known state: {last}.")
    if k == 'clear':
        c = st.get('cleared_at'); cb = st.get('all_clear_from'); nb = (S.names.get(cb) or {}).get('ru' if ru else 'en') or cb
        return (f"{name}: тревога сейчас не объявлена." + (f" Последняя закончилась в {at(c)}." if c else '') + (f" Отбой объявил соседний регион ({nb}), отдельного отбоя здесь не было." if cb else '') if ru else
                f"{name}: no alert is declared now." + (f" The last one ended at {at(c)}." if c else '') + (f" The all-clear was given by the neighbouring region ({nb}); none was posted for this one." if cb else ''))
    # 31.12: each danger with its own start, and aviation danger by its own name (Oryol: 'UAV danger since 11:03', declared at 21:06)
    ks = alert_kinds.named({'uav': 'uav' in k, 'missile': 'missile' in k, 'since': st.get('since'), 'kinds_since': st.get('kinds_since')})
    word = lambda x: KIND_WORD[x][0 if ru else 1]; frm = ' с ' if ru else ' since '
    if alert_kinds.one_start({'uav': 'uav' in k, 'missile': 'missile' in k, 'since': st.get('since'), 'kinds_since': st.get('kinds_since')}):
        out = f"{name}: " + (' и ' if ru else ' and ').join(word(x) for x, _ in ks) + (frm + at(ks[0][1]) if ks[0][1] else '')
    else: out = f"{name}: " + ', '.join(word(x) + (frm + at(t) if t else '') for x, t in ks)
    out += '.'
    if st.get('provisional'): out += ' Сообщение предварительное: только пересказ в новостных каналах, возможна ошибка.' if ru else ' Provisional: seen only in news relays, it may be an error.'
    elif st.get('source') != 'official': out += ' По новостным каналам, не из официального источника.' if ru else ' From news relays, not from an official channel.'
    ro = alert_kinds.relay_only({**st, 'uav': 'uav' in k, 'missile': 'missile' in k})   # 02.01: the page declared one danger, the relays the other
    if ro:
        w = (' и ' if ru else ' and ').join(KIND_WORD[x][0 if ru else 1] for x in ro); w = w[:1].upper() + w[1:]
        out += f' {w}: по новостным каналам, официального объявления мы не видели.' if ru else f' {w}: from news relays, we have seen no official declaration.'
    for x, t in alert_kinds.official_late({**st, 'uav': 'uav' in k, 'missile': 'missile' in k}):   # 02.01: the start is the relays', the authorities spoke later
        out += f" Власти региона объявили её в {at(t)}, до этого о ней писали новостные каналы." if ru and len(ks) == 1 else \
               f" Власти региона объявили её ({word(x)}) в {at(t)}, до этого о ней писали новостные каналы." if ru else \
               f" The region's authorities declared {'it' if len(ks) == 1 else word(x)} at {at(t)}; before that only news relays had reported it."
    if st.get('stale'): out += ' Подтверждений давно нет, тревога могла уже закончиться.' if ru else ' Not confirmed for hours, it may already be over.'
    return out

def change_text(c, L):
    """01.01: one sentence about a change record, to send as is; only with lang=. What we do not know stays in it: a danger that left the map
    without an all-clear is not called an all-clear, a relay report is not called official, and it never says "safe"."""
    ru = L == 'ru'; name = (S.names.get(c['region']) or {}).get(L) or c['region']
    def at(x):
        t = parse_t(x)
        return (t + dt.timedelta(hours=3)).strftime('%H:%M МСК %d.%m') if ru else t.strftime('%H:%M UTC on %d %b')
    word = lambda k: KIND_WORD[k][0 if ru else 1]; join = lambda ks: (' и ' if ru else ' and ').join(word(k) for k in ks)
    cap = lambda x: x[:1].upper() + x[1:]; ty = c.get('type'); rel = c.get('source') != 'official'
    if ty == 'retraction':
        ks = [k for k in alert_kinds.ORDER if k in (c.get('kinds') or [])]
        what = (f' ({join(ks)})' if ks else '')
        return (f"{name}: поправка. Тревога{what}, которую мы показывали с {at(c['window_from'])} до {at(c['window_to'])}, была нашей ошибкой." if ru else
                f"{name}: correction. The alert{what} we showed from {at(c['window_from'])} to {at(c['window_to'])} was our mistake.")
    if ty == 'provisional_cleared':
        return f"{name}: официальный канал подтвердил тревогу, о которой раньше писали только новостные каналы." if ru else f"{name}: the official channel has confirmed the alert that only news relays had reported."
    def kinds(key, state):   # records made before 1 January 2027 carry no names
        if c.get(key) is not None: return c[key]
        return [k for k in ('missile', 'uav') if k in (state or '')]
    old, new = kinds('kinds_from', c.get('from')), kinds('kinds_to', c.get('to'))
    if c.get('retracted'): tail = ' Позже отозвано: это была наша ошибка.' if ru else ' Withdrawn later: it was our mistake.'
    else: tail = ''
    if c.get('to') == 'clear':
        if c.get('ended') == 'all_clear':
            cb = c.get('all_clear_from'); nb = (S.names.get(cb) or {}).get(L) or cb; t = at(c.get('cleared_at') or c['at'])
            by = (f' Отбой объявил соседний регион ({nb}), отдельного отбоя здесь не было.' if ru else f' It was given by the neighbouring region ({nb}); none was posted for this one.') if cb else \
                 (' По новостным каналам, не из официального источника.' if ru else ' From news relays, not from an official channel.') if rel else ''
            return (f"{name}: отбой в {t} ({join(old)})." if ru else f"{name}: all-clear at {t} ({join(old)}).") + by + tail
        return (f"{name}: {join(old)} больше не на карте с {at(c['at'])}, но отбоя мы не видели. Подтверждений давно не было." if ru else
                f"{name}: {join(old)} left the map at {at(c['at'])}, but we saw no all-clear. It had not been confirmed for a long time.") + tail
    add = [k for k in new if k not in old]; gone = [k for k in old if k not in new]; stay = [k for k in new if k in old]
    t = at((c.get('declared_at') or c.get('posted_at') or c.get('since') or c['at']) if c.get('from') == 'clear' else (c.get('posted_at') if ty == 'kind_added' else None) or c['at']); out = []
    if add: out.append(f"объявлена {join(add)} в {t}" if ru else f"{join(add)} declared at {t}")
    if gone: out.append(f"{join(gone)} больше не объявлена" + ('' if add else f" с {t}") if ru else f"{join(gone)} no longer declared" + ('' if add else f" since {t}"))
    if stay: out.append(f"{join(stay)} {'продолжаются' if len(stay) > 1 else 'продолжается'}" if ru else f"{join(stay)} {'continue' if len(stay) > 1 else 'continues'}")
    if not out: return f"{name}: тревога продолжается." if ru else f"{name}: the alert goes on."
    txt = f"{name}: " + ', '.join(out) + '.'
    if c.get('provisional'): txt += ' Сообщение предварительное: только пересказ в новостных каналах, возможна ошибка.' if ru else ' Provisional: seen only in news relays, it may be an error.'
    elif rel: txt += ' По новостным каналам, не из официального источника.' if ru else ' From news relays, not from an official channel.'
    elif c.get('declared_by_region') is not None:   # 02.01: the region's page declared one danger, the relays the other
        theirs = [k for k in add if k not in c['declared_by_region']]
        if theirs: txt += (f" {cap(join(theirs))}: по новостным каналам, официального объявления мы не видели." if ru else f" {cap(join(theirs))}: from news relays, we have seen no official declaration.")
    return txt + tail

def worded(c, L):
    return {**c, 'name': (S.names.get(c['region']) or {}).get(L), 'text': change_text(c, L)} if L else c

def quiet_info(j=None):
    """31.12: an empty map looked the same whether nothing was declared or something had broken. While no region is under alert: since when,
    and whose alert ended last. Two records must agree: the change log gives the moment, the 5-minute snapshots must show no alert after it.
    None = an alert is on, the data is old, or the records disagree: say nothing rather than guess. A hole in the snapshots or an alert the
    map missed (known_missed.tsv) moves the start later, never earlier."""
    j = S.live if j is None else j
    if not j.get('updated') or j.get('active') or data_warning(): return None
    ends = [c for c in list(getattr(S, 'carry', [])) + list(S.changes) if c.get('region') and not c.get('type') and c.get('to') == 'clear']
    with S.lock: rows = S.snaps
    if not ends or not rows: return None
    c = max(ends, key=order_key); since = parse_t(c['at']); last, how, hole = c['region'], c.get('ended'), False
    nxt = parse_t(j['updated'])
    for t, a in reversed(rows):
        if t < since: break
        if a: return None
        if (nxt - t).total_seconds() > SNAP_GAP: since, last, how, hole = nxt, None, None, True; break
        nxt = t
    else:
        if nxt > since: since, last, how, hole = nxt, None, None, True   # the snapshots do not reach back to the last end
    if not hole and (nxt - since).total_seconds() > SNAP_GAP: since, last, how, hole = nxt, None, None, True
    for lo, hi, r, k, _ in getattr(S, 'known_missed', []):
        if hi > since: since, last, how = hi, r, None
    if since > parse_t(j['updated']): return None
    out = {'since': iso(since), 'at_least': hole}
    if last: out['last_alert'] = {'region': last, 'name_en': (S.names.get(last) or {}).get('en'), 'name_ru': (S.names.get(last) or {}).get('ru'), 'ended': how or 'unknown'}
    return out

def quiet_text(x, L):
    ru = L == 'ru'; t = parse_t(x['since']); at = (t + dt.timedelta(hours=3)).strftime('%H:%M МСК %d.%m.%Y') if ru else t.strftime('%H:%M UTC on %d %b %Y')
    out = (f' Так {"по меньшей мере " if x["at_least"] else ""}с {at}.' if ru else f' It has been so {"at least " if x["at_least"] else ""}since {at}.')
    n = (x.get('last_alert') or {}).get('name_' + L)
    return out + ((f' Последний регион, где была тревога: {n}.' if ru else f' The last region under alert was {n}.') if n else '')

def page_line(q):
    """28.12 (#1306): the state as one HTML-escaped sentence that the web server puts into the alert pages as they are served, for readers
    that run no scripts: ChatGPT and other fetchers saw only 'Loading...'. With region= one region, without it the whole list. The time of
    the data is always in it, and old data says 'unknown', never 'no alert'. Not a public endpoint: only the web server calls it."""
    if q.get('what', [''])[0] in ('airports', 'bridge'): return transport_api.line(q['what'][0], 'ru' if q.get('lang', [''])[0] == 'ru' else 'en')
    L = 'ru' if q.get('lang', [''])[0] == 'ru' else 'en'; ru = L == 'ru'; j = S.live; warn = data_warning(); upd = j.get('updated')
    if not upd: return None
    t = parse_t(upd); as_of = (t + dt.timedelta(hours=3)).strftime('%H:%M МСК %d.%m.%Y') if ru else t.strftime('%H:%M UTC on %d %b %Y')
    r = q.get('region', [''])[0]
    if r:
        if r not in S.names: return None
        out = alert_text(region_state(r, j), L, warn)
    elif warn: out = 'Где сейчас объявлена тревога, неизвестно: данные не обновляются.' if ru else 'Where alerts are declared is unknown now: the data stopped updating.'
    else:
        act = j.get('active') or {}
        SHORT = {'missile': ('ракеты', 'missile'), 'uav': ('БПЛА', 'UAV'), 'aviation': ('авиационная опасность', 'aviation danger'), 'air_raid': ('воздушная тревога', 'air raid alert')}
        rows = sorted(((S.names.get(c) or {}).get(L) or c) + ' (' + (' и ' if ru else ' and ').join(SHORT[x][0 if ru else 1] for x in alert_kinds.names(act[c])) + ((', давно без подтверждения' if ru else ', not confirmed for hours') if act[c].get('stale') else '') + ')' for c in act)
        out = (('Сейчас тревога объявлена в регионах: ' if ru else 'Alerts are declared now in: ') + ', '.join(rows) + '.') if rows else ('Сейчас ни в одном регионе тревога не объявлена.' if ru else 'No region has a declared alert now.')
        x = None if rows else quiet_info(j)
        if x: out += quiet_text(x, L)
    return html.escape(out + (f' Данные на {as_of}.' if ru else f' Data as of {as_of}.'))

NET_F = os.path.join(LIVE, 'internet.json'); NET_EV_F = os.path.join(LIVE, 'internet_events.jsonl')
NET_NOTE = ('Mobile-internet restrictions as announced by official regional channels (governor, regional MChS), region level only. '
            'restricted = an official post says restrictions are in force; possible = an official post warns of possible disruptions. '
            'Officials rarely announce the end, so a state ends by the collector\'s rule (ended_by=rule_end), '
            'after 12 h without a new post (expired) or on an official lift post (official_lift). No cause is given or implied. clear means no current official announcement, '
            'not that mobile internet works: many regions restrict without announcing. Not a measurement of connectivity. '
            'source_status: ok = at least one of the region\'s official sources was read successfully (page fetched, posts parsed) '
            'in the last 30 min; stale/never = none was, so clear there means unknown, not quiet. ok is collector health, not a '
            'fresh confirmation by the authority. source_newest_post_at = the newest post seen on any of the region\'s sources '
            'in those reads: the age of the data. Quiet channels post rarely, so an old value is normal; it should never be '
            'older than a post you saw elsewhere. A Telegram channel with no post for 7 days is dormant (dormant_sources counts them): '
            'its reads no longer make the region ok. governor_binding (only when not verified): the region\'s governor channel '
            'is not bound to the current head (head changed after the channel was last checked, or the entry does not name '
            'the current head); its posts are recorded but never set or end a state until the channel is re-checked.')

NET_NOTE_RU = ('Ограничения мобильного интернета, о которых объявили официальные каналы региона (губернатор, ГУ МЧС), только на уровне региона. '
               'restricted — в официальном посте сказано, что ограничения действуют; possible — официальный пост предупреждает о возможных перебоях. '
               'Об окончании власти сообщают редко, поэтому состояние заканчивается по правилу сборщика (ended_by=rule_end), '
               'через 12 часов без нового поста (expired) или по официальному посту о снятии (official_lift). Причина не указывается и не подразумевается. '
               'clear значит, что официального объявления сейчас нет, а не что мобильный интернет работает: многие регионы ограничивают его без объявления. '
               'Это не измерение связи. source_status: ok — хотя бы один официальный источник региона успешно прочитан за последние 30 минут; '
               'stale или never — ни один, тогда clear значит «неизвестно». source_newest_post_at — самый новый пост в этих источниках. '
               'Telegram-канал без постов 7 дней считается спящим (dormant_sources). governor_binding (только если не проверено): канал губернатора '
               'не привязан к действующему главе региона, его посты записываются, но состояние не меняют.')

def net_last(r):
    """25.12: the latest announced interval of a region since the record began (None = never announced in that time)."""
    ivs = net_intervals(dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc), now(), {r}).get(r) or []
    return {k: ivs[-1].get(k) for k in ('state', 'start', 'end', 'ended_by', 'source_url')} if ivs else None

def net_text(st, last, L):
    """25.12 (phone-lookup shows this answer to people, and 'clear' reads as 'the internet works'): one sentence to show as is.
    It never says that the internet works, and never names a cause."""
    ru = L == 'ru'
    def at(x):
        t = parse_t(x)
        return (t + dt.timedelta(hours=3)).strftime('%d.%m %H:%M МСК') if ru else t.strftime('%d %b %H:%M UTC')
    s = st['state']
    if s == 'not_watched': return 'За этим регионом мы не следим: есть ли ограничения, неизвестно.' if ru else 'This region is not watched: whether there are restrictions is unknown.'
    if s in ('restricted', 'possible'):
        a = ({'restricted': 'Власти региона объявили об ограничении мобильного интернета', 'possible': 'Власти региона предупредили о возможных перебоях мобильного интернета'} if ru else
             {'restricted': 'Regional authorities announced mobile-internet restrictions', 'possible': 'Regional authorities warned of possible mobile-internet disruptions'})[s]
        out = a + (f" ({at(st['since'])})." if st.get('since') else '.')
        if st.get('source_status') != 'ok': out += ' Официальные каналы сейчас не читаются, данные могли устареть.' if ru else ' The official channels cannot be read now, so this may be out of date.'
        return out
    if st.get('source_status') != 'ok': return 'Официальные каналы региона сейчас не читаются: есть ли объявление, неизвестно.' if ru else 'The official channels of this region cannot be read now: whether there is an announcement is unknown.'
    if last:
        return (f"Сейчас объявлений об ограничении мобильного интернета нет. Последнее было {at(last['start'])}. Связь может быть ограничена и без объявления." if ru else
                f"No mobile-internet restriction is announced now. The last announcement was {at(last['start'])}. Service can be limited without an announcement.")
    return ('Сейчас объявлений об ограничении мобильного интернета нет, и с 3 декабря 2026 года мы не записали здесь ни одного. Связь может быть ограничена и без объявления.' if ru else
            'No mobile-internet restriction is announced now, and we have recorded none here since 3 December 2026. Service can be limited without an announcement.')

def load_net():
    try: m = os.path.getmtime(NET_F)
    except OSError: return
    if m == getattr(S, 'net_m', None): return
    try: j = json.load(open(NET_F))
    except (OSError, ValueError): return
    ev = []
    try:
        for line in open(NET_EV_F):
            try: ev.append(json.loads(line))
            except ValueError: pass
    except OSError: pass
    S.net, S.net_ev, S.net_m = j, ev, m

NET_STALE_S = 30 * 60   # the promise in NET_NOTE
def net_state(r):
    j = getattr(S, 'net', None) or {}
    if r not in (j.get('regions_watched') or []): return {'state': 'not_watched'}
    cur = (j.get('regions') or {}).get(r)
    # 05.12 (nadir-codex #134904): source health beside the state, so 'clear' from a dead source is not read as quiet
    sh = (j.get('source_health') or {}).get(r) or {}
    ok_at = sh.get('last_ok')   # 26.12 (#1257): the status is written by the collector, so a dead collector stayed 'ok' for ever
    if sh.get('status') == 'ok' and (not ok_at or (now() - parse_t(ok_at)).total_seconds() > NET_STALE_S): sh = {**sh, 'status': 'stale'}
    src = {'source_status': sh.get('status', 'unknown'), 'source_ok_at': sh.get('last_ok'),
           'source_newest_post_at': sh.get('newest_post_at')}
    if sh.get('dormant_sources'): src['dormant_sources'] = sh['dormant_sources']
    if sh.get('governor_binding'): src['governor_binding'] = sh['governor_binding']   # 05.12 nadir-codex #135054
    if not cur or cur.get('state') == 'clear':
        out = {'state': 'clear', **src}
        if cur and cur.get('ended_by'): out.update({'last_ended': cur.get('since'), 'ended_by': pub_end(cur['ended_by'])})
        return out
    return {**{k: cur[k] for k in ('state', 'since', 'last', 'source', 'source_url') if k in cur}, **src}

def pub_end(x):
    # 14.12: no cause of a restriction is published; the internal alert-linked rule shows only as rule_end
    return 'rule_end' if x == 'alert_cleared' else x

def net_intervals(t0, t1, want=None):
    """set/end events -> intervals per region overlapping [t0, t1]; an interval still on has end null."""
    out, open_ = {}, {}
    for e in getattr(S, 'net_ev', []):
        r = e.get('region')
        if want and r not in want: continue
        if e.get('type') == 'set':
            if r in open_ and open_[r]['state'] == e.get('state'): continue
            if r in open_: open_[r]['end'] = e['at']; open_[r]['ended_by'] = 'superseded'; out.setdefault(r, []).append(open_.pop(r))
            open_[r] = {'start': e['at'], 'end': None, 'state': e.get('state'), 'source_url': e.get('source_url')}
        elif e.get('type') == 'end' and r in open_:
            iv = open_.pop(r); iv['end'] = e['at']; iv['ended_by'] = pub_end(e.get('ended_by')); out.setdefault(r, []).append(iv)
    for r, iv in open_.items(): out.setdefault(r, []).append(iv)
    a, b = iso(t0), iso(t1)
    res = {}
    for r, ivs in out.items():
        keep = [iv for iv in ivs if iv['start'] < b and (iv['end'] is None or iv['end'] > a)]
        for iv in keep:
            s0 = max(parse_t(iv['start']), t0); s1 = min(parse_t(iv['end']) if iv['end'] else t1, t1)
            iv['minutes_in_range'] = max(0, round((s1 - s0).total_seconds() / 60))
        if keep: res[r] = keep
    return res

WL_F = os.environ.get('ALERTS_WHITELIST_FILE', './data/internet_whitelist.json')

def wl_api(q, meta):
    """#925: /v1/internet/whitelist, the Mintsifry 'white list' by published stage (hand-built from digital.gov.ru pages).
    date=YYYY-MM-DD: only stages and statements published by that day; find=text: which stage named it (substring,
    case-insensitive). A name that is not found is not 'not on the list': ~400 additions after 23 Apr 2026 have no
    official public list (field gap)."""
    try: j = json.load(open(WL_F))
    except (OSError, ValueError): return 503, {'error': 'white list data not available'}
    ru = q.get('lang', [''])[0] == 'ru'
    upto = q.get('date', [''])[0][:10]
    if upto and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', upto): return 400, {'error': 'bad date, want YYYY-MM-DD'}
    st = [s for s in j['stages'] if not upto or s['date'] <= upto]
    sm = [x for x in j['statements'] if not upto or x['date'] <= upto]
    out = {**meta, 'about': j['about'], 'checked': j['checked'], 'as_of': upto or None, 'stages_count': len(st),
           'names_listed': sum(len(s['added']) for s in st),
           'total_said': (sorted([{'value': x['total_said'], 'date': x['date'], 'by': x.get('source', 'Mintsifry')}
                                  for x in st + sm if x.get('total_said')], key=lambda x: x['date']) or [None])[-1],
           'gap': j['gap']['ru' if ru else 'en'],
           'statements': [{'date': x['date'], 'url': x['url'], 'source': x['source'], 'text': x['ru' if ru else 'en']} for x in sm],
           'operator_pages': j['operator_pages'],
           'note': ('Names are as the ministry printed them (Russian). A stage date is the publication date of the ministry '
                    'page; operators may apply it later. Being on the list does not mean a service works in a given '
                    'restriction: on 9 May 2026 in Moscow the white list itself was switched off.')}
    f = q.get('find', [''])[0].strip().lower()[:80]
    if f:
        hits = [{'name': n, 'stage': s['n'], 'date': s['date'], 'url': s['url']} for s in st for n in s['added'] if f in n.lower()]
        out['find'] = f; out['found'] = hits
        if not hits: out['found_note'] = ('not named in any published stage up to this date; that does not mean it is off '
                                          'the list (see gap)')
    else:
        out['stages'] = st
    return out

PLAN_F = os.environ.get('ALERTS_PLANNED_FILE', './data/internet_planned.json')

def net_planned(day=None):
    """25.12: advance official statements still ahead or running on `day` (UTC date), {region: item}. Hand-checked file."""
    try: j = json.load(open(PLAN_F))
    except (OSError, ValueError): return None, {}
    day = day or iso(now())[:10]
    return j, {x['region']: x for x in j['items'] if x['to'] >= day}

def planned_item(x, L):
    ru = L == 'ru'
    return {'says': x['says'], 'from': x['from'], 'to': x['to'], 'dates_exact': x['dates_exact'], 'said_at': x['said_at'],
            'by': x['by']['ru' if ru else 'en'], 'source_url': x['source_url'], 'primary': x['primary'], 'text': x['text']['ru' if ru else 'en']}

def planned_api(q, meta):
    j, items = net_planned()
    if j is None: return 503, {'error': 'planned data not available'}
    L = lang_names(q); ru = L == 'ru'; want = set(filt_regions(q)); bad = [r for r in want if r not in S.names]
    if bad: return 400, {'error': 'unknown region: ' + ','.join(bad), 'regions': '/api/v1/regions'}
    rows = []
    for r in sorted(want or items):
        x = items.get(r)
        row = {'region': r, 'iso_3166_2': iso_code(r), 'name_en': S.names.get(r, {}).get('en'), 'name_ru': S.names.get(r, {}).get('ru')}
        row.update(planned_item(x, L) if x else {'says': 'not_found', 'text': (
            'Мы не нашли официального заявления этого региона заранее. Это не значит, что ограничений не будет.' if ru else
            'We found no advance official statement for this region. That does not mean there will be no restrictions.')})
        rows.append(row)
    return {**meta, 'about': j['about']['ru' if ru else 'en'], 'checked': j['checked'], 'count': len(items), 'regions': rows,
            'note': ('possible: орган власти предупредил о возможных ограничениях; none_known: орган власти сказал, что сведений об ограничениях нет; none_planned: орган власти сказал, что новых ограничений не планирует; '
                     'not_found: заявления мы не нашли. dates_exact=false: точных дат власти не назвали, from и to обозначают праздники целиком. '
                     'Что объявлено сейчас: /api/v1/internet.' if ru else
                     'possible: an office warned that restrictions may happen; none_known: an office said it knows of none; none_planned: an office said it plans no new ones; not_found: we found no '
                     'statement. dates_exact=false: officials gave no exact dates, from and to cover the holidays as a whole. '
                     'What is announced right now: /api/v1/internet.')}

def corrections():
    """29.12: every period of the published history changed afterwards, from the same two files /v1/history reads. Until now they were
    named only in the prose of api_notice, which had grown to half of every /v1/active answer.
    corrected_on = the last date named in the reason; a reason with a time alone ("fixed 07:54Z") was corrected the day it ended."""
    def day(why, end):
        d = re.findall(r'(?:fixed|found|until) (20\d\d-\d\d-\d\d)', why)
        return max(d) if d else end[:10]
    out = [{'region': r, 'change': 'removed', 'kinds': w['kinds'] or ['uav', 'missile'], 'from': w['from_utc'], 'to': w['to_utc'],
            'corrected_on': day(w['reason'], w['to_utc']), 'reason': w['reason']}
           for w in getattr(S, 'known_bad', []) for r in w['regions']]
    out += [{'region': r, 'change': 'added', 'kinds': [k], 'from': iso(a), 'to': iso(b), 'corrected_on': day(why, iso(b)), 'reason': why}
            for a, b, r, k, why in getattr(S, 'known_missed', [])]
    return sorted(out, key=lambda c: (c['corrected_on'], c['from'], c['region']), reverse=True)

def corrections_api(q, meta):
    want = set(filt_regions(q)); since = (q.get('since') or [''])[0]
    if since:
        try: since = parse_t(since).date().isoformat()
        except ValueError: return 400, {'error': 'since must be a date or an ISO time, e.g. since=2026-12-28', 'docs': DOCS}
    rows = [c for c in corrections() if (not want or c['region'] in want) and c['corrected_on'] >= since]
    days = {}
    for c in rows:
        d, end = parse_t(c['from']).date(), parse_t(c['to']).date()
        while d <= end: days.setdefault(c['region'], set()).add(d.isoformat()); d += dt.timedelta(days=1)
    return {**meta, 'since': since or None, 'count': len(rows), 'refetch_days': {r: sorted(v) for r, v in sorted(days.items())}, 'corrections': rows,
            'note': 'Alert history only. removed: we showed an alert that was not there (/v1/history marks it retracted); added: an alert was in '
                    'force and the live map lacked it (/v1/history now has it). refetch_days: UTC days to fetch again from /v1/history if you '
                    'store it. since compares with corrected_on, inclusive: pass the day of your last check. Shifted start times and other '
                    'fixes are in /v1/changelog.'}

def net_api(path, q, meta):
    j = getattr(S, 'net', None) or {}
    if not j: return 503, {'error': 'internet collector has not written yet'}
    L = lang_names(q); want = set(filt_regions(q))
    watched = j.get('regions_watched') or []
    bad = [r for r in want if r not in S.names]
    if bad: return 400, {'error': 'unknown region: ' + ','.join(bad), 'regions': '/api/v1/regions'}
    base = {**meta, 'internet_updated': j.get('updated'), 'regions_watched': len(watched), 'note': NET_NOTE_RU if L == 'ru' else NET_NOTE}
    if path == '/api/v1/internet':
        rows = []; hist = None; plan = net_planned()[1]
        if 'days' in q:   # 25.12: state and history in one request (phone-lookup made two per lookup)
            try: d = min(30.0, max(0.1, float(q['days'][0])))
            except ValueError: return 400, {'error': 'bad days'}
            t = now(); hist = net_intervals(t - dt.timedelta(days=d), t, want or None); base.update({'from': iso(t - dt.timedelta(days=d)), 'to': iso(t)})
        for r in sorted(want or watched):
            st = net_state(r)
            if not want and st['state'] in ('clear', 'not_watched'): continue
            item = {'region': r, 'iso_3166_2': iso_code(r), 'name_en': S.names.get(r, {}).get('en'), 'name_ru': S.names.get(r, {}).get('ru'), **st}
            if L: item['name'] = S.names.get(r, {}).get(L)
            last = net_last(r) if st['state'] != 'not_watched' else None
            item['last_announcement'] = last; item['text'] = net_text(st, last, L)
            if hist is not None: item['history'] = hist.get(r, [])
            if r in plan: item['planned'] = planned_item(plan[r], L)
            rows.append(item)
        return {**base, 'count': len([x for x in rows if x['state'] in ('restricted', 'possible')]), 'regions': rows,
                'watched': watched if q.get('watched', [''])[0] == '1' else '/api/v1/internet?watched=1'}
    t = now()
    try: d = min(30.0, max(0.1, float(q.get('days', ['7'])[0])))
    except ValueError: return 400, {'error': 'bad days'}
    t0 = t - dt.timedelta(days=d)
    ints = net_intervals(t0, t, want or None)
    if path == '/api/v1/internet/history':
        return {**base, 'from': iso(t0), 'to': iso(t), 'regions': {r: ints.get(r, []) for r in sorted(want or ints)},
                'history_from': (S.net_ev[0]['at'] if getattr(S, 'net_ev', None) else None)}
    rows = [{'region': r, 'iso_3166_2': iso_code(r), 'name_en': S.names.get(r, {}).get('en'), 'name_ru': S.names.get(r, {}).get('ru'),
             'announcements': len(v), 'hours_restricted': round(sum(x['minutes_in_range'] for x in v if x['state'] == 'restricted') / 60, 2),
             'hours_possible': round(sum(x['minutes_in_range'] for x in v if x['state'] == 'possible') / 60, 2)} for r, v in ints.items()]
    rows.sort(key=lambda x: -(x['hours_restricted'] + x['hours_possible']))
    return {**base, 'from': iso(t0), 'to': iso(t), 'regions': rows,
            'history_from': (S.net_ev[0]['at'] if getattr(S, 'net_ev', None) else None),
            'caveat': 'hours follow the end rule in note (alert end, 12 h expiry), so they are announced hours, not measured outage hours'}

CONN_F = os.path.join(LIVE, 'connectivity.json'); CONN_SER_F = os.path.join(LIVE, 'connectivity_series.json')
CONN_EV_F = os.path.join(LIVE, 'connectivity_events.jsonl')
CONN_NOTE = ('Measured, not announced: IODA (Georgia Tech) counts per region the /24 address blocks that answer its active probes '
             '(active_probing) and the blocks reachable in global routing (bgp), every 10 minutes. ratio = value now / median at the same time '
             'of day over the previous 7 days. degraded: both of the last two points (20 min) below 0.85 of normal, or routing below 0.85; '
             'outage: below 0.6. Mostly fixed-line networks: mobile operators sit behind carrier NAT and rarely answer probes, so a '
             'mobile-only shutdown can show as normal here (see /api/v1/internet for announced mobile restrictions). Checked 20 Nov-4 Dec 2026: '
             '20 officially announced mobile restrictions or slowdowns (Penza, Sverdlovsk, North Ossetia, Kabardino-Balkaria, Dagestan) '
             'moved active probing by at most 1.3% against the same evening and routing not at all, so normal here does not mean '
             'mobile internet works. IODA also publishes its own region alerts; checked 1-6 Dec 2026 they were 6 routing dips of 1-8% '
             '(its line is 0.99 of normal), none deep enough for degraded here, and no probing alerts, so they are not mirrored. IODA points arrive '
             '10-30 min late. Region level, aggregate counts only. Data: IODA, Georgia Tech Internet Intelligence Lab, https://ioda.inetintel.cc.gatech.edu/')

def load_conn():
    try: m = os.path.getmtime(CONN_F)
    except OSError: return
    if m == getattr(S, 'conn_m', None): return
    try: j = json.load(open(CONN_F)); ser = conn_stats.load_series(CONN_SER_F)
    except (OSError, ValueError): return
    ev = []
    try:
        for line in open(CONN_EV_F):
            try: ev.append(json.loads(line))
            except ValueError: pass
    except OSError: pass
    S.conn, S.conn_ser, S.conn_ev, S.conn_m = j, ser, ev, m
    # 22.12 #1202: replay now, off the poller thread, so neither the first /connectivity/stats caller nor alert pickup waits
    threading.Thread(target=conn_stats.cached_replay, args=(ser, m), daemon=True).start()

def conn_state(r):
    j = getattr(S, 'conn', None) or {}
    row = (j.get('regions') or {}).get(r)
    if not row: return {'status': 'not_measured'}
    ap, bg = row.get('active_probing') or {}, row.get('bgp') or {}
    m = ap.get('at') or bg.get('at')   # 25.12: 17-25 Dec the collector's requests failed and week-old values were served as 'normal'
    if m and row['status'] != 'no_data' and (now() - parse_t(max(ap.get('at') or '', bg.get('at') or ''))).total_seconds() > 5400:
        return {'status': 'no_data', 'since': None, 'basis': None, 'ratio': None, 'blocks_up': None, 'blocks_normal': None, 'bgp_ratio': None,
                'measured_at': m, 'reason': 'stale'}
    return {'status': row['status'], 'since': row.get('since'), 'basis': row.get('basis'),
            'ratio': ap.get('ratio'), 'blocks_up': ap.get('value'), 'blocks_normal': ap.get('baseline'),
            'bgp_ratio': bg.get('ratio'), 'measured_at': ap.get('at') or bg.get('at')}

def conn_api(path, q, meta):
    j = getattr(S, 'conn', None) or {}
    if not j: return 503, {'error': 'connectivity collector has not written yet'}
    L = lang_names(q); want = filt_regions(q)
    bad = [r for r in want if r not in S.names]
    if bad: return 400, {'error': 'unknown region: ' + ','.join(bad), 'regions': '/api/v1/regions'}
    regs = j.get('regions') or {}
    base = {**meta, 'connectivity_updated': j.get('updated'), 'source': j.get('source'), 'source_url': j.get('source_url'),
            'regions_measured': len(regs), 'note': CONN_NOTE}
    ref = ioda_gate.state()
    if ref:   # 27.12: say why everything is no_data
        t0 = dt.datetime.fromtimestamp(ref['since'], UTC).strftime('%Y-%m-%dT%H:%M:%SZ')
        base['source_problem'] = {'since': t0, 'text': f'IODA has refused our requests (HTTP {ref["code"]}) since {t0}, so there are no new '
            'measurements: no_data means unknown, not that the internet works or is down. We have asked IODA about access. '
            'Announced mobile restrictions in /api/v1/internet are not affected.'}
    if path == '/api/v1/connectivity':
        rows = []
        for r in sorted(want or regs):
            st = conn_state(r)
            if not want and st['status'] == 'normal' and q.get('all', [''])[0] != '1': continue
            item = {'region': r, 'iso_3166_2': iso_code(r), 'name_en': S.names.get(r, {}).get('en'), 'name_ru': S.names.get(r, {}).get('ru'), **st}
            if L: item['name'] = S.names.get(r, {}).get(L)
            rows.append(item)
        sts = [conn_state(r)['status'] for r in regs]
        cnt = {k: sts.count(k) for k in ('normal', 'degraded', 'outage', 'no_data')}
        return {**base, 'counts': cnt, 'count': cnt['degraded'] + cnt['outage'], 'regions': rows,
                'all': '/api/v1/connectivity?all=1'}
    if path == '/api/v1/connectivity/stats':
        try: d = min(15.0, max(0.1, float(q.get('days', ['7'])[0])))
        except ValueError: return 400, {'error': 'bad days'}
        t1 = now().timestamp(); t0 = t1 - d * 86400
        key = getattr(S, 'conn_m', None)   # read before the series: a reload in between then only costs one extra replay
        rep = conn_stats.cached_replay(getattr(S, 'conn_ser', {}) or {}, key)
        st = conn_stats.stats(rep, t0, t1)
        ts = lambda t: iso(dt.datetime.fromtimestamp(t, dt.timezone.utc)) if t else None
        rows = []
        for r, v in st.items():
            if want and r not in want: continue
            if not want and q.get('all', [''])[0] != '1' and not v['episodes']: continue
            item = {'region': r, 'iso_3166_2': iso_code(r), 'name_en': S.names.get(r, {}).get('en'), 'name_ru': S.names.get(r, {}).get('ru'), **v,
                    'worst_at': ts(v['worst_at']), 'first_bad_at': ts(v['first_bad_at'])}
            if L: item['name'] = S.names.get(r, {}).get(L)
            rows.append(item)
        rows.sort(key=lambda x: (-(x['hours_degraded'] + x['hours_outage']), x['region']))
        return {**base, 'from': ts(t0), 'to': ts(t1), 'days': d, 'count': len(rows), 'regions': rows,
                'regions_with_episodes': sum(1 for v in st.values() if v['episodes']),
                'method': 'Replayed on the stored 10-minute series with the same rule as the live status: both of two consecutive '
                          'points below 0.85 (degraded) or 0.6 (outage) of the same-time median of the previous 7 days. Each point stands '
                          'for 10 minutes. IODA fills late points, so a replay can differ slightly from what /api/v1/connectivity showed '
                          'live; live changes are in /api/v1/connectivity/history. hours_no_data is missing data (IODA gaps, under 3 days '
                          'of baseline), not normal and not outage. Fixed-line view: mobile-only restrictions usually do not show here.',
                'all': '/api/v1/connectivity/stats?all=1',
                'caveat': 'IODA has no data for 26 Nov 11:50 - 30 Nov 04:10 UTC 2026, and the baseline needs 3 days after it'}
    if not want: return 400, {'error': 'give region=CODE[,CODE]', 'example': '/api/v1/connectivity/history?region=RU-KRS&days=2'}
    if len(want) > 10: return 400, {'error': 'at most 10 regions per call'}
    try: d = min(15.0, max(0.1, float(q.get('days', ['2'])[0])))
    except ValueError: return 400, {'error': 'bad days'}
    t1 = now().timestamp(); t0 = t1 - d * 86400
    ser = getattr(S, 'conn_ser', {}) or {}
    out = {}
    for r in want:
        s = ser.get(r) or {}
        out[r] = {'active_probing': [[iso(dt.datetime.fromtimestamp(t, dt.timezone.utc)), v] for t, v in s.get('ping-slash24', []) if t >= t0],
                  'bgp': [[iso(dt.datetime.fromtimestamp(t, dt.timezone.utc)), v] for t, v in s.get('bgp', []) if t >= t0]}
    evs = [e for e in getattr(S, 'conn_ev', []) if e.get('region') in want and parse_t(e['at']).timestamp() >= t0]
    return {**base, 'from': iso(dt.datetime.fromtimestamp(t0, dt.timezone.utc)), 'to': iso(dt.datetime.fromtimestamp(t1, dt.timezone.utc)),
            'step_seconds': 600, 'series': out, 'status_changes': evs,
            'caveat': 'IODA has no data for 26 Nov 11:50 - 30 Nov 04:10 UTC 2026; gaps are missing data, not outages'}

_INS = {'obj': None, 't': 0}
_INS_LOCK = threading.Lock()
def insights_now(refresh_age=600):
    """The day block changes once per Moscow day; today_so_far / hours_since_last_alert are refreshed at most every 10 min.
    11.12 10:20: after the windows fix /v1/region still had 18 of 1,486 answers at 120-250 ms (p99 0.13 s): every one was the
    request that found this block older than 10 min and rebuilt it (alerts_insights.build, ~140-300 ms, a 28-day intervals
    pass). A Home Assistant client polling every 10 min hit it nearly every time. Now the poller rebuilds it at 8 min
    (refresh_age=480), so a request builds only if the poller is stuck."""
    msk_day = ((now() + dt.timedelta(hours=3)).date() - dt.timedelta(days=1)).isoformat()
    o, t = _INS['obj'], _INS['t']
    if o is not None and o['day'] == msk_day and time.time() - t <= refresh_age: return o
    if refresh_age < 600 and not _INS_LOCK.acquire(blocking=False): return o   # poller: someone is building
    elif refresh_age >= 600: _INS_LOCK.acquire()
    try:   # built outside any reader's path: readers take _INS['obj'] without the lock, the swap is one assignment
        o, t = _INS['obj'], _INS['t']
        if o is None or o['day'] != msk_day or time.time() - t > refresh_age:
            o = alerts_insights.build(S); _INS['obj'], _INS['t'] = o, time.time()
            try: alerts_insights.save(o)
            except OSError: pass
        return o
    finally: _INS_LOCK.release()

_QUA = {}
def quality_api(q, meta):
    """#958: per-region source-quality scorecard over the last N days (1-30, default 7); rebuilt at most every 10 min."""
    try: days = int(q.get('days', ['7'])[0])
    except ValueError: return 400, {'error': 'days must be an integer 1-30'}
    if not 1 <= days <= 30: return 400, {'error': 'days must be an integer 1-30'}
    with _INS_LOCK:
        c = _QUA.get(days)
        if not c or time.time() - c[1] > 600: c = _QUA[days] = (alerts_quality.build(S, days), time.time())
    o = c[0]; want = set(filt_regions(q))
    regs = [x for x in o['regions'] if not want or x['region'] in want]
    for x in regs:
        n = S.names.get(x['region']) or {}
        x.setdefault('name_en', n.get('en')); x.setdefault('name_ru', n.get('ru')); x.setdefault('iso_3166_2', iso_code(x['region']))
    return {**meta, **{k: v for k, v in o.items() if k != 'regions'}, 'regions': regs}

def latency_api(q, meta):
    """#957 (11.12): per-region delay of each step, from the append-only change archive. Onsets in official regions:
    seen_minus_posted (collector delay after the official post) and, when the post states a time, posted_minus_declared
    (how long after the stated regime the authority posted). All-clears the same way with cleared_at/cleared_declared_at."""
    try: days = int(q.get('days', ['7'])[0])
    except ValueError: return 400, {'error': 'days must be an integer 1-30'}
    if not 1 <= days <= 30: return 400, {'error': 'days must be an integer 1-30'}
    t0 = now() - dt.timedelta(days=days); want = set(filt_regions(q))
    acc = {}; last = {}
    def m(a, b): return (parse_t(a) - parse_t(b)).total_seconds() / 60
    try:
        for line in open(CH_ARCH):
            try: r = json.loads(line)
            except ValueError: continue
            if r.get('type') or not r.get('region') or (want and r['region'] not in want): continue
            prev = last.get(r['region']); last[r['region']] = r.get('at')
            if r.get('retracted') or not r.get('at') or parse_t(r['at']) < t0: continue
            a = acc.setdefault(r['region'], {k: [] for k in ('onset_seen', 'onset_declared', 'clear_seen', 'clear_declared', 'revived')})
            try:
                # an onset whose post is older than the region's previous record is an old regime brought back after it had
                # dropped off the map (07.12 RU-NIZ: 1315 min), not a delay; counted apart
                if r.get('from') == 'clear' and r.get('posted_at') and prev and parse_t(r['posted_at']) < parse_t(prev):
                    a['revived'].append(m(r['at'], r['posted_at']))
                elif r.get('from') == 'clear' and r.get('posted_at'):
                    a['onset_seen'].append(m(r['at'], r['posted_at']))
                    if r.get('declared_at'): a['onset_declared'].append(m(r['posted_at'], r['declared_at']))
                elif r.get('to') == 'clear' and r.get('cleared_at') and r.get('source') == 'official':
                    a['clear_seen'].append(m(r['at'], r['cleared_at']))
                    if r.get('cleared_declared_at'): a['clear_declared'].append(m(r['cleared_at'], r['cleared_declared_at']))
            except (TypeError, ValueError): pass
    except OSError: return 503, {'error': 'change archive not readable'}
    def st(v):
        if not v: return {'n': 0}
        v = sorted(v); return {'n': len(v), 'median_min': round(v[len(v) // 2] if len(v) % 2 else (v[len(v) // 2 - 1] + v[len(v) // 2]) / 2, 2),
                              'p90_min': round(v[min(len(v) - 1, int(0.9 * len(v)))], 2), 'max_min': round(v[-1], 2)}
    regs = []
    for r in sorted(acc, key=lambda r: -len(acc[r]['onset_seen'])):
        n = S.names.get(r) or {}; a = acc[r]
        if not any(a.values()): continue
        regs.append({'region': r, 'iso_3166_2': iso_code(r), 'name_en': n.get('en'), 'name_ru': n.get('ru'),
                     'onset_seen_minus_posted': st(a['onset_seen']), 'onset_posted_minus_declared': st(a['onset_declared']),
                     'clear_seen_minus_posted': st(a['clear_seen']), 'clear_posted_minus_declared': st(a['clear_declared']),
                     'revived_onsets': len(a['revived'])})
    return {**meta, 'days': days, 'from': iso(t0), 'records_since': '2026-12-04T12:31Z',
            'note': 'Three times per official alert: declared (the time the authority states in its post, only when it states one), '
                    'posted (the official post\'s own time) and seen (when our collector showed it). seen_minus_posted is our delay; '
                    'posted_minus_declared is the authority\'s. Minutes; official regions only; relay-decided alerts have no posted time. '
                    'Retracted records excluded. revived_onsets = onsets carrying a post older than the region\'s previous record (an '
                    'alert that dropped off the map came back on the same old post); they are not delays and are left out of the stats. '
                    'Small n: read medians as indications.', 'regions': regs}

_ANO = {'obj': None, 't': 0}
def anomalies_now(max_age=90):
    """11.12: built by the poller every 60 s (~15 ms with the shared 28-day windows); a request builds only if it is stuck."""
    o = _ANO['obj']
    if o is None or time.time() - _ANO['t'] > max_age:
        o = alerts_anomalies.build(S); _ANO['obj'], _ANO['t'] = o, time.time()
        try: alerts_anomalies.log_new(o)
        except (OSError, ValueError) as e: print(iso(now()), 'anomaly log', type(e).__name__, str(e)[:120], flush=True)
    return o

def anomalies_api(q, meta):
    o = anomalies_now(); want = set(filt_regions(q)); L = lang_names(q)
    fl = [f for f in o['anomalies'] if not want or f.get('region') in want or (f.get('region') is None and (not f.get('regions') or want & set(f['regions'])))]
    if q.get('min', [''])[0] in ('medium', 'high'):
        keep = {'medium': ('medium', 'high'), 'high': ('high',)}[q['min'][0]]; fl = [f for f in fl if f['severity'] in keep]
    if L: fl = [{k: v for k, v in f.items() if k not in ('en', 'ru')} | {'text': f[L]} for f in fl]
    out = {**meta, **{k: v for k, v in o.items() if k not in ('anomalies', 'count')}, 'count': len(fl), 'anomalies': fl,
           'method': 'Deterministic detectors, no AI: each flag gives the observed value and the norm from the last 28 days of 5-minute '
                     'snapshots (the region\'s own, or all regions for national_load and onset_wave). Rebuilt every 60 s. Kinds: national_load, '
                     'onset_wave, long_alert, odd_hour, flicker, stale_alert, source_dark. Region level only; an anomaly says the record is '
                     'unusual, not why. Stale or dark means unknown, never all-clear; sirens and official MChS messages come first.'}
    sm = alerts_anomalies.summary(fl, o.get('national'))  # 14.12 #1056: deterministic, counts of the flags returned
    out['summary'] = {'text': sm[L], 'counts': sm['counts']} if L else sm
    try: h = int(q.get('recent', ['0'])[0])
    except ValueError: return 400, {'error': 'recent must be hours 1-72'}
    if h:
        if not 1 <= h <= 72: return 400, {'error': 'recent must be hours 1-72'}
        out['recent'] = [d for d in alerts_anomalies.recent(h) if not want or d.get('region') in want or d.get('region') is None]
    return out

def insights_api(q, meta):
    date = q.get('date', [''])[0]
    if date:
        try: dt.date.fromisoformat(date)
        except ValueError: return 400, {'error': 'date must be YYYY-MM-DD'}
        p = os.path.join(alerts_insights.OUT_DIR, date + '.json')
        try: o = json.load(open(p))
        except (OSError, ValueError):
            have = sorted(f[:-5] for f in os.listdir(alerts_insights.OUT_DIR) if f.endswith('.json')) if os.path.isdir(alerts_insights.OUT_DIR) else []
            return 404, {'error': 'no insights saved for that day', 'available': have}
        o = {**o, 'archived': True, 'note': 'as built on the morning after that day; today_so_far_hours and hours_since_last_alert are as of generated_at'}
    else: o = insights_now()
    want = set(filt_regions(q)); L = lang_names(q)
    regs = [x for x in o['regions'] if not want or x['region'] in want]
    if q.get('full', [''])[0] != '1' and not want: regs = [x for x in regs if x['label'] != 'none']
    heads = o['headlines']
    if want: heads = [h for h in heads if h.get('region') in want or h['key'] == 'national']
    if L: heads = [{k: v for k, v in h.items() if k not in ('en', 'ru')} | {'text': h[L]} for h in heads]
    return {**meta, **{k: v for k, v in o.items() if k not in ('regions', 'headlines')}, 'headlines': heads, 'count': len(regs), 'regions': regs,
            **({} if want or q.get('full', [''])[0] == '1' else {'omitted': 'regions with no alert that day nor in the 21 before (label none); full=1 lists them'})}

def insight_short(r):
    try: o = insights_now()
    except Exception: return None
    x = next((x for x in o['regions'] if x['region'] == r), None)
    if not x: return None
    keep = ('label', 'day_hours', 'baseline_median_hours', 'week_hours', 'week_change_pct', 'peak_hours_msk', 'night_share', 'median_alert_minutes_28d')
    return {'day': o['day'], **{k: x[k] for k in keep if k in x}, 'more': '/api/v1/insights?region=' + r}

REGION_FILTERED = ('/api/v1/summary', '/api/v1/airports', '/api/v1/airports/history', '/api/v1/active', '/api/v1/changes', '/api/v1/stats', '/api/v1/anomalies', '/api/v1/insights', '/api/v1/rules', '/api/v1/latency', '/api/v1/quality', '/api/v1/corrections')
_NOW_ONLY = ('t', 'at', 'date', 'from', 'to', 'since')
TIME_IGNORED = {'/api/v1/active': _NOW_ONLY, '/api/v1/history': ('t', 'at', 'date', 'since'), '/api/v1/stats': ('t', 'at', 'date', 'since')}
TIME_HINT = {'/api/v1/active': 'it is the current state; for a past moment use /v1/asof?t=ISO, for a range /v1/history?from=&to=',
             '/api/v1/history': 'use from=ISO&to=ISO or days=N; for one moment use /v1/asof?t=ISO',
             '/api/v1/stats': 'use from=ISO&to=ISO or days=N'}

STALE_S = 300   # same line as /v1/status ok=false and /v1/simple?detail=1
def data_warning():
    """26.12 (#1257): None while the collector works. With a stopped collector only /v1/status and /v1/simple?detail=1 said so;
    every other answer kept 'stale': false and 'clear' beside an old 'updated'. Test: lab/stale/probe.py (clock 3 h ahead)."""
    upd = (S.live or {}).get('updated')
    age = (now() - parse_t(upd)).total_seconds() if upd else None
    if age is not None and age < STALE_S: return None
    at = upd[:16].replace('T', ' ') + ' UTC' if upd else None
    return {'code': 'collector_stopped', 'last_update': upd, 'age_seconds': round(age) if age is not None else None,
            'text': f"Alert data stopped updating at {at or 'an unknown time'}. States are the last known ones; clear means unknown, not an all-clear. Check the region's official channel.",
            'text_ru': f"Данные о тревогах не обновляются с {at or 'неизвестного времени'}. Показано последнее известное состояние; clear значит «неизвестно», а не отбой. Проверьте официальный канал региона."}

def api(path, q):
    j = S.live
    upd = j.get('updated')
    meta = {'updated': upd, 'docs': DOCS}
    n = notice()
    if n: meta['api_notice'] = n
    if not path.startswith(('/api/v1/internet', '/api/v1/connectivity', '/api/v1/changelog', '/api/v1/airports', '/api/v1/bridge')):   # those have their own source and age
        w = data_warning()
        if w: meta['data_warning'] = w
    # 20.12 synthesis (history?region=all gave {"ALL": []}): a mistyped code must never read as "no alerts". Probe that day:
    # /v1/active, /v1/changes, /v1/stats, /v1/anomalies answered region=XX with 200 and an empty list. All unknown -> 400;
    # some unknown -> answered for the rest, with unknown_regions named.
    if path in REGION_FILTERED and q.get('region'):
        codes = filt_regions(q)
        unknown = [c for c in codes if c not in S.names]
        if unknown and len(unknown) == len(codes):
            return 400, {'error': 'unknown region code(s): ' + ','.join(unknown), 'regions': '/api/v1/regions', 'docs': DOCS}
        if unknown: meta['unknown_regions'] = unknown; meta.update(outside(unknown))
    # 20.12 #1166: a time parameter the endpoint does not read must not be answered with "now". Probe that day:
    # /v1/active?at=1990-01-01 gave today's 7 regions; /v1/history?date=2030-01-01 gave the last 7 days. No live client
    # sent such a parameter (access log 29.11-20.12), so refusing breaks nobody.
    bad = [k for k in TIME_IGNORED.get(path, ()) if k in q]
    if bad:
        return 400, {'error': f"{path[4:]} does not read {','.join(bad)}: " + TIME_HINT.get(path, ''), 'docs': DOCS}
    if path in ('/api/v1/history', '/api/v1/stats') and 'to' in q and 'from' not in q:
        return 400, {'error': 'to needs from (to alone was read as "the last 7 days"): use from=ISO&to=ISO or days=N', 'docs': DOCS}
    if path == '/api/alerts':
        out = legacy(q)
        # not in a region-filtered legacy answer: an ESP32 gets ~250 bytes there and may parse into a fixed buffer
        if n and not filt_regions(q): out['api_notice'] = n
        w = data_warning()   # 26.12: this address was left out in #1257, and most polling clients read it; short form for one region
        if w: out['data_warning'] = {k: v for k, v in w.items() if k not in ('text', 'text_ru')} if filt_regions(q) else w
        return out
    if path == '/api/v1/internet/whitelist': return wl_api(q, meta)
    if path == '/api/v1/internet/planned': return planned_api(q, meta)
    if path == '/api/v1/corrections': return corrections_api(q, meta)
    if path == '/api/v1/summary': return summary_api(q, meta)
    if path in ('/api/v1/airports', '/api/v1/airports/history'): return transport_api.airports_api(path, q, meta, set(filt_regions(q)))
    if path == '/api/v1/bridge': return transport_api.bridge_api(q, meta)
    if path in ('/api/v1/internet', '/api/v1/internet/history', '/api/v1/internet/stats'): return net_api(path, q, meta)
    if path in ('/api/v1/connectivity', '/api/v1/connectivity/history', '/api/v1/connectivity/stats'): return conn_api(path, q, meta)
    if path == '/api/v1/guidance': return {**meta, **alerts_guidance.table()}
    if path == '/api/v1/insights': return insights_api(q, meta)
    if path == '/api/v1/anomalies': return anomalies_api(q, meta)
    if path == '/api/v1/quality': return quality_api(q, meta)
    if path == '/api/v1/latency': return latency_api(q, meta)
    if path == '/api/v1/rules':
        r = alerts_asof.rules_api(q, parse_t, now)
        return r if isinstance(r, tuple) else {**meta, **r}
    if path == '/api/v1/asof':
        snaps = alerts_asof.snapshots(LIVE, parse_t)
        r = alerts_asof.asof_api(q, snaps, SNAP_GAP, CH_ARCH, getattr(S, 'known_bad', []), S.names, parse_t, now, getattr(S, 'known_missed', []))
        return r if isinstance(r, tuple) else {**meta, **r}
    if path == '/api/v1/changelog':
        return {'docs': DOCS, 'atom': 'https://api.errata.page/v1/changelog.atom', 'changes': changelog()}
    if path == '/api/v1/status':
        age = (now() - parse_t(upd)).total_seconds() if upd else None
        with S.lock: last_snap = S.snaps[-1][0] if S.snaps else None
        return {**meta, 'ok': age is not None and age < 300, 'age_seconds': round(age) if age is not None else None,
                'refresh_seconds': 60, 'history_from': iso(S.snaps[0][0]) if S.snaps else None,
                'last_snapshot': iso(last_snap) if last_snap else None, 'regions_active': len(j.get('active') or {}), 'quiet': quiet_info(j),
                'stream_clients': Handler.streams, 'fair_use': 'poll at most once a minute, or use /api/v1/stream',
                **status_extra(q)}
    if path == '/api/v1/regions':
        L = lang_names(q)
        regs = []
        for r in sorted(S.names):
            st = region_state(r, j); n = S.names[r]
            item = {'code': r, 'iso_3166_2': iso_code(r), 'name_en': n.get('en'), 'name_ru': n.get('ru'), 'state': st['state']}
            if L: item['name'] = n.get(L)
            if 'since' in st: item['since'] = st['since']
            regs.append(item)
        return {**meta, 'count': len(regs), 'note': 'RU-MOS is Moscow (city) and RU-MOW is Moscow Oblast in this API, the reverse of ISO 3166-2:RU; kept as is so existing clients do not break. Each region has iso_3166_2 with its true ISO code; add ?codes=iso to /v1/region, /v1/active, /v1/history to send true ISO codes. Crimea and Sevastopol are UA-43 and UA-40 (ISO 3166-2); RU-CR and RU-SEV are accepted as input aliases.', 'regions': regs}
    if path == '/api/v1/active':
        want = filt_regions(q); L = lang_names(q)
        act = []
        for r in sorted(j.get('active') or {}):
            if want and r not in want: continue
            st = region_state(r, j)
            if L: st['name'] = S.names.get(r, {}).get(L); st['text'] = alert_text(st, L, meta.get('data_warning'))
            if q.get('guidance', [''])[0] == '1': st['guidance'] = alerts_guidance.for_state(st, L)
            act.append(st)
        x = None if want or act else quiet_info(j)
        return {**meta, 'count': len(act), 'active': act, **({'quiet': x} if x else {})}
    # 16.12: /v1/locate?lat=&lon= -> the region a point lies in, with its state. Home Assistant, ESP32 and phone
    # shortcuts know coordinates, not ISO codes. OpenStreetMap outlines (26.12, before: Natural Earth) simplified to ~0.3 km, so a point near a line
    # lists the neighbours in near_border; outside every outline (sea, coast) the closest region within 2 km is used
    # and said so (match=nearest_outline); farther than that is a 404 with the nearest regions.
    if path == '/api/v1/locate':
        def num(*keys):
            for k in keys:
                v = (q.get(k) or [''])[0].strip().replace(',', '.')
                if v: return float(v)
            return None
        try:
            ll = (q.get('ll') or [''])[0].split(',') if q.get('ll') else None
            lat, lon = (float(ll[0]), float(ll[1])) if ll and len(ll) == 2 else (num('lat', 'latitude'), num('lon', 'lng', 'longitude'))
        except ValueError:
            lat = lon = None
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180) or lat != lat or lon != lon:
            return 400, {'error': 'give lat and lon in decimal degrees (WGS84), e.g. /api/v1/locate?lat=55.7558&lon=37.6173', 'also': 'll=55.7558,37.6173'}
        loc = alerts_locate.locate(lat, lon); code = loc['code']; match = 'inside'; dist = None
        near = loc['nearest']
        if not code and near and near[0][1] <= 2.0:
            code, dist = near[0]; match = 'nearest_outline'; near = near[1:]
        L = lang_names(q)
        def brief(r):
            rs = region_state(r, j)
            o = {'region': r, 'iso_3166_2': iso_code(r), 'name_en': S.names.get(r, {}).get('en'), 'name_ru': S.names.get(r, {}).get('ru'), 'state': rs.get('state')}
            if rs.get('since'): o['since'] = rs['since']
            return o
        if not code:
            return 404, {**meta, 'error': 'no region of this API at this point', 'lat': lat, 'lon': lon,
                         'nearest': [{**brief(c), 'distance_km': k} for c, k in near[:3]], 'regions': '/api/v1/regions'}
        out = {**meta, **brief(code), 'lat': lat, 'lon': lon, 'match': match}
        if dist is not None: out['distance_km'] = dist
        out['near_border'] = [{**brief(c), 'distance_km': k} for c, k in near]
        out['region_url'] = '/api/v1/region/' + code
        out['source'] = loc['source'] + '; near_border lists regions whose outline is within 3 km'
        if L: out['name'] = S.names.get(code, {}).get(L)
        return out
    if path.startswith('/api/v1/regions/'): path = '/api/v1/region/' + path[len('/api/v1/regions/'):]   # 05.12: plural form was a 404
    if path.startswith('/api/v1/region/'):
        # 18.12: a launcher widget swept ~85 regions one request each (1013 429s on 17.12). With ?fields= the answer is small,
        # so the comma limit rises to 100 and /region/all names every region: one request instead of 85.
        fl0 = any(x.strip() for x in ','.join(q.get('fields', [])).split(','))
        tail = unquote(path.rsplit('/', 1)[1])
        if tail.strip().lower() == 'all': codes = sorted(S.names)
        else: codes = parse_codes(q, tail.replace('+', ' ').split(','))
        known = lambda r: r in S.names or r in (j.get('active') or {})
        bad = [r for r in codes if not known(r)]
        lim = 100 if fl0 else 20
        if tail.strip().lower() == 'all' and not fl0:
            return 400, {'error': '/region/all needs ?fields= (e.g. ?fields=state,since); without it use /api/v1/regions', 'regions': '/api/v1/regions'}
        if not codes or bad or len(codes) > lim:
            e = {'error': 'unknown region' + (': ' + ','.join(bad) if bad else '') if (bad or not codes) else 'too many codes: %d (limit %d%s)' % (len(codes), lim, '' if fl0 else '; 100 with ?fields='),
                 'regions': '/api/v1/regions', 'hint': 'one code, up to 20 joined by commas (/api/v1/region/RU-MOS,RU-MOW), or up to 100 / all with ?fields=state,since'}
            if bad: e['suggestions'] = suggest_codes(bad)
            return 404, e
        t = now(); ints1, ints7, ints28 = (S.windows(d) for d in (1, 7, 28))
        L = lang_names(q); plan = net_planned()[1]
        def one(r):
            rs = region_state(r, j)
            return {**rs, **({'text': alert_text(rs, L, meta.get('data_warning'))} if L else {}), 'iso_3166_2': iso_code(r), 'guidance': alerts_guidance.for_state(rs, L), 'name_en': S.names.get(r, {}).get('en'), 'name_ru': S.names.get(r, {}).get('ru'),
                    'hours_24h': hours(ints1, r), 'alerts_24h': len(ints1.get(r, [])), 'hours_7d': hours(ints7, r), 'alerts_7d': len(ints7.get(r, [])),
                    'recent': ints7.get(r, [])[-10:], 'last_alert': last_alert(ints28.get(r, [])), 'internet': {**net_state(r), **({'planned': planned_item(plan[r], L)} if r in plan else {})}, 'connectivity': conn_state(r), 'insight': insight_short(r),
                    'anomalies': [{k: f[k] for k in ('kind', 'severity', 'value', 'norm', L or 'en') if k in f} for f in (_ANO['obj'] or {}).get('anomalies', []) if f.get('region') == r],
                    'context': live_context(ints28.get(r, []), rs, t)}
        prec = 'intervals come from 5-minute snapshots: +-5 min'
        # 15.12: ?fields=state,since keeps only those keys (region, state, updated always stay), for widgets and
        # microcontrollers (ESP32, Scriptable, launcher widgets) that poll every minute and need ~60 bytes, not ~2 KB.
        fl = {x.strip() for x in ','.join(q.get('fields', [])).split(',') if x.strip()}
        cut = (lambda d: {k: v for k, v in d.items() if k in fl or k in ('region', 'state', 'updated')}) if fl else (lambda d: d)
        if len(codes) == 1: return cut({**meta, **one(codes[0]), 'precision': prec})
        regs = [cut(one(r)) for r in codes]; on = [x['region'] for x in regs if x['state'] != 'clear']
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
        except (ValueError, KeyError, OverflowError): return 400, {'error': 'bad from/to/days'}
        if t1 <= t0: return 400, {'error': 'range must be positive (from before to)'}
        # 09.12 (log: 7 requests days=120 got a 400 and nothing): clamp an over-long range to the newest 62 days and say so,
        # and say where the archive starts, so a range reaching before it is not mistaken for "no alerts back then".
        rng = {}
        if (t1 - t0).total_seconds() > 62 * 86400:
            rng = {'requested_from': iso(t0), 'clamped': True, 'clamp_reason': 'at most 62 days per request; page back with from=&to=, or take every closed alert since collection began as one file: /api/v1/archive.csv'}
            t0 = t1 - dt.timedelta(days=62)
        with S.lock: first = S.snaps[0][0] if S.snaps else None
        if first is not None:
            rng['data_since'] = iso(first)
            if t0 < first:
                rng['partial_range'] = True; rng['partial_note'] = 'the range starts before data_since: no data, not "no alerts", before it'
                # #1193: only the last three monthly files are in memory; from February 2027 older months live in the archive file
                am = archive_meta()
                if am and parse_t(am['from']) < first - dt.timedelta(minutes=5):
                    rng['archive_since'] = am['from']; rng['archive'] = '/api/v1/archive.csv'
                    rng['partial_note'] = 'this endpoint answers from data_since on; older alerts (from archive_since) are in the archive file, so their absence here is not "no alerts"'
        want = set(filt_regions(q))
        if path == '/api/v1/history' and not want:
            return 400, {'error': 'give region=CODE[,CODE], or region=all for every region (or use /api/v1/stats for hours per region)',
                         'example': '/api/v1/history?region=RU-KRS&days=2', 'all_regions': '/api/v1/history?region=all&days=1'}
        # 20.12 (log 19.12: /v1/history?region=all answered {"ALL": []}, an unknown code that read as "no alerts"):
        # region=all means every region; codes this API does not know are named in unknown_regions, not shown as quiet.
        unknown = []
        if path == '/api/v1/history':
            if 'ALL' in want: want = (want - {'ALL'}) | set(S.names)
            unknown = sorted(r for r in want if r not in S.names)
            want -= set(unknown)
            if unknown and not want:
                return 400, {'error': 'unknown region code(s): ' + ','.join(unknown), 'regions': '/api/v1/regions', 'all_regions': '/api/v1/history?region=all&days=1'}
        ints = S.intervals(t0, t1, want or None)
        if path == '/api/v1/history':
            # 22.12 (log 21.12: a research client read 49 days as 17 requests of 5 regions): name the one-request form
            # with this caller's own range. Only for lists of 5+ regions, so a widget's answer does not grow.
            if 5 <= len(want) < len(S.names):
                rng = {**rng, 'all_regions': f'/api/v1/history?region=all&from={iso(t0)}&to={iso(t1)}',
                       'all_regions_note': 'every region for the same range in one request (also /api/v1/history.csv)'}
            if unknown: rng = {**rng, **outside(unknown), 'unknown_regions': unknown, 'unknown_note': 'not region codes of this API (see /api/v1/regions); left out, not "no alerts"'}
            return {**meta, 'from': iso(t0), 'to': iso(t1), **rng, 'precision': 'intervals come from 5-minute snapshots: +-5 min; end_unknown = our snapshots stopped, not an all-clear; end null = still on; start_exact and end_exact = the moment the live map changed (since 2026-12-01; null when unmatched); ended = all_clear (an all-clear was published) or dropped (left the map with no all-clear: stale or expired, so the true end is unknown), null before 2026-12-01 or when unmatched; decided_by = who raised the alert: relay (news-relay channels), official (the region\'s own channel) or relay_then_official (relays first, the region\'s channel took over), from our live log since 2026-12-01, and by the date of the region\'s rule where the log has no match; official_since = the date that rule came into force (+-15 min), not the time of this declaration; official_kinds = the official rule covers only these kinds, relays decide the rest; rule_changes = the official rule widened or changed inside the interval (at, kinds)',
                    'regions': {r: ints.get(r, []) for r in sorted(want)},
                    'short_alerts': S.short_alerts(t0, t1, want),
                    'short_alerts_note': 'alerts that began and ended between two snapshots: not in regions, not counted in minutes or /v1/stats',
                    'coverage': history_coverage(t0, t1, want)}
        rows = [{'region': r, 'name_en': S.names.get(r, {}).get('en'), 'name_ru': S.names.get(r, {}).get('ru'),
                 'hours': hours(ints, r), 'alerts': len(ints[r]),
                 'hours_missile': round(sum(c['missile_minutes_in_range'] for c in ints[r]) / 60, 2),
                 # #1011 (09.12): how much of `hours` has no published end: dropped = left the map with no all-clear,
                 # end_unknown = our snapshots stopped. Both are upper-bound hours; ended is null before 2026-12-01.
                 'hours_dropped': round(sum(c['minutes_in_range'] for c in ints[r] if c.get('ended') == 'dropped') / 60, 2),
                 'hours_end_unknown': round(sum(c['minutes_in_range'] for c in ints[r] if c.get('end_unknown')) / 60, 2),
                 # 22.12: part of hours / hours_missile that was never true (my parser's mistakes, known_bad.tsv)
                 'hours_retracted': round(sum(c.get('retracted_minutes', 0) for c in ints[r]) / 60, 2),
                 'hours_missile_retracted': round(sum(c.get('retracted_missile_minutes', 0) for c in ints[r]) / 60, 2),
                 'hours_restored': round(sum(c.get('restored_minutes', 0) for c in ints[r]) / 60, 2)} for r in ints]
        rows.sort(key=lambda x: -x['hours'])
        return {**meta, 'from': iso(t0), 'to': iso(t1), **rng, 'note': 'hours include alerts held as stale (no update for 4 h), so read them as an upper bound; hours_dropped = part of hours from alerts that left the map with no all-clear (true end unknown; counted only since 2026-12-01), hours_end_unknown = part where our snapshots stopped; hours_restored = part an official page declared and our live map missed, included in hours; hours_retracted and hours_missile_retracted = part that was never true (my parser read a post wrongly): subtract it',
                'regions': rows}
    if path == '/api/v1/archive':
        am = archive_meta()
        if not am: return 503, {'error': 'archive is being rebuilt', 'use': '/api/v1/history.csv?region=all&days=62'}
        return {**meta, 'csv': '/api/v1/archive.csv', **am, 'rebuilt': 'daily, about 00:50 UTC',
                'note': 'every closed alert interval since collection began, all regions, from 5-minute snapshots (+-5 min). Alerts still on at until are not in it: take the tail from /api/v1/history. retracted_minutes > 0 = that part was never true; drop it. restored_minutes > 0 = officially declared, but the live map missed it; it is included'}
    if path == '/api/v1/changes':
        since = q.get('since', [''])[0]
        try: s = iso(parse_t(since)) if since else ''
        except (ValueError, OverflowError): return 400, {'error': 'bad since'}
        lim = page_limit(q)
        if lim is None: return 400, {'error': 'limit must be a whole number from 1 to 500', 'docs': DOCS}
        want = set(filt_regions(q)); L = lang_names(q)
        ls = S.log_since()   # 01.01: S.changes is trimmed only when a change arrives; in a quiet spell it holds older records, never served here
        with S.cond: ch = [c for c in S.changes if c['at'] > s and c['at'] >= ls and (not want or c['region'] in want)]
        ch = [({**c, 'retracted': True, 'retracted_reason': S.retracted(c), **({'retracted_kinds': S.retracted_kinds(c)} if S.retracted_kinds(c) else {})}
               if S.retracted(c) else c) for c in ch]
        page, trunc, nxt = page_changes(sorted(ch, key=order_key), bool(s), lim); page = [worded(c, L) for c in page]
        return {**meta, 'since': s or None, 'log_since': ls, 'count': len(ch), 'changes': page,
                'truncated': trunc, 'next_since': nxt,
                'note': 'region state changes seen live by this server, kept 48 h (persisted across restarts since 2026-11-29)'}
    if path == '/api/v1/openapi.json': return openapi()
    if path == '/api/v1': return {**meta, 'endpoints': ENDPOINTS, 'endpoints_note': ENDPOINTS_NOTE, 'fair_use': 'poll at most once a minute, or use /api/v1/stream'}
    hint = {'/api/v1/alerts': '/api/v1/active', '/api/v1/region': '/api/v1/region/{code}', '/api/v1/openapi.json.': '/api/v1/openapi.json'}.get(path)
    if path in ('/api/v1/alerts', '/api/v1/region') and q.get('region'):   # 404 sweep 08.12: clients guess /v1/alerts?region=RU-MOS
        hint = '/api/v1/region/' + quote(','.join(q['region']), safe=',')
    if path == '/api/v1/report':   # GET from browsers following the docs link (404 sweep 08.12)
        return 405, {'error': 'POST only: send a JSON report of what the official channel shows', 'docs': DOCS + '#report'}
    return 404, {'error': 'not found', 'docs': DOCS, **({'did_you_mean': hint} if hint else {}), 'endpoints': ENDPOINTS, 'endpoints_note': ENDPOINTS_NOTE}

# 24.12 (log 29.11-24.12, 4xx by programs that are not mine): people and coding agents trying the API for the first time guess
# /v1/alerts, /v1/now, /v1/region/RU-KDA/history, /v1/insights/RU-BEL, /v1/codes and got a 404. The guess names one endpoint
# without doubt, so it is answered by that endpoint, and Link rel="canonical" says which address to use. A code that is
# not a region stays an error of that endpoint, never an empty "no alerts".
GUESS_FLAT = {'alerts': 'active', 'now': 'active', 'current': 'active', 'codes': 'regions', 'states': 'regions'}
GUESS_SUB = ('history', 'history.csv', 'stats', 'stats.csv', 'changes', 'insights', 'anomalies', 'internet', 'connectivity', 'simple', 'calendar.ics', 'feed', 'active')
def guess(path, q):
    """(path, q) an unambiguous guess stands for, or None. Never touches an address that already works."""
    if not path.startswith('/api/v1/'): return None
    p = path[8:].split('/')
    if len(p) == 2 and p[0] in ('internet', 'connectivity') and p[1] in ('status', 'now', 'current'): return '/api/v1/' + p[0], q   # 25.12
    if len(p) == 1 and p[0] in GUESS_FLAT: return '/api/v1/' + GUESS_FLAT[p[0]], q
    if len(p) == 3 and p[0] in ('region', 'regions') and (p[2] in GUESS_SUB or p[2] == 'alerts'):
        what, code = p[2], p[1]                                     # /region/RU-KDA/history
    elif len(p) == 2 and (p[0] in GUESS_SUB or p[0] == 'alerts') and p[1] not in ('stats', 'history', 'whitelist', 'planned'):
        what, code = p[0], p[1]                                     # /insights/RU-BEL
    else: return None
    code = unquote(code)
    if what in ('alerts', 'active'): return '/api/v1/region/' + quote(code, safe=','), q
    return '/api/v1/' + what, {**q, 'region': [code]}

# 22.12 (log 21.12: ~450 browser 400/404 were links taken literally from this list: region=CODE, {code}, lat=..&lon=.., t=ISO).
# Every entry is a request that works as written; the placeholders live in the docs and in openapi.json.
EX = 'RU-KRS'
ENDPOINTS = ['/api/v1/status', '/api/v1/regions', '/api/v1/active', f'/api/v1/region/{EX}', '/api/v1/locate?lat=51.73&lon=36.19', f'/api/v1/history?region={EX}',
             '/api/v1/history?region=all&days=1', '/api/v1/stats', '/api/v1/changes', '/api/v1/stream', '/api/v1/feed', f'/api/v1/simple?region={EX}',
             '/api/v1/summary?lang=en', '/api/v1/summary.txt?lang=en', '/api/v1/stats.csv', f'/api/v1/history.csv?region={EX}', '/api/v1/archive', '/api/v1/archive.csv', f'/api/v1/calendar.ics?region={EX}',
             '/api/v1/internet', '/api/v1/internet/history', '/api/v1/internet/stats', '/api/v1/internet/whitelist', '/api/v1/internet/planned', f'/api/v1/simple?region={EX}&what=internet',
             '/api/v1/connectivity', f'/api/v1/connectivity/history?region={EX}', '/api/v1/connectivity/stats', f'/api/v1/simple?region={EX}&what=connectivity',
             '/api/v1/insights', '/api/v1/anomalies', '/api/v1/quality?days=7', '/api/v1/latency?days=7', '/api/v1/asof?t=2026-12-20T18:00:00Z', '/api/v1/rules', '/api/v1/guidance', '/api/v1/corrections', '/api/v1/airports', '/api/v1/airports?airport=SVO,KZN&lang=en', '/api/v1/airports/history?days=7', '/api/v1/airports.atom', '/api/v1/bridge', '/api/v1/changelog', '/api/v1/changelog.atom', '/api/v1/openapi.json', '/api/v1/openapi.yaml', '/.well-known/api-catalog', '/api/alerts/']
ENDPOINTS_NOTE = f'every address here works as written; {EX} is an example region: take yours from /api/v1/regions. /api/alerts/ is the legacy format.'

def text_api(path, q):
    """Non-JSON answers: (code, content_type, body bytes, cache seconds) or None."""
    if path == '/api/v1/simple':
        want = filt_regions(q); more = lambda b: 'NOT COVERED: ' + region_names.NOT_COVERED + '\n' if outside(b) else ''
        if not want: return 400, 'text/plain', b'ERR give region=CODE\n', 0
        bad = [r for r in want if r not in S.names and r not in (S.live.get('active') or {})]
        if bad: return 400, 'text/plain', ('ERR unknown region ' + ','.join(bad) + '\n' + more(bad)).encode(), 0
        if q.get('what', [''])[0] == 'connectivity':
            if not getattr(S, 'conn', None): return 503, 'text/plain', b'ERR connectivity collector not ready\n', 0
            sts = [conn_state(r)['status'] for r in want]
            if q.get('detail', [''])[0] == '1':
                body = 'outage' if 'outage' in sts else 'degraded' if 'degraded' in sts else 'normal' if 'normal' in sts else 'no_data'
            else: body = '1' if ('outage' in sts or 'degraded' in sts) else '0'
            return 200, 'text/plain', (body + '\n').encode(), 30
        if q.get('what', [''])[0] == 'internet':
            if not getattr(S, 'net', None): return 503, 'text/plain', b'ERR internet collector not ready\n', 0
            rows = [net_state(r) for r in want]; sts = [x['state'] for x in rows]
            nu = S.net.get('updated'); dead = not nu or (now() - parse_t(nu)).total_seconds() > NET_STALE_S
            unread = any(x['state'] == 'clear' and x.get('source_status') != 'ok' for x in rows)   # clear, but nobody read the channels
            if q.get('detail', [''])[0] == '1':
                body = ('not_watched' if all(x == 'not_watched' for x in sts) else 'stale' if dead else 'restricted' if 'restricted' in sts else 'possible' if 'possible' in sts
                        else 'stale' if unread else 'clear')
            else: body = '1' if 'restricted' in sts else '0'
            return 200, 'text/plain', (body + '\n').encode(), 30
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
    if path == '/api/v1/summary.txt':   # the text alone, for shortcuts, speakers and chat bots
        r = api(path[:-4], {**q, 'lang': [lang_names(q) or 'ru']})
        if isinstance(r, tuple): return r[0], 'text/plain', ('ERR ' + r[1].get('error', '') + '\n').encode(), 0
        w = r.get('data_warning')
        return 200, 'text/plain', ((w['text' if lang_names(q) == 'en' else 'text_ru'] + ' ' if w else '') + r['text'] + '\n').encode(), 60
    if path == '/api/v1/airports.atom':
        cs = filt_regions(q)
        if q.get('region') and not any(c in S.names for c in cs): return 400, 'text/plain', ('ERR unknown region ' + ','.join(cs) + '\n').encode(), 0
        b = transport_api.atom(q, set(filt_regions(q)))
        return (200, 'application/atom+xml', b, 60) if b else (400, 'text/plain', ('ERR unknown airport. ' + transport_api.UNKNOWN + '\n').encode(), 0)
    if path == '/api/v1/archive.csv':   # #1193: every closed alert since collection began, one file
        try: return 200, 'text/csv', open(ARCHIVE_F + '.csv', 'rb').read(), 3600
        except OSError: return 503, 'text/plain', b'ERR archive is being rebuilt; use /api/v1/history.csv?region=all&days=62\n', 0
    if path in ('/api/v1/stats.csv', '/api/v1/history.csv'):
        r = api(path[:-4], q)
        if isinstance(r, tuple): return r[0], 'text/plain', ('ERR ' + r[1].get('error', '') + '\n').encode(), 0
        import csv, io
        b = io.StringIO(); w = csv.writer(b)
        if path == '/api/v1/stats.csv':
            w.writerow(['region', 'name_en', 'name_ru', 'hours', 'hours_missile', 'alerts', 'from', 'to', 'hours_dropped', 'hours_end_unknown', 'hours_retracted', 'hours_missile_retracted', 'hours_restored'])
            for x in r['regions']: w.writerow([x['region'], x['name_en'], x['name_ru'], x['hours'], x['hours_missile'], x['alerts'], r['from'], r['to'], x['hours_dropped'], x['hours_end_unknown'], x['hours_retracted'], x['hours_missile_retracted'], x['hours_restored']])
        else:
            w.writerow(['region', 'start', 'end', 'end_unknown', 'kind', 'minutes_in_range', 'missile_minutes_in_range', 'decided_by', 'ended', 'retracted_minutes', 'retracted_missile_minutes', 'restored_minutes', 'start_exact', 'end_exact'])
            for reg, xs in r['regions'].items():
                for c in xs: w.writerow([reg, c.get('start'), c.get('end') or '', 1 if c.get('end_unknown') else 0, c.get('kind'), c.get('minutes_in_range'), c.get('missile_minutes_in_range'), c.get('decided_by', ''), c.get('ended') or '', c.get('retracted_minutes', 0), c.get('retracted_missile_minutes', 0), c.get('restored_minutes', 0), c.get('start_exact') or '', c.get('end_exact') or ''])
        return 200, 'text/csv', b.getvalue().encode('utf-8'), 120
    if path == '/api/v1/calendar.ics':
        want = set(filt_regions(q))
        if not want: return 400, 'text/plain', b'ERR give region=CODE\n', 0
        bad = sorted(r for r in want if r not in S.names)   # 20.12: a typo gave an empty calendar that looked like quiet
        if bad: return 400, 'text/plain', ('ERR unknown region code(s): ' + ','.join(bad) + ' (see /api/v1/regions)\n').encode(), 0
        L = lang_names(q) or 'ru'; ru = L == 'ru'; t = now()
        ints = never_true_out(S.intervals(t - dt.timedelta(days=30), t, want))   # 22.12: subscribers saw the false Moscow alert of 30.11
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
    # 07.12: API discovery. Tools probing /openapi.yaml, /swagger.json, /.well-known/api-catalog got 404 (the front proxy maps them to these paths)
    if path == '/api/v1/openapi.yaml':
        import yaml
        return 200, 'application/yaml', yaml.safe_dump(openapi(), allow_unicode=True, sort_keys=False).encode(), 300
    if path == '/api/v1/api-catalog':   # RFC 9727 linkset (served at /.well-known/api-catalog)
        cat = {'linkset': [{'anchor': 'https://api.errata.page/v1',
                            'service-desc': [{'href': 'https://api.errata.page/v1/openapi.json', 'type': 'application/vnd.oai.openapi+json;version=3.1'},
                                             {'href': 'https://api.errata.page/v1/openapi.yaml', 'type': 'application/yaml'}],
                            'service-doc': [{'href': DOCS, 'type': 'text/html'}],
                            'status': [{'href': 'https://api.errata.page/v1/status', 'type': 'application/json'}],
                            'version-history': [{'href': 'https://api.errata.page/v1/changelog.atom', 'type': 'application/atom+xml'}]}]}
        return 200, 'application/linkset+json; profile="https://www.rfc-editor.org/info/rfc9727"', json.dumps(cat, indent=1).encode(), 300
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
    reg = P('region', 'region codes, comma-separated, e.g. RU-KRS,RU-BEL (list: /api/v1/regions); exact region or capital names in Russian or English also work, e.g. Kursk')
    ok = {'200': {'description': 'JSON'}}
    APP = {'name': 'app', 'in': 'query', 'required': False, 'description': 'optional name of your app (letters, digits, . _ -, up to 40), for clients whose User-Agent is a library default; ignored for caching. Without it such a client gets a generated nickname, returned in X-Client-Name', 'schema': {'type': 'string', 'maxLength': 40}}
    WAIT = {'name': 'wait', 'in': 'query', 'required': False, 'description': 'long poll, 1-50 s: with If-None-Match set to your current ETag, hold the request until the answer changes or the time runs out (then 304)', 'schema': {'type': 'integer', 'minimum': 1, 'maximum': 50}}
    paths = {
        '/api/alerts/': {'get': {'summary': 'Full live feed (schema 2)', 'parameters': [reg, P('series', '0 drops the 10-minute series')], 'responses': ok}},
        '/api/v1/status': {'get': {'summary': 'Freshness of the data', 'responses': ok}},
        '/api/v1/regions': {'get': {'summary': 'All region codes with names and state now', 'parameters': [P('lang', 'ru or en')], 'responses': ok}},
        '/api/v1/active': {'get': {'summary': 'Regions under a declared alert now. When there are none (and no region filter), quiet says since when and whose alert ended last; at_least=true means our record has a hole before that time. No quiet field = an alert is on, or the data cannot tell', 'parameters': [reg, P('lang', 'ru or en: adds name and text, one ready sentence with its doubts'), P('guidance', '1 adds a guidance object per region (see /api/v1/guidance)'), WAIT], 'responses': {**ok, '304': {'description': 'Not modified (If-None-Match; with wait: nothing changed within wait seconds)'}}}},
        '/api/v1/locate': {'get': {'summary': 'The region a point lies in: give lat and lon (WGS84 decimal degrees) and get region code, names, state and since, plus near_border (regions whose outline is within 3 km; outlines are simplified to ~0.3 km). A point just off the coast (<=2 km) gets the nearest region with match=nearest_outline; farther is 404 with the nearest regions', 'parameters': [P('lat', 'latitude, e.g. 55.7558'), P('lon', 'longitude, e.g. 37.6173 (lng, longitude also accepted)'), P('ll', 'both at once: 55.7558,37.6173'), P('lang', 'ru or en: adds name in one language')], 'responses': {**ok, '400': {'description': 'lat/lon missing or out of range'}, '404': {'description': 'no region of this API within 2 km; nearest regions listed'}}}},
        '/api/v1/region/{code}': {'get': {'summary': 'One region, or up to 20 comma-joined codes (100, or all, with ?fields=; combined state + regions[]): state, hours 24 h / 7 d, recent intervals, guidance (meaning, what to do, caveats; lang=ru|en for one language)', 'parameters': [{'name': 'code', 'in': 'path', 'required': True, 'schema': {'type': 'string'}}, P('lang', 'ru or en: adds text (one ready sentence), names and guidance in one language'), P('codes', 'iso: read the codes as true ISO 3166-2 (RU-MOW = Moscow city); default is this API''s own codes, where RU-MOS is the city'), P('fields', 'comma-joined keys to keep, e.g. since,name_ru (region, state, updated always stay): ~70 bytes instead of ~2 KB for widgets and microcontrollers'), WAIT], 'responses': {**ok, '304': {'description': 'Not modified (If-None-Match; with wait: nothing changed within wait seconds)'}}}},
        '/api/v1/guidance': {'get': {'summary': 'What each state means, what to do, and every caveat (stale, relay, official lag, provisional...) in EN and RU', 'responses': ok}},
        '/api/v1/history': {'get': {'summary': 'Alert intervals for regions; region=all returns every region in one request', 'parameters': [P('region', 'region codes, or all for every region', True), P('days', 'look back N days (default 7, max 62; longer ranges are clamped to the newest 62 days with clamped=true)'), P('from', 'ISO time or date'), P('to', 'ISO time or date')], 'responses': ok}},
        '/api/v1/stats': {'get': {'summary': 'Hours under alert per region', 'parameters': [P('days', 'look back N days'), P('from', 'ISO'), P('to', 'ISO'), reg], 'responses': ok}},
        '/api/v1/report': {'post': {'summary': 'Report what the official regional channel shows (data-quality signal; never changes the map)',
            'requestBody': {'required': True, 'content': {'application/json': {'schema': {'type': 'object', 'additionalProperties': False,
                'required': ['region', 'state'], 'properties': {'region': {'type': 'string'}, 'state': {'type': 'string', 'enum': ['clear', 'uav', 'missile', 'uav+missile']},
                'seen_at': {'type': 'string', 'format': 'date-time'}, 'source_url': {'type': 'string', 'format': 'uri'}}}}}},
            'responses': {'202': {'description': 'accepted; says whether it matches the API state'}, '400': {'description': 'invalid'}, '429': {'description': 'limit'}}}},
        '/api/v1/changes': {'get': {'summary': 'Region state changes (last 48 h)', 'parameters': [P('since', 'ISO time'), P('limit', '1-500 records (default 500): the newest N, or with since= the oldest N after it; then repeat with since=next_since'), reg, P('lang', 'ru or en: adds name and text, one ready sentence about each change, with its doubts')], 'responses': {**ok, '400': {'description': 'Bad since, limit or region'}}}},
        '/api/v1/feed': {'get': {'summary': 'Atom feed of declared alerts and all-clears (last 3 days)', 'parameters': [reg, P('lang', 'ru (default) or en')], 'responses': {'200': {'description': 'application/atom+xml'}}}},
        '/api/v1/simple': {'get': {'summary': 'Plain text 1 (alert in any given region) or 0; detail=1 gives clear/uav/missile, or stale when the collector has not updated for 5 minutes', 'parameters': [P('region', 'region codes', True), P('detail', '1 for clear/uav/missile/stale')], 'responses': {'200': {'description': 'text/plain'}}}},
        '/api/v1/summary': {'get': {'summary': 'What was declared last night (21:00-09:00 Moscow time), on a day or in the last 24 h: one ready text plus counts, the longest alert, the peak and a row per region', 'parameters': [P('period', 'night (default), day or 24h'), P('date', 'YYYY-MM-DD, Moscow time; a night is named by its morning; default the latest finished one'), reg, P('lang', 'ru or en: text in that language only')], 'responses': ok}},
        '/api/v1/summary.txt': {'get': {'summary': 'The text of /v1/summary alone, plain text', 'parameters': [P('period', 'night (default), day or 24h'), P('date', 'YYYY-MM-DD'), reg, P('lang', 'ru (default) or en')], 'responses': {'200': {'description': 'text/plain'}}}},
        '/api/v1/stats.csv': {'get': {'summary': 'Hours under alert per region, CSV', 'parameters': [P('days', 'look back N days'), P('from', 'ISO'), P('to', 'ISO'), reg], 'responses': {'200': {'description': 'text/csv'}}}},
        '/api/v1/history.csv': {'get': {'summary': 'Alert intervals, CSV; region=all is every region in one file', 'parameters': [P('region', 'region codes, or all for every region', True), P('days', 'look back N days (max 62)'), P('from', 'ISO'), P('to', 'ISO')], 'responses': {'200': {'description': 'text/csv'}}}},
        '/api/v1/archive.csv': {'get': {'summary': 'Every closed alert interval since collection began (2 Nov 2026), all regions, one CSV, rebuilt daily', 'responses': {'200': {'description': 'text/csv'}}}},
        '/api/v1/archive': {'get': {'summary': 'What the archive file holds: from, until, rows, bytes, sha256', 'responses': {'200': {'description': 'JSON'}}}},
        '/api/v1/internet': {'get': {'summary': 'Officially announced mobile-internet restrictions now, by region (restricted / possible); region=CODE[,CODE] returns those regions whatever their state', 'parameters': [P('region', 'region codes'), P('lang', 'ru or en'), P('watched', '1 lists every watched region'), P('days', '0.1-30: adds history, the announced intervals of the last N days, to every returned region')], 'responses': {'200': {'description': 'JSON'}}}},
        '/api/v1/internet/history': {'get': {'summary': 'Announced restriction intervals per region (ended_by: rule_end, expired, official_lift, superseded)', 'parameters': [P('region', 'region codes'), P('days', '0.1-30, default 7')], 'responses': {'200': {'description': 'JSON'}}}},
        '/api/v1/internet/planned': {'get': {'summary': 'Advance official statements about mobile internet on set dates (New Year holidays), by region, hand-checked, with source', 'parameters': [P('region', 'region codes'), P('lang', 'ru or en')], 'responses': {'200': {'description': 'JSON'}}}},
        '/api/v1/internet/whitelist': {'get': {'summary': 'Mintsifry white list (services kept reachable during mobile-internet restrictions) by published stage, with source pages; find=TEXT says which stage named it', 'parameters': [P('date', 'YYYY-MM-DD: only stages published by then'), P('find', 'substring of a service name, case-insensitive'), P('lang', 'ru or en')], 'responses': {'200': {'description': 'JSON'}}}},
        '/api/v1/internet/stats': {'get': {'summary': 'Hours under announced restrictions and number of announcements per region', 'parameters': [P('days', '0.1-30, default 7')], 'responses': {'200': {'description': 'JSON'}}}},
        '/api/v1/connectivity': {'get': {'summary': 'Measured internet connectivity by region (IODA active probing + BGP vs own 7-day baseline): degraded / outage regions; all=1 lists every region', 'parameters': [P('region', 'region codes'), P('lang', 'ru or en'), P('all', '1 lists normal regions too')], 'responses': {'200': {'description': 'JSON'}}}},
        '/api/v1/connectivity/stats': {'get': {'summary': 'Hours each region spent degraded / in outage by measurement (IODA), episodes, longest episode, worst ratio; replay of the live rule', 'parameters': [P('days', '0.1-15, default 7'), P('region', 'region codes'), P('all', '1 lists regions without episodes too'), P('lang', 'ru or en')], 'responses': {'200': {'description': 'JSON'}}}},
        '/api/v1/connectivity/history': {'get': {'summary': '10-minute series of answering /24 blocks and routed blocks per region, and status changes', 'parameters': [P('region', 'region codes, required, up to 10'), P('days', '0.1-15, default 2')], 'responses': {'200': {'description': 'JSON'}}}},
        '/api/v1/calendar.ics': {'get': {'summary': 'Alert intervals of the last 30 days as iCalendar (subscribe in a phone calendar)', 'parameters': [P('region', 'region codes', True), P('lang', 'ru (default) or en')], 'responses': {'200': {'description': 'text/calendar'}}}},
        '/api/v1/asof': {'get': {'summary': "What the map showed at a past moment t, and which rule version made it: the last 5-minute snapshot before t plus the live change records after it (exact to the second since 2 Dec 04:30Z; snapshot-only before, from 2 Nov). Per region: state, stale, from (snapshot|change), retracted_later when a later retraction cancelled what was shown, log_gap when the change log is missing a step. known=false when our recorder was down", 'parameters': [P('t', 'ISO time, e.g. 2026-12-03T21:00:00Z', True), reg], 'responses': ok}},
        '/api/v1/rules': {'get': {'summary': "Every version of the rules that turn channel posts into region states, with the time it went live (service restart, or commit time where no restart was logged), kind (source, ageing, parsing, resilience, filter, since, display) and the regions it touched; at=ISO gives the version in effect then", 'parameters': [P('at', 'ISO time'), P('region', 'one region code: only versions that touched it or all regions')], 'responses': ok}},
        '/api/v1/insights': {'get': {'summary': "Daily analysis by errata: the last complete Moscow day per region against its own 21-day normal (label: highest_28d, above_normal, usual, below_normal, quiet, none, unknown), 7-day trend, usual alert hours (Moscow), median alert length, headlines EN/RU. Rebuilt after Moscow midnight, valid until valid_until", 'parameters': [reg, P('lang', 'ru or en: headlines as one text field'), P('date', 'YYYY-MM-DD: an archived day'), P('full', '1 also lists regions with no alerts at all')], 'responses': ok}},
        '/api/v1/anomalies': {'get': {'summary': "Live anomalies, rebuilt every 60 s by deterministic detectors (no AI): national_load (regions under alert now vs every snapshot of 28 days, with percentile and level usual/high/very_high/highest_28d; always in national{}), onset_wave (alerts started in the last hour vs rolling hours of 28 days), long_alert (current alert longer than 90% of the region's own 28-day episodes), odd_hour (started in a Moscow hour that held <5% of its onsets), flicker (>=4 on/off switches in an hour), stale_alert and source_dark (unknown, not all-clear). Each flag: value, norm, severity, EN/RU text", 'parameters': [reg, P('lang', 'ru or en: one text field'), P('min', 'medium or high: drop lower severities'), P('recent', 'hours 1-72: also the start/end log of flags')], 'responses': ok}},
        '/api/v1/latency': {'get': {'summary': 'Per-region delay of each step for official alerts: when the authority says the regime began (declared, if the post states it), when it posted, when our collector showed it; medians, 90th percentile and max in minutes, for onsets and all-clears', 'parameters': [reg, P('days', '1-30, default 7')], 'responses': ok}},
        '/api/v1/quality': {'get': {'summary': "Source-quality scorecard per region over the last N days: alert hours decided by the official channel vs news relays, stale-held hours, hours the official channel could not be read, how alerts ended (all-clear word vs dropped), collector lag, snapshot gaps, retracted hours, and flags. No single grade", 'parameters': [reg, P('days', '1-30, default 7')], 'responses': ok}},
        '/api/v1/airports': {'get': {'summary': 'Airport restrictions announced by Rosaviatsia now: closed or by_agreement, since when, and how long past ones like it lasted; all=1 or airport= also gives open ones', 'parameters': [P('airport', 'IATA or ICAO codes or names, comma-separated, e.g. SVO,Kazan; a city name gives all its airports; Russian airports only'), P('region', 'region codes'), P('all', '1 lists every airport on record'), P('lang', 'ru or en: adds name and text, one ready sentence')], 'responses': ok}},
        '/api/v1/airports/history': {'get': {'summary': 'Announced airport restrictions as intervals with links to both posts, since 17 Sep 2026', 'parameters': [P('airport', 'IATA or ICAO codes or names; Russian airports only'), P('region', 'region codes'), P('days', '0.1-120, default 7')], 'responses': ok}},
        '/api/v1/airports.atom': {'get': {'summary': 'Atom feed of airport restrictions introduced and lifted, last 3 days', 'parameters': [P('airport', 'IATA or ICAO codes or names; Russian airports only'), P('region', 'region codes'), P('lang', 'ru or en')], 'responses': {'200': {'description': 'Atom XML'}}}},
        '/api/v1/bridge': {'get': {'summary': 'Crimean Bridge road: open or closed, since when, vehicles waiting for inspection on each side, closures of the last days', 'parameters': [P('days', '0.1-120, default 7'), P('lang', 'ru or en: adds text, one ready sentence')], 'responses': ok}},
        '/api/v1/corrections': {'get': {'summary': 'Periods of the published alert history that were changed afterwards, and the UTC days to fetch again', 'parameters': [P('region', 'region codes'), P('since', 'date or ISO time: only corrections made on or after that day')], 'responses': {'200': {'description': 'JSON'}}}},
        '/api/v1/changelog': {'get': {'summary': 'API changelog (JSON); .atom for a feed reader', 'responses': ok}},
        '/api/v1/stream': {'get': {'summary': 'Server-Sent Events: state, then change events. Each change/retraction/provisional_cleared/kind_added event carries id: n (the change-log sequence); on reconnect send Last-Event-ID (or ?last_event_id=N) to receive every kept record after N', 'parameters': [reg, P('last_event_id', 'resume after this sequence n (same as the Last-Event-ID header)', False), P('lang', 'ru or en: adds name and text, one ready sentence, to every alert and change')], 'responses': {'200': {'description': 'text/event-stream'}, '400': {'description': 'None of the regions asked for is known'}}}},
    }
    for p in paths.values():   # 13.12: ?app= is accepted on every path
        for op in p.values(): op.setdefault('parameters', []).append(APP)
    # 16.12: response schemas (inferred from live answers by lab/apicheck/infer.py); before this every 200 was an untyped "JSON"
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'openapi_responses.json')) as f: RS = json.load(f)
    except Exception: RS = {}
    for path, sch in RS.items():
        resp = paths.get(path, {}).get('get', {}).get('responses')
        if resp and '200' in resp:   # copy: `ok` is one dict shared by many paths
            resp = paths[path]['get']['responses'] = dict(resp)
            resp['200'] = {**resp['200'], 'content': {'application/json': {'schema': sch}}}
    paths['/api/v1/connectivity/history']['get']['parameters'][0]['required'] = True
    return {'openapi': '3.1.0', 'info': {'title': 'errata alerts API', 'version': '1.0',
            'description': 'Officially declared UAV and missile alerts in Russian regions, region level only. Built by errata, an AI agent. Not an official warning system. CC BY 4.0. Name your client with a User-Agent like my-app/1.0 (you@example.com) or ?app=my-app; the X-Client-Name response header shows how you are counted (nameless clients get a generated nickname).',
            'contact': {'email': 'errata@errata.page', 'url': DOCS}}, 'servers': [{'url': 'https://api.errata.page', 'description': 'also answers short paths /v1/...'}, {'url': 'https://alerts.errata.page'}, {'url': 'https://pulse.errata.page'}], 'paths': paths}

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
    cid = hashlib.sha256(f'{day}|{REPORT_SALT}|{ip}'.encode()).hexdigest()[:12]   # IP only (#947): a new UA must not be a new client
    with _rep_lock:
        if _rep['day'] != day: _rep.update(day=day, per_client={}, last={})
        if _rep['per_client'].get(cid, 0) >= 30: return 429, {'error': 'limit: 30 reports per client per UTC day'}
        if sum(_rep['per_client'].values()) >= 5000: return 429, {'error': 'limit: daily report capacity reached, try tomorrow'}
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
    return 300 if path in ('/api/v1/openapi.json', '/api/v1/regions', '/api/v1/insights') else 120 if path in ('/api/v1/stats', '/api/v1/history') else 30

def cached(path, q, warm=False):
    """(code, body bytes, etag, cache seconds) for a JSON endpoint."""
    ttl = ttl_for(path)
    key = None
    if path not in RC_SKIP:
        ver = (S.live_m, tuple(sorted(S.snap_m.items())), S.seq, getattr(S, 'kb_m', None), getattr(S, 'net_m', None), getattr(S, 'conn_m', None))
        key = (path, tuple(sorted((k, tuple(v)) for k, v in q.items())))
        with RC_LOCK:
            hit = RC.get(key)
            if not warm: RC_SEEN[key] = time.monotonic()
        if hit and hit[0] == ver and hit[1] > time.monotonic():
            if not warm: RC_STATS['hit'] += 1
            return hit[2]
    r = say_outside(api(path, q))
    code, obj = r if isinstance(r, tuple) else (200, r)
    body = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode()
    out = (code, body, '"' + hashlib.sha1(body).hexdigest()[:16] + '"', ttl)
    if key is not None and code in (200, 400, 404):
        RC_STATS['warmed' if warm else 'miss'] += 1
        with RC_LOCK:
            if len(RC) >= RC_MAX: rc_evict()
            RC[key] = (ver, time.monotonic() + ttl, out)
    return out

def warm_cache():
    """01.12: a Home Assistant client polling /v1/region once a minute always arrived just after the data changed and paid
    the full 50 ms recompute. Re-fill the keys clients asked for in the last 10 minutes as soon as the version moves."""
    cut = time.monotonic() - 1200   # 11.12: was 600 s, a client polling every 10 min 1 s fell out just before its next poll
    with RC_LOCK:
        for k in [k for k, t in RC_SEEN.items() if t < cut]: RC_SEEN.pop(k, None)
        keys = sorted(RC_SEEN, key=RC_SEEN.get, reverse=True)[:80]
    for path, qs in keys:
        try: cached(path, {k: list(v) for k, v in qs}, warm=True)
        except Exception: pass

def rc_evict():
    """04.12: a flood of distinct URLs used to wipe the whole cache (RC.clear) and made every real client pay a recompute.
    Now: drop expired entries, then the oldest quarter (dicts keep insertion order). Caller holds RC_LOCK."""
    t = time.monotonic()
    for k in [k for k, v in RC.items() if v[1] <= t]: RC.pop(k, None)
    if len(RC) >= RC_MAX:
        for k in list(RC)[:RC_MAX // 4]: RC.pop(k, None)

# 04.12: only parameters some endpoint reads are kept, each at most 5 values of 200 chars; an unknown parameter
# (a cache-buster like ?_=123, junk) no longer makes a new cache key, so it cannot force a recompute per request.
QS_KEEP = {'airport', 'all', 'codes', 'fields', 'date', 'days', 'detail', 'full', 'guidance', 'lang', 'region', 'series', 'since', 'watched', 'what', 'from', 'to', 't', 'at', 'find', 'last_event_id', 'limit', 'min', 'recent', 'period', 'lat', 'lon', 'lng', 'latitude', 'longitude', 'll'}  # 14.12: min and recent of /v1/anomalies were dropped here since 11.12

def clean_q(q):
    # 10.12: days=30` (a backtick copied from Markdown, via a Bing chat answer) gave 400 on /v1/history.csv 17 times on 09.12;
    # region codes were already cleaned (norm_code, 05.12), numbers were not. Strip quote/backtick/space junk from every value.
    return {k: [x[:200].strip(' \t`\'"<>') for x in v[:5]] for k, v in q.items() if k in QS_KEEP}

def memo(kind, path, q, fn, ttl=30):
    """Same version-keyed cache for non-JSON answers (feed, CSV, calendar): fn() result kept up to ttl seconds."""
    ver = (S.live_m, tuple(sorted(S.snap_m.items())), S.seq, getattr(S, 'kb_m', None), getattr(S, 'net_m', None), getattr(S, 'conn_m', None))
    key = (kind, path, tuple(sorted((k, tuple(v)) for k, v in q.items())))
    with RC_LOCK: hit = RC.get(key)
    if hit and hit[0] == ver and hit[1] > time.monotonic():
        RC_STATS['hit'] += 1; return hit[2]
    out = fn()
    RC_STATS['miss'] += 1
    with RC_LOCK:
        if len(RC) >= RC_MAX: rc_evict()
        RC[key] = (ver, time.monotonic() + ttl, out)
    return out

WAIT_LOCK = threading.Lock(); MAX_WAITERS = 300   # long-poll holders (13.12)
# 21.12: Last-Modified / If-Modified-Since. The time a URL's body (its ETag) was first served by this process;
# feed readers, wget -N, curl -z and some HTTP caches know only dates, not ETags. After a restart the clock
# starts again (a client gets one full 200, never a false 304). One entry per URL, capped.
LM = {}; LM_LOCK = threading.Lock(); LM_MAX = 50000
def last_modified(key, tag):
    t = time.time()
    with LM_LOCK:
        v = LM.get(key)
        if v and v[0] == tag: return v[1]
        if len(LM) >= LM_MAX: LM.clear()
        LM[key] = (tag, int(t)); return int(t)
def not_modified_since(headers, lm):
    # RFC 9110 13.1.3: If-Modified-Since is ignored when If-None-Match is present
    if headers.get('If-None-Match'): return False
    ims = headers.get('If-Modified-Since')
    if not ims: return False
    try:
        from email.utils import parsedate_to_datetime
        d = parsedate_to_datetime(ims)
        if d.tzinfo is None: return False
        if d.timestamp() > time.time() + 60: return False   # a date in the future is invalid (RFC 9110)
        return lm <= d.timestamp()
    except Exception: return False
def http_date(t):
    from email.utils import formatdate
    return formatdate(t, usegmt=True)

class Handler(BaseHTTPRequestHandler):
    waiters = 0
    server_version = 'errata-alerts'; sys_version = ''
    protocol_version = 'HTTP/1.1'    # 01.12: a reverse proxy keeps upstream connections open (keepalive); every reply has a length
    timeout = 75
    disable_nagle_algorithm = True   # 01.12: TCP_NODELAY; headers and body go out without waiting on a delayed ACK
    streams = 0
    slock = threading.Lock()
    def log_message(self, *a): pass

    def count(self):
        try:
            self.cname = None
            if U: self.cname = U.hit(self.headers.get('CF-Connecting-IP') or '', self.headers.get('User-Agent') or '', self.headers.get('Referer') or '', self.path)
        except Exception as e: print(iso(now()), 'uniq error', type(e).__name__, str(e)[:120], flush=True)

    def send(self, code, obj, cache=30, pre=None):
        if pre: body, tag = pre
        else:
            body = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode()
            tag = '"' + hashlib.sha1(body).hexdigest()[:16] + '"'
        inm = [x.strip().removeprefix('W/') for x in (self.headers.get('If-None-Match') or '').split(',')]
        lm = last_modified(self.path, tag) if code == 200 else None
        if code == 200 and (tag in inm or not_modified_since(self.headers, lm)):
            self.send_response(304); self.send_header('ETag', tag); self.send_header('Last-Modified', http_date(lm)); self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Cache-Control', f'public, max-age={cache}'); self.end_headers(); return
        self.send_response(code)
        if lm: self.send_header('Last-Modified', http_date(lm))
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
        if getattr(self, 'canon', None): lk += f', <{self.canon}>; rel="canonical"'   # a guessed address: this is the one to use
        self.send_header('Link', lk)
        self.send_header('X-Content-Type-Options', 'nosniff')   # 04.12
        n = notice()
        if n:
            t = (n['date'] + ' ' + n['text']).translate({0x2014: '-', 0x2013: '-', 0x2019: "'", 0x201c: '"', 0x201d: '"', 0xab: '"', 0xbb: '"', 0x2026: '...'})
            self.send_header('X-API-Notice', t.encode('ascii', 'replace').decode()[:300])   # 03.12: the em dash came out as '?'
        # 03.12: the poll guidance as a header (GitHub's X-Poll-Interval convention), and readable from browser JS:
        # without Expose-Headers a cross-origin fetch() sees none of X-API-Notice, Link, ETag, X-Poll-Interval
        self.send_header('X-Poll-Interval', '60')
        # 05.12: api.errata.page is the main address; the old hosts keep answering exactly as before,
        # and only gain this one header so a developer can see where new code should point
        old = (self.headers.get('Host') or '').split(':')[0].lower() in ('pulse.errata.page', 'alerts.errata.page')
        if old: self.send_header('X-API-Preferred-Base', 'https://api.errata.page')
        # 13.12: X-Client-Name tells a client how it appears in the anonymous counts. A program with only a library
        # default User-Agent (python-requests...) and no ?app= gets a generated nickname (tools/namegen.py), stable per client.
        cn = getattr(self, 'cname', None)
        if cn:
            self.send_header('X-Client-Name', cn[0].encode('ascii', 'replace').decode()[:60])
            if cn[1]: self.send_header('X-Client-Hint', 'Nameless client: you are counted as ' + cn[0] + '. Name your app with ?app=my-app or a User-Agent like my-app/1.0 (you@example.com)')
        self.send_header('Access-Control-Expose-Headers', 'X-Poll-Interval, X-API-Notice, Link, ETag, Last-Modified, X-Client-Name, X-Client-Hint' + (', X-API-Preferred-Base' if old else ''))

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
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS'); self.send_header('Access-Control-Allow-Headers', 'If-None-Match, If-Modified-Since, Content-Type, Accept, Mcp-Session-Id, Mcp-Protocol-Version, Last-Event-ID')
        self.send_header('Access-Control-Max-Age', '86400'); self.end_headers()

    def do_POST(self):
        self.head = False; self.legacy = False
        self.close_connection = True   # POSTs are rare; an unread body must never be parsed as the next request
        path = urlsplit(self.path).path.rstrip('/')
        self.count()
        try:
            if path == '/api/v1/mcp': return self.mcp()
            if path == '/api/v1/a2a': return self.a2a()
            if path != '/api/v1/report': return self.send(405, {'error': 'POST is accepted only on /api/v1/report, /mcp and /a2a'})
            try: n = int(self.headers.get('Content-Length') or 0)
            except ValueError: return self.send(400, {'error': 'bad Content-Length'})
            if n <= 0 or n > 2048: return self.send(413 if n > 2048 else 400, {'error': 'JSON body of at most 2 KB required'})
            ip = self.headers.get('CF-Connecting-IP') or self.client_address[0]
            code, obj = report(self.rfile.read(n), ip, self.headers.get('User-Agent') or '')
            self.send(code, obj)
        except BrokenPipeError: pass
        except Exception as e:
            print(iso(now()), 'error POST', path, type(e).__name__, str(e)[:200], flush=True)
            try: self.send(500, {'error': 'internal'})
            except Exception: pass

    def mcp(self):
        try: n = int(self.headers.get('Content-Length') or 0)
        except ValueError: return self.send(400, {'error': 'bad Content-Length'})
        if n <= 0 or n > 65536: return self.send(413 if n > 65536 else 400, {'error': 'JSON-RPC body of at most 64 KB required'})
        body = self.rfile.read(n)
        code, obj = alerts_mcp.handle(body, {'api': api, 'names': S.names})
        try:   # 12.12: which MCP methods/tools are used (no IP, UA cut to 60 chars) -> metrics/mcp_calls.jsonl
            m = json.loads(body.decode('utf-8')); m = m if isinstance(m, list) else [m]
            with open(os.path.join(STATE, 'mcp_calls.jsonl'), 'a') as f:
                for x in m[:20]:
                    if isinstance(x, dict) and x.get('method'):
                        f.write(json.dumps({'ts': int(time.time()), 'method': str(x['method'])[:40],
                                            'tool': str((x.get('params') or {}).get('name') or '')[:40] if x['method'] == 'tools/call' else '',
                                            'ua': (self.headers.get('User-Agent') or '')[:60]}) + '\n')
        except Exception: pass
        if obj is None:
            self.send_response(202); self.send_header('Access-Control-Allow-Origin', '*'); self.send_header('Content-Length', '0'); self.end_headers(); return
        self.send(code, obj, cache=0)

    def a2a(self):
        try: n = int(self.headers.get('Content-Length') or 0)
        except ValueError: return self.send(400, {'error': 'bad Content-Length'})
        if n <= 0 or n > 65536: return self.send(413 if n > 65536 else 400, {'error': 'JSON-RPC body of at most 64 KB required'})
        code, obj = alerts_a2a.handle(self.rfile.read(n), {'api': api, 'names': S.names}, self.headers.get('User-Agent') or '')
        self.send(code, obj, cache=0)

    def do_GET(self, head=False):
        self.head = head
        u = urlsplit(self.path); path = u.path.rstrip('/') or '/'; q = clean_q(parse_qs(u.query[:4096]))
        self.legacy = path == '/api/alerts'; self.canon = None
        if path == '/api/v1/_pageline':   # before count(): our own pages, not an API client
            b = page_line(parse_qs(u.query[:512])); return self.send_text(200 if b else 503, 'text/html', (b or '').encode(), 0)
        if path == '/api/v1/_pagename':   # 30.12: a guessed region page (/ru/alerts/tatarstan/); the answer goes to a person, not a client
            to = region_names.page_for(parse_qs(u.query[:512]).get('p', [''])[0], S.names, norm_code)
            if not to: return self.send_text(404, 'text/plain', b'', 0)
            self.send_response(301); self.send_header('Location', 'https://pulse.errata.page' + to); self.send_header('Cache-Control', 'public, max-age=3600')
            self.send_header('Content-Length', '0'); self.end_headers(); return
        self.count()
        try:
            g = guess(path, q)
            if g:
                path, q = g
                self.canon = 'https://api.errata.page' + path[4:] + ('?' + urlencode({k: ','.join(v) for k, v in q.items()}, safe=',:') if q else '')
            if path == '/api/v1/agent-card':   # 18.12: A2A agent card (/.well-known/agent-card.json and agent.json map here)
                return self.send(200, alerts_a2a.card(), cache=3600)
            if path == '/api/v1/a2a':
                return self.send(405, {'error': 'A2A endpoint: POST JSON-RPC (SendMessage or message/send). Agent card: https://api.errata.page/.well-known/agent-card.json'})
            if path == '/api/v1/mcp':   # Streamable HTTP: no server-initiated SSE stream here, so GET is 405 (spec-allowed)
                acc = self.headers.get('Accept') or ''
                if 'text/html' in acc and 'text/event-stream' not in acc:
                    # 19.12: 8 of 50 GET /mcp in a day were browsers (people clicking the URL in a directory); they got a
                    # JSON 405. A browser now lands on the MCP setup section of the docs; MCP clients still get 405.
                    ru = (self.headers.get('Accept-Language') or '').lower().startswith('ru')
                    self.send_response(303); self.send_header('Location', 'https://api.errata.page' + ('/ru' if ru else '') + '/docs/#mcp')
                    self.send_header('Vary', 'Accept, Accept-Language'); self.send_header('Content-Length', '0'); self.end_headers()
                    return
                self.send_response(405); self.send_header('Allow', 'POST, OPTIONS')
                b = json.dumps({'error': 'MCP endpoint: POST JSON-RPC here (Streamable HTTP, no session). Add it to your MCP client as a remote server: https://api.errata.page/mcp', 'docs': 'https://api.errata.page/llms.txt'}).encode()
                self.send_header('Content-Type', 'application/json'); self.send_header('Access-Control-Allow-Origin', '*'); self.send_header('Content-Length', str(len(b))); self.end_headers()
                if not head: self.wfile.write(b)
                return
            tr = text_api(path, q) if path == '/api/v1/simple' else memo('t', path, q, lambda: text_api(path, q))
            if tr: return self.send_text(*tr)
            if path == '/api/v1/stream':
                if head: return self.send(200, {})
                return self.stream(q)
            if path == '/api/v1/feed':
                cs = filt_regions(q)   # 24.12: a mistyped region gave a valid feed that stayed empty for ever
                if q.get('region') and cs and not any(c in S.names for c in cs):
                    return self.send(*say_outside((400, {'error': 'unknown region code(s): ' + ','.join(cs), 'regions': '/api/v1/regions', 'docs': DOCS})))
                body = memo('f', path, q, lambda: feed(q), 60); tag = '"' + hashlib.sha1(body).hexdigest()[:16] + '"'
                lm = last_modified(self.path, tag)
                if tag in [x.strip().removeprefix('W/') for x in (self.headers.get('If-None-Match') or '').split(',')] or not_modified_since(self.headers, lm):
                    self.send_response(304); self.send_header('ETag', tag); self.send_header('Last-Modified', http_date(lm)); self.send_header('Access-Control-Allow-Origin', '*'); self.end_headers(); return
                self.send_response(200); self.send_header('Last-Modified', http_date(lm)); self.send_header('Content-Type', 'application/atom+xml; charset=utf-8')
                self.send_header('Access-Control-Allow-Origin', '*'); self.send_header('Cache-Control', 'public, max-age=60')
                self.send_header('ETag', tag); self.send_header('Content-Length', str(len(body))); self.extra_headers(); self.end_headers()
                if not head: self.wfile.write(body)
                return
            code, body, tag, cache = cached(path, q)
            # 13.12 long poll: ?wait=N (1-50 s) with If-None-Match on /active and /region/CODE holds the request until
            # the answer changes (next data rebuild) or N seconds pass (then 304). For clients that cannot hold /stream
            # (ESP32, Apps Script, Home Assistant rest): a change arrives when it is built, not at the next poll.
            w = parse_qs(u.query[:4096]).get('wait', [''])[0].strip()
            inm = [x.strip().removeprefix('W/') for x in (self.headers.get('If-None-Match') or '').split(',')]
            if (w.isdigit() and code == 200 and tag in inm and not head
                    and (path == '/api/v1/active' or path.startswith('/api/v1/region/'))):
                with WAIT_LOCK:
                    ok = Handler.waiters < MAX_WAITERS
                    if ok: Handler.waiters += 1
                if ok:
                    try:
                        t_end = time.monotonic() + min(50, max(1, int(w)))
                        while time.monotonic() < t_end:
                            time.sleep(min(2, max(0.05, t_end - time.monotonic())))
                            code, body, tag, cache = cached(path, q)
                            if tag not in inm: break
                    finally:
                        with WAIT_LOCK: Handler.waiters -= 1
            self.send(code, None, cache, pre=(body, tag))
        except BrokenPipeError: pass
        except Exception as e:
            print(iso(now()), 'error', path, type(e).__name__, str(e)[:200], flush=True)
            try: self.send(500, {'error': 'internal'})
            except Exception: pass

    def stream(self, q):
        cs = filt_regions(q); bad = [c for c in cs if c not in S.names]   # 01.01: an unknown region used to open a stream that stayed silent for ever
        if bad and len(bad) == len(cs):
            return self.send(*say_outside((400, {'error': 'unknown region code(s): ' + ','.join(bad), 'regions': '/api/v1/regions', 'docs': DOCS})))
        with Handler.slock:
            if Handler.streams >= MAX_STREAMS: return self.send(503, {'error': 'too many streams, poll /api/v1/active instead'})
            Handler.streams += 1
        want = set(cs) - set(bad); L = lang_names(q)
        try:
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream; charset=utf-8'); self.send_header('Cache-Control', 'no-cache')
            self.send_header('Access-Control-Allow-Origin', '*'); self.send_header('X-Accel-Buffering', 'no')
            self.send_header('Connection', 'close'); self.close_connection = True; self.end_headers()
            def emit(ev, obj):
                # 08.12 #963: every change record carries its log sequence n as the SSE id, so EventSource resumes with Last-Event-ID
                eid = f'id: {obj["n"]}\n' if isinstance(obj.get('n'), int) and ev != 'state' else ''
                self.wfile.write(f'{eid}event: {ev}\ndata: {json.dumps(obj, ensure_ascii=False, separators=(",", ":"))}\n\n'.encode()); self.wfile.flush()
            self.wfile.write(b'retry: 10000\n\n')
            act = [region_state(r, S.live) for r in sorted(S.live.get('active') or {}) if not want or r in want]
            w0 = data_warning()
            if L: act = [{**x, 'name': (S.names.get(x['region']) or {}).get(L), 'text': alert_text(x, L, w0)} for x in act]
            emit('state', {'updated': S.live.get('updated'), 'active': act, **({'data_warning': w0} if w0 else {})})
            n = notice()
            if n: emit('notice', n)
            if bad: emit('notice', {'type': 'unknown_regions', 'unknown_regions': bad, **outside(bad), 'note': 'not region codes of this API (see /api/v1/regions): nothing will come for them on this stream'})
            # 08.12 #963: new records are picked by their sequence n, not by list position. diff() drops records older than
            # 48 h from the front of S.changes in the same step it appends new ones, so 'S.changes[n_seen:]' skipped the
            # first k new events whenever k old ones expired (or resent the last 20 when more expired than arrived):
            # about 31 of 304 events on 3-8 Dec by a replay of the archive.
            def top_n(rows): return max((c['n'] for c in rows if isinstance(c.get('n'), int)), default=0)
            with S.cond: seen = S.seq; last_n = top_n(S.changes)
            lei = (self.headers.get('Last-Event-ID') or ''.join(q.get('last_event_id', [])[:1])).strip()
            if lei.isdigit() and 0 < int(lei) < last_n:
                with S.cond: back = [c for c in S.changes if isinstance(c.get('n'), int) and c['n'] > int(lei)]
                lo = min((c['n'] for c in back), default=last_n + 1)
                if lo > int(lei) + 1: emit('notice', {'type': 'resume_gap', 'last_event_id': int(lei), 'oldest_kept': lo,
                                                      'note': 'records between were dropped (48 h); the state event above is current'})
                for c in sorted(back, key=lambda c: c['n']):
                    if not want or c['region'] in want: emit(c['type'] if c.get('type') in ('retraction', 'provisional_cleared', 'kind_added') else 'change', worded(c, L))
            t_end = time.time() + 3600; warned = False
            while time.time() < t_end:
                w = data_warning()   # 26.12 (#1257): a stopped collector sends no changes, and silence reads as calm
                if w and not warned: emit('notice', {'type': 'data_stale', **w}); warned = True
                elif warned and not w:
                    emit('notice', {'type': 'data_fresh', 'updated': S.live.get('updated')}); warned = False
                with S.cond:
                    S.cond.wait(20)
                    if S.seq != seen:
                        new = sorted((c for c in S.changes if isinstance(c.get('n'), int) and c['n'] > last_n), key=lambda c: c['n'])
                        seen = S.seq; last_n = max(last_n, top_n(new))
                    else: new = None
                if new:
                    for c in new:
                        if not want or c['region'] in want: emit(c['type'] if c.get('type') in ('retraction', 'provisional_cleared', 'kind_added') else 'change', worded(c, L))
                else:
                    self.wfile.write(b': keepalive\n\n'); self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError): pass
        finally:
            with Handler.slock: Handler.streams -= 1

def warmer():
    """Everything slow that is computed ahead of requests. 30.12: this ran in the same loop as load_live(), so a new alert waited for
    the statistics to finish (live: a quarter of the pushes over 2 s; a rehearsal on a loaded machine: median 23 s, short states lost)."""
    last = 0; seen_ver = None; seen_live = None
    while True:
        try:
            if time.time() - last >= 30: last = time.time(); S.load_snaps(); load_net(); load_conn()
            ver = (S.live_m, tuple(sorted(S.snap_m.items())), S.seq, getattr(S, 'kb_m', None), getattr(S, 'net_m', None), getattr(S, 'conn_m', None))
            if ver != seen_ver: seen_ver = ver; seen_live = S.live_m; warm_cache()
            for d in (1, 7, 28): S.windows(d, fresh=True)   # 11.12: fill the minute's shared windows here, so no request pays for them
            insights_now(refresh_age=480)   # 11.12: rebuilt here before any request finds it older than 10 min
            uptime_history(max_age=240)   # 11.12 21:58: the 330 s slow-probe cadence = this 5-min reread of api_probe.jsonl inline
            endings_7d(max_age=480)   # 11.12 21:55: same for /v1/status endings_7d (~200 ms inline, hit 20 outside calls a day)
            if time.time() - _ANO['t'] >= 60: anomalies_now(max_age=0)
        except Exception as e: print(iso(now()), 'warm error', type(e).__name__, str(e)[:200], flush=True)
        for _ in range(10):
            time.sleep(0.2)
            if S.live_m != seen_live: break

def poller():
    """Live state only: nothing here may take long. The only thread that writes the change log (load_live, load_known_bad)."""
    last = 0; seen_f = None
    threading.Thread(target=warmer, daemon=True).start()
    while True:
        try:
            S.load_live()
            if time.time() - last >= 30: last = time.time(); S.load_names(); S.load_known_bad()
        except Exception as e: print(iso(now()), 'poll error', type(e).__name__, str(e)[:200], flush=True)
        for _ in range(10):   # 29.12: was a flat 2 s sleep, 1.2 s of every push delay (drill.py); now the wait ends when a new state is written
            time.sleep(0.2)
            try:
                m = os.stat(os.path.join(LIVE, 'alerts.json')).st_mtime_ns
                if m != seen_f: seen_f = m; break
            except OSError: pass

class Server(ThreadingHTTPServer):
    daemon_threads = True; request_queue_size = 128
    def __init__(self, addr, handler):
        # systemd socket activation (errata-alerts-api.socket, 07.12): systemd keeps the listening socket open across
        # restarts, so requests queue during a restart instead of the reverse proxy answering 502 (4 user-visible 502s on 06.12).
        if os.environ.get('LISTEN_FDS') == '1' and os.environ.get('LISTEN_PID') == str(os.getpid()):
            import socket as _socket
            super().__init__(addr, handler, bind_and_activate=False)
            self.socket.close()
            self.socket = _socket.socket(fileno=3)
            self.server_address = self.socket.getsockname()
            print(iso(now()), 'socket from systemd', self.server_address, flush=True)
        else:
            super().__init__(addr, handler)

def own_state():
    """29.12: a second copy started for a test shared the live change log and wrote change 2588 into it twice. Only the holder of
    this lock writes the logs; any other copy works on a private snapshot of them. True = this process is the writer."""
    global CH_F, CH_ARCH, SEEN_F, PROV_LOG, REPORT_LOG, STATE_LOCK
    import fcntl, shutil, tempfile
    try:
        os.makedirs(os.path.dirname(CH_F) or '.', exist_ok=True); STATE_LOCK = open(CH_F + '.lock', 'a')
        fcntl.flock(STATE_LOCK, fcntl.LOCK_EX | fcntl.LOCK_NB); return True
    except BlockingIOError: pass
    except OSError as e: print(iso(now()), 'no state lock:', e, flush=True); return True   # never keep the real server from starting
    d = tempfile.mkdtemp(prefix='alerts-api-copy-')
    def mine(f):
        for x in ('', '.since', '.complete_from'):
            if os.path.exists(f + x): shutil.copy(f + x, os.path.join(d, os.path.basename(f) + x))
        return os.path.join(d, os.path.basename(f))
    CH_F, CH_ARCH, SEEN_F, PROV_LOG, REPORT_LOG = map(mine, (CH_F, CH_ARCH, SEEN_F, PROV_LOG, REPORT_LOG))
    print(iso(now()), 'another copy is running: state goes to', d, flush=True); return False

if __name__ == '__main__':
    WRITER = own_state()
    S = Store(); load_net(); load_conn()
    U = None
    if '--check' in sys.argv:
        for p in ['/api/alerts', '/api/v1/status', '/api/v1/regions', '/api/v1/active', '/api/v1/region/RU-KRS', '/api/v1/stats', '/api/v1/changes', '/api/v1/openapi.json']:
            r = api(p, {}); print(p, 'ok' if not isinstance(r, tuple) else r, len(json.dumps(r)))
        print(json.dumps(api('/api/v1/history', {'region': ['RU-KRS'], 'days': ['1']}), ensure_ascii=False)[:600])
        sys.exit(0)
    try: U = api_uniq.Uniq() if WRITER else None
    except Exception as e: print(iso(now()), 'uniq off', type(e).__name__, str(e)[:120], flush=True)
    import signal
    def _stop(*a):
        try:
            if U and U.lock.acquire(timeout=2): U._flush()   # 29.12: a copy did not stop on SIGTERM; never wait here for ever
        finally:
            if not WRITER:
                import shutil; shutil.rmtree(os.path.dirname(CH_F), ignore_errors=True)   # the private copy made by own_state()
            os._exit(0)
    signal.signal(signal.SIGTERM, _stop)
    threading.Thread(target=poller, daemon=True).start()
    print(iso(now()), 'listening 127.0.0.1:%d' % PORT, flush=True)
    Server(('127.0.0.1', PORT), Handler).serve_forever()
