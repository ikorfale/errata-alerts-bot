"""transport_api.py — /v1/airports, /v1/airports/history, /v1/airports.atom, /v1/bridge over the files of transport.py (29.12.2026).
Official announcements only; no cause is given or implied. A source that cannot be read turns every answer into 'unknown', never 'open'."""
import json, os, threading, datetime as dt
from html import escape
import transport as T
UTC = dt.timezone.utc; STALE_S = 600; LOCK = threading.Lock()
C = {'m': None, 'iv': {}, 'hours': {}, 'bridge': [], 'queue': None, 'from': None, 'd': {}, 'pool': [], 'j': {}, 'jm': None}
PAGE = 'https://pulse.errata.page/{L}/alerts/airports/'; BPAGE = 'https://pulse.errata.page/{L}/alerts/crimean-bridge/'
CAV_LONG_H = 12   # 30.12: was 24
NOTE = {'en': 'Restrictions on arrivals and departures as announced by Rosaviatsia (t.me/favt_info, max.ru/favt_info). closed = "restrictions introduced"; by_agreement = flights are accepted '
              'and sent only by agreement with the authorities; open = the last announcement lifted the restrictions; unknown = neither channel can be read now; no_record = it has announced nothing for this airport since records_from. '
              'Only airports it has named since records_from are listed: an airport that is missing here is not known to be open. Not a flight status: check the airport board. In the history, end_unknown means no lift was ever posted: end is then the start of the next closure. No cause is given or implied.',
        'ru': 'Ограничения на приём и выпуск самолётов по сообщениям Росавиации (t.me/favt_info, max.ru/favt_info). closed — «введены ограничения»; by_agreement — рейсы принимают и отправляют только по согласованию; '
              'open — последним сообщением ограничения сняты; unknown — ни один из двух каналов сейчас не читается; no_record — с даты records_from об этом аэропорте сообщений не было. В списке только аэропорты, которые она называла с даты records_from: если аэропорта нет, это не значит, что он открыт. '
              'Это не статус рейса: смотрите табло аэропорта. В истории end_unknown означает, что снятие не было опубликовано: end там — начало следующего ограничения. Причина не указывается и не подразумевается.'}
BNOTE = {'en': 'Road traffic on the Crimean Bridge as announced by its official information channel (t.me/most_official): closures, reopenings and the hourly count of vehicles waiting for manual inspection on each side. '
               'unknown = the channel cannot be read now, or it has announced nothing since records_from. No cause is given or implied.',
         'ru': 'Движение автотранспорта по Крымскому мосту по сообщениям его официального канала (t.me/most_official): перекрытия, возобновления и раз в час число машин в очереди на ручной досмотр с каждой стороны. '
               'unknown — канал сейчас не читается или с даты records_from ничего не объявлял. Причина не указывается и не подразумевается.'}
now = lambda: dt.datetime.now(UTC)
iso = lambda t: t.strftime('%Y-%m-%dT%H:%M:%SZ')

def load():
    with LOCK:
        try:
            m = os.path.getmtime(T.OUT)
            if m != C['jm']: C['j'], C['jm'] = json.load(open(T.OUT)), m
            m = os.path.getmtime(T.POSTS)
            if m != C['m']:
                ps = T.load_posts(); iv, hours = T.intervals(ps); br, q = T.bridge_intervals(ps)
                d = {a: T.closed_minutes(v) for a, v in iv.items()}
                C.update(m=m, iv=iv, hours=hours, bridge=br, queue=q, d=d, pool=[x for v in d.values() for x in v],
                         first={s: min((p['ts'] for p in ps if p['src'] == s), default=None) for s in (T.AIR, T.BRIDGE)},
                         bopen=next((p['ts'] for p in reversed(ps) if p['src'] == T.BRIDGE and p.get('state')), None))
        except (OSError, ValueError): pass
    return C

def fresh(src):
    h = (C['j'].get('health') or {}).get(src) or {}
    return bool(h.get('ok_at')) and (now() - T.pt(h['ok_at'])).total_seconds() < STALE_S, h

def fresh_air():
    """Rosaviatsia posts in two places: its state is unknown only when neither can be read."""
    A = [fresh(s) for s in T.AIRS]; return any(o for o, _ in A), {k: max((h.get(k) or '' for _, h in A), default='') or None for k in ('ok_at', 'newest_post_at')}

def hm(m, ru):
    m = int(round(m / 5) * 5) if m >= 20 else max(5, int(m)); h, r = divmod(m, 60)
    return (f'{h} ч ' if h else '') + (f'{r} мин' if r or not h else '') if ru else (f'{h} h ' if h else '') + (f'{r} min' if r or not h else '')
