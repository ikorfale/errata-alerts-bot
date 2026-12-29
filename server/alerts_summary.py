"""alerts_summary.py — /v1/summary: what was declared last night (or a day, or the last 24 h), counted and said in one short text.
29.12: outside clients named MorningBriefingShortcut, golos-alerts-poster, broadcast-monitor and others build this from /v1/history by hand.
Pure functions over intervals already cleaned by the API (Store.intervals); region level only, declared alerts only, no cause, no forecast."""
import datetime as dt
MSK = dt.timedelta(hours=3); UTC = dt.timezone.utc
PERIODS = ('night', 'day', '24h')
MON_RU = 'января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split()
MON_EN = 'January February March April May June July August September October November December'.split()
P = lambda x: dt.datetime.fromisoformat(x.replace('Z', '+00:00'))
Z = lambda t: t.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')

def window(period, date, t):
    """-> (from, to, complete, date) in UTC, or a ValueError with the message for the client. night = 21:00-09:00 Moscow, named by its morning."""
    if period not in PERIODS: raise ValueError('period must be night, day or 24h')
    if period == '24h':
        if date: raise ValueError('period=24h always ends now: use period=night or period=day with date')
        return t - dt.timedelta(hours=24), t, True, None
    if date:
        try: d = dt.date.fromisoformat(date)
        except ValueError: raise ValueError('date must be YYYY-MM-DD (Moscow time; a night is named by its morning)')
    else:
        m = t + MSK; d = m.date()
        if period == 'day' or m.hour < 9: d -= dt.timedelta(days=1)   # the latest finished one
    mid = dt.datetime(d.year, d.month, d.day, tzinfo=UTC) - MSK
    a, b = (mid - dt.timedelta(hours=3), mid + dt.timedelta(hours=9)) if period == 'night' else (mid, mid + dt.timedelta(days=1))
    if a >= t: raise ValueError('that period has not begun yet')
    return a, min(b, t), b <= t, d.isoformat()

def plural(n, one, few, many):
    n = abs(n) % 100
    return many if 10 < n < 20 else one if n % 10 == 1 else few if 1 < n % 10 < 5 else many

def dur(m, ru):
    h, k = divmod(int(m), 60)
    return ' '.join(x for x in ((f'{h} ч' if ru else f'{h} h') if h else '', (f'{k} мин' if ru else f'{k} min') if k or not h else '') if x)

def minus(L, bad):
    """The parts of the spans L that lie outside every span in bad."""
    for p, q in bad: L = [x for s, e in L for x in ((s, min(e, p)), (max(s, q), e)) if x[0] < x[1]]
    return L

def true_spans(c, a, b):
    """-> ([(from, to)] when an alert really was on, [(from, to)] of missile danger inside it); withdrawn parts are cut out."""
    bad = c.get('_bad', []); s, e = max(P(c['start']), a), min(P(c['end']), b) if c.get('end') else b
    ms = [(max(p, s), min(q, e)) for p, q in c.get('_ms', []) if max(p, s) < min(q, e)]
    return minus([(s, e)], [x[:2] for x in bad if not x[2]]), minus(ms, [x[:2] for x in bad if not x[2] or 'missile' in x[2]])

def rows(ints, a, b):
    """One row per region; minutes that were never true (retracted) are left out."""
    out = []
    for r, L in ints.items():
        al = mi = mm = 0; on = was = False; ends = set(); spans = []; pub = []
        for c in L:
            m = c['minutes_in_range'] - c.get('retracted_minutes', 0)
            if m <= 0: continue
            sp, ms = true_spans(c, a, b)
            if not sp: continue
            al += 1; mi += m; mm += max(0, c['missile_minutes_in_range'] - c.get('retracted_missile_minutes', 0)); spans += sp
            for s, e in sp: pub.append({'from': Z(s), 'to': Z(e), 'missile': [[Z(max(p, s)), Z(min(q, e))] for p, q in ms if max(p, s) < min(q, e)]})
            on = on or ((not c.get('end') or P(c['end']) > b) and sp[-1][1] >= b); was = was or (P(c['start']) < a and sp[0][0] <= a)
            if c.get('end') and P(c['end']) <= b and (c.get('end_unknown') or c.get('ended') == 'dropped'): ends.add('unknown')
        if al: out.append({'region': r, 'alerts': al, 'minutes': mi, 'missile_minutes': mm, **({'on_at_start': True} if was else {}), 'first_start': Z(min(x[0] for x in spans)), 'on_at_end': on,
                           **({} if on else {'last_end': Z(max(x[1] for x in spans))}), 'end_uncertain': bool(ends), 'spans': pub, '_s': spans})
    return sorted(out, key=lambda x: (-x['minutes'], x['region']))

