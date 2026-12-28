"""/v1/asof and /v1/rules (04.12.2026): what the map showed at a past moment, and which rules made it.

asof: base = the last snapshot whose data time (upd) is at or before T. When the change archive is complete over
(base, T] (from the .complete_from marker, 02.12 04:30Z, and no 'gap' record from an API restart inside), the live
change records in between are replayed, so the answer is what the stream showed at T. Regions inside a retracted
(known-bad) window say so: 'as shown then', not 'as corrected now'. Reviewed by a second model 04.12 (12 items).
rules: $ALERTS_STATE_DIR/rules.json (built by a separate script from the collector's git history); the version in effect at T is the last non-pending row with at <= T."""
import bisect, json, os, datetime as dt

UTC = dt.timezone.utc
RULES_F = os.path.join(os.environ.get('ALERTS_STATE_DIR', './state'), 'rules.json')
SNAP_K = {'u': 'uav', 'm': 'missile', 'b': 'uav+missile'}
_rules = {'m': None, 'tab': None}
CHECK_F = os.path.join(os.environ.get('ALERTS_STATE_DIR', './state'), 'asof_check.json')   # written by a replay check
_arch = {'m': None, 'rows': []}


def iso(t): return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def rules():
    try: m = os.path.getmtime(RULES_F)
    except OSError: return None
    if m != _rules['m']:
        try: _rules['tab'] = json.load(open(RULES_F)); _rules['m'] = m
        except (OSError, ValueError): return _rules['tab']
    return _rules['tab']


def version_at(t_iso):
    tab = rules()
    if not tab: return None
    v = None
    for r in tab['rules']:
        if r.get('basis') == 'pending': continue
        if r['at'] <= t_iso: v = r
        else: break
    return v


def ambiguous(t):
    """True when t falls inside the at_window of a version (commit and chosen restart differ, item 9)."""
    tab = rules(); ti = iso(t)
    return bool(tab) and any(w[0] <= ti <= w[1] and w[0] != w[1] for w in (r.get('at_window') or [] for r in tab['rules']) if w)


def short_rule(r):
    if not r: return None
    return {k: r.get(k) for k in ('version', 'id', 'at', 'basis', 'commit', 'kind', 'scope', 'regions', 'en') if k in r}


_snaps = {'m': None, 'rows': []}


def snapshots(live_dir, parse_t):
    """[(data time, ts, active)] from every monthly snapshot file. Data time = 'upd', when the map's data was built
    (median 36 s before the recorder's ts on 1-4 Dec); keyed by ts, a change stamped between upd and ts looked missing."""
    import glob
    files = sorted(glob.glob(os.path.join(live_dir, '20??-??.jsonl')))
    m = tuple((f, os.path.getmtime(f)) for f in files)
    if m != _snaps['m']:
        rows = []
        for f in files:
            for ln in open(f):
                try:
                    r = json.loads(ln); ts = parse_t(r['ts'])
                    u = parse_t(r['upd']) if r.get('upd') else ts
                    rows.append((min(u, ts), ts, r.get('a') or {}))
                except (ValueError, KeyError, TypeError): pass
        rows.sort(key=lambda x: x[0])
        _snaps['rows'], _snaps['m'] = rows, m
    return _snaps['rows']


def archive(path):
    try: m = os.path.getmtime(path)
    except OSError: return []
    if m != _arch['m']:
        rows = []
        for ln in open(path):
            try: rows.append(json.loads(ln))
            except ValueError: pass
        rows.sort(key=lambda c: c.get('at', ''))
        _arch['rows'], _arch['m'] = rows, m
    return _arch['rows']


_steps = {'rows': None, 'ix': None}


