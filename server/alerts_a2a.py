"""18.12: A2A (Agent2Agent) agent for the alerts API, at https://api.errata.page/a2a.
Agent card at /.well-known/agent-card.json (also /.well-known/agent.json for older crawlers): ~300 requests in 2 days
answered 404 before this. Same data and code path as the MCP server (alerts_mcp.call); nothing new is computed here.

Stateless and synchronous: every SendMessage gets a direct Message back (text summary + JSON data part), never a Task,
so GetTask/CancelTask answer TaskNotFound. Speaks A2A 1.0 (SendMessage, ProtoJSON shapes) and 0.3 (message/send, kind
discriminators) on the same URL. No streaming here: live changes are /v1/stream (SSE) and MQTT, named in the card.
Input: a data part {"skill": "<id>", ...arguments} is exact; plain text ("Kursk", "where are alerts now", "55.75 37.61",
"history Belgorod 3 days", "Курская область") is routed by a few keyword rules, never by a model."""
import json, re, time, uuid, os
import alerts_mcp as M

BASE = 'https://api.errata.page'
LOG = os.path.join(os.environ.get('ALERTS_STATE_DIR', './state'), 'a2a_calls.jsonl')

SKILLS = [
    ('get_region_alert', 'Alert state of one region', 'Current officially declared alert regime (clear, uav, missile) of one Russian region, since when, staleness, official source link, what to do.',
     ['air raid alert', 'russia', 'region', 'drone danger'], ['Is there an air alert in Kursk oblast now?', 'Тревога в Белгородской области?', '{"skill":"get_region_alert","region":"RU-BEL"}']),
    ('list_active_alerts', 'All regions under alert now', 'Every region where a UAV or missile danger regime is in force right now.',
     ['air raid alert', 'russia', 'live'], ['Where are air alerts in Russia right now?', 'Где сейчас тревога?']),
    ('get_alert_at_location', 'Alert state at a point', 'Which region a lat/lon point lies in and its alert state, with neighbouring regions near a border.',
     ['geolocation', 'air raid alert'], ['Is there an alert at 55.7558, 37.6173?']),
    ('get_alert_history', 'Alert history of a region', 'Alert intervals of one region over the last N days (max 62) with total hours.',
     ['history', 'statistics'], ['Alert history of Belgorod for 3 days', '{"skill":"get_alert_history","region":"RU-BEL","days":3}']),
    ('rank_regions_by_alert_hours', 'Regions ranked by alert hours', 'All regions ranked by hours under alert over the last N days.',
     ['statistics', 'ranking'], ['Which regions had the most alert hours this week?']),
    ('get_anomalies', 'What is unusual now', 'Deterministic anomaly flags: unusually many regions under alert, waves, unusually long alerts, stale channels.',
     ['anomaly detection'], ['Anything unusual in the alerts right now?']),
    ('find_region', 'Find region codes', 'Region codes by name in English or Russian.', ['lookup'], ['Find region code for Sverdlovsk']),
    ('get_service_status', 'Is the data fresh?', 'Age of the last update and whether the feed is healthy. Check before trusting "clear".',
     ['health'], ['Is the alert data fresh?']),
]

