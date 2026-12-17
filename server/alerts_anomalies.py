#!/usr/bin/env python3
"""alerts_anomalies.py — live anomaly detectors over the declared-alert record, served as /api/v1/anomalies.

Why (11.12.2026): /v1/insights reads yesterday; this reads now. Deterministic detectors, no model in the loop:
every flag carries the observed number, the norm it is compared with (the region's or the country's own last 28 days of
5-minute snapshots) and the time. Region level, officially declared alerts only: no towns, counts of drones, routes or
causes; nothing here predicts where or when anything will fly.

Detectors
  national_load   how many regions are under alert now against every snapshot of the last 28 days (percentile, max)
  onset_wave      alerts started in the last 60 min, all regions, against every rolling 60-min count of the last 28 days
  long_alert      a region's current alert is longer than 90% of its own alert episodes of 28 days (needs >= 10 episodes)
  odd_hour        a region's current alert started in a Moscow hour (+-1 h) that held < 5% of its own onsets (needs >= 20)
  flicker         a region switched on/off >= 4 times in the last 60 min (live change log, retractions excluded)
  stale_alert     an alert shown with no update for 4+ hours: its state is unknown, not confirmed
  source_dark     the region's official channel was unreadable in the last snapshot: a quiet there is unknown, not calm
"""
import bisect, datetime as dt, json, os

UTC = dt.timezone.utc
MSK = dt.timezone(dt.timedelta(hours=3))
DAYS = 28
LOG = os.environ.get('ALERTS_ANOMALY_LOG', './state/anomalies.jsonl')
SNAP_GAP = 900

def _p(s): return dt.datetime.fromisoformat(s.replace('Z', '+00:00')).astimezone(UTC)
def _iso(t): return t.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')

def _pct_rank(xs_sorted, v):
    """share of values strictly below v plus half the ties, in percent"""
    if not xs_sorted: return None
    lo = bisect.bisect_left(xs_sorted, v); hi = bisect.bisect_right(xs_sorted, v)
    return round(100 * (lo + (hi - lo) / 2) / len(xs_sorted), 1)

def _q(xs_sorted, q):
    if not xs_sorted: return None
    k = (len(xs_sorted) - 1) * q; f = int(k); c = min(f + 1, len(xs_sorted) - 1)
    return xs_sorted[f] + (xs_sorted[c] - xs_sorted[f]) * (k - f)

def _episodes(L):
    """merge intervals closer than 6 min; returns [start, end|None, touched_gap]"""
    eps = []
    for c in sorted(L, key=lambda c: c['start']):
        a = _p(c['start']); b = _p(c['end']) if c.get('end') else None; bad = bool(c.get('end_unknown') or c.get('open_start'))
        if eps and eps[-1][1] is not None and (a - eps[-1][1]).total_seconds() <= 360:
            eps[-1] = [eps[-1][0], b, eps[-1][2] or bad]
        else: eps.append([a, b, bad])
    return eps

