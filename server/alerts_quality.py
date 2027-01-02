"""#958 (06.12): per-region source-quality scorecard for /v1/quality.

How much of a region's alert record over the last N days rests on what kind of source, and how clean it was:
who decided the hours (the region's official channel or news relays), how many hours were held stale (no update
for 4 h), how long the deciding official channel could not be read (snapshot field o), how alerts ended (an
all-clear word vs simply dropped), collector lag against the official post time, snapshot gaps, and hours I later
retracted (known_bad windows). Plain numbers and a few flags; no single grade, because the parts do not add up.

Everything comes from records the API already keeps: 5-minute snapshots (via store.intervals / store.snaps),
the append-only change archive (from 01.12), official_since.tsv, known_bad.tsv. Coverage starts are reported.
"""
import datetime as dt, json, os, statistics

UTC = dt.timezone.utc
ARCH = os.path.join(os.environ.get('ALERTS_STATE_DIR', './state'), 'changes-archive.jsonl')
SNAP_GAP = 15 * 60


def _p(s): return dt.datetime.fromisoformat(s.replace('Z', '+00:00')).astimezone(UTC)
def _iso(t): return t.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')
def _h(m): return round(m / 60, 2)
def _med(xs): return round(statistics.median(xs), 1) if xs else None


def _overlap(a0, a1, b0, b1):
    s, e = max(a0, b0), min(a1, b1)
    return max(0.0, (e - s).total_seconds() / 60)