def steps(rows, parse_t):
    """(times, records, gaps, sorted?) of the state changes, each time parsed once per archive version. 27.12: every
    question used to parse all the records again (0.005 s and growing daily; the replay check took 36 s)."""
    if _steps['rows'] is rows: return _steps['ix']
    ts, cs = [], []
    for c in rows:
        if c.get('type') or 'to' not in c: continue      # retraction / provisional_cleared / gap carry no state
        try: ct = parse_t(c['at'])
        except (ValueError, TypeError, KeyError): continue
        ts.append(ct); cs.append(c)
    ix = (ts, cs, [(parse_t(c['from']), parse_t(c['to']), c) for c in rows if c.get('type') == 'gap'],
          all(a <= b for a, b in zip(ts, ts[1:])))
    _steps['ix'] = ix; _steps['rows'] = rows             # rows last: another thread must not see new rows with an old index
    return ix


def rules_api(q, parse_t, now):
    tab = rules()
    if not tab: return 503, {'error': 'rules table not built yet'}
    at = q.get('at', [''])[0]
    out = {'about': tab['about'], 'generated': tab['generated'], 'journal_since': tab.get('journal_since'),
           'count': tab['count'], 'current_version': tab['rules'][-1]['version'] if tab['rules'] else None}
    reg = q.get('region', [''])[0].strip().upper()
    if reg and not reg.replace('-', '').isalnum(): return 400, {'error': 'bad region'}
    rows = tab['rules']
    if reg: rows = [r for r in rows if r['scope'] == 'all' or reg in r['regions']]
    if at:
        try: t = parse_t(at)
        except ValueError: return 400, {'error': 'bad at (ISO time, e.g. 2026-12-01T12:00:00Z)'}
        v = version_at(iso(t))
        out.update({'at': iso(t), 'version_at': v})
    out.update({'region': reg or None, 'rules': rows})
    return out


def _check():
    try: return json.load(open(CHECK_F)).get('text')
    except (OSError, ValueError): return 'replay check not run yet'


def _bad_at(known_bad, r, t_iso):
    """Known-bad window (a retraction) covering region r at t: (reason, kinds) or None. Matches the base snapshot's
    regions too, and clear ones (a retracted all-clear), not only replayed records (Fable review 04.12, item 2)."""
    for w in known_bad or []:
        if r in w['regions'] and w['from_utc'] <= t_iso <= w['to_utc']:
            return w['reason'], w.get('kinds') or []
    return None


