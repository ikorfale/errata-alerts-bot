#!/usr/bin/env python3
"""transport.py — airport restrictions as announced by Rosaviatsia (t.me/favt_info) and the state of the Crimean Bridge road as
announced by its official information channel (t.me/most_official). User service errata-transport (29.12.2026).

30.12: Rosaviatsia posts the same text in MAX (max.ru/favt_info), usually 0.5-2.5 min earlier, and that page is read too: some lifts never
appear in the Telegram preview (a reply without readable text on 15.11), or only as "UPD: открыт" added to the old closure post. A post
already recorded from the other source is kept with dup_of and changes nothing.

Only official posts, one state per airport: closed (ВВЕДЕНЫ ограничения на прием и выпуск), by_agreement (принимает и отправляет рейсы
по согласованию), open (СНЯТЫ). No cause is stored or implied (rule of 14.12), nothing is linked to alerts.
Writes pulse/alerts_live/transport_posts.jsonl (append-only: id, ts, src, set) and transport.json (now, health) every CYCLE s.
transport.py --once | --seed FILE (backfill made by lab/transport/backfill.py) | --audit
"""
import json, os, re, sys, time, html, bisect, urllib.request, datetime as dt
LIVE = os.environ.get('ALERTS_DATA_DIR', './data')
POSTS, OUT = os.path.join(LIVE, 'transport_posts.jsonl'), os.path.join(LIVE, 'transport.json')
AIR, BRIDGE, CYCLE = 'favt_info', 'most_official', 60
MAX, MAX_URL = 'favt_max', 'https://max.ru/favt_info'; AIRS = (AIR, MAX)
DUP_S = 1200         # the same announcement in the other source: same state, same airports, at most this far apart
MISSED_LIFT_H = 12   # a closure announced again this long after the last word on it is a new closure: the lift between was never seen.
                     # 17.09-29.12: 14 repeats, 6 within 1.9 h, 8 after 20.6 h or more, nothing between
