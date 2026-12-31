#!/usr/bin/env python3
"""region_names.py: a region given in words -> this API's code. Used by alerts_api.filt_regions and /v1/region/<...>.

26.12: /v1/active?region=Москва dropped the Cyrillic letters, was left with no filter and answered 200 with every region's
alerts. Names now resolve; anything not recognised stays as written, so the caller reports it as unknown.
Exact matches only, never prefixes or typos: a wrong region is worse than an error. Names meaning two regions
("Алтай", "Altai", "Moscow region" is NOT one of them) return None."""
import re

GENERIC = {'область', 'обл', 'край', 'республика', 'респ', 'автономный', 'автономная', 'округ', 'ао', 'oblast', 'krai', 'kray',
           'republic', 'of', 'the', 'region', 'autonomous', 'okrug', 'respublika'}
# Names that the generic-word rule cannot derive. The left side is compared after norm().
ALIAS = {
    'RU-MOS': 'moscow city|город москва|г москва|мск',
    'RU-MOW': 'московская|подмосковье|moscow region|moskovskaya',
    'RU-SPE': 'спб|питер|санкт петербург|петербург|spb|st petersburg|petersburg|sankt peterburg',
    'RU-LEN': 'ленобласть', 'UA-43': 'республика крым|симферополь|krym|simferopol', 'UA-40': 'sebastopol|город севастополь|г севастополь',
    'RU-ALT': 'барнаул|barnaul|altai krai|altay krai', 'RU-AL': 'горно алтайск|altai republic|altay republic',
    'RU-AD': 'майкоп', 'RU-BA': 'башкирия|уфа|ufa|bashkiria', 'RU-BU': 'улан удэ', 'RU-CE': 'чеченская|грозный|chechnya|grozny',
    'RU-CU': 'чувашская|чебоксары|chuvashia', 'RU-DA': 'махачкала', 'RU-IN': 'магас', 'RU-KB': 'кабардино балкарская|нальчик',
    'RU-KC': 'карачаево черкесская|черкесск|karachay cherkessia', 'RU-KK': 'абакан', 'RU-KL': 'элиста', 'RU-KO': 'сыктывкар',
    'RU-KR': 'петрозаводск', 'RU-ME': 'йошкар ола', 'RU-MO': 'саранск',
    'RU-SA': 'саха|республика саха якутия|саха якутия|якутск|yakutia', 'RU-SE': 'северная осетия|владикавказ|north ossetia', 'RU-TA': 'казань|kazan',
    'RU-TY': 'тува|кызыл|tyva', 'RU-UD': 'удмуртская|ижевск|izhevsk|udmurtia', 'RU-KDA': 'краснодар|кубань', 'RU-KYA': 'красноярск',
    'RU-KAM': 'камчатка|петропавловск камчатский', 'RU-PER': 'пермь', 'RU-PRI': 'приморье|владивосток|vladivostok',
    'RU-STA': 'ставрополь', 'RU-KHA': 'хабаровск', 'RU-ZAB': 'забайкалье|чита|chita', 'RU-AMU': 'благовещенск', 'RU-ARK': 'архангельск',
    'RU-AST': 'астрахань', 'RU-BEL': 'белгород', 'RU-BRY': 'брянск', 'RU-VLA': 'владимир', 'RU-VGG': 'волгоград', 'RU-VLG': 'вологда',
    'RU-VOR': 'воронеж', 'RU-IVA': 'иваново', 'RU-IRK': 'иркутск', 'RU-KGD': 'калининград', 'RU-KLU': 'калуга', 'RU-KEM': 'кемерово|кузбасс',
    'RU-KIR': 'киров', 'RU-KOS': 'кострома', 'RU-KGN': 'курган', 'RU-KRS': 'курск', 'RU-LIP': 'липецк', 'RU-MAG': 'магадан', 'RU-MUR': 'мурманск',
    'RU-NIZ': 'нижний новгород', 'RU-NGR': 'великий новгород|veliky novgorod', 'RU-NVS': 'новосибирск', 'RU-OMS': 'омск', 'RU-ORE': 'оренбург',
    'RU-ORL': 'орел|orel', 'RU-PNZ': 'пенза', 'RU-PSK': 'псков', 'RU-ROS': 'ростов|ростов на дону|rostov on don', 'RU-RYA': 'рязань', 'RU-SAM': 'самара',
    'RU-SAR': 'саратов', 'RU-SAK': 'сахалин|южно сахалинск', 'RU-SVE': 'екатеринбург|yekaterinburg|ekaterinburg', 'RU-SMO': 'смоленск',
    'RU-TAM': 'тамбов', 'RU-TVE': 'тверь', 'RU-TOM': 'томск', 'RU-TUL': 'тула', 'RU-TYU': 'тюмень', 'RU-ULY': 'ульяновск', 'RU-CHE': 'челябинск',
    'RU-YAR': 'ярославль', 'RU-YEV': 'еврейская|еао|биробиджан|birobidzhan|jewish autonomous oblast', 'RU-NEN': 'нао|нарьян мар',
    'RU-KHM': 'хмао|хмао югра|югра|ханты мансийск|khmao', 'RU-YAN': 'янао|ямал|салехард|yamal', 'RU-CHU': 'чукотка|анадырь|chukotka'}
