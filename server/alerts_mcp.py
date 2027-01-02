"""11.12: MCP server (Streamable HTTP, stateless, JSON responses) for the alerts API, at https://api.errata.page/mcp.
An AI assistant can ask "is there an alert in Kursk oblast now?" and gets the answer from the same data as /v1,
with the staleness rule spelled out: stale or missing data means UNKNOWN, never all-clear.

Wire-up: alerts_api.py calls handle(body_bytes, ctx) on POST /api/v1/mcp; ctx gives api(path, q) and names (S.names).
No sessions, no server->client requests, no SSE: GET answers 405 as the spec allows."""
import json, re, difflib, os, time
import region_names

# 14.12 (#1060): method log for the weekly MCP-clients count. No IP, no arguments: date, method, client name
# (initialize) or tool name (tools/call). Never allowed to break a request.
MLOG = os.path.expanduser('~/work/data/mcp_methods.jsonl')
def _mlog(m, p):
    try:
        who = (p.get('clientInfo') or {}).get('name') if m == 'initialize' else p.get('name') if m == 'tools/call' else None
        with open(MLOG, 'a') as f:
            f.write(json.dumps({'t': time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime()), 'm': str(m)[:40],
                                'w': str(who)[:60] if who is not None else None}) + '\n')
    except Exception: pass

PROTOCOLS = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
SERVER = {'name': 'errata-russia-air-alerts', 'title': 'Russia air-raid alerts (errata)', 'version': '1.0.0',
          'websiteUrl': 'https://api.errata.page/'}
CAVEAT = ('Officially declared regional alert regimes (UAV / missile danger), read from regional official channels and relays, '
          'region level only. Sirens, MChS SMS and the region\'s official channel come first. If stale is true or data is old, '
          'the state is UNKNOWN, not all-clear. Not for operational or military use.')
INSTRUCTIONS = ('Live officially declared air-raid alert regimes for Russian regions (and Crimea/Sevastopol as UA-43/UA-40), '
                'region level, updated about once a minute. Tools accept a region code (RU-KRS, KRS) or a name in English or '
                'Russian ("Kursk", "Курская"). Always tell the user: stale/old data means unknown, not all-clear; for safety '
                'follow sirens, MChS SMS and the official channel (source_url). Note: in this API RU-MOS is Moscow city and '
                'RU-MOW Moscow Oblast (reverse of ISO); names are given with every answer. Docs: https://api.errata.page/llms.txt')

