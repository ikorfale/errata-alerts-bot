#!/usr/bin/env python3
"""transport.py — airport restrictions as announced by Rosaviatsia (t.me/favt_info) and the state of the Crimean Bridge road as
announced by its official information channel (t.me/most_official). User service errata-transport (29.12.2026).

Only official posts, one state per airport: closed (ВВЕДЕНЫ ограничения на прием и выпуск), by_agreement (принимает и отправляет рейсы
по согласованию), open (СНЯТЫ). No cause is stored or implied (rule of 14.12), nothing is linked to alerts.
Writes pulse/alerts_live/transport_posts.jsonl (append-only: id, ts, src, set) and transport.json (now, health) every CYCLE s.
transport.py --once | --seed FILE (backfill made by lab/transport/backfill.py) | --audit
"""
import json, os, re, sys, time, html, bisect, urllib.request, datetime as dt
LIVE = os.environ.get('ALERTS_DATA_DIR', './data')
POSTS, OUT = os.path.join(LIVE, 'transport_posts.jsonl'), os.path.join(LIVE, 'transport.json')
AIR, BRIDGE, CYCLE = 'favt_info', 'most_official', 60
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
_CLOSE = re.compile(r'ВВЕДЕН[ЫО]\s*(?:дополнительн\w*\W*)?(?:временн\w*\s*)?ограничени\w*\s*на\s+при[её]м', re.I)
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

def tg_posts(ch, before=None):
    s = urllib.request.urlopen(urllib.request.Request(f'https://t.me/s/{ch}' + (f'?before={before}' if before else ''), headers={'User-Agent': UA}), timeout=20).read().decode('utf-8', 'replace')
    out = []
    for b in s.split('tgme_widget_message_wrap')[1:]:
        i = re.search(r'data-post="[^"/]+/(\d+)"', b); t = re.search(r'<time datetime="([^"]+)" class="time"', b) or re.search(r'datetime="([^"]+)"', b); x = re.search(r'js-message_text"[^>]*>(.*?)</div>', b, re.S)
        if i and t: out.append({'id': int(i.group(1)), 'ts': t.group(1), 'text': html.unescape(re.sub('<[^>]+>', '', re.sub(r'<br\s*/?>', '\n', x.group(1)))) if x else ''})
    return out

def z(ts): return dt.datetime.fromisoformat(ts.replace('Z', '+00:00')).astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')
def pt(s): return dt.datetime.fromisoformat(s.replace('Z', '+00:00'))
def nowz(): return dt.datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')

def row(ch, m):
    p = (parse_air if ch == AIR else parse_bridge)(m['text'])
    return {'src': ch, 'id': m['id'], 'ts': z(m['ts']), **p} if p else None

def load_posts(f=POSTS):
    out = {}
    try:
        for l in open(f):
            try: r = json.loads(l); out[(r['src'], r['id'])] = r
            except (ValueError, KeyError): pass
    except OSError: pass
    return sorted(out.values(), key=lambda r: (r['ts'], r['id']))

def intervals(posts):
    """{airport id: [{state, start, end|None, url, end_url}]} for closed and by_agreement; a repeated post of the same state continues it.
    Also the latest announced working hours per airport."""
    cur, out, hours = {}, {}, {}
    for r in posts:
        if r['src'] != AIR: continue
        u = f"https://t.me/{AIR}/{r['id']}"
        for a, h in (r.get('hours') or {}).items(): hours[a] = {'from': h[0], 'to': h[1], 'announced': r['ts'], 'source_url': u}
        for a in (list(cur) if r['ids'] == ['*'] else r['ids']):
            c = cur.get(a)
            if c and c['state'] == r['state']: c['confirmed'] = r['ts']; continue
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
def expect(durs, pool, elapsed, k=12):
    """How much longer such closures lasted: past closures that ran at least `elapsed` minutes. This airport's own when there are
    at least k of them, else every airport's. None below k. An observed share, not a forecast by anyone."""
    for basis, d in (('this_airport', durs), ('all_airports', pool)):
        s = sorted(v for v in d if v > elapsed)
        if len(s) >= k: return {'basis': basis, 'closures': len(s), 'half_ended_within_min': round(s[len(s) // 2] - elapsed), 'four_of_five_within_min': round(s[min(len(s) - 1, int(len(s) * .8))] - elapsed)}
    return None

def cycle(health):
    have = {(r['src'], r['id']) for r in load_posts()}; new = []
    for ch in (AIR, BRIDGE):
        h = health.setdefault(ch, {})
        try:
            ps = tg_posts(ch)
            seen = h.get('last_id') or max([i for s, i in have if s == ch] or [0])
            if ch == AIR and ps and seen:   # a burst longer than one page: walk back to what we have, so no lift is missed
                for _ in range(10):
                    lo = min(p['id'] for p in ps)
                    if lo <= seen + 1: break
                    more = tg_posts(ch, lo)
                    if not more or min(p['id'] for p in more) >= lo: break
                    ps = more + ps
            if not ps: raise ValueError('no posts parsed')
            h.update(ok_at=nowz(), last_id=max(p['id'] for p in ps), newest_post_at=z(max(p['ts'] for p in ps)), error=None)
            new += [r for r in (row(ch, p) for p in ps) if r and (ch, r['id']) not in have]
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