def peak(rs):
    ev = sorted([(s, 1) for x in rs for s, _ in x['_s']] + [(e, -1) for x in rs for _, e in x['_s']], key=lambda v: (v[0], v[1]))
    n = best = 0; at = None
    for t, d in ev:
        n += d
        if n > best: best, at = n, t
    return {'regions': best, 'at': Z(at)} if best else None

def when(period, a, b, date, ru, complete):
    hm = lambda t: (t + MSK).strftime('%H:%M'); m1, m2 = (a + MSK), (b + MSK)
    dm = (lambda x: f'{x.day} {MON_RU[x.month - 1]}') if ru else (lambda x: f'{x.day} {MON_EN[x.month - 1]}')
    if period == '24h': return 'За последние 24 часа' if ru else 'In the last 24 hours'
    if period == 'day':
        s = f'За {dm(m1)}' if ru else f'On {dm(m1)}'
        return s + ('' if complete else (f' (к {hm(b)} МСК)' if ru else f' (so far, by {hm(b)} Moscow time)'))
    x = dt.date.fromisoformat(date); y = x - dt.timedelta(days=1)
    left = str(y.day) if y.month == x.month else dm(y)
    return (f'В ночь {"со" if y.day == 2 else "с"} {left} на {dm(x)} ({hm(a)}–{hm(b)} МСК)' if ru else f'On the night of {left}–{dm(x)} ({hm(a)}–{hm(b)} Moscow time)')