UA = 'Mozilla/5.0 (compatible; errata-api/1.0; +https://api.errata.page)'
UTC = dt.timezone.utc
# name in the posts: (IATA, ICAO, ru, en, region, slug). Codes checked against OurAirports 29.12.
_A = """КАЛУГА|KLF|UUBC|Калуга (Грабцево)|Kaluga (Grabtsevo)|RU-KLU
САРАТОВ|GSV|UWSG|Саратов (Гагарин)|Saratov (Gagarin)|RU-SAR
ПЕНЗА|PEZ|UWPP|Пенза|Penza|RU-PNZ
ГЕЛЕНДЖИК|GDZ|URKG|Геленджик|Gelendzhik|RU-KDA
СОЧИ|AER|URSS|Сочи|Sochi|RU-KDA
КРАСНОДАР|KRR|URKK|Краснодар (Пашковский)|Krasnodar (Pashkovsky)|RU-KDA
ДОМОДЕДОВО|DME|UUDD|Москва (Домодедово)|Moscow (Domodedovo)|RU-MOW
ВНУКОВО|VKO|UUWW|Москва (Внуково)|Moscow (Vnukovo)|RU-MOS
ШЕРЕМЕТЬЕВО|SVO|UUEE|Москва (Шереметьево)|Moscow (Sheremetyevo)|RU-MOW
ЖУКОВСКИЙ|ZIA|UUBW|Жуковский (Раменское)|Zhukovsky (Ramenskoye)|RU-MOW
ПУЛКОВО|LED|ULLI|Санкт-Петербург (Пулково)|St Petersburg (Pulkovo)|RU-SPE
САМАРА|KUF|UWWW|Самара (Курумоч)|Samara (Kurumoch)|RU-SAM
УЛЬЯНОВСК|ULV|UWLL|Ульяновск (Баратаевка)|Ulyanovsk (Baratayevka)|RU-ULY
КАЗАНЬ|KZN|UWKD|Казань|Kazan|RU-TA
БУГУЛЬМА|UUA|UWKB|Бугульма|Bugulma|RU-TA
НИЖНЕКАМСК|NBC|UWKE|Нижнекамск (Бегишево)|Nizhnekamsk (Begishevo)|RU-TA
ТАМБОВ|TBW|UUOT|Тамбов (Донское)|Tambov (Donskoye)|RU-TAM
ЧЕБОКСАРЫ|CSY|UWKS|Чебоксары|Cheboksary|RU-CU
ЯРОСЛАВЛЬ|IAR|UUDL|Ярославль (Туношна)|Yaroslavl (Tunoshna)|RU-YAR
САРАНСК|SKX|UWPS|Саранск|Saransk|RU-MO
УФА|UFA|UWUU|Уфа|Ufa|RU-BA
НИЖНИЙ НОВГОРОД|GOJ|UWGG|Нижний Новгород (Чкалов)|Nizhny Novgorod (Chkalov)|RU-NIZ
ВОЛГОГРАД|VOG|URWW|Волгоград (Гумрак)|Volgograd (Gumrak)|RU-VGG
ИЖЕВСК|IJK|USII|Ижевск|Izhevsk|RU-UD
ПЕРМЬ|PEE|USPP|Пермь (Большое Савино)|Perm (Bolshoye Savino)|RU-PER
КИРОВ|KVX|USKK|Киров (Победилово)|Kirov (Pobedilovo)|RU-KIR
ОРЕНБУРГ|REN|UWOO|Оренбург|Orenburg|RU-ORE
ОРСК|OSW|UWOR|Орск|Orsk|RU-ORE
ЧЕРЕПОВЕЦ|CEE|ULWC|Череповец|Cherepovets|RU-VLG
ПСКОВ|PKV|ULOO|Псков|Pskov|RU-PSK
ЕКАТЕРИНБУРГ|SVX|USSS|Екатеринбург (Кольцово)|Yekaterinburg (Koltsovo)|RU-SVE
ИВАНОВО|IWA|UUBI|Иваново (Южный)|Ivanovo (Yuzhny)|RU-IVA
МАХАЧКАЛА|MCX|URML|Махачкала (Уйташ)|Makhachkala (Uytash)|RU-DA
ТЮМЕНЬ|TJM|USTR|Тюмень (Рощино)|Tyumen (Roshchino)|RU-TYU
ТОБОЛЬСК|RMZ|USTJ|Тобольск (Ремезов)|Tobolsk (Remezov)|RU-TYU
КОСТРОМА|KMW|UUBA|Кострома (Сокеркино)|Kostroma (Sokerkino)|RU-KOS
СУРГУТ|SGC|USRR|Сургут|Surgut|RU-KHM
СОВЕТСКИЙ|OVS|USHS|Советский|Sovetsky|RU-KHM
УРАЙ|URJ|USHU|Урай|Uray|RU-KHM
НЯГАНЬ|NYA|USHN|Нягань|Nyagan|RU-KHM
КОГАЛЫМ|KGP|USRK|Когалым|Kogalym|RU-KHM
ХАНТЫ-МАНСИЙСК|HMA|USHH|Ханты-Мансийск|Khanty-Mansiysk|RU-KHM
ОМСК|OMS|UNOO|Омск (Центральный)|Omsk (Tsentralny)|RU-OMS
УХТА|UCT|UUYH|Ухта|Ukhta|RU-KO
СЫКТЫВКАР|SCW|UUYY|Сыктывкар|Syktyvkar|RU-KO
ГРОЗНЫЙ|GRV|URMG|Грозный (Северный)|Grozny (Severny)|RU-CE
КУРГАН|KRO|USUU|Курган|Kurgan|RU-KGN
ВЛАДИКАВКАЗ|OGZ|URMO|Владикавказ (Беслан)|Vladikavkaz (Beslan)|RU-SE
АСТРАХАНЬ|ASF|URWA|Астрахань (Нариманово)|Astrakhan (Narimanovo)|RU-AST
ПЕТРОЗАВОДСК|PES|ULPB|Петрозаводск|Petrozavodsk|RU-KR
НОВЫЙ УРЕНГОЙ|NUX|USMU|Новый Уренгой|Novy Urengoy|RU-YAN
НАДЫМ|NYM|USMM|Надым|Nadym|RU-YAN
САБЕТТА|SBT|USDA|Сабетта|Sabetta|RU-YAN
УТРЕННИЙ|||Утренний|Utrenny|RU-YAN
БОВАНЕНКОВО|BVJ||Бованенково|Bovanenkovo|RU-YAN
МАГНИТОГОРСК|MQF|USCM|Магнитогорск|Magnitogorsk|RU-CHE
ЧЕЛЯБИНСК|CEK|USCC|Челябинск (Баландино)|Chelyabinsk (Balandino)|RU-CHE
АПАТИТЫ|KVK||Апатиты (Хибины)|Apatity (Khibiny)|RU-MUR
МУРМАНСК|MMK|ULMM|Мурманск|Murmansk|RU-MUR
КОТЛАС|KSZ|ULKK|Котлас|Kotlas|RU-ARK
АРХАНГЕЛЬСК|ARH|ULAA|Архангельск (Талаги)|Arkhangelsk (Talagi)|RU-ARK
КАЛИНИНГРАД|KGD|UMKK|Калининград (Храброво)|Kaliningrad (Khrabrovo)|RU-KGD
МИНЕРАЛЬНЫЕ ВОДЫ|MRV|URMM|Минеральные Воды|Mineralnye Vody|RU-STA
СТАВРОПОЛЬ|STW|URMT|Ставрополь (Шпаковское)|Stavropol (Shpakovskoye)|RU-STA
ЭЛИСТА|ESL|URWI|Элиста|Elista|RU-KL
ВОРКУТА|VKT|UUYW|Воркута|Vorkuta|RU-KO
НОВОСИБИРСК|OVB|UNNT|Новосибирск (Толмачёво)|Novosibirsk (Tolmachevo)|RU-NVS
ТОМСК|TOF|UNTT|Томск|Tomsk|RU-TOM
БАРНАУЛ|BAX|UNBB|Барнаул|Barnaul|RU-ALT"""
AIRPORTS = {}   # id (IATA, or the Latin name where there is none) -> info
_KEY = {}
for _l in _A.splitlines():
    k, ia, ic, ru, en, reg = _l.split('|'); i = ia or en.upper()
    AIRPORTS[i] = {'id': i, 'iata': ia or None, 'icao': ic or None, 'name_ru': ru, 'name_en': en, 'region': reg}; _KEY[k] = i