def asof_api(q, snaps, snap_gap, arch_path, known_bad, names, parse_t, now, known_missed=()):
    """snaps: snapshots() rows [(data time, recorder ts, {region: 'u'|'m'|'b'[*]})]; known_bad: [{from_utc, to_utc,
    regions, reason, kinds}] from known_bad.tsv."""
    raw = q.get('t', q.get('at', ['']))[0]
    if not raw: return 400, {'error': 'give t=ISO time', 'example': '/api/v1/asof?t=2026-12-03T21:00:00Z&region=RU-ULY'}
    try: t = parse_t(raw)
    except ValueError: return 400, {'error': 'bad t (ISO time, e.g. 2026-12-03T21:00:00Z)'}
    if t > now(): return 400, {'error': 't is in the future'}
    want = [x.strip().upper() for x in q.get('region', [''])[0].split(',') if x.strip()]
    bad = [r for r in want if r not in names]
    if bad: return 400, {'error': 'unknown region: ' + ','.join(bad), 'regions': '/api/v1/regions'}
    base = {'t': iso(t), 'rules': '/api/v1/rules?at=' + iso(t)}
    # base snapshot by data time; the recorder's liveness by its own ts (item 3: a stalled builder is not a dead recorder)
    i = bisect.bisect_right(snaps, t, key=lambda x: x[0]) - 1
    j = bisect.bisect_right(snaps, t, key=lambda x: x[1]) - 1
    rows = archive(arch_path)
    try: complete = parse_t(open(arch_path + '.complete_from').read().strip())
    except (OSError, ValueError): complete = None          # item 4: no marker, no replay
    if i < 0:
        return {**base, 'known': False, 'reason': 'before the first snapshot (' + iso(snaps[0][0]) + ')' if snaps else 'no snapshots'}
    st, sts, a = snaps[i]
    times, recs, gaps, in_order = steps(rows, parse_t)
    def gap_in(t0, t1):
        return [g for g0, g1, g in gaps if g0 < t1 and g1 > t0]
    recorder_alive = j >= 0 and (t - snaps[j][1]).total_seconds() <= snap_gap
    can_replay = complete is not None and st >= complete and not gap_in(st, t)
    if not recorder_alive and not can_replay:
        return {**base, 'known': False, 'reason': 'no snapshot in the %d minutes before t (our recorder was down) and no complete '
                'change log to bridge it: unknown, not clear' % (snap_gap // 60)}
    state = {r: {'state': SNAP_K.get(v.rstrip('*'), v), 'stale': v.endswith('*'), 'from': 'snapshot'} for r, v in a.items()}
    applied = 0; gapr = set(); late = set()
    if can_replay:
        lo, hi = (bisect.bisect_right(times, st), bisect.bisect_right(times, t)) if in_order else (0, len(times))
        for ct, c in zip(times[lo:hi], recs[lo:hi]):
            if ct <= st or ct > t: continue
            r = c['region']; prev = state.get(r, {}).get('state', 'clear')
            if c['to'] == prev: late.add(r); continue          # item 6: already in the base, a late or repeated record
            if c.get('from') is not None and c['from'] != prev: gapr.add(r)
            applied += 1
            if c['to'] == 'clear': state.pop(r, None); state[r] = {'state': 'clear', 'from': 'change', 'change_at': c['at']}
            else: state[r] = {'state': c['to'], 'stale': None, 'from': 'change', 'change_at': c['at']}
        mode = 'snapshot+changes'
    else:
        mode = 'snapshot'
    tiso = iso(t)
    regs = want or sorted(r for r in state if state[r]['state'] != 'clear')
    out = []
    for r in regs:
        x = {'region': r, 'name_en': names.get(r, {}).get('en'), **state.get(r, {'state': 'clear', 'from': 'snapshot'})}
        if x.get('change_at'): x['rules_version'] = (version_at(x['change_at'][:19] + 'Z') or {}).get('version')
        kb = _bad_at(known_bad, r, tiso)
        if kb:
            x['retracted_later'] = kb[0]
            if kb[1]: x['retracted_kinds'] = kb[1]
        if r in gapr: x['log_gap'] = True
        out.append(x)
    v = version_at(iso(st))
    res = {**base, 'known': True, 'mode': mode,
           'rules_version': short_rule(v), 'rules_version_ambiguous': ambiguous(st),
           'snapshot_ts': iso(sts), 'snapshot_data_time': iso(st), 'data_age_seconds': round((t - st).total_seconds()),
           'changes_applied': applied, 'change_archive_complete_from': iso(complete) if complete else None,
           'count_active': sum(1 for x in out if x['state'] != 'clear'), 'regions': out,
           'precision': ('snapshot: the state in the last 5-minute snapshot before t, so a change inside those minutes may '
                         'be missing; snapshot+changes: the live change records after that snapshot are replayed, so the '
                         'state is what the stream showed at t (stale is unknown for a replayed region). data_age_seconds: '
                         'how old the map data was at t (large = the builder had stalled, the map showed old data). '
                         'rules_version: the version that built the base snapshot; a replayed region carries its own. '
                         'retracted_later: t falls in a window we later retracted for this region; the map showed it anyway. '
                         'log_gap: a replayed record did not start from the state we had. Replay check: ' + _check())}
    if mode == 'snapshot' and complete and st >= complete:
        res['archive_gap'] = [{k: g[k] for k in ('from', 'to')} for g in gap_in(st, t)]
    if late: res['late_records'] = sorted(late)
    # 26.12: declared by an official page at t, not shown by the map then (the state above stays what was shown)
    miss = [{'region': r, 'kind': k, 'declared_from': iso(lo), 'declared_until': iso(hi), 'reason': why} for lo, hi, r, k, why in known_missed or ()
            if lo <= t < hi and (not want or r in want) and k not in state.get(r, {}).get('state', 'clear')]
    if miss: res['missed_then'] = miss
    return res