def build(store, now_utc=None):
    t = now_utc or dt.datetime.now(UTC)
    t0 = t - dt.timedelta(days=DAYS)
    with store.lock:
        rows = store.snaps; live = store.live or {}; ons = dict(getattr(store, 'onsets', {}) or {})
        dark = dict(getattr(store, 'snap_dark', {}) or {}); changes = list(store.changes)
    names = store.names
    act = live.get('active') or {}
    i0 = bisect.bisect_left(rows, t0, key=lambda x: x[0])
    hist = rows[i0:]
    flags = []
    def nm(r): n = names.get(r) or {}; return n.get('en') or r, n.get('ru') or r
    def flag(kind, sev, region, value, norm, en, ru, **kw):
        d = {'kind': kind, 'severity': sev, 'region': region, 'value': value, 'norm': norm, 'en': en, 'ru': ru, **kw}
        if region: d['name_en'], d['name_ru'] = nm(region)
        flags.append(d)

    # national_load: regions under alert now vs every snapshot of 28 days (gaps are simply missing snapshots)
    n_now = len(act); n_miss = sum(1 for v in act.values() if v.get('missile'))
    counts = sorted(len(a) for _, a in hist)
    nat = {'regions_under_alert': n_now, 'missile_regions': n_miss, 'snapshots_28d': len(counts)}
    if len(counts) >= 1000:
        p50, p90, p99, mx = _q(counts, .5), _q(counts, .9), _q(counts, .99), counts[-1]
        pr = _pct_rank(counts, n_now)
        lvl = 'highest_28d' if n_now >= mx and n_now > 0 else 'very_high' if n_now > p99 else 'high' if n_now > p90 else 'usual' if n_now >= _q(counts, .1) else 'low'
        nat.update({'percentile_28d': pr, 'median_28d': round(p50, 1), 'p90_28d': round(p90, 1), 'max_28d': mx, 'level': lvl})
        if lvl in ('high', 'very_high', 'highest_28d'):
            sev = 'high' if lvl != 'high' else 'medium'
            flag('national_load', sev, None, n_now, {'median_28d': round(p50, 1), 'p90_28d': round(p90, 1), 'max_28d': mx, 'percentile': pr},
                 f'{n_now} regions are under alert now; in the last 28 days the median was {p50:g} and the maximum {mx}'
                 + (' (a 28-day high).' if lvl == 'highest_28d' else f' (higher than {pr:g}% of 5-minute snapshots).'),
                 f'Сейчас тревога в {n_now} регионах; за 28 дней медиана {p50:g}, максимум {mx}'
                 + (' (максимум за 28 дней).' if lvl == 'highest_28d' else f' (больше, чем в {pr:g}% пятиминутных снимков).'))
    else: nat['level'] = 'unknown'

    # onset_wave: onsets in the last 60 min vs rolling 60-min counts over 28 days (snapshot-derived onsets, +-5 min)
    all_on = sorted(x for L in ons.values() for x in L if x >= t0 - dt.timedelta(hours=1))
    last_hour = sum(1 for x in all_on if t - dt.timedelta(hours=1) < x <= t)
    roll = []
    for _, (ts, _a) in enumerate(hist[::2]):   # every 10 min is enough resolution for the norm
        roll.append(bisect.bisect_right(all_on, ts) - bisect.bisect_right(all_on, ts - dt.timedelta(hours=1)))
    roll.sort()
    nat['onsets_last_60min'] = last_hour
    if len(roll) >= 500:
        p95, mx = _q(roll, .95), roll[-1]
        nat.update({'onsets_60min_p95_28d': round(p95, 1), 'onsets_60min_max_28d': mx})
        if last_hour >= 3 and last_hour > p95:
            regs = sorted({r for r, L in ons.items() for x in L if t - dt.timedelta(hours=1) < x <= t})
            flag('onset_wave', 'high' if last_hour >= mx else 'medium', None, last_hour, {'p95_28d': round(p95, 1), 'max_28d': mx},
                 f'Alerts started in {last_hour} regions in the last hour; 95% of hours in the last 28 days had at most {p95:g}.',
                 f'За последний час тревога началась в {last_hour} регионах; в 95% часов за 28 дней было не больше {p95:g}.',
                 regions=regs)

    # per-region detectors on the current alerts
    iv = store.windows(DAYS)
    for r, a in sorted(act.items()):
        try: since = _p(a['since'])
        except (KeyError, TypeError, ValueError): continue
        eps = _episodes(iv.get(r, []))
        cur = None
        for e in eps:
            if e[1] is None: cur = e
        dur = (t - (cur[0] if cur else since)).total_seconds() / 60
        done = sorted((e[1] - e[0]).total_seconds() / 60 for e in eps if e[1] is not None and not e[2])
        if len(done) >= 10:
            p90, mx = _q(done, .9), done[-1]
            if dur > p90 and dur >= 60:
                flag('long_alert', 'medium' if dur <= mx else 'high', r, round(dur), {'p90_minutes_28d': round(p90), 'max_minutes_28d': round(mx), 'episodes': len(done)},
                     f'{nm(r)[0]}: the current alert has lasted {dur / 60:.1f} h; 90% of its alerts in the last 28 days ended within {p90 / 60:.1f} h'
                     + (' (longest in 28 days).' if dur > mx else '.'),
                     f'{nm(r)[1]}: текущая тревога идёт {dur / 60:.1f} ч; 90% тревог за 28 дней заканчивались за {p90 / 60:.1f} ч'.replace('.', ',')
                     + (' (самая долгая за 28 дней).' if dur > mx else '.'),
                     since=_iso(cur[0] if cur else since))
        st = cur[0] if cur else since
        if (t - st).total_seconds() <= 3 * 3600:
            hrs = [x.astimezone(MSK).hour for x in ons.get(r, []) if t0 <= x < st - dt.timedelta(minutes=30)]
            if len(hrs) >= 20:
                h = st.astimezone(MSK).hour
                near = sum(1 for x in hrs if min((x - h) % 24, (h - x) % 24) <= 1)
                share = near / len(hrs)
                if share < .05:
                    flag('odd_hour', 'low', r, h, {'onsets_28d': len(hrs), 'share_within_1h_pct': round(100 * share, 1)},
                         f'{nm(r)[0]}: alert started at {h:02d}:xx Moscow time; only {near} of its {len(hrs)} alerts in 28 days started within an hour of that.',
                         f'{nm(r)[1]}: тревога началась в {h:02d}:xx по Москве; из {len(hrs)} тревог за 28 дней лишь {near} начинались в пределах часа от этого времени.',
                         since=_iso(st))
        if a.get('stale'):
            try: last = _p(a['last']); age = round((t - last).total_seconds() / 3600, 1)
            except (KeyError, TypeError, ValueError): last, age = None, None
            # 17.12: in border regions a quiet official channel during a long alert is routine (102 stale flags in
            # 6 days, mostly KRS/BRY/ORL/AD/KLU). If the alert is still within the region's own 28-day p90 length,
            # the flag stays (the state is still unconfirmed) but drops to low severity and says it is usual there.
            usual = len(done) >= 10 and dur <= _q(done, .9)
            flag('stale_alert', 'low' if usual else 'medium', r, age,
                 {'stale_after_hours': live.get('stale_hours'), 'within_region_p90_length': usual},
                 f'{nm(r)[0]}: shown under alert but with no update for {age} h; treat it as unknown and check the official channel.'
                 + (' Alerts this long without new posts are usual for this region.' if usual else ''),
                 f'{nm(r)[1]}: тревога показана, но обновлений нет {age} ч; считайте состояние неизвестным и проверьте официальный канал.'.replace('.', ',', 1)
                 + (' Для этого региона такие долгие тревоги без новых сообщений обычны.' if usual else '') if age else '',
                 last_update=a.get('last'), usual_for_region=usual)

    # flicker: live change log, last 60 min
    cut = _iso(t - dt.timedelta(hours=1)); per = {}
    for c in changes:
        if c.get('type') or c.get('retracted') or c.get('at', '') < cut: continue
        if 'clear' in (c.get('from'), c.get('to')): per[c['region']] = per.get(c['region'], 0) + 1
    for r, k in sorted(per.items()):
        if k >= 4:
            flag('flicker', 'low', r, k, {'threshold': 4},
                 f'{nm(r)[0]}: the alert switched on or off {k} times in the last hour; the state may be unsettled, check the official channel.',
                 f'{nm(r)[1]}: тревога включалась или снималась {k} раз за последний час; состояние может быть неустойчивым, сверьтесь с официальным каналом.')

    # source_dark: official channel unreadable in the latest snapshot (only if that snapshot is fresh)
    if hist and (t - hist[-1][0]).total_seconds() <= SNAP_GAP:
        lt = hist[-1][0]; dk = sorted(dark.get(lt, ()))
        for r in dk:
            k = len(hist) - 1   # how long it has been dark, walking back over consecutive snapshots
            while k > 0 and r in dark.get(hist[k - 1][0], ()) and (hist[k][0] - hist[k - 1][0]).total_seconds() <= SNAP_GAP: k -= 1
            mins = round((lt - hist[k][0]).total_seconds() / 60)
            if mins < 30: continue
            flag('source_dark', 'low', r, mins, {'min_minutes': 30},
                 f'{nm(r)[0]}: its official alert channel has been unreadable to us for {mins} min; a quiet map there means unknown, not calm.',
                 f'{nm(r)[1]}: официальный канал тревог не читается у нас {mins} мин; спокойная карта там значит «неизвестно», а не «тихо».',
                 dark_since=_iso(hist[k][0]))

    order = {'high': 0, 'medium': 1, 'low': 2}
    flags.sort(key=lambda f: (order[f['severity']], f['kind'], f.get('region') or ''))
    # 14.12 (synthesis: matched controls, from the star screen): a region's flag means less when many regions carry the
    # same flag at once. same_kind_now = other regions flagged with this kind now; a common-mode cue, not a verdict.
    kinds = {}
    for f in flags:
        if f.get('region'): kinds[f['kind']] = kinds.get(f['kind'], 0) + 1
    for f in flags:
        if f.get('region'): f['same_kind_now'] = kinds[f['kind']] - 1
    for f in flags: f['key'] =f['kind'] + ':' + (f.get('region') or 'national') + ':' + (f.get('since') or f.get('dark_since') or f.get('last_update') or '')
    return {'generated_at': _iso(t), 'window_days': DAYS, 'national': nat, 'count': len(flags), 'anomalies': flags}