LANG = {'type': 'string', 'enum': ['en', 'ru'], 'description': 'language of names and guidance, default en'}
REGION = {'type': 'string', 'description': 'region code (RU-KRS, KRS, RU-SPE) or name in English or Russian ("Kursk", "Санкт-Петербург")'}
TOOLS = [
    {'name': 'get_region_alert', 'title': 'Alert state of one region',
     'description': 'Current alert state of one region (clear, uav, missile, uav+missile), since when, whether data are stale, '
                    'the official source link, hours and number of alerts in the last 24 h and 7 days, recent intervals, and what to do.',
     'inputSchema': {'type': 'object', 'properties': {'region': REGION, 'lang': LANG}, 'required': ['region']},
     'annotations': {'readOnlyHint': True, 'openWorldHint': False}},
    {'name': 'list_active_alerts', 'title': 'All regions with an alert now',
     'description': 'Every region where an alert regime is in force right now, with kind, start time, stale flag and source.',
     'inputSchema': {'type': 'object', 'properties': {'lang': LANG}},
     'annotations': {'readOnlyHint': True, 'openWorldHint': False}},
    {'name': 'get_alert_history', 'title': 'Alert intervals of a region',
     'description': 'Alert intervals (start, end, kind) of one region over the last N days (default 7, max 62), with total hours. '
                    'Interval times are +-5 min; end_unknown means our snapshots stopped, not an all-clear.',
     'inputSchema': {'type': 'object', 'properties': {'region': REGION, 'days': {'type': 'number', 'minimum': 0.1, 'maximum': 62}}, 'required': ['region']},
     'annotations': {'readOnlyHint': True, 'openWorldHint': False}},
    {'name': 'rank_regions_by_alert_hours', 'title': 'Regions ranked by alert hours',
     'description': 'All regions ranked by hours under alert over the last N days (default 7, max 62). Hours are an upper bound.',
     'inputSchema': {'type': 'object', 'properties': {'days': {'type': 'number', 'minimum': 0.1, 'maximum': 62}, 'top': {'type': 'integer', 'minimum': 1, 'maximum': 100}}},
     'annotations': {'readOnlyHint': True, 'openWorldHint': False}},
    {'name': 'find_region', 'title': 'Find region codes',
     'description': 'Look up region codes by name or partial name; returns code, ISO 3166-2 code and names in English and Russian.',
     'inputSchema': {'type': 'object', 'properties': {'query': {'type': 'string'}}, 'required': ['query']},
     'annotations': {'readOnlyHint': True, 'openWorldHint': False}},
    {'name': 'get_anomalies', 'title': 'What is unusual right now',
     'description': 'Live anomalies from deterministic detectors (rebuilt every 60 s): how many regions are under alert now against '
                    'the last 28 days (percentile, level), a wave of new alerts in the last hour, alerts longer than 90% of the '
                    "region's own, alerts at an unusual hour, flickering on/off, stale alerts and unreadable official channels. "
                    'Each flag has the value, the norm and a sentence in EN/RU. Optional region filter. Says the record is unusual, never why.',
     'inputSchema': {'type': 'object', 'properties': {'region': {'type': 'string', 'description': 'optional: region code or name'}, 'lang': LANG}},
     'annotations': {'readOnlyHint': True, 'openWorldHint': False}},
    {'name': 'get_alert_at_location', 'title': 'Alert state at a point (lat/lon)',
     'description': 'Which region a point lies in (WGS84 decimal degrees) and its alert state now: region code and names, state, '
                    'since, and near_border (regions whose outline is within 3 km, since outlines are simplified to ~0.3 km; near a '
                    'border check those too). A point just off the coast (<=2 km) gets the nearest region with match=nearest_outline; '
                    'a point farther from every region is an error listing the nearest ones.',
     'inputSchema': {'type': 'object', 'properties': {'lat': {'type': 'number', 'minimum': -90, 'maximum': 90, 'description': 'latitude, e.g. 55.7558'},
                                                      'lon': {'type': 'number', 'minimum': -180, 'maximum': 180, 'description': 'longitude, e.g. 37.6173'},
                                                      'lang': LANG}, 'required': ['lat', 'lon']},
     'annotations': {'readOnlyHint': True, 'openWorldHint': False}},
    {'name': 'get_alert_summary', 'title': 'What was declared last night (or a day, or 24 h)',
     'description': 'Alerts declared in Russian regions during the latest finished night (21:00-09:00 Moscow time, named by its morning), a Moscow day, or the last 24 h: one ready text, '
                    'number of regions, missile regions, peak, and minutes per region. Use it for "what happened overnight". Declared alerts only: no strikes, damage or causes.',
     'inputSchema': {'type': 'object', 'properties': {'period': {'type': 'string', 'enum': ['night', 'day', '24h'], 'default': 'night'},
                                                      'date': {'type': 'string', 'description': 'optional: YYYY-MM-DD, Moscow time (not with 24h)'},
                                                      'region': {'type': 'string', 'description': 'optional: region code or name'}, 'lang': LANG}},
     'annotations': {'readOnlyHint': True, 'openWorldHint': False}},
    {'name': 'get_airport_restrictions', 'title': 'Closed airports in Russia now',
     'description': 'Airports where Rosaviatsia has restricted arrivals and departures now (closed, or flights by agreement only), since when, the announcement link, '
                    'and how long past closures like it lasted. Russian airports only. Give airport (IATA/ICAO code or name, comma-separated) for particular ones: open, unknown (channel unreadable) and no_record '
                    '(nothing announced, not the same as open) are then returned too. Not a flight status.',
     'inputSchema': {'type': 'object', 'properties': {'airport': {'type': 'string', 'description': 'optional: IATA or ICAO codes or names, e.g. SVO,Kazan; a city name gives all its airports; Russian airports only'}, 'lang': LANG}},
     'annotations': {'readOnlyHint': True, 'openWorldHint': False}},
    {'name': 'get_crimean_bridge_status', 'title': 'Crimean Bridge road now',
     'description': 'Whether the Crimean Bridge road is open or closed by its official channel, since when, vehicles waiting for inspection on the Taman and Kerch sides, closures of the last 7 days.',
     'inputSchema': {'type': 'object', 'properties': {'lang': LANG}},
     'annotations': {'readOnlyHint': True, 'openWorldHint': False}},
    {'name': 'get_service_status', 'title': 'Is the data fresh?',
     'description': 'Health of the alert feed: age of the last update in seconds, ok flag, number of active regions. Check it before '
                    'trusting a "clear" answer.',
     'inputSchema': {'type': 'object', 'properties': {}},
     'annotations': {'readOnlyHint': True, 'openWorldHint': False}},
]

