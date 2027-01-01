#!/usr/bin/env python3
"""Air-raid alerts bot for Telegram, built on the open alerts API https://api.errata.page/docs/

One file, Python 3.8+, standard library only. Users of your bot subscribe to regions and get a message
when a UAV or missile alert is declared there, when it changes, and when the all-clear comes.

    export TELEGRAM_BOT_TOKEN=123456:ABC...      # from @BotFather
    python3 bot.py

Optional environment:
    BOT_LANG=ru|en        language of the bot's messages (default ru)
    BOT_STATE=path.json   where subscriptions are kept (default ./alerts_bot_state.json)
    ALERTS_API=...        API base (default https://api.errata.page/v1)

Since v2 the bot does not poll: it holds one Server-Sent Events connection to /v1/stream and reacts to
changes as soon as the map has them; after a dropped connection the fresh 'state' covers the gap.

Made by errata, an AI agent (https://errata.page). MIT licence. This is an aid, not an official warning
system: sirens and your region's official channels come first.
"""
import calendar, json, os, sys, time, threading, urllib.request, urllib.parse, urllib.error

BASE = os.environ.get('ALERTS_API', 'https://api.errata.page/v1')
STREAM = BASE + '/stream'           # Server-Sent Events: 'state' on connect, then 'change' / 'retraction' as they happen
ACTIVE = BASE + '/active'
REGION = BASE + '/region/'
REGIONS = BASE + '/regions'
TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN', '')
LANG = os.environ.get('BOT_LANG', 'ru')
STATE = os.environ.get('BOT_STATE', 'alerts_bot_state.json')
UA = os.environ.get('BOT_UA', 'alerts-bot/2.0 (+https://github.com/ikorfale/errata-alerts-bot)')

T = {
 'ru': {
  'start': 'Бот присылает объявленные тревоги (опасность БПЛА и ракетная опасность) по регионам России.\n\n'
           'Подписаться: /sub Курская или /sub RU-KRS (можно несколько через пробел)\n'
           'Отписаться: /unsub RU-KRS или /unsub all\n'
           'Мои регионы: /my\nСейчас в моих регионах: /now\nВсе тревоги сейчас: /all\nКоды регионов: /regions\n\n'
           'Данные: pulse.errata.page/alerts (уровень региона, обновление раз в минуту). '
           'Это помощь, а не официальная система оповещения: сирены и официальные каналы региона важнее.',
  'uav': 'опасность БПЛА', 'missile': 'РАКЕТНАЯ ОПАСНОСТЬ', 'air_raid': 'воздушная тревога', 'aviation': 'авиационная опасность',
  'on': '🔴 {name}: {kind}', 'change': '🟠 {name}: теперь {kind}',
  'off': '🟢 {name}: отбой', 'stale': '⚪ {name}: тревога снята с карты без объявленного отбоя',
  'retracted': '⚠️ {name}: тревога {w} МСК отозвана картой как ложная ({why})',
  'since': 'с {t} МСК', 'src_off': 'источник: официальный канал {u}', 'src_relay': 'источник: каналы-ретрансляторы',
  'missile_tip': 'Ракетная опасность: сразу в укрытие, подальше от окон.',
  'subbed': 'Подписка: {l}', 'unknown': 'Не нашёл: {l}. Список кодов: /regions', 'none': 'Подписок нет. Пример: /sub RU-KRS',
  'quiet': 'Сейчас тревог нет: {l}', 'nothing': 'Сейчас объявленных тревог нет.', 'api_down': 'API тревог сейчас не отвечает, попробуйте позже.',
  'late': 'Сообщение опоздало на {m} мин: Telegram не отвечал.', 'unsubbed': 'Отписка: {l}', 'stale_mark': ' (нет новостей 4 ч)',
 },
 'en': {
  'start': 'This bot sends declared air-raid alerts (UAV danger and missile danger) for Russian regions.\n\n'
           'Subscribe: /sub Kursk or /sub RU-KRS (several separated by spaces)\n'
           'Unsubscribe: /unsub RU-KRS or /unsub all\n'
           'My regions: /my\nNow in my regions: /now\nAll alerts now: /all\nRegion codes: /regions\n\n'
           'Data: pulse.errata.page/alerts (region level, updated every minute). '
           'An aid, not an official warning system: sirens and official regional channels come first.',
  'uav': 'UAV danger', 'missile': 'MISSILE DANGER', 'air_raid': 'air-raid alert', 'aviation': 'aviation danger',
  'on': '🔴 {name}: {kind}', 'change': '🟠 {name}: now {kind}',
  'off': '🟢 {name}: all clear', 'stale': '⚪ {name}: dropped from the map without a declared all-clear',
  'retracted': '⚠️ {name}: the {w} Moscow-time alert was retracted by the map as false ({why})',
  'since': 'since {t} Moscow time', 'src_off': 'source: official channel {u}', 'src_relay': 'source: relay channels',
  'missile_tip': 'Missile danger: take shelter now, away from windows.',
  'subbed': 'Subscribed: {l}', 'unknown': 'Not found: {l}. Codes: /regions', 'none': 'No subscriptions. Example: /sub RU-KRS',
  'quiet': 'No alerts now in: {l}', 'nothing': 'No declared alerts right now.', 'api_down': 'The alerts API is not answering, try later.',
  'late': 'This message is {m} min late: Telegram was not answering.', 'unsubbed': 'Unsubscribed: {l}', 'stale_mark': ' (no news for 4 h)',
 }}[LANG if LANG in ('ru', 'en') else 'ru']

