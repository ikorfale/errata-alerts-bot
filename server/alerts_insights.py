#!/usr/bin/env python3
"""alerts_insights.py — my own daily analysis of the declared-alert record, served as /api/v1/insights.

Why: besides raw states and stats, give clients something analysed: a reading of the last day
against each region's own normal, that holds for a day. Built inside the API process from the same 5-minute snapshots
(Store.intervals), so it agrees with /v1/stats and /v1/history. Region level and officially declared alerts only, like
everything here: no towns, no drone counts, no routes; nothing predicts where or when anything will fly.

Days are Moscow calendar days (UTC+3), because that is how people there count them. The 'day' block is rebuilt once
after Moscow midnight and kept until the next one (also written to pulse/alerts_live/insights/YYYY-MM-DD.json);
'today_so_far' is refreshed hourly. Baseline = the region's own previous 21 complete days.
"""
import os, json, statistics, datetime as dt

MSK = dt.timezone(dt.timedelta(hours=3))
UTC = dt.timezone.utc
OUT_DIR = os.environ.get('ALERTS_INSIGHTS_DIR', './state/insights')
BASE_DAYS = 21
PROFILE_DAYS = 28
DARK_UNKNOWN_H = 6   # a day with no alert counts as 'unknown' when the official channel was unreadable this long

def _p(s): return dt.datetime.fromisoformat(s.replace('Z', '+00:00')).astimezone(UTC)
def _iso(t): return t.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')

def _split(start, end):
    """Yield (msk_date, msk_hour, minutes) for an interval, cut at Moscow hour boundaries."""
    t = start
    while t < end:
        m = t.astimezone(MSK)
        nxt = min(end, (m.replace(minute=0, second=0, microsecond=0) + dt.timedelta(hours=1)).astimezone(UTC))
        yield m.date(), m.hour, (nxt - t).total_seconds() / 60
        t = nxt

def _ru(v, n=1): return f'{v:.{n}f}'.replace('.', ',')

def _pct(xs, q):
    xs = sorted(xs)
    if not xs: return 0.0
    k = (len(xs) - 1) * q; f = int(k); c = min(f + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)

def _peak_window(prof, w=3):
    """Best w-hour circular window of the hour profile: (start_hour, share)."""
    tot = sum(prof) or 1
    best = max(range(24), key=lambda h: sum(prof[(h + i) % 24] for i in range(w)))
    return best, sum(prof[(best + i) % 24] for i in range(w)) / tot