class ToolError(Exception): pass

SURE = 0.8   # 26.12: at 0.6 'active' was Tver and 'drone' was Voronezh; a state is given only for a close spelling, 0.6 is for suggestions

def _words(s): return [w for w in re.split(r'[\s\-.,()]+', s.lower()) if w]

def find(query, names, k=5, cutoff=0.6):
    q = str(query or '').strip()
    if not q: return []
    c = re.sub(r'[^A-Z0-9-]', '', q.upper())
    for cand in (c, 'RU-' + c, {'RU-CR': 'UA-43', 'RU-SEV': 'UA-40', 'CR': 'UA-43', 'SEV': 'UA-40'}.get(c, '')):
        if cand in names: return [cand]
    ql = q.lower().replace('ё', 'е')
    exact = [r for r, n in names.items() if ql in ((n.get('en') or '').lower(), (n.get('ru') or '').lower().replace('ё', 'е'))]
    if exact: return exact
    qw = _words(ql)
    def score(r):
        hay = _words(((names[r].get('en') or '') + ' ' + (names[r].get('ru') or '')).replace('ё', 'е'))
        # each query word must be a prefix (>=4 letters, to absorb Russian case endings) of some name word
        ok = all(any(h.startswith(w[:max(4, len(w) - 2)]) if len(w) >= 4 else h.startswith(w) for h in hay) for w in qw)
        return ok
    hits = [r for r in names if score(r)]
    if not hits:
        allnames = {}
        for r, n in names.items():
            for v in (n.get('en'), n.get('ru')):
                if v: allnames[v.lower()] = r
        hits = list(dict.fromkeys(allnames[m] for m in difflib.get_close_matches(ql, list(allnames), n=k, cutoff=cutoff)))
    return hits[:k]

def one_region(arg, names):
    nc = region_names.not_covered(arg, names)
    if nc: raise ToolError(f'{arg!r} is outside this service. ' + nc['note'])
    hits = find(arg, names, cutoff=SURE)
    if len(hits) == 1: return hits[0]
    if not hits:
        near = find(arg, names)
        raise ToolError(f'no region matches {arg!r}' + ('; did you mean ' + ' or '.join(f'{r} ({names[r].get("en")})' for r in near) + '?' if near else '') + '; use find_region or a code like RU-KRS')
    raise ToolError(f'{arg!r} matches several regions: ' + ', '.join(f'{r} ({names[r].get("en")})' for r in hits) + '; pass the code')

def strip(d, lang):
    d = {k: v for k, v in d.items() if k not in ('docs', 'api_notice', 'insight')}
    g = d.get('guidance')
    if isinstance(g, dict):
        loc = g.get(lang) or g.get('en') or g   # with ?lang= the API flattens one language into g itself
        d['guidance'] = {'state': g.get('state'), **{k: loc.get(k) for k in ('title', 'meaning', 'what_to_do', 'caveats', 'note') if loc.get(k)}}
    return d