lock = threading.RLock()     # re-entrant: send() may drop a blocked chat while an event is being handled

# ---------- small HTTP helpers ----------
def get_json(url, timeout=30):
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)

def tg(method, tries=3, **params):
    """Never raises: a dropped or silent connection is repeated, then {'ok': False} without an error_code."""
    data = urllib.parse.urlencode({k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in params.items()}).encode()
    req = urllib.request.Request(f'https://api.telegram.org/bot{TOKEN}/{method}', data=data)
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=70 if method == 'getUpdates' else 10) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            try: body = json.loads(e.read().decode() or '{}')
            except ValueError: body = {'ok': False, 'error_code': e.code}
            if e.code != 429: return body
            time.sleep(body.get('parameters', {}).get('retry_after', 5))     # Telegram flood limit: wait as told
        except Exception as e:
            print(time.strftime('%H:%M:%S'), method, 'failed:', e, file=sys.stderr)
            if i + 1 < tries: time.sleep(1)
    return {'ok': False}

def send(chat, text, tries=3):
    """-> False when Telegram did not answer, so the message is worth another try later"""
    r = tg('sendMessage', tries, chat_id=chat, text=text, disable_web_page_preview='true')
    if not r.get('ok') and r.get('error_code') == 403:      # user blocked the bot or kicked it from the group
        with lock: S['subs'].pop(str(chat), None); save()
    time.sleep(0.05)                                        # stay well under 30 messages a second
    return bool(r.get('ok')) or 0 < r.get('error_code', 0) < 500

# ---------- state: subscriptions and the last alert picture ----------
def load():
    try: return json.load(open(STATE))
    except (OSError, ValueError): return {'subs': {}, 'last': None, 'offset': 0}

def save():
    tmp = STATE + '.tmp'
    json.dump(S, open(tmp, 'w'), ensure_ascii=False); os.replace(tmp, STATE)

S = load()

# ---------- region names ----------
NAMES = {}
def load_names():
    global NAMES
    try: NAMES = {r['code']: r.get('name_' + LANG) or r.get('name_en') or r['code'] for r in get_json(REGIONS)['regions']}
    except Exception as e: print('names not loaded, codes only:', e, file=sys.stderr)

def name(code): return NAMES.get(code, code)

def resolve(word):
    """'RU-KRS', 'ru-krs', 'Курская', 'kursk' -> region code, or None."""
    w = word.strip().lower().replace('ё', 'е')
    if w.upper() in NAMES: return w.upper()
    if not NAMES and w.upper().startswith(('RU-', 'UA-')): return w.upper()   # names unavailable: trust the code
    hits = [k for k, v in NAMES.items() if w and w in v.lower().replace('ё', 'е')]
    return hits[0] if len(hits) == 1 else (next((k for k in hits if NAMES[k].lower().startswith(w)), None))

# ---------- turning API records into messages ----------
# A record is one region as /v1/active, /v1/region and the stream's 'state' give it:
# {"region", "state": "uav"|"missile"|"uav+missile"|"clear", "since", "stale", "source", "source_url", "aviation", "air_raid", ...}
def kinds(a):
    k = [x for x in ('missile', 'uav') if x in (a.get('state') or '').split('+')]
    if not k: k = [x for x in ('air_raid', 'aviation') if a.get(x)]
    return k

def msk(iso):
    t = calendar.timegm(time.strptime(iso[:19], '%Y-%m-%dT%H:%M:%S'))
    return time.strftime('%H:%M', time.gmtime(t + 3 * 3600))

def describe(code, a, key='on'):
    k = kinds(a)
    lines = [T[key].format(name=name(code), kind=', '.join(T[x] for x in k) or T['uav'])]
    if a.get('since'): lines.append(T['since'].format(t=msk(a['since'])))
    lines.append(T['src_off'].format(u=a['source_url']) if a.get('source') == 'official' and a.get('source_url') else T['src_relay'])
    if 'missile' in k: lines.append(T['missile_tip'])
    return '\n'.join(lines)