TWO = {'алтай', 'altai', 'altay', 'altaj'}      # a republic and a krai

def unmojibake(x):
    """Raw UTF-8 in a URL (curl .../region/Москва) reaches http.server as Latin-1 characters."""
    try: return x.encode('latin-1').decode('utf-8')
    except (UnicodeEncodeError, UnicodeDecodeError): return x

def norm(x):
    return ' '.join(re.sub(r'[^0-9a-zа-я]+', ' ', unmojibake(str(x)).lower().replace('ё', 'е')).split())

# 30.12: people and AI assistants guess page addresses and region names in Latin letters (ryazanskaya-oblast, moskva). Every
# Russian name gets its usual romanisations; a letter with several has them all. Still exact: no prefixes, no typos.
_LAT = dict(zip('абвгдезиклмнопрстуф', 'a b v g d e z i k l m n o p r s t u f'.split()))
_LAT.update({'ж': 'zh', 'ч': 'ch', 'ш': 'sh', 'щ': 'shch', 'ъ': '', 'ь': '', 'ы': 'y', 'э': 'e', 'х': ('kh', 'h'), 'ц': 'ts', 'й': ('y', 'i', 'j'),
             'ю': ('yu', 'iu'), 'я': ('ya', 'ia', 'ja')})
def latin(k):
    """All romanisations of a normalised Russian name; one choice per letter for the whole name, so the list stays short."""
    if not re.search('[а-я]', k): return set()
    out = set()
    for kh in _LAT['х']:
        for j in _LAT['й']:
            for yu, ya in zip(_LAT['ю'] + ('yu',), _LAT['я']):
                m = {**_LAT, 'х': kh, 'й': j, 'ю': yu, 'я': ya}
                v = ''.join(m.get(c, c) for c in k)
                out |= {v, re.sub(r'(?<=[a-z])(yy|iy|ii|ij|yi)\b', 'y', v)}      # Краснодарский: krasnodarskiy, krasnodarsky
    return {' '.join(v.split()) for v in out}

def index(names):
    full, short = {}, {}
    def put(d, k, c):
        if k: d.setdefault(k, set()).add(c)
    for c, n in names.items():
        for v in (n.get('en'), n.get('ru')):
            if not v: continue
            k = norm(v); put(full, k, c); put(short, ' '.join(w for w in k.split() if w not in GENERIC), c)
        for a in ALIAS.get(c, '').split('|'): put(full, norm(a), c)
    lat = {}, {}      # second, so that a romanisation never changes what an English name or an alias already means
    for d, e in zip((full, short), lat):
        for k, cs in d.items():
            for v in latin(k):
                for c in cs: put(e, v, c)
                w = ' '.join(x for x in v.split() if x not in GENERIC)
                if d is full and w: [put(lat[1], w, c) for c in cs]
    for e in lat:
        for k, cs in e.items():
            if k not in full and k not in short and k not in TWO: (full if e is lat[0] else short).setdefault(k, set()).update(cs)
    return full, short