def text(rs, pk, w, period, a, b, ru, name, want, gap, complete):
    """One paragraph to show, send or read aloud as is. It names doubts and never says that a region was safe."""
    hm = lambda x: (P(x) + MSK).strftime('%H:%M'); L = lambda xs: ', '.join(name(x['region'], ru) for x in xs)
    unsure = '' if not rs or not rs[0]['end_uncertain'] else (' Не для каждой тревоги там был отбой, поэтому времени могло быть меньше.' if ru else ' Not every alert there ended with a published all-clear, so the real time may be shorter.')
    warn = '' if not gap else (' Часть этого времени наши данные не собирались, список может быть неполным.' if ru else ' Our data has gaps in this period, so the list may be incomplete.')
    scope = '' if not want else f' ({", ".join(name(r, ru) for r in want)})'
    if not rs and len(want) == 1:
        return (f'{w}, {name(want[0], True)}: тревог по нашим данным не объявляли.' if ru else f'{w}, {name(want[0], False)}: no alerts were declared, as far as our sources show.') + warn
    if not rs: return (f'{w} тревог по нашим данным не объявляли{scope}.' if ru else f'{w} no alerts were declared, as far as our sources show{scope}.') + warn
    if len(want) == 1:
        x = rs[0]; n = x['alerts']; o = [f"{w}, {name(x['region'], ru)}: {n} {plural(n, 'тревога', 'тревоги', 'тревог')}, всего {dur(x['minutes'], True)}." if ru else
                                      f"{w}, {name(x['region'], ru)}: {n} alert{'s' * (n != 1)}, {dur(x['minutes'], False)} in total."]
        if x['missile_minutes']: o.append(f"Из них ракетная опасность: {dur(x['missile_minutes'], True)}." if ru else f"Missile danger: {dur(x['missile_minutes'], False)} of that.")
        if unsure: o.append(unsure.strip())
    else:
        n = len(rs); o = [f"{w} тревогу объявляли в {n} {'регионе' if n % 10 == 1 and n % 100 != 11 else 'регионах'}{scope}." if ru else f"{w} alerts were declared in {n} region{'s' * (n != 1)}{scope}."]
        ms = sorted((x for x in rs if x['missile_minutes']), key=lambda x: -x['missile_minutes'])
        if ms:
            tail = '' if len(ms) <= 5 else (f' и ещё {len(ms) - 5}' if ru else f' and {len(ms) - 5} more')
            o.append(f'Ракетная опасность: {L(ms[:5])}{tail}.' if ru else f'Missile danger: {L(ms[:5])}{tail}.')
        o.append(f"Дольше всего: {name(rs[0]['region'], ru)}, {dur(rs[0]['minutes'], True)}.{unsure}" if ru else f"Longest: {name(rs[0]['region'], ru)}, {dur(rs[0]['minutes'], False)}.{unsure}")
        if pk and n > 2 and pk['regions'] > 1:
            o.append(f"Больше всего одновременно: {pk['regions']}, около {hm(pk['at'])} МСК." if ru else f"The most at once: {pk['regions']}, around {hm(pk['at'])} Moscow time.")
    on = [x for x in rs if x['on_at_end']]
    if on:
        k = '' if len(want) == 1 else ': ' + L(on[:8]) + ('' if len(on) <= 8 else (f' и ещё {len(on) - 8}' if ru else f' and {len(on) - 8} more'))
        end = ('Сейчас' if ru else 'Now') if period == '24h' or not complete else (f'К {(b + MSK):%H:%M} МСК' if ru else f'At {(b + MSK):%H:%M} Moscow time')
        o.append(f'{end} тревога ещё действовала{k}.'.replace('Сейчас тревога ещё действовала', 'Сейчас тревога ещё действует') if ru else f"{end} still on{k}.")
    return ' '.join(o) + warn

def build(q, t, intervals, name, coverage_gap, data_from):
    """-> (code, obj). intervals(a, b, regions) must already leave out alerts that were never true."""
    g = lambda k, d='': (q.get(k) or [d])[0].strip()
    want = q.get('_codes') or []
    try: a, b, complete, date = window(g('period', 'night').lower() or 'night', g('date'), t)
    except (ValueError, OverflowError) as e: return 400, {'error': str(e), 'example': '/api/v1/summary?period=night&lang=ru'}
    period = g('period', 'night').lower() or 'night'
    if data_from and a < data_from: return 400, {'error': 'no data that early', 'data_since': Z(data_from)}
    rs = rows(intervals(a, b, set(want) or None), a, b); pk = peak(rs); gap = coverage_gap(a, b); lg = g('lang')
    say = lambda ru: text(rs, pk, when(period, a, b, date, ru, complete), period, a, b, ru, name, want, gap, complete)
    for x in rs: x.pop('_s'); x['name'] = name(x['region'], lg == 'ru')
    return 200, {'period': period, **({'date': date} if date else {}), 'from': Z(a), 'to': Z(b), 'complete': complete,
                 **({'text': say(lg == 'ru')} if lg in ('ru', 'en') else {'text': say(False), 'text_ru': say(True)}),
                 'count': len(rs), 'missile_regions': sum(x['missile_minutes'] > 0 for x in rs), 'region_hours': round(sum(x['minutes'] for x in rs) / 60, 1),
                 'peak': pk, 'data_gap': gap, 'regions': rs,
                 'note': 'declared alerts from 5-minute snapshots (+-5 min); night = 21:00-09:00 Moscow time, named by its morning; without date the latest finished one. '
                         'end_uncertain = an alert ended without a published all-clear or our data stopped, so minutes are an upper bound. on_at_start = it was already on when the period began; first_start is then the start of the period. spans = when the alert was on inside the period; missile = the parts of it under missile danger. A region missing here had no declared alert that we saw; that is not proof of calm.'}
