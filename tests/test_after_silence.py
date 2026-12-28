"""An alert nobody mentions for hours ('stale') and then: reported again, replaced by a new one, or cleared. No network."""
import importlib.util, os, tempfile
os.environ.update(TELEGRAM_BOT_TOKEN='x', ALERTS_API='http://127.0.0.1:9/v1', BOT_STATE=os.path.join(tempfile.mkdtemp(), 's.json'), BOT_LANG='en')
p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'bot.py')
spec = importlib.util.spec_from_file_location('bot', p); bot = importlib.util.module_from_spec(spec); spec.loader.exec_module(bot)
R = 'RU-VOR'; sent = []; bot.send = lambda chat, text: sent.append(text); bot.S['subs'] = {'1': [R]}
bot.region = lambda code: {'region': R, 'state': 'clear', 'cleared_at': '2026-12-27T19:00:00.000Z'}
def rec(since, last, stale=False, state='uav'): return {'region': R, 'state': state, 'since': f'2026-12-27T{since}:00.000Z', 'last': f'2026-12-27T{last}:00Z', 'stale': stale, 'source': 'relay'}
quiet = rec('12:40', '12:45', True)
def reconnect(old, *new):
    sent.clear(); bot.S['last'] = {R: old} if old else {}; bot.handle_event('state', {'active': list(new)}); return [t[0] for t in sent]
assert reconnect(quiet, rec('12:40', '18:55')) == [], sent                              # same alert: already announced
assert reconnect(quiet, rec('18:55', '18:55')) == ['🔴'], sent                          # a new one after the silence
assert reconnect(quiet, rec('12:40', '18:55', state='uav+missile')) == ['🟠'], sent     # same alert, now with missiles
assert reconnect(quiet) == ['🟢'], sent                                                 # the all-clear came while disconnected
assert reconnect(None, rec('18:55', '18:55')) == ['🔴'], sent
sent.clear(); bot.S['last'] = {R: quiet}                                                # the all-clear arrives as an event
bot.handle_event('change', {'region': R, 'from': 'uav', 'to': 'clear', 'ended': 'all_clear', 'cleared_at': '2026-12-27T19:00:00Z', 'was_stale': True})
assert [t[0] for t in sent] == ['🟢'], sent
print('ok')