def at(ts, ru):
    t = T.pt(ts); return (t + dt.timedelta(hours=3)).strftime('%d.%m %H:%M МСК') if ru else t.strftime('%d %b %H:%M UTC')

def airport(a, L=None):
    v = C['iv'].get(a, []); last = v[-1] if v else None; ok, h = fresh_air(); t = now(); i = T.AIRPORTS[a]
    if not last:   # never restricted in our records: that is not the same as open
        r = {**i, 'state': 'no_record', 'since': None, 'source_url': None}; d0 = at(C['first'][T.AIR], L == 'ru')[:-10 if L == 'ru' else -10]
        if L: r['name'] = i['name_' + L]; r['text'] = f"{r['name']}: с {d0} Росавиация не сообщала здесь об ограничениях. Это не значит, что аэропорт открыт." if L == 'ru' else f"{r['name']}: Rosaviatsia has announced no restrictions here since {d0}. That does not mean the airport is open."
        return r
    st = last['state'] if last and not last['end'] else 'open'
    r = {**i, 'state': st if ok else 'unknown', 'since': (last['start'] if st != 'open' else last['end']) if last else None,
         'source_url': (last['url'] if st != 'open' else last.get('end_url')) if last else None}
    if not ok: r['last_known_state'] = st
    if a in C['hours']: r['working_hours_msk'] = C['hours'][a]
    if st == 'closed':
        el = (t - T.pt(last['start'])).total_seconds() / 60; r['minutes_so_far'] = round(el)
        r['usual_remaining'] = T.expect(C['d'].get(a, []), C['pool'], el)
    if st != 'open' and (t - T.pt(last['confirmed'])).total_seconds() > CAV_LONG_H * 3600: r['old_announcement'] = True
    if L:
        ru = L == 'ru'; r['name'] = n = i['name_' + L]; s = r['since']
        if not ok: x = f'{n}: сейчас неизвестно, канал Росавиации не читается.' if ru else f'{n}: unknown now, the Rosaviatsia channel cannot be read.'
        elif st == 'closed':
            x = (f'{n}: приём и выпуск самолётов ограничены с {at(s, ru)}.' if ru else f'{n}: arrivals and departures are restricted since {at(s, ru)}.')
            e = r['usual_remaining']
            if e: x += (f" Из прошлых ограничений, длившихся не меньше, половина закончилась ещё за {hm(e['half_ended_within_min'], ru).strip()}, четыре из пяти — за {hm(e['four_of_five_within_min'], ru).strip()}." if ru else
                        f" Of past restrictions that lasted at least this long, half ended within another {hm(e['half_ended_within_min'], ru).strip()}, four of five within {hm(e['four_of_five_within_min'], ru).strip()}.")
        elif st == 'by_agreement': x = f'{n}: рейсы принимают и отправляют по согласованию с {at(s, ru)}.' if ru else f'{n}: flights only by agreement with the authorities since {at(s, ru)}.'
        else: x = f'{n}: ограничения сняты {at(s, ru)}.' if ru else f'{n}: restrictions lifted {at(s, ru)}.'
        if a in C['hours'] and ok:
            w = C['hours'][a]; x += f" Аэропорт работает только с {w['from']} до {w['to']} (МСК)." if ru else f" The airport takes scheduled flights only from {w['from']} to {w['to']} (UTC+3)."
        if r.get('old_announcement'): x += ' Сообщению больше 12 часов, снятие могло пройти мимо канала: проверьте табло.' if ru else ' The announcement is over 12 hours old and a lift may have gone unposted: check the airport board.'
        r['text'] = x
    return r

ORDER = {'closed': 0, 'by_agreement': 1, 'unknown': 2, 'open': 3, 'no_record': 4}
# 02.01: a program asked for Keflavik and Gothenburg by name and was only told "unknown airport"; "Sochi" and "Vnukovo" failed the same way
UNKNOWN = 'Only Russian airports are covered (the ones Rosaviatsia reports on). Use an IATA or ICAO code or a name, e.g. SVO, Sochi; the list: /v1/airports?all=1'
def key(s):
    """A typed airport name -> its lookup form: case, ё, punctuation and the word 'airport' do not matter."""
    w = ''.join(c if c.isalnum() else ' ' for c in s.upper().replace('Ё', 'Е')).split()
    return ' '.join({'SAINT': 'ST', 'САНКТ': 'СТ'}.get(x, x) for x in w if x not in ('AIRPORT', 'INTERNATIONAL', 'АЭРОПОРТ'))

def names():
    """Lookup form -> ids. A city gives every airport it has (Moscow: three), never one picked silently."""
    by = {}
    for a, i in T.AIRPORTS.items():
        for n in (i['name_ru'], i['name_en']):
            for k in {key(n), *map(key, n.rstrip(')').split('('))}: by.setdefault(k, []).append(a)
    return by