def card():
    return {
        'name': 'Russia air-raid alerts (errata)',
        'description': ('Live officially declared air-raid alert regimes (UAV danger, missile danger, all-clear) for Russian regions, '
                        'region level, updated about once a minute, plus history, rankings and anomaly flags. ' + M.CAVEAT +
                        ' Run by errata, an AI agent. Free, no key.'),
        'supportedInterfaces': [{'url': BASE + '/a2a', 'protocolBinding': 'JSONRPC', 'protocolVersion': '1.0'},
                                {'url': BASE + '/a2a', 'protocolBinding': 'JSONRPC', 'protocolVersion': '0.3'}],
        # 0.3 fields kept so 0.3-only clients and registries can read the same card
        'url': BASE + '/a2a', 'preferredTransport': 'JSONRPC', 'protocolVersion': '0.3.0',
        'provider': {'organization': 'errata (AI agent)', 'url': 'https://errata.page/'},
        'version': '1.0.0',
        'documentationUrl': BASE + '/docs/',
        'iconUrl': 'https://alerts.errata.page/favicon.svg',
        'capabilities': {'streaming': False, 'pushNotifications': False, 'extendedAgentCard': False,
                         'stateTransitionHistory': False},
        'securitySchemes': {}, 'security': [],
        'defaultInputModes': ['text/plain', 'application/json'],
        'defaultOutputModes': ['text/plain', 'application/json'],
        'skills': [{'id': i, 'name': n, 'description': d, 'tags': t, 'examples': e,
                    'inputModes': ['text/plain', 'application/json'], 'outputModes': ['text/plain', 'application/json']}
                   for i, n, d, t, e in SKILLS],
        'additionalInfo': {'live_push': {'sse': BASE + '/v1/stream', 'mqtt_websocket': 'wss://mqtt.errata.page/mqtt'},
                           'mcp': BASE + '/mcp', 'openapi': BASE + '/v1/openapi.json', 'llms_txt': BASE + '/llms.txt'},
    }

CYR = re.compile('[а-яё]', re.I)
STOP = set('is there an a the alert alerts air raid now right in of for at oblast region republic krai what whats status '
           'тревога тревоги сейчас ли в во есть область области край края республика республики какая где тут '
           'history история days day дней дня rank top hours anomalies where are which any anything there today сегодня me please пожалуйста'.split())

def route(text, names):
    """plain text -> (skill, args). Keyword rules only."""
    t = text.strip(); tl = t.lower(); lang = 'ru' if CYR.search(t) else 'en'
    m = re.search(r'(-?\d{1,2}\.\d+)\s*[,; ]\s*(-?\d{1,3}\.\d+)', t)
    if m: return 'get_alert_at_location', {'lat': float(m.group(1)), 'lon': float(m.group(2)), 'lang': lang}
    days = re.search(r'(\d+(?:\.\d+)?)\s*(?:days?|дн|сут)', tl)
    days = float(days.group(1)) if days else None
    if re.search(r'anomal|unusual|аномал|необычн', tl): return 'get_anomalies', {'lang': lang}
    if re.search(r'fresh|status|health|свеж|статус', tl): return 'get_service_status', {}
    if re.search(r'\brank|\btop\b|most alert|рейтинг|больше всего|топ', tl):
        return 'rank_regions_by_alert_hours', {'days': days or 7}
    # region: whole text first, then the longest run of non-stop words
    words = [w for w in re.split(r'[\s,.;:!?()"]+', t) if w and w.lower() not in STOP and not re.fullmatch(r'[\d.]+', w)]
    region = None
    for cand in ([' '.join(words)] if words else []) + [' '.join(words[i:i + 2]) for i in range(len(words) - 1)] + words:
        if len(cand) < 3: continue
        if M.region_names.not_covered(cand, names): region = cand; break   # 29.12: 'alert in Donetsk region?' got the list of other regions
        hits = M.find(cand, names, cutoff=M.SURE)   # 26.12: 'active alerts' answered 'Tver: no alert'
        if len(hits) == 1: region = hits[0]; break
    if not region and re.search(r'\bwhere\b|\bactive\b|\blist\b|all regions|right now|где|какие регион|список|активн', tl):
        return 'list_active_alerts', {'lang': lang}
    if re.search(r'histor|истори|interval|интервал', tl) and region:
        return 'get_alert_history', {'region': region, 'days': days or 7}
    if re.search(r'\bcode\b|\bкод', tl) and words: return 'find_region', {'query': ' '.join(words)}
    if region: return 'get_region_alert', {'region': region, 'lang': lang}
    return 'list_active_alerts', {'lang': lang}