_KEY['ХРАБРОВО'] = 'KGD'
_NAME = re.compile(r'(?<![А-ЯЁа-яё\-])(' + '|'.join(sorted(map(re.escape, _KEY), key=len, reverse=True)) + r')(?![А-ЯЁа-яё\-])')
_NAME_T = re.compile(_NAME.pattern, re.I)
_CLOSE = re.compile(r'ВВЕДЕН[ЫО]\s*(?:дополнительн\w*\W*)?(?:временн\w*\s*)?ограничени\w*\W*на\s+при[её]м', re.I)
_OPEN = re.compile(r'СНЯТ[ЫО]\b.{0,60}?ограничени', re.I | re.S)
_AGREE = re.compile(r'принима\w+\s+и\s+отправля\w+\s+рейсы\s*по\s+согласованию', re.I)
_HALF = re.compile(r'(возобновил\w*\s+обслуживание\s+рейсов\s+на\s+(вылет|прил[её]т)|(при[её]м|выпуск)\s+воздушных\s+судов\s+временно\s+ограничен)', re.I)
_ALL = re.compile(r'Все\s+аэропорты\s+России.{0,80}принимают\s+и\s+отправляют', re.I | re.S)
_HOURS = re.compile(r'аэропорт\s+([А-ЯЁ][А-Яа-яё\- ]+?)\s+(?:принимает\s+регулярные\s+рейсы|[—-])\s+(?:с\s+)+(\d{1,2}:\d\d)\s+до\s+(\d{1,2}:\d\d)')

def clean(x): return re.sub(r'\s+', ' ', (x or '').replace('\u200b', '').replace('\xa0', ' ').replace('\ufe0f', '')).strip()

def parse_air(text):
    """-> {'state', 'ids', 'unknown', 'hours'} or None when the post sets no airport state."""
    x = clean(text)
    hits = [(m.start(), s) for rx, s in ((_CLOSE, 'closed'), (_OPEN, 'open'), (_AGREE, 'by_agreement'), (_HALF, 'by_agreement')) for m in [rx.search(x)] if m]
    if not hits: return {'state': 'open', 'ids': ['*'], 'unknown': [], 'hours': {}} if _ALL.search(x) else None
    pos, st = min(hits); head = x[:pos]
    if not re.search(r'аэропорт', head, re.I): return None
    ids = list(dict.fromkeys(_KEY[m] for m in _NAME.findall(head)))
    if not ids and len(head) < 160: ids = list(dict.fromkeys(_KEY[m.upper()] for m in _NAME_T.findall(head)))   # 'Астрахань (Нариманово)' in two posts
    rest = _NAME.sub(' ', re.sub(r'\([^)]*\)', ' ', head))
    unk = [w for w in re.findall(r'[А-ЯЁ][А-ЯЁ\-]{2,}(?:\s+[А-ЯЁ]{3,})*', rest)]
    if not ids and not unk: return None
    hours = {}
    for n, a, b in _HOURS.findall(x):
        if n.strip().upper() in _KEY: hours[_KEY[n.strip().upper()]] = [a.zfill(5), b.zfill(5)]
    return {'state': st, 'ids': ids, 'unknown': unk, 'hours': hours}