def build(store, days=7, now_utc=None, arch=ARCH):
    now_utc = now_utc or dt.datetime.now(UTC)
    t0 = now_utc - dt.timedelta(days=days)
    ints = store.intervals(t0, now_utc)
    with store.lock:
        rows = list(store.snaps); dark = dict(getattr(store, 'snap_dark', {}))
        o_since = getattr(store, 'o_since', None); kb = list(getattr(store, 'known_bad', []) or [])
    R = {}
    def reg(r): return R.setdefault(r, {'alert_min': 0.0, 'official_min': 0.0, 'relay_min': 0.0, 'mixed_min': 0.0,
                                         'stale_min': 0.0, 'dark_min': 0.0, 'dark_alert_min': 0.0, 'gap_ends': 0, 'retracted_min': 0.0, 'restored_min': 0.0,
                                         'onsets': 0, 'all_clear': 0, 'dropped': 0, 'ended_stale': 0, 'stale_dropped': 0, 'retractions': 0,
                                         '_lag_on': [], '_lag_off': []})
    # 1. hours and who decided them
    off = {}   # 02.01: only intervals counted as official can give their dark minutes to the relays
    for r, L in ints.items():
        x = reg(r)
        for c in L:
            m = c.get('minutes_in_range', 0); x['alert_min'] += m; x['restored_min'] += c.get('restored_minutes', 0)
            x[{'official': 'official_min', 'relay': 'relay_min'}.get(c.get('decided_by'), 'mixed_min')] += m
            if c.get('end_unknown'): x['gap_ends'] += 1
            s = max(_p(c['start']), t0); e = min(_p(c['end']) if c.get('end') else now_utc, now_utc)
            if c.get('decided_by') == 'official': off.setdefault(r, []).append((s, e))
            for w in kb:
                if r in w['regions']:
                    x['retracted_min'] += _overlap(s, e, _p(w['from_utc']), _p(w['to_utc']))
    # 2. per-tick stale and dark minutes (step to the next snapshot, capped at the gap rule)
    moved = {}
    for i, (t, a) in enumerate(rows):
        if t < t0 or t > now_utc: continue
        nt = rows[i + 1][0] if i + 1 < len(rows) else now_utc
        m = min((nt - t).total_seconds(), SNAP_GAP) / 60
        for r, s in a.items():
            if isinstance(s, str) and s.endswith('*'): reg(r)['stale_min'] += m
        for r in dark.get(t, ()):
            reg(r)['dark_min'] += m
            if r in a: reg(r)['dark_alert_min'] += m
            if r in a and any(s <= t < e for s, e in off.get(r, ())): moved[r] = moved.get(r, 0) + m   # on while its official channel was unread: relays decided this
    for r, x in R.items():   # dark ticks inside an alert the page raised move from official to relay
        mv = min(moved.get(r, 0), x['official_min']); x['official_min'] -= mv; x['relay_min'] += mv
    # 3. the change archive: onsets, how alerts ended, lags
    ch_from = None
    try:
        for line in open(arch):
            try: c = json.loads(line)
            except ValueError: continue
            if not c.get('at') or not c.get('region'): continue
            at = _p(c['at']); ch_from = ch_from or at
            if at < t0 or at > now_utc: continue
            x = reg(c['region'])
            if c.get('type') == 'retraction': x['retractions'] += 1; continue
            if c.get('type'): continue
            if c.get('from') == 'clear' and c.get('to') != 'clear':
                x['onsets'] += 1
                if c.get('posted_at'): x['_lag_on'].append((at - _p(c['posted_at'])).total_seconds() / 60)
            elif c.get('to') == 'clear':
                if c.get('ended') == 'all_clear':
                    x['all_clear'] += 1
                    if c.get('cleared_at'): x['_lag_off'].append((at - _p(c['cleared_at'])).total_seconds() / 60)
                elif c.get('ended') == 'dropped': x['dropped'] += 1
                if c.get('was_stale'):
                    x['ended_stale'] += 1
                    if c.get('ended') == 'dropped': x['stale_dropped'] += 1
    except OSError: pass
    out = []
    for r, x in R.items():
        if x['alert_min'] < 1 and not x['onsets'] and not x['dark_min'] and not x['retractions']: continue
        am = x['alert_min']; ends = x['all_clear'] + x['dropped']
        row = {'region': r, 'alert_hours': _h(am),
               'official_hours': _h(x['official_min']), 'relay_hours': _h(x['relay_min']),
               'switch_hours': _h(x['mixed_min']),
               'official_share': round(x['official_min'] / am, 2) if am >= 1 else None,
               'stale_hours': _h(x['stale_min']), 'stale_share': round(x['stale_min'] / am, 2) if am >= 1 else None,
               'source_dark_hours': _h(x['dark_min']), 'snapshot_gap_ends': x['gap_ends'],
               'retracted_hours': _h(x['retracted_min']), 'restored_hours': _h(x['restored_min']), 'retractions': x['retractions'],
               'onsets': x['onsets'], 'ended_all_clear': x['all_clear'], 'ended_dropped': x['dropped'],
               'ended_while_stale': x['ended_stale'], 'ended_while_stale_dropped': x['stale_dropped'],
               'all_clear_share': round(x['all_clear'] / ends, 2) if ends else None,
               'collector_lag_min_median': _med(x['_lag_on']), 'clear_lag_min_median': _med(x['_lag_off'])}
        fl = []
        if am >= 1 and x['official_min'] == 0: fl.append('relay_only')
        if row['stale_share'] is not None and row['stale_share'] >= 0.2: fl.append('stale_heavy')
        if ends >= 3 and x['dropped'] > x['all_clear']: fl.append('ends_without_all_clear')
        # 13.12 (#982): stale_heavy fired for 31 of 57 regions, and 75 of 100 alerts that ended while hatched stale ended with
        # an explicit all-clear (official 37/50, relay 38/50): mostly a live alert nobody repeated. This flag marks where
        # silence did hide an ended alert: >=2 stale ends that simply disappeared, at least as many as stale all-clears.
        if x['stale_dropped'] >= 2 and 2 * x['stale_dropped'] >= x['ended_stale']: fl.append('stale_then_dropped')
        if x['dark_min'] >= 360: fl.append('official_channel_dark')
        if x['retracted_min'] > 0: fl.append('had_retraction')
        row['flags'] = fl
        out.append(row)
    out.sort(key=lambda z: -z['alert_hours'])
    tot = sum(z['alert_hours'] for z in out) or 1
    return {
        'window': {'days': days, 'from': _iso(t0), 'to': _iso(now_utc)},
        'coverage': {'snapshots_from': _iso(rows[0][0]) if rows else None,
                     'changes_from': _iso(ch_from) if ch_from else None,
                     'source_dark_tracked_from': _iso(o_since) if o_since else None},
        'summary': {'regions': len(out), 'alert_hours': round(tot, 1),
                    'official_share': round(sum(z['official_hours'] for z in out) / tot, 2),
                    'stale_share': round(sum(z['stale_hours'] for z in out) / tot, 2),
                    'regions_relay_only': [z['region'] for z in out if 'relay_only' in z['flags']],
                    'regions_flagged': {f: [z['region'] for z in out if f in z['flags']] for f in
                                        ('stale_heavy', 'stale_then_dropped', 'ends_without_all_clear', 'official_channel_dark', 'had_retraction')}},
        'fields': {
            'official_hours / relay_hours / switch_hours': 'alert hours decided by the region\'s official channel rule, by news relays, or by an interval that spanned the switch date (official_since, +-15 min)',
            'note on official_hours': 'the rule date says official, but hours when that channel could not be read (source_dark_hours while on) are counted as relay_hours',
            'stale_hours': 'hours shown as on although the deciding source gave no update for 4 h; an upper bound on time we did not really know. For an official channel that announces a long regime once and then holds it, stale often means a long quiet regime, not a lost source',
            'source_dark_hours': 'hours the deciding official channel could not be read (unparsed or unreachable); relays decided meanwhile. Tracked only since source_dark_tracked_from',
            'snapshot_gap_ends': 'intervals cut by a hole of 15+ min in our own snapshots (end_unknown), not by an all-clear',
            'restored_hours': 'alert hours an official page declared and the live map missed, added to history later',
            'retracted_hours': 'alert hours inside windows I later published as never true (/v1/changes retraction)',
            'ended_all_clear / ended_dropped': 'from the change archive: ended by an all-clear word, or the alert simply disappeared from the source',
            'collector_lag_min_median': 'median minutes from the official post time (posted_at) to the moment this API recorded the onset',
            'clear_lag_min_median': 'median minutes from the stated all-clear time to the moment this API recorded it',
            'ended_while_stale_dropped': 'of ended_while_stale, how many simply disappeared (no all-clear): the case where shown-but-stale really meant over',
            'flags': 'relay_only, stale_heavy (stale_share>=0.2; common: most stale alerts end with a real all-clear), stale_then_dropped (>=2 alerts that ended while stale had no all-clear, and they are at least half of the stale ends), ends_without_all_clear (>=3 ends, more dropped than all-clear), official_channel_dark (>=6 h), had_retraction'},
        'not_measured': 'missed alerts (an official alert we never showed) need an independent ground truth per region; '
                        'we have one only for regions with an official channel, and there the official channel is the decider, so it cannot grade itself',
        'regions': out}