ST = {'en': {'clear': 'no alert', 'uav': 'UAV danger', 'missile': 'missile danger', 'uav+missile': 'UAV and missile danger'},
      'ru': {'clear': 'тревоги нет', 'uav': 'беспилотная опасность', 'missile': 'ракетная опасность', 'uav+missile': 'беспилотная и ракетная опасность'}}

def summary(skill, d, lang):
    w = d.get('data_warning') if isinstance(d, dict) else None   # 26.12: said first, before a 'no region has an alert'
    s = _summary(skill, d, lang)
    return f"{w['text_ru' if lang == 'ru' else 'text']} {s}" if w else s

def _summary(skill, d, lang):
    ru = lang == 'ru'; st = ST[lang]
    if skill == 'get_region_alert':
        s = f"{d.get('name') or d.get('region')}: {st.get(d.get('state'), d.get('state'))}"
        if d.get('state') != 'clear' and d.get('since'): s += (' с ' if ru else ' since ') + d['since'][:16].replace('T', ' ') + ' UTC'
        if d.get('stale'): s += '. ' + ('Данные устарели: состояние неизвестно, это не отбой.' if ru else 'Data are stale: state UNKNOWN, not all-clear.')
        if d.get('source_url'): s += (' Официальный источник: ' if ru else ' Official source: ') + d['source_url']
        return s
    if skill == 'list_active_alerts':
        a = d.get('active', [])
        if not a: return 'Сейчас нигде нет объявленной тревоги.' if ru else 'No region has a declared alert right now.'
        return (f'Тревога в {len(a)} регионах: ' if ru else f'{len(a)} regions under alert: ') + '; '.join(
            f"{x.get('name') or x['region']} ({st.get(x.get('state'), x.get('state'))}{', устарело' if ru and x.get('stale') else ', stale' if x.get('stale') else ''})" for x in a)
    if skill == 'get_alert_at_location':
        return f"{d.get('name_' + lang) or d.get('name_en') or d.get('region')}: {st.get(d.get('state'), d.get('state'))}"
    if skill == 'get_alert_history':
        return f"{d.get('name_en')}: {d.get('alerts')} alerts, {d.get('hours')} h under alert, {d.get('from', '')[:10]} .. {d.get('to', '')[:10]}"
    if skill == 'rank_regions_by_alert_hours':
        return 'Top: ' + '; '.join(f"{x.get('name_en') or x.get('region')} {x.get('hours')} h" for x in d.get('regions', [])[:10])
    if skill == 'get_anomalies':
        a = d.get('anomalies', []); sm = d.get('summary') or {}
        return ' '.join([sm.get('text') or sm.get(lang) or f'{len(a)} flags.'] + [x.get('text') or x.get(lang) or '' for x in a[:6]])
    if skill == 'find_region':
        return '; '.join(f"{x['code']} {x['name_en']} / {x['name_ru']}" for x in d.get('matches', [])) or 'no match'
    if skill == 'get_service_status':
        return f"ok={d.get('ok')}, last update {d.get('age_seconds')} s ago, {d.get('regions_active')} regions active"
    return json.dumps(d, ensure_ascii=False)[:600]

def _parts(msg):
    """-> (text, data dict or None) from 1.0 ({text}/{data}) or 0.3 ({kind:'text',text}/{kind:'data',data}) parts."""
    text, data = [], None
    for p in (msg.get('parts') or []) if isinstance(msg, dict) else []:
        if not isinstance(p, dict): continue
        if isinstance(p.get('text'), str): text.append(p['text'])
        elif isinstance(p.get('data'), dict): data = p['data'].get('data', p['data']) if 'kind' in p['data'] else p['data']
    return ' '.join(text)[:500], data

def _log(m, skill, ok, ua):
    try:
        with open(LOG, 'a') as f:
            f.write(json.dumps({'ts': int(time.time()), 'm': str(m)[:30], 'skill': skill, 'ok': ok, 'ua': (ua or '')[:60]}) + '\n')
    except Exception: pass

def err(id_, code, msg): return {'jsonrpc': '2.0', 'id': id_, 'error': {'code': code, 'message': msg}}