_UPD = re.compile(r'\bUPD\b[.:\s]*(.*)', re.I)
def upd_open(text):
    """Airports reopened by a line added later to a closure post ('UPD: аэропорт открыт', 'UPD. Казань открыта ...', 'UPD. Ограничения сняты')."""
    x = clean(text); m = _UPD.search(x); p = parse_air(x)
    if not m or not p or p['state'] == 'open' or not re.search(r'\bоткрыт|\bснят', m.group(1), re.I): return []
    return list(dict.fromkeys(_KEY[n.upper()] for n in _NAME_T.findall(m.group(1)))) or p['ids']

def parse_bridge(text):
    x = clean(text); out = {}
    if re.search(r'движение\s+автотранспорта.{0,40}перекрыто', x, re.I): out['state'] = 'closed'
    elif re.search(r'движение\s+автотранспорта.{0,40}(возобновлено|открыто)', x, re.I): out['state'] = 'open'
    if re.search(r'С\s+обеих\s+сторон.{0,80}(затруднений|очеред\w+).{0,60}нет', x, re.I): out['queue'] = {'taman': 0, 'kerch': 0}
    else:
        q, w = {}, {}
        for k, rx in (('taman', r'со\s+стороны\s+Тамани'), ('kerch', r'со\s+стороны\s+Керчи')):
            m = re.search(rx + r'(.*?)(?=(?:В\s+очереди|Со\s+стороны|Чтобы|$))', x, re.I)
            if not m: continue
            s = m.group(1); n = re.search(r'находит\w+\s+(?:около\s+|более\s+)?(\d[\d ]*)\s+транспортн', s)
            if n: q[k] = int(n.group(1).replace(' ', ''))
            elif re.search(r'(очеред\w+|затруднений).{0,60}нет', s, re.I): q[k] = 0
            t = re.search(r'Время\s+ожидания\s+(?:составляет\s+)?([^.]{3,40})\.', s, re.I)
            if t: w[k] = t.group(1).strip()
        if q: out['queue'] = q
        if w: out['wait'] = w
    return out or None

def tg_posts(ch, before=None, after=None):
    s = urllib.request.urlopen(urllib.request.Request(f'https://t.me/s/{ch}' + (f'?before={before}' if before else f'?after={after}' if after else ''), headers={'User-Agent': UA}), timeout=20).read().decode('utf-8', 'replace')
    out = []
    for b in s.split('tgme_widget_message_wrap')[1:]:
        i = re.search(r'data-post="[^"/]+/(\d+)"', b); t = re.search(r'<time datetime="([^"]+)" class="time"', b) or re.search(r'datetime="([^"]+)"', b); x = re.search(r'js-message_text"[^>]*>(.*?)</div>', b, re.S)
        if i and t: out.append({'id': int(i.group(1)), 'ts': t.group(1), 'text': html.unescape(re.sub('<[^>]+>', '', re.sub(r'<br\s*/?>', '\n', x.group(1)))) if x else ''})
    return out

_MAX = re.compile(r'\{id:(\d+),link:"([^"]*)",createdAt:"([^"]+)",updatedAt:"([^"]*)",text:("(?:[^"\\]|\\.)*")')
def max_posts(page=None):
    """The last ~10 posts of the Rosaviatsia MAX page, oldest first."""
    s = page if page is not None else urllib.request.urlopen(urllib.request.Request(MAX_URL, headers={'User-Agent': UA}), timeout=20).read().decode('utf-8', 'replace')
    out = []
    for i, u, c, e, t in _MAX.findall(s):
        try: out.append({'id': int(i), 'url': u, 'ts': c, 'edited': e or c, 'text': json.loads(t)})
        except ValueError: continue
    return sorted(out, key=lambda p: p['ts'])

def z(ts): return dt.datetime.fromisoformat(ts.replace('Z', '+00:00')).astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')
def pt(s): return dt.datetime.fromisoformat(s.replace('Z', '+00:00'))
def nowz(): return dt.datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')

