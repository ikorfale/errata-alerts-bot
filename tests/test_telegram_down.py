"""Telegram drops or ignores connections for a while: the bot must stay up and no subscriber may lose an alert.
usage: python3 tests/test_telegram_down.py [path/to/bot.py]   (offline: Telegram is faked, no waiting)"""
import importlib.util, io, json, os, sys, tempfile, time, urllib.error, urllib.parse
D = tempfile.mkdtemp(); os.environ.update(TELEGRAM_BOT_TOKEN='x', BOT_STATE=D + '/s.json', BOT_LANG='en')
src = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'bot.py')
spec = importlib.util.spec_from_file_location('bot', src); bot = importlib.util.module_from_spec(spec); spec.loader.exec_module(bot)
clock = [time.time()]
class Clock:
    def __getattr__(self, k): return getattr(time, k)
    def time(self): return clock[0]
    def sleep(self, x): clock[0] += x
bot.time = Clock(); fail, got = [0], []
def urlopen(req, timeout=None):
    if 'telegram' not in req.full_url: raise urllib.error.URLError('no API in this test')
    if fail[0]: fail[0] -= 1; clock[0] += timeout; raise urllib.error.URLError('reset')
    p = dict(urllib.parse.parse_qsl(req.data.decode())); got.append((p.get('chat_id'), p.get('text', '')))
    return io.BytesIO(b'{"ok": true, "result": []}')
bot.urllib.request.urlopen = urlopen
bot.S.update(subs={'1': ['RU-KRS'], '2': ['RU-KRS'], '3': ['RU-KRS']}, last={})
change = lambda a, b: bot.handle_event('change', {'region': 'RU-KRS', 'from': a, 'to': b, 'source': 'official', 'ended': 'all_clear', 'cleared_at': '2027-01-01T08:00:00Z'})
bad = []
def want(what, x, exp):
    print('ok  ' if x == exp else 'FAIL', what, '' if x == exp else f'{x} != {exp}')
    if x != exp: bad.append(what)
def run(what, f):
    try: f()
    except Exception as e: want(what + ' must not raise', repr(e), None)
fail[0] = 1; run('getUpdates', lambda: want('a dropped long poll does not stop the bot', bot.tg('getUpdates').get('ok'), True)); got.clear()
fail[0] = 1; run('one reset', lambda: change('clear', 'uav')); want('one reset: everyone is told once', sorted(c for c, _ in got), ['1', '2', '3']); got.clear()
fail[0] = 10 ** 9; run('outage', lambda: change('uav', 'missile')); want('outage: nothing sent', got, [])
saved = json.load(open(D + '/s.json')); want('the debt is saved', len(saved.get('owed', {})), 3)
step = getattr(bot, 'owed_step', lambda: None); step(); want('still down: debt kept', len(bot.S.get('owed', {})), 3)
fail[0] = 0; clock[0] += 60; step(); want('back: everyone is told once, marked late', sorted((c, 'late' in t) for c, t in got), [('1', True), ('2', True), ('3', True)]); got.clear()
step(); want('and only once', got, [])
fail[0] = 10 ** 9; run('outage', lambda: change('missile', 'uav')); run('outage', lambda: change('uav', 'clear')); fail[0] = 0; step()
want('two changes in one outage: only the last word', [t[:1] for _, t in got], ['🟢'] * 3)
print('FAIL: ' + '; '.join(bad) if bad else 'OK'); sys.exit(bool(bad))