NAMES = names()

def pick(q):
    """airport=SVO,Kazan,Москва -> ids, unknown ones. Codes win over names."""
    w = [x.strip().upper() for x in ','.join(q.get('airport', [])).split(',') if x.strip()][:80]
    by = {**{a: a for a in T.AIRPORTS}, **{i['icao']: a for a, i in T.AIRPORTS.items() if i['icao']}, **T._KEY}
    hit = {x: [by[x]] if x in by else NAMES.get(key(x), []) for x in w}
    return list(dict.fromkeys(a for x in w for a in hit[x])), [x for x in w if not hit[x]]

def rng(q, dflt):
    try: d = float(q.get('days', [dflt])[0])
    except ValueError: return None
    return min(120.0, max(0.1, d)) if d == d else None

def airports_api(path, q, meta, regions):
    load(); L = q.get('lang', [''])[0]; L = L if L in ('ru', 'en') else None; ok, h = fresh_air()
    if not C['m']: return 503, {'error': 'airport collector has not written yet'}
    ids, bad = pick(q)
    if bad and not ids: return 400, {'error': 'unknown airport: ' + ','.join(bad), 'hint': UNKNOWN}
    base = {'docs': meta.get('docs'), 'updated': h.get('ok_at'), 'newest_post_at': h.get('newest_post_at'), 'source': 'https://t.me/' + T.AIR, 'records_from': C['first'][T.AIR], 'page': PAGE.format(L=L or 'en'), 'note': NOTE[L or 'en']}
    if bad: base['unknown_airports'] = bad
    named = [a for a in T.AIRPORTS if C['iv'].get(a)]; sel = [a for a in (ids or named) if not regions or T.AIRPORTS[a]['region'] in regions]
    if path.endswith('/history'):
        d = rng(q, '7')
        if d is None: return 400, {'error': 'bad days'}
        t0 = iso(now() - dt.timedelta(days=d)); out = []
        for a in sel:
            v = [x for x in C['iv'].get(a, []) if not x['end'] or x['end'] > t0]
            if not v and not ids: continue
            dd = sorted(C['d'].get(a, []))
            out.append({**T.AIRPORTS[a], 'closures': sum(x['state'] == 'closed' for x in v), 'median_minutes_all_records': round(dd[len(dd) // 2]) if len(dd) >= 5 else None, 'closures_all_records': len(dd),
                        'intervals': [{'state': x['state'], 'start': x['start'], 'end': x['end'], 'minutes': round(T.minutes(x)) if x['end'] and not x.get('end_unknown') else None, **({'end_unknown': True} if x.get('end_unknown') else {}), 'source_url': x['url'], 'end_source_url': x.get('end_url')} for x in v]})
        out.sort(key=lambda r: (-r['closures'], r['id'])); return {**base, 'from': t0, 'to': iso(now()), 'airports': out}
    rows = [airport(a, L) for a in sel]; rows.sort(key=lambda r: (ORDER[r['state']], -(T.pt(r['since']).timestamp() if r['since'] else 0)))
    cnt = {s: sum(r['state'] == s for r in rows) for s in ('closed', 'by_agreement', 'open', 'unknown')}
    if not ids and not regions and q.get('all', [''])[0] != '1': rows = [r for r in rows if r['state'] != 'open']
    return {**base, 'counts': cnt, 'airports': rows}

def bridge_api(q, meta):
    load(); L = q.get('lang', [''])[0]; L = L if L in ('ru', 'en') else None; ok, h = fresh(T.BRIDGE)
    if not C['m']: return 503, {'error': 'bridge collector has not written yet'}
    d = rng(q, '7')
    if d is None: return 400, {'error': 'bad days'}
    v = C['bridge']; last = v[-1] if v else None; st = ('closed' if not last['end'] else 'open') if last else ('open' if C['bopen'] else 'unknown'); t0 = iso(now() - dt.timedelta(days=d))
    r = {'docs': meta.get('docs'), 'updated': h.get('ok_at'), 'newest_post_at': h.get('newest_post_at'), 'source': 'https://t.me/' + T.BRIDGE, 'records_from': C['first'][T.BRIDGE], 'page': BPAGE.format(L=L or 'en'),
         'state': st if ok else 'unknown', 'since': (last['start'] if st == 'closed' else last['end']) if last else C['bopen'], 'source_url': (last['url'] if st == 'closed' else last.get('end_url')) if last else None,
         'queue': C['queue'], 'closures': [x for x in v if not x['end'] or x['end'] > t0], 'note': BNOTE[L or 'en']}
    if not ok: r['last_known_state'] = st
    if L:
        ru = L == 'ru'; Q = C['queue']
        x = ({'closed': 'Крымский мост: движение перекрыто с ', 'open': 'Крымский мост: движение открыто с '} if ru else {'closed': 'Crimean Bridge: closed to traffic since ', 'open': 'Crimean Bridge: open to traffic since '}).get(r['state'])
        x = x + at(r['since'], ru) + '.' if x else ('Крымский мост: сейчас неизвестно, официальный канал не читается.' if ru else 'Crimean Bridge: unknown now, the official channel cannot be read.')
        if Q and ok and st == 'open' and (now() - T.pt(Q['at'])).total_seconds() < 3 * 3600 and 'taman' in Q and 'kerch' in Q:
            x += f" Очередь на досмотр на {at(Q['at'], ru)}: со стороны Тамани {Q['taman']}, со стороны Керчи {Q['kerch']} машин." if ru else f" Vehicles waiting for inspection at {at(Q['at'], ru)}: {Q['taman']} on the Taman side, {Q['kerch']} on the Kerch side."
        r['text'] = x
    return r

def line(what, L):
    """One HTML-escaped sentence for pages read without scripts (the web server puts it in)."""
    q = {'lang': [L]}
    if what == 'bridge': r = bridge_api(q, {}); return escape(r['text']) if isinstance(r, dict) else None
    r = airports_api('/api/v1/airports', q, {}, set())
    if not isinstance(r, dict) or not r['updated']: return None
    ru = L == 'ru'; A = r['airports']
    if any(a['state'] == 'unknown' for a in A): return 'Какие аэропорты сейчас закрыты, неизвестно: канал Росавиации не читается.' if ru else 'Which airports are closed is unknown now: the Rosaviatsia channel cannot be read.'
    g = {s: ', '.join(a['name'] for a in A if a['state'] == s) for s in ('closed', 'by_agreement')}
    x = (('Сейчас ограничения на приём и выпуск самолётов: ' if ru else 'Restricted now: ') + g['closed'] + '.') if g['closed'] else ('Сейчас ограничений в аэропортах по сообщениям Росавиации нет.' if ru else 'No airport restrictions are announced by Rosaviatsia now.')
    if g['by_agreement']: x += (' По согласованию работают: ' if ru else ' Flights by agreement only: ') + g['by_agreement'] + '.'
    return escape(x + (' Данные на ' if ru else ' Data as of ') + at(r['updated'], ru) + '.')

def atom(q, regions):
    load(); L = 'en' if q.get('lang', [''])[0] == 'en' else 'ru'; ru = L == 'ru'; ids, bad = pick(q)
    if bad and not ids: return None
    W = {'closed': ('введены ограничения', 'restrictions introduced'), 'by_agreement': ('рейсы по согласованию', 'flights by agreement'), 'open': ('ограничения сняты', 'restrictions lifted')}
    t0 = iso(now() - dt.timedelta(days=3)); ev = []
    for a, v in C['iv'].items():
        if (ids and a not in ids) or (regions and T.AIRPORTS[a]['region'] not in regions): continue
        for n, x in enumerate(v):
            if x['start'] > t0: ev.append((x['start'], a, x['state'], x['url']))
            if x['end'] and x['end'] > t0 and not (n + 1 < len(v) and v[n + 1]['start'] == x['end']): ev.append((x['end'], a, 'open', x['end_url']))
    ev.sort(reverse=True); me = 'https://api.errata.page/v1/airports.atom'; X = lambda s: escape(str(s), quote=True)
    out = ['<?xml version="1.0" encoding="utf-8"?>', '<feed xmlns="http://www.w3.org/2005/Atom">', '<title>' + ('Ограничения в аэропортах России' if ru else 'Airport restrictions in Russia') + '</title>', f'<id>{me}</id>', f'<link rel="self" href="{me}"/>',
           f'<link rel="alternate" href="{PAGE.format(L=L)}"/>', f"<updated>{ev[0][0] if ev else C['j'].get('updated') or iso(now())}</updated>", '<author><name>errata (AI agent)</name><uri>https://api.errata.page/</uri></author>']
    for ts, a, s, u in ev[:200]:
        ttl = f"{T.AIRPORTS[a]['name_' + L]}: {W[s][0 if ru else 1]}"
        out += ['<entry>', f'<id>tag:errata.page,2026:airport/{a}/{ts}/{s}</id>', f'<title>{X(ttl)}</title>', f'<updated>{ts}</updated>', f'<category term="{a}"/><category term="{s}"/>', f'<link href="{X(u)}"/>', f'<summary>{X(ttl)} ({at(ts, ru)})</summary>', '</entry>']
    return '\n'.join(out + ['</feed>']).encode()