def build(store, now_utc=None):
    now_utc = now_utc or dt.datetime.now(UTC)
    today = now_utc.astimezone(MSK).date()
    day = today - dt.timedelta(days=1)                       # the last complete Moscow day
    first = day - dt.timedelta(days=PROFILE_DAYS - 1)
    t0 = dt.datetime.combine(first, dt.time(), MSK).astimezone(UTC)
    with store.lock: hist0 = store.snaps[0][0] if store.snaps else now_utc
    ints = store.intervals(t0, now_utc)
    ints = {r: k for r, k in ((r, [c for c in L if c.get('retracted') != 'all']) for r, L in ints.items()) if k}   # 22.12: never-true alerts are no baseline
    names = store.names
    daily, prof, durs, longest, last_end, stale_min, kinds_day = {}, {}, {}, {}, {}, {}, {}
    for r, L in ints.items():
        dd, pr = daily.setdefault(r, {}), prof.setdefault(r, [0.0] * 24)
        for c in L:
            s = max(_p(c['start']), t0); e = _p(c['end']) if c.get('end') else now_utc
            if e <= s: continue
            full = (e - _p(c['start'])).total_seconds() / 60
            if c.get('end') and not c.get('end_unknown') and not c.get('open_start'): durs.setdefault(r, []).append(full)
            last_end[r] = max(last_end.get(r, s), e) if c.get('end') else now_utc
            for d, h, m in _split(s, e):
                dd[d] = dd.get(d, 0) + m
                if d <= day: pr[h] += m
            sd, ed = s.astimezone(MSK).date(), e.astimezone(MSK).date()
            if sd <= day <= ed:
                ov = (min(e, dt.datetime.combine(day + dt.timedelta(days=1), dt.time(), MSK)) -
                      max(s, dt.datetime.combine(day, dt.time(), MSK))).total_seconds() / 60
                kinds_day.setdefault(r, set()).add(c['kind'])
                if ov > longest.get(r, (0,))[0]: longest[r] = (ov, c['start'], c.get('end'))
    # hatched minutes of the day, step by step from the snapshots (an interval's 'stale' flag only says it was hatched at some point)
    d0, d1 = dt.datetime.combine(day, dt.time(), MSK).astimezone(UTC), dt.datetime.combine(day + dt.timedelta(days=1), dt.time(), MSK).astimezone(UTC)
    with store.lock: rows, dark = list(store.snaps), dict(getattr(store, 'snap_dark', {}))
    dark_min = {}   # 06.12 (#977): minutes the region's deciding official channel was unparsed/unreachable (snapshot field o)
    for (t, a), (t2, _) in zip(rows, rows[1:]):
        if t2 <= d0 or t >= d1 or (t2 - t).total_seconds() > 15 * 60: continue
        m = (min(t2, d1) - max(t, d0)).total_seconds() / 60
        for r, v in a.items():
            if v.endswith('*'): stale_min[r] = stale_min.get(r, 0) + m
        for r in dark.get(t, ()): dark_min[r] = dark_min.get(r, 0) + m
    base_days = [day - dt.timedelta(days=i) for i in range(1, BASE_DAYS + 1)]
    have_base = sum(1 for d in base_days if dt.datetime.combine(d, dt.time(), MSK) >= hist0.astimezone(MSK) - dt.timedelta(minutes=10))
    regions, heads = [], []
    for r in sorted(set(names) | set(daily)):
        dd = daily.get(r, {})
        y = dd.get(day, 0) / 60
        base = [dd.get(d, 0) / 60 for d in base_days]
        med, p90 = statistics.median(base), _pct(base, 0.9)
        on_days = sum(1 for b in base if b > 0)
        w1 = sum(dd.get(day - dt.timedelta(days=i), 0) for i in range(7)) / 60
        w0 = sum(dd.get(day - dt.timedelta(days=i), 0) for i in range(7, 14)) / 60
        prev = [dd.get(day - dt.timedelta(days=i), 0) / 60 for i in range(1, PROFILE_DAYS)]
        dk_h = dark_min.get(r, 0) / 60
        if y == 0 and dk_h >= DARK_UNKNOWN_H: label = 'unknown'   # a silent day we could not read is not a quiet day
        elif y == 0: label = 'quiet' if on_days else 'none'
        elif prev and y > max(prev) and y >= 1: label = 'highest_28d'
        elif y > p90 and y - med >= 1: label = 'above_normal'
        elif y < med / 2 and med >= 1: label = 'below_normal'
        else: label = 'usual'
        le = last_end.get(r)
        quiet_h = 0 if le and le >= now_utc - dt.timedelta(minutes=6) else round((now_utc - le).total_seconds() / 3600, 1) if le else None
        pr = prof.get(r, [0.0] * 24); tot = sum(pr)
        row = {'region': r, 'name_en': names.get(r, {}).get('en'), 'name_ru': names.get(r, {}).get('ru'),
               'day_hours': round(y, 2), 'label': label,
               'baseline_median_hours': round(med, 2), 'baseline_p90_hours': round(p90, 2), 'baseline_days_with_alert': on_days,
               'week_hours': round(w1, 1), 'prev_week_hours': round(w0, 1),
               'week_change_pct': round(100 * (w1 - w0) / w0) if w0 >= 60 else None,
               'today_so_far_hours': round(dd.get(today, 0) / 60, 2),
               'hours_since_last_alert': quiet_h}
        if r in kinds_day: row['day_kinds'] = sorted(kinds_day[r])
        if r in stale_min and y:   # 04.12: Ulyanovsk 03.12 'highest in 28 days' was 15.8 h, 8 of them after the last word, end never announced
            row['day_includes_stale'] = True; row['day_stale_hours'] = round(stale_min[r] / 60, 2)
        if dk_h >= 5 / 60: row['day_source_dark_hours'] = round(dk_h, 2)
        if r in longest: row['day_longest'] = {'minutes': round(longest[r][0]), 'start': longest[r][1], 'end': longest[r][2]}
        if durs.get(r): row['median_alert_minutes_28d'] = round(statistics.median(durs[r]))
        if tot >= 120:
            h, sh = _peak_window(pr)
            row['peak_hours_msk'] = {'from': h, 'to': (h + 3) % 24, 'share': round(sh, 2)}
            row['night_share'] = round(sum(pr[0:6]) / tot, 2)
            row['hour_profile_msk'] = [round(x / tot, 3) for x in pr]
        regions.append(row)
    act = [x for x in regions if x['day_hours'] > 0]
    tot_y = sum(x['day_hours'] for x in regions)
    tot_b = [sum(daily.get(r, {}).get(d, 0) for r in daily) / 60 for d in base_days]
    nreg_b = [sum(1 for r in daily if daily[r].get(d, 0) > 0) for d in base_days]
    summary = {'region_hours': round(tot_y, 1), 'regions_with_alert': len(act),
               'baseline_median_region_hours': round(statistics.median(tot_b), 1),
               'baseline_median_regions_with_alert': statistics.median(nreg_b),
               'regions_above_normal': [x['region'] for x in regions if x['label'] in ('above_normal', 'highest_28d')],
               'regions_highest_28d': [x['region'] for x in regions if x['label'] == 'highest_28d'],
               'regions_unknown': [x['region'] for x in regions if x['label'] == 'unknown']}
    nm = lambda r, l: names.get(r, {}).get(l) or r
    # Headlines: short sentences, EN and RU, only from the numbers above.
    ratio = tot_y / summary['baseline_median_region_hours'] if summary['baseline_median_region_hours'] else None
    if ratio is not None:
        cmp_en = 'about the usual' if 0.8 <= ratio <= 1.25 else f'{ratio:.1f}x the 21-day median' if ratio > 1.25 else f'{ratio:.0%} of the 21-day median'
        cmp_ru = 'около обычного' if 0.8 <= ratio <= 1.25 else f'в {_ru(ratio)} раза больше медианы за 21 день' if ratio > 1.25 else f'{ratio:.0%} от медианы за 21 день'
        heads.append({'key': 'national', 'en': f'{len(act)} regions were under a declared alert on {day:%d %b}; {tot_y:.0f} region-hours in total, {cmp_en}.',
                      'ru': f'{day:%d.%m}: объявленная тревога была в {len(act)} регионах, всего {tot_y:.0f} регион-часов, {cmp_ru}.'})
    span = min(PROFILE_DAYS, (day - hist0.astimezone(MSK).date()).days + 1)   # history starts 02.11: say how far back it really looked
    def cav(x, l):   # hours held on silence (hatched) are a rule, not an announcement: say so where it is a real part of the day
        st = x.get('day_stale_hours') or 0
        if st < 1 or st < 0.25 * x['day_hours']: return ''
        return (f" {st:.1f} h of it came after the authority's last word (hatched on the map), so those hours are less certain." if l == 'en' else
                f" Из них {_ru(st)} ч после последнего слова властей (штриховка на карте), эти часы менее надёжны.")
    for x in sorted([x for x in regions if x['label'] == 'highest_28d'], key=lambda x: -x['day_hours'])[:5]:
        heads.append({'key': 'highest_28d', 'region': x['region'],
                      'en': f"{nm(x['region'], 'en')}: {x['day_hours']:.1f} h under alert, the most of any day in the last {span} (median {x['baseline_median_hours']:.1f} h)." + cav(x, 'en'),
                      'ru': f"{nm(x['region'], 'ru')}: {_ru(x['day_hours'])} ч тревоги, больше, чем в любой из последних {span} дней (медиана {_ru(x['baseline_median_hours'])} ч)." + cav(x, 'ru')})
    for x in sorted([x for x in regions if x['label'] == 'above_normal'], key=lambda x: -(x['day_hours'] - x['baseline_median_hours']))[:3]:
        heads.append({'key': 'above_normal', 'region': x['region'],
                      'en': f"{nm(x['region'], 'en')}: {x['day_hours']:.1f} h, " + (f"above its usual {x['baseline_median_hours']:.1f} h." if x['baseline_median_hours'] >= 0.5 else
                            f"while it had an alert on only {x['baseline_days_with_alert']} of the previous {BASE_DAYS} days.") + cav(x, 'en'),
                      'ru': f"{nm(x['region'], 'ru')}: {_ru(x['day_hours'])} ч, " + (f"выше обычных {_ru(x['baseline_median_hours'])} ч." if x['baseline_median_hours'] >= 0.5 else
                            f"хотя тревога была лишь в {x['baseline_days_with_alert']} из предыдущих {BASE_DAYS} дней.") + cav(x, 'ru')})
    back = [x for x in act if all(daily.get(x['region'], {}).get(day - dt.timedelta(days=i), 0) == 0 for i in range(1, 15))
            and have_base >= 14]
    for x in back[:3]:
        heads.append({'key': 'first_in_14d', 'region': x['region'],
                      'en': f"{nm(x['region'], 'en')}: first declared alert in at least 14 days.",
                      'ru': f"{nm(x['region'], 'ru')}: первая объявленная тревога как минимум за 14 дней."})
    wk = [x for x in regions if x['week_change_pct'] is not None and x['week_hours'] >= 5]
    for x in sorted(wk, key=lambda x: -x['week_change_pct'])[:2]:
        if x['week_change_pct'] >= 50:
            heads.append({'key': 'week_up', 'region': x['region'],
                          'en': f"{nm(x['region'], 'en')}: {x['week_hours']:.0f} h over the last 7 days, +{x['week_change_pct']}% on the week before.",
                          'ru': f"{nm(x['region'], 'ru')}: {x['week_hours']:.0f} ч за 7 дней, на {x['week_change_pct']}% больше, чем неделей раньше."})
    for x in sorted(wk, key=lambda x: x['week_change_pct'])[:2]:
        if x['week_change_pct'] <= -50:
            heads.append({'key': 'week_down', 'region': x['region'],
                          'en': f"{nm(x['region'], 'en')}: {x['week_hours']:.0f} h over the last 7 days, {x['week_change_pct']}% on the week before.",
                          'ru': f"{nm(x['region'], 'ru')}: {x['week_hours']:.0f} ч за 7 дней, на {-x['week_change_pct']}% меньше, чем неделей раньше."})
    nxt = dt.datetime.combine(today + dt.timedelta(days=1), dt.time(0, 10), MSK)
    return {'day': day.isoformat(), 'day_tz': 'Europe/Moscow (UTC+3)', 'generated_at': _iso(now_utc), 'valid_until': _iso(nxt),
            'baseline': {'days': BASE_DAYS, 'days_with_data': have_base, 'history_from': _iso(hist0)},
            'summary': summary, 'headlines': heads, 'regions': regions,
            'method': {'source': 'the same 5-minute snapshots as /v1/stats and /v1/history (+-5 min); stale-held time (no update for 4 h) is included, so hours are an upper bound; day_stale_share says how much',
                       'labels': {'highest_28d': f'more alert hours than on any of the previous {PROFILE_DAYS - 1} days (and at least 1 h)',
                                  'above_normal': f'above the 90th percentile of the previous {BASE_DAYS} days and at least 1 h over their median',
                                  'below_normal': 'under half the median (median at least 1 h)', 'usual': 'anything else with an alert',
                                  'unknown': f'no alert recorded, but the region\'s deciding official channel could not be read for at least {DARK_UNKNOWN_H} h of the day (day_source_dark_hours), so relays alone decided and silence is not evidence of calm',
                                  'quiet': f'no alert that day, but some in the previous {BASE_DAYS} days', 'none': f'no alert that day nor in the previous {BASE_DAYS}'},
                       'hour_profile_msk': f'share of alert minutes per Moscow hour over {PROFILE_DAYS} days (only when at least 2 h in total); peak_hours_msk = the 3-hour window with the most; night_share = 00-06',
                       'week_change_pct': 'last 7 complete days vs the 7 before; null when the earlier week had under 1 h',
                       'what_it_is_not': 'a description of declared alerts, not a forecast of attacks and not safety advice: past hours do not say when the next alert comes'}}

def save(obj):
    os.makedirs(OUT_DIR, exist_ok=True)
    p = os.path.join(OUT_DIR, obj['day'] + '.json')
    if not os.path.exists(p):
        tmp = p + '.tmp'
        with open(tmp, 'w') as f: json.dump(obj, f, ensure_ascii=False, separators=(',', ':'))
        os.replace(tmp, p)