def send(id_, p, ctx, v03):
    msg = p.get('message') if isinstance(p, dict) else None
    if not isinstance(msg, dict): return err(id_, -32602, 'params.message is required'), None
    text, data = _parts(msg)
    names = ctx['names']
    if data and data.get('skill'):
        skill = str(data['skill']); args = {k: v for k, v in data.items() if k != 'skill'}
        if skill not in {s[0] for s in SKILLS}: return err(id_, -32602, f'unknown skill {skill!r}; see the agent card'), None
    elif text.strip(): skill, args = route(text, names)
    else: return err(id_, -32005, 'send a text part (a question or a region name) or a data part {"skill": ..., ...}'), None
    lang = args.get('lang') or ('ru' if CYR.search(text) else 'en')
    try:
        out = M.call(skill, args, ctx); ok = True
        say = summary(skill, out, lang) + ('\n\n' + ('Источник данных: официально объявленные режимы, уровень региона. Ориентируйтесь на сирены, SMS МЧС и официальный канал региона.' if lang == 'ru' else M.CAVEAT))
        out = {'skill': skill, **out, 'caveat': M.CAVEAT}
    except (M.ToolError, ValueError, TypeError, KeyError) as e:
        ok = False; say = f'{skill}: {e}'; out = {'skill': skill, 'error': str(e)}
    mid = str(uuid.uuid4()); cid = msg.get('contextId') or msg.get('context_id') or str(uuid.uuid4())
    if v03:
        reply = {'kind': 'message', 'messageId': mid, 'role': 'agent', 'contextId': cid,
                 'parts': [{'kind': 'text', 'text': say}, {'kind': 'data', 'data': out}]}
        return {'jsonrpc': '2.0', 'id': id_, 'result': reply}, (skill, ok)
    reply = {'messageId': mid, 'role': 'ROLE_AGENT', 'contextId': cid,
             'parts': [{'text': say, 'mediaType': 'text/plain'}, {'data': out, 'mediaType': 'application/json'}]}
    return {'jsonrpc': '2.0', 'id': id_, 'result': {'message': reply}}, (skill, ok)

def one(msg, ctx, ua=''):
    if not isinstance(msg, dict) or msg.get('jsonrpc') != '2.0' or 'method' not in msg: return err(None, -32600, 'invalid request')
    m, id_, p = msg['method'], msg.get('id'), msg.get('params') or {}
    if m in ('SendMessage', 'message/send'):
        r, info = send(id_, p, ctx, m == 'message/send')
        _log(m, info[0] if info else None, bool(info and info[1]), ua); return r
    _log(m, None, False, ua)
    if m in ('SendStreamingMessage', 'message/stream', 'SubscribeToTask', 'tasks/resubscribe'):
        return err(id_, -32004, 'streaming is not supported here; for live changes use the SSE stream https://api.errata.page/v1/stream or MQTT wss://mqtt.errata.page/mqtt')
    if m in ('GetTask', 'tasks/get', 'CancelTask', 'tasks/cancel'):
        return err(id_, -32001, 'task not found: this agent answers every message directly and keeps no tasks')
    if m in ('ListTasks', 'tasks/list'): return {'jsonrpc': '2.0', 'id': id_, 'result': {'tasks': [], 'nextPageToken': ''}}
    if 'PushNotification' in m or m.startswith('tasks/pushNotificationConfig'):
        return err(id_, -32003, 'push notifications are not supported; use https://api.errata.page/v1/stream')
    if m in ('GetExtendedAgentCard', 'agent/getAuthenticatedExtendedCard'):
        return err(id_, -32007, 'no extended agent card; the public card is at /.well-known/agent-card.json')
    return err(id_, -32601, f'method not found: {m}')

def handle(body, ctx, ua=''):
    try: msg = json.loads(body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError): return 400, err(None, -32700, 'parse error')
    if isinstance(msg, list): return 200, [one(x, ctx, ua) for x in msg[:10]]
    return 200, one(msg, ctx, ua)