_IDX = {}
def lookup(x, names):
    """The code for a name, or None when it is unknown or means two regions."""
    key = (id(names), len(names))
    if key not in _IDX: _IDX.clear(); _IDX[key] = index(names)
    full, short = _IDX[key]; k = norm(x)
    if not k or k in TWO: return None
    hit = full.get(k)
    if not hit:
        s = ' '.join(w for w in k.split() if w not in GENERIC)
        if s in TWO: return None
        hit = full.get(s) or short.get(s)
        # "московская область" must not fall through to the city, nor "Moscow Oblast": both are full names above
    return next(iter(hit)) if hit and len(hit) == 1 else None

# 29.12: UA-14, DNR and RU-LUG were answered "did you mean Crimea / Vologda / Udmurtia": a client that follows the hint shows another
# region's calm. Regions this API has no data for get no guess, only the plain fact. Codes: ISO 3166-2:UA plus the ones apps really sent.
_OUT = {'UA-14': 'Donetsk', 'UA-09': 'Luhansk', 'UA-23': 'Zaporizhzhia', 'UA-65': 'Kherson'}
_OUT_AS = {'DNR': 'UA-14', 'DPR': 'UA-14', 'DON': 'UA-14', 'LNR': 'UA-09', 'LPR': 'UA-09', 'LUG': 'UA-09', 'ZAP': 'UA-23', 'KHE': 'UA-65'}
_OUT_NAME = (('UA-14', ('донецкая', 'донецкая народная', 'днр', 'donetsk')), ('UA-09', ('луганская', 'луганская народная', 'лнр', 'luhansk', 'lugansk')),
             ('UA-23', ('запорожская', 'zaporizhzhia', 'zaporozhye')), ('UA-65', ('херсонская', 'kherson')))
_KIND = {'область', 'обл', 'республика', 'region', 'oblast', 'republic', 'peoples', "people's"}
NOT_COVERED = 'This API has no data for this region. That is not "no alert": it says nothing about danger there.'
def not_covered(x, names):
    """{'sent', 'region'?, 'note'} when x is a real place outside this API's regions, else None (a typo of a known code is not one)."""
    raw = str(x or '').strip(); c = re.sub(r'[^A-Z0-9-]', '', raw.upper())
    if c and c in names: return None
    parts = c.split('-'); hit = None
    if parts[0] == 'UA' and len(parts) > 1: hit = '-'.join(parts[:2]); hit = _OUT_AS.get(parts[1], hit)
    elif parts[-1] in _OUT_AS and (len(parts) == 1 or parts[0] in ('RU', 'RUS') and len(parts) == 2): hit = _OUT_AS[parts[-1]]
    elif re.fullmatch(r'(BY|KZ|GE|MD|LV|LT|EE|FI|PL)-[A-Z0-9]{1,3}', c): hit = c
    else:
        w = ' '.join(t for t in re.split(r'[\s\-.,()_]+', raw.lower()) if t and t not in _KIND)
        hit = next((k for k, ns in _OUT_NAME if w in ns), None)
    if not hit or hit in names: return None
    return {'sent': raw[:40], **({'region': _OUT[hit]} if hit in _OUT else {}), 'note': NOT_COVERED}

def slug(en):
    """The region's page address on the map site; the same rule as slug() in errata-pulse/build_alerts.py."""
    return re.sub(r'[^a-z0-9]+', '-', en.replace(' (occupied)', '').lower()).strip('-')

def page_for(path, names, code=None):
    """/ru/alerts/<guess>/ -> /ru/alerts/<the region's page>/, or None. For addresses the web server has no page for (30.12)."""
    m = re.fullmatch(r'/(en|ru)/alerts/([^/]{2,80})/?', unmojibake(str(path)))
    if not m: return None
    g = re.sub(r'\.html?$', '', m[2]); c = lookup(g, names) or lookup(re.sub(r'[-_ ]occupied$', '', g), names)
    if not c and code:
        c = code(g) if re.fullmatch(r'[A-Za-z]{2}-[A-Za-z0-9]{2,3}', g) else None
        if c not in names: c = None
    if not c: return None
    sl = slug(names[c]['en'])
    return f'/{m[1]}/alerts/{sl}/' if sl != m[2] else None      # never back to the address that just failed