_open = {}
def log_new(o):
    """append-only: a line when a flag first appears and when it goes away (key-based), so the history can be replayed"""
    global _open
    now_keys = {f['key']: f for f in o['anomalies'] if f['kind'] not in ('national_load', 'onset_wave')}
    # national flags: one key per episode, not per value
    for f in o['anomalies']:
        if f['kind'] in ('national_load', 'onset_wave'): now_keys[f['kind'] + ':national'] = f
    if not _open and os.path.exists(LOG):
        try:
            for ln in open(LOG):
                d = json.loads(ln)
                if d['event'] == 'start': _open[d['key']] = d
                else: _open.pop(d['key'], None)
        except (OSError, ValueError, KeyError): pass
    out = []
    for k, f in now_keys.items():
        if k not in _open:
            d = {'at': o['generated_at'], 'event': 'start', 'key': k, 'kind': f['kind'], 'region': f.get('region'), 'severity': f['severity'], 'value': f['value'], 'norm': f['norm']}
            _open[k] = d; out.append(d)
    for k in [k for k in _open if k not in now_keys]:
        out.append({'at': o['generated_at'], 'event': 'end', 'key': k}); _open.pop(k)
    if out:
        with open(LOG, 'a') as fh: fh.writelines(json.dumps(d, ensure_ascii=False) + '\n' for d in out)