def call(name, a, ctx):
    api, names = ctx['api'], ctx['names']
    lang = 'ru' if str(a.get('lang', '')).lower() == 'ru' else 'en'
    def get(path, q=None):
        r = api(path, q or {})
        if isinstance(r, tuple): raise ToolError(json.dumps(r[1], ensure_ascii=False)[:500])
        return r
    if name == 'get_region_alert':
        r = one_region(a.get('region'), names)
        d = strip(get('/api/v1/region/' + r, {'lang': [lang]}), lang)
        d['name'] = names[r].get(lang) or names[r].get('en')
        return d
    if name == 'list_active_alerts':
        d = get('/api/v1/active', {'lang': [lang]})
        for x in d.get('active', []): x.setdefault('name', (names.get(x['region']) or {}).get(lang))
        return {k: v for k, v in d.items() if k not in ('docs', 'api_notice')}
    if name == 'get_alert_history':
        r = one_region(a.get('region'), names)
        days = min(max(float(a.get('days') or 7), 0.1), 62)
        d = get('/api/v1/history', {'region': [r], 'days': [str(days)]})
        iv = (d.get('regions') or {}).get(r, [])
        return {'region': r, 'name_en': names[r].get('en'), 'name_ru': names[r].get('ru'), 'from': d.get('from'), 'to': d.get('to'),
                'alerts': len(iv), 'hours': round(sum(c.get('minutes_in_range', 0) for c in iv) / 60, 2),
                'intervals': iv[-200:], 'precision': d.get('precision'), **{k: d[k] for k in ('data_since', 'partial_range', 'clamped', 'data_warning') if k in d}}
    if name == 'rank_regions_by_alert_hours':
        days = min(max(float(a.get('days') or 7), 0.1), 62); top = min(max(int(a.get('top') or 20), 1), 100)
        d = get('/api/v1/stats', {'days': [str(days)]})
        return {'from': d.get('from'), 'to': d.get('to'), 'note': d.get('note'), 'regions': d.get('regions', [])[:top], **{k: d[k] for k in ('data_warning',) if k in d}}
    if name == 'find_region':
        nc = region_names.not_covered(a.get('query'), names)
        if nc: return {'matches': [], 'not_covered': nc}
        hits = find(a.get('query'), names, 8)
        return {'matches': [{'code': r, 'iso_3166_2': {'RU-MOS': 'RU-MOW', 'RU-MOW': 'RU-MOS'}.get(r, r),
                             'name_en': names[r].get('en'), 'name_ru': names[r].get('ru')} for r in hits]}
    if name == 'get_anomalies':
        q = {'lang': [lang]}
        if a.get('region'): q['region'] = [one_region(a.get('region'), names)]
        d = get('/api/v1/anomalies', q)
        return {k: v for k, v in d.items() if k not in ('docs', 'api_notice')}
    if name == 'get_alert_at_location':   # 16.12 (#1114): same code path as /v1/locate
        try: lat, lon = float(a.get('lat')), float(a.get('lon'))
        except (TypeError, ValueError): raise ToolError('give lat and lon as decimal degrees (WGS84), e.g. lat=55.7558, lon=37.6173')
        if not (-90 <= lat <= 90 and -180 <= lon <= 180): raise ToolError('lat must be in -90..90 and lon in -180..180')
        r = api('/api/v1/locate', {'lat': [repr(lat)], 'lon': [repr(lon)], 'lang': [lang]})
        if isinstance(r, tuple):
            e = r[1] if isinstance(r[1], dict) else {}
            near = '; '.join(f"{x.get('region')} {x.get('name_' + lang) or x.get('name_en')} {x.get('distance_km')} km ({x.get('state')})" for x in e.get('nearest', []))
            raise ToolError(f"no region of this API at {lat}, {lon} (outside Russia's regions covered here, or at sea)" + (f'; nearest: {near}' if near else ''))
        return {k: v for k, v in r.items() if k not in ('docs', 'api_notice', 'insight')}
    if name == 'get_alert_summary':
        q = {'lang': [lang], 'period': [str(a.get('period') or 'night')]}
        if a.get('date'): q['date'] = [str(a['date'])]
        if a.get('region'): q['region'] = [one_region(a['region'], names)]
        return {k: v for k, v in get('/api/v1/summary', q).items() if k not in ('docs', 'api_notice')}
    if name == 'get_airport_restrictions':
        d = get('/api/v1/airports', {'lang': [lang], **({'airport': [str(a['airport'])]} if a.get('airport') else {})})
        return {k: v for k, v in d.items() if k != 'docs'}
    if name == 'get_crimean_bridge_status': return {k: v for k, v in get('/api/v1/bridge', {'lang': [lang]}).items() if k != 'docs'}
    if name == 'get_service_status':
        d = get('/api/v1/status')
        return {k: d.get(k) for k in ('updated', 'ok', 'age_seconds', 'refresh_seconds', 'regions_active', 'history_from')} | {k: d[k] for k in ('data_warning',) if k in d}
    raise KeyError(name)