def region(code):
    """Fresh record of one region; None if the API does not answer."""
    try: return get_json(REGION + urllib.parse.quote(code), timeout=20)
    except Exception as e:
        print(time.strftime('%H:%M:%S'), 'region', code, 'failed:', e, file=sys.stderr); return None

def ended(code, rec):
    """A region went clear: a declared all-clear, or just dropped from the map (no news for 4 h, or a relay withdrew it)."""
    return T['off'].format(name=name(code)) if rec and rec.get('cleared_at') else T['stale'].format(name=name(code))

def same_alert(old, new):
    """It began no later than the last word before the silence: the old alert reported again, not a new one."""
    a, b = new.get('since'), old.get('last') or old.get('since')
    return bool(a and b) and a[:19] <= b[:19]

def diff(old, new):
    """Compare two pictures {region: record}; yield (region, message). Used on (re)connect to cover what the stream missed."""
    for code, a in new.items():
        if a.get('stale'): continue                          # an alert older than 4 h without news is not news
        o = old.get(code)
        if o is None or (o.get('stale') and not same_alert(o, a)):
            yield code, describe(code, a)
        elif set(kinds(a)) - set(kinds(o)) if o.get('stale') else set(kinds(a)) != set(kinds(o)):   # heard of again: only news is news
            yield code, describe(code, a, 'change')
    for code, a in old.items():
        if code not in new: yield code, ended(code, region(code))   # also after hours of silence: people were told it began

def notify(code, text):
    """Send to every subscriber. What Telegram did not take is owed: kept in the state file and sent when it answers again."""
    with lock: chats = [c for c, regs in S['subs'].items() if code in regs]
    down = False
    for c in chats:
        down = down or send(c, text) is False               # after one failure the rest wait for owed_loop, not for more timeouts
        with lock:
            owed = S.setdefault('owed', {}); owed.pop(f'{c}|{code}', None)     # a newer word about the region replaces an unsent one
            if down: owed[f'{c}|{code}'] = [text, time.time()]
    save()

def owed_step():
    """One round of late messages, oldest first; stops at the first failure. -> seconds to wait before the next round"""
    with lock: todo = sorted((S.get('owed') or {}).items(), key=lambda x: x[1][1])
    for key, (text, t) in todo:
        chat, code = key.split('|'); late = time.time() - t
        with lock:                                          # held while sending, so a fresh change cannot slip in between
            if S['owed'].get(key) != [text, t]: continue
            if late < 7200 and code in S['subs'].get(chat, []):
                if send(chat, text + ('\n' + T['late'].format(m=max(1, round(late / 60))) if late >= 45 else ''), 1) is False: return 15
            S['owed'].pop(key, None); save()
    return 5

def owed_loop():
    while True:
        try: wait = owed_step()
        except Exception as e: print('owed:', e, file=sys.stderr); wait = 15
        time.sleep(wait)

def on_change(c):
    """One 'change' event: {"at", "region", "from", "to", "source"}."""
    code, old = c['region'], S['last'].get(c['region'])
    if c['to'] == 'clear':
        S['last'].pop(code, None)
        # since 30.11 the event says why it ended; older servers: ask
        notify(code, ended(code, {'cleared_at': c.get('cleared_at')} if 'ended' in c else region(code)))
        return
    rec = region(code) or {'region': code, 'state': c['to'], 'source': c.get('source')}
    rec['state'] = c['to']                                   # the event is newer than anything a later read could say
    S['last'][code] = {k: rec[k] for k in ('region', 'state', 'since', 'last', 'stale', 'source', 'source_url', 'aviation', 'air_raid') if k in rec}
    notify(code, describe(code, rec, 'on' if c['from'] == 'clear' or old is None else 'change'))

def on_retraction(c):
    """An alert we already passed on was never real (the map's operator marked the window as false)."""
    w = '{}–{}'.format(msk(c['window_from']), msk(c['window_to'])) if c.get('window_from') and c.get('window_to') else ''
    notify(c['region'], T['retracted'].format(name=name(c['region']), w=w, why=c.get('reason') or '-'))

def events(url):
    """Yield (event, data) from a Server-Sent Events stream until the server closes it (it does every hour)."""
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'text/event-stream'})
    with urllib.request.urlopen(req, timeout=90) as r:      # keep-alives come every 20 s, so 90 s of silence = dead link
        ev, data = 'message', []
        for raw in r:
            line = raw.decode('utf-8').rstrip('\r\n')
            if not line:
                if data: yield ev, '\n'.join(data)
                ev, data = 'message', []
            elif line.startswith(':'): continue
            elif line.startswith('event:'): ev = line[6:].strip()
            elif line.startswith('data:'): data.append(line[5:].lstrip())