def recent(hours=24):
    cut = _iso(dt.datetime.now(UTC) - dt.timedelta(hours=hours)); res = []
    try:
        for ln in open(LOG):
            try: d = json.loads(ln)
            except ValueError: continue
            if d.get('at', '') >= cut: res.append(d)
    except OSError: pass
    return res


# 14.12 (#1056): one deterministic EN/RU line summarising the flags returned (after filters). No AI on purpose: each flag
# already carries its own sentence, and generated prose on a safety-related feed could state a number or a cause that is
# not in the data. Every number in the line is a count of the flags themselves or the national level.
_SUM_EN = {'national_load': 'unusual national load', 'onset_wave': 'a wave of new alerts', 'long_alert': 'long alert',
           'odd_hour': 'alert at an unusual hour', 'flicker': 'flickering state', 'stale_alert': 'stale alert (state unknown)',
           'source_dark': 'official channel unreadable'}
_SUM_RU = {'national_load': 'необычная общая нагрузка', 'onset_wave': 'волна новых тревог', 'long_alert': 'долгая тревога',
           'odd_hour': 'тревога в необычный час', 'flicker': 'мигающее состояние', 'stale_alert': 'тревога без обновлений (состояние неизвестно)',
           'source_dark': 'официальный канал не читается'}
_LVL_RU = {'highest_28d': 'максимум за 28 дней', 'usual': 'обычная', 'high': 'высокая', 'very_high': 'очень высокая', 'low': 'низкая', 'unknown': 'неизвестна'}


def summary(flags, national=None):
    order = list(_SUM_EN); c = {}
    for f in flags: c[f['kind']] = c.get(f['kind'], 0) + 1
    ks = sorted(c, key=lambda k: (order.index(k) if k in order else 99))
    lvl = (national or {}).get('level'); n = (national or {}).get('regions_under_alert')
    head_en = f'{n} regions under a declared alert now (national load: {lvl}). ' if n is not None and lvl else ''
    head_ru = f'Сейчас тревога объявлена в регионах: {n} (общая нагрузка: {_LVL_RU.get(lvl, lvl)}). ' if n is not None and lvl else ''
    if not flags:
        return {'en': head_en + 'No anomalies flagged.', 'ru': head_ru + 'Аномалий нет.', 'counts': {}}
    en = '; '.join(f"{_SUM_EN.get(k, k)}: {c[k]}" for k in ks); ru = '; '.join(f"{_SUM_RU.get(k, k)}: {c[k]}" for k in ks)
    return {'en': f'{head_en}{len(flags)} flags: {en}. Stale or unreadable means unknown, not all-clear.',
            'ru': f'{head_ru}Флагов: {len(flags)}: {ru}. Нет обновлений или канал не читается — значит неизвестно, а не отбой.',
            'counts': {k: c[k] for k in ks}}