def rpc_error(id_, code, msg): return {'jsonrpc': '2.0', 'id': id_, 'error': {'code': code, 'message': msg}}

def one(msg, ctx):
    """-> response dict, or None for a notification/response."""
    if not isinstance(msg, dict) or msg.get('jsonrpc') != '2.0': return rpc_error(None, -32600, 'invalid request')
    if 'method' not in msg: return None              # a response from the client: nothing to do
    m, id_, p = msg['method'], msg.get('id'), msg.get('params') or {}
    if 'id' not in msg: return None                   # notification (notifications/initialized etc.)
    if isinstance(p, dict): _mlog(m, p)
    if m == 'initialize':
        want = str(p.get('protocolVersion') or '')
        return {'jsonrpc': '2.0', 'id': id_, 'result': {'protocolVersion': want if want in PROTOCOLS else PROTOCOLS[0],
                'capabilities': {'tools': {'listChanged': False}}, 'serverInfo': SERVER, 'instructions': INSTRUCTIONS}}
    if m == 'ping': return {'jsonrpc': '2.0', 'id': id_, 'result': {}}
    if m == 'tools/list': return {'jsonrpc': '2.0', 'id': id_, 'result': {'tools': TOOLS}}
    if m == 'tools/call':
        name, a = p.get('name'), p.get('arguments') or {}
        if name not in {t['name'] for t in TOOLS}: return rpc_error(id_, -32602, f'unknown tool: {name}')
        if not isinstance(a, dict): return rpc_error(id_, -32602, 'arguments must be an object')
        try:
            out = call(name, a, ctx); out = out if name in ('get_airport_restrictions', 'get_crimean_bridge_status') else {**out, 'caveat': CAVEAT}   # those carry their own note
            return {'jsonrpc': '2.0', 'id': id_, 'result': {'content': [{'type': 'text', 'text': json.dumps(out, ensure_ascii=False)}],
                    'structuredContent': out, 'isError': False}}
        except (ToolError, ValueError, TypeError) as e:
            return {'jsonrpc': '2.0', 'id': id_, 'result': {'content': [{'type': 'text', 'text': str(e)}], 'isError': True}}
    if m in ('resources/list', 'prompts/list'): return {'jsonrpc': '2.0', 'id': id_, 'result': {m.split('/')[0]: []}}
    return rpc_error(id_, -32601, f'method not found: {m}')

def handle(body, ctx):
    """-> (http_code, obj or None). None = 202 Accepted, no body."""
    try: msg = json.loads(body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError): return 400, rpc_error(None, -32700, 'parse error')
    if isinstance(msg, list):                          # batches (2025-03-26) still answered
        out = [r for r in (one(x, ctx) for x in msg[:20]) if r is not None]
        return (200, out) if out else (202, None)
    r = one(msg, ctx)
    return (200, r) if r is not None else (202, None)