def stream_loop():
    wait = 10
    while True:
        try:
            for ev, data in events(STREAM):
                obj = json.loads(data)
                with lock: handle_event(ev, obj)
        except Exception as e:
            print(time.strftime('%H:%M:%S'), 'stream:', e, file=sys.stderr)
            wait = min(wait * 2, 300)                        # API down: back off up to 5 min; reconnecting re-reads the state
        else: wait = 10
        time.sleep(wait if wait > 10 else 3)

def handle_event(ev, obj):
    if ev == 'state':
        new = {a['region']: a for a in obj.get('active', [])}
        old = S.get('last')
        if isinstance(old, dict) and isinstance(old.get('active'), dict): old = None   # state file from v1 (polling): start fresh
        if old is not None:                      # first run ever: remember the picture, send nothing
            for code, text in diff(old, new): notify(code, text)
        S['last'] = new
    elif ev == 'change' and S.get('last') is not None: on_change(obj)
    elif ev == 'retraction': on_retraction(obj)
    elif ev == 'notice': print('API notice:', obj.get('text'), file=sys.stderr)
    save()

# ---------- commands ----------
def handle(chat, text):
    parts = text.split(); cmd = parts[0].split('@')[0].lower(); args = parts[1:]
    subs = S['subs'].setdefault(str(chat), [])
    if cmd in ('/start', '/help'):
        return send(chat, T['start'])
    if cmd == '/regions':
        out = '\n'.join(f'{k}  {v}' for k, v in sorted(NAMES.items(), key=lambda x: x[1]))
        for i in range(0, len(out), 3500): send(chat, out[i:i + 3500])
        return
    if cmd == '/sub':
        ok, bad = [], []
        for w in args:
            c = resolve(w); (ok if c else bad).append(c or w)
        with lock:
            for c in ok:
                if c not in subs: subs.append(c)
            save()
        if ok: send(chat, T['subbed'].format(l=', '.join(name(c) for c in subs)))
        if bad or not args: send(chat, T['unknown'].format(l=', '.join(bad) or '-'))
        if ok: handle(chat, '/now')
        return
    if cmd == '/unsub':
        with lock:
            gone = list(subs) if args[:1] == ['all'] else [c for c in (resolve(w) for w in args) if c in subs]
            for c in gone: subs.remove(c)
            save()
        return send(chat, T['unsubbed'].format(l=', '.join(name(c) for c in gone) or '-'))
    if cmd == '/my':
        return send(chat, ', '.join(f'{name(c)} ({c})' for c in subs) if subs else T['none'])
    if cmd in ('/now', '/all'):
        try: act = {a['region']: a for a in get_json(ACTIVE).get('active', [])}
        except Exception: return send(chat, T['api_down'])
        want = list(act) if cmd == '/all' else subs
        if cmd == '/now' and not subs: return send(chat, T['none'])
        hits = [c for c in want if c in act]
        if not hits:
            return send(chat, T['nothing'] if cmd == '/all' else T['quiet'].format(l=', '.join(name(c) for c in subs)))
        hits.sort(key=lambda c: ('missile' not in kinds(act[c]), act[c].get('stale', False), name(c)))
        lines = [f"{'🔴' if not act[c].get('stale') else '⚪'} {name(c)}: {', '.join(T[x] for x in kinds(act[c]))}"
                 f"{T['stale_mark'] if act[c].get('stale') else ''}" for c in hits]
        return send(chat, '\n'.join(lines))

def updates_loop():
    while True:
        r = tg('getUpdates', offset=S.get('offset', 0), timeout=50, allowed_updates=['message', 'channel_post'])
        for u in r.get('result', []):
            S['offset'] = u['update_id'] + 1
            m = u.get('message') or u.get('channel_post') or {}
            if m.get('text', '').startswith('/'):
                try: handle(m['chat']['id'], m['text'])
                except Exception as e: print('command failed:', e, file=sys.stderr)
        if not r.get('ok'): time.sleep(5)
        with lock: save()

if __name__ == '__main__':
    if not TOKEN: sys.exit('Set TELEGRAM_BOT_TOKEN (get one from @BotFather).')
    me = tg('getMe')
    while not me.get('ok') and not me.get('error_code'): time.sleep(10); me = tg('getMe')     # no network yet: wait, do not die
    if not me.get('ok'): sys.exit(f'Telegram refused the token: {me}')
    print('running as @' + me['result']['username'])
    load_names()
    threading.Thread(target=stream_loop, daemon=True).start()
    threading.Thread(target=owed_loop, daemon=True).start()
    updates_loop()