def row(ch, m):
    p = (parse_bridge if ch == BRIDGE else parse_air)(m['text'])
    return {'src': ch, 'id': m['id'], 'ts': z(m['ts']), **({'url': m['url']} if m.get('url') else {}), **p} if p else None

def air_rows(ch, posts, have):
    """New rows of one source. have: every row on file. A post that is already on file but was edited since gives one more row: airports
    added to its list, or the UPD line that reopens them, dated by the edit (MAX) or by the moment we saw it (Telegram shows no edit time)."""
    byid = {}
    for r in have:
        if r['src'] == ch: byid.setdefault(r['id'], []).append(r)
    new, used = [], {(r['src'], r['dup_of']) for r in have if r.get('dup_of')}
    for m in posts:
        r = row(ch, m)
        if not r: continue
        old = byid.get(m['id']) or []; now_ = nowz(); at = max(r['ts'], z(m['edited'])) if m.get('edited') else now_
        if not old:
            for h in have:   # the other source had it first: one to one, so closed-open-closed within minutes stays three events
                if h['src'] in AIRS and h['src'] != ch and not h.get('dup_of') and not h.get('edit') and (ch, h['id']) not in used and h['state'] == r['state'] and set(h['ids']) == set(r['ids']) \
                   and abs((pt(h['ts']) - pt(r['ts'])).total_seconds()) <= DUP_S:
                    r['dup_of'] = h['id']; used.add((ch, h['id'])); break
            new.append({**r, 'seen': now_})
        else:
            more = [a for a in r['ids'] if a not in {x for o in old for x in o['ids']}]
            if more and r['ids'] != ['*']: new.append({**r, 'ids': more, 'ts': at, 'edit': 'ids' + str(len(r['ids'])), 'seen': now_})
        up = [a for a in upd_open(m['text']) if not any(a in o['ids'] for o in old if o.get('edit') and o['state'] == 'open')]
        if up: new.append({**r, 'state': 'open', 'ids': up, 'hours': {}, 'ts': at, 'edit': 'upd' + str(len(up)), 'seen': now_}); new[-1].pop('dup_of', None)
    return new

def load_posts(f=POSTS):
    out = {}
    try:
        for l in open(f):
            try: r = json.loads(l); out[(r['src'], r['id'], r.get('edit'))] = r
            except (ValueError, KeyError): pass
    except OSError: pass
    return sorted(out.values(), key=lambda r: (r['ts'], r['id']))

def intervals(posts):
    """{airport id: [{state, start, end|None, url, end_url}]} for closed and by_agreement; a repeated post of the same state continues it.
    Also the latest announced working hours per airport. end_unknown: the lift was never seen, `end` is only the next closure's start."""
    cur, out, hours = {}, {}, {}
    for r in posts:
        if r['src'] not in AIRS or r.get('dup_of'): continue
        u = r.get('url') or f"https://t.me/{AIR}/{r['id']}"
        for a, h in (r.get('hours') or {}).items(): hours[a] = {'from': h[0], 'to': h[1], 'announced': r['ts'], 'source_url': u}
        for a in (list(cur) if r['ids'] == ['*'] else r['ids']):
            c = cur.get(a)
            if c and c['state'] == r['state']:
                if r['state'] != 'closed' or (pt(r['ts']) - pt(c['confirmed'])).total_seconds() < MISSED_LIFT_H * 3600: c['confirmed'] = r['ts']; continue
                c['end_unknown'] = True
            if c: c['end'], c['end_url'] = r['ts'], u; cur.pop(a)
            out.setdefault(a, [])
            if r['state'] != 'open':
                cur[a] = {'state': r['state'], 'start': r['ts'], 'end': None, 'confirmed': r['ts'], 'url': u}; out[a].append(cur[a])
    return out, hours

def bridge_intervals(posts):
    out, c, q = [], None, None
    for r in posts:
        if r['src'] != BRIDGE: continue
        u = f"https://t.me/{BRIDGE}/{r['id']}"
        if r.get('queue') is not None: q = {'at': r['ts'], **r['queue'], 'wait': r.get('wait') or {}, 'source_url': u}
        if r.get('state') == 'closed' and not c: c = {'start': r['ts'], 'end': None, 'url': u}; out.append(c)
        elif r.get('state') == 'open' and c: c['end'], c['end_url'] = r['ts'], u; c = None
    return out, q

def minutes(x): return (pt(x['end']) - pt(x['start'])).total_seconds() / 60
def closed_minutes(v): return [minutes(x) for x in v if x['end'] and x['state'] == 'closed' and not x.get('end_unknown')]
def expect(durs, pool, elapsed, k=12):
    """How much longer such closures lasted: past closures that ran at least `elapsed` minutes. This airport's own when there are
    at least k of them, else every airport's. None below k. An observed share, not a forecast by anyone."""
    for basis, d in (('this_airport', durs), ('all_airports', pool)):
        s = sorted(v for v in d if v > elapsed)
        if len(s) >= k: return {'basis': basis, 'closures': len(s), 'half_ended_within_min': round(s[len(s) // 2] - elapsed), 'four_of_five_within_min': round(s[min(len(s) - 1, int(len(s) * .8))] - elapsed)}
    return None

TICK = [0]
def head(ch, last):
    """Newest posts. 30.12 (lab/tgfast/fresh.py): the plain address is often a stored copy, behind in 25 of 47 reads, and so is one repeated ?after=
    number; a number that changes every time was behind in 2 of 47. An empty or full answer (20 posts: the newest may be cut off) = the plain page."""
    if last and last > 20:
        TICK[0] += 1
        ps = tg_posts(ch, after=last - 8 - TICK[0] % 6)
        if ps and len(ps) < 20: return ps
    return tg_posts(ch)

def cycle(health):
    rows = load_posts(); have = {(r['src'], r['id']) for r in rows}; new = []
    try:
        ps = max_posts()
        if not ps: raise ValueError('no posts parsed')   # MAX sometimes serves an empty shell
        new += air_rows(MAX, ps, rows); health[MAX] = {'ok_at': nowz(), 'last_id': ps[-1]['id'], 'newest_post_at': z(ps[-1]['ts']), 'error': None}
    except Exception as e: health.setdefault(MAX, {})['error'] = f'{type(e).__name__}: {e}'[:120]
    for ch in (AIR, BRIDGE):
        h = health.setdefault(ch, {})
        try:
            seen = h.get('last_id') or max([i for s, i in have if s == ch] or [0])
            ps = head(ch, seen)
            if ch == AIR and ps and seen:   # a burst longer than one page: walk back to what we have, so no lift is missed
                for _ in range(10):
                    lo = min(p['id'] for p in ps)
                    if lo <= seen + 1: break
                    more = tg_posts(ch, lo)
                    if not more or min(p['id'] for p in more) >= lo: break
                    ps = more + ps
            if not ps: raise ValueError('no posts parsed')
            h.update(ok_at=nowz(), last_id=max(seen, *(p['id'] for p in ps)), newest_post_at=max(h.get('newest_post_at') or '', z(max(p['ts'] for p in ps))), error=None)   # an older copy never takes the clock back
            new += air_rows(AIR, ps, rows + new) if ch == AIR else [{**r, 'seen': nowz()} for r in (row(ch, p) for p in ps) if r and (ch, r['id']) not in have]
        except Exception as e: h['error'] = f'{type(e).__name__}: {e}'[:120]
    if new:
        with open(POSTS, 'a') as f:
            for r in sorted(new, key=lambda r: r['ts']): f.write(json.dumps(r, ensure_ascii=False) + '\n')
        for r in new:
            if r.get('unknown'): print('unknown airport name', r['unknown'], r['id'], flush=True)
    tmp = OUT + '.tmp'; json.dump({'updated': nowz(), 'health': health}, open(tmp, 'w')); os.replace(tmp, OUT)
    return new

if __name__ == '__main__':
    if '--seed' in sys.argv:
        f = sys.argv[sys.argv.index('--seed') + 1]; ch = os.path.basename(f)[:-6]; have = {(r['src'], r['id']) for r in load_posts()}
        rows = [r for r in (row(ch, json.loads(l)) for l in open(f)) if r and (ch, r['id']) not in have]
        with open(POSTS, 'a') as g:
            for r in rows: g.write(json.dumps(r, ensure_ascii=False) + '\n')
        print('seeded', len(rows))
    elif '--once' in sys.argv: print(len(cycle({})), open(OUT).read())
    else:
        H = {}
        while True:
            t0 = time.time()
            try: cycle(H)
            except Exception as e: print('cycle', type(e).__name__, e, flush=True)
            time.sleep(max(5, CYCLE - (time.time() - t0)))
