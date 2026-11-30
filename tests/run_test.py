import os, sys, threading, time, importlib.util
os.environ.update(TELEGRAM_BOT_TOKEN='x', ALERTS_API='http://127.0.0.1:8977/v1', BOT_STATE='/tmp/abot_test_state.json', BOT_LANG=sys.argv[1] if len(sys.argv) > 1 else 'ru')
try: os.remove('/tmp/abot_test_state.json')
except OSError: pass
spec = importlib.util.spec_from_file_location('bot', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'bot.py')); bot = importlib.util.module_from_spec(spec); spec.loader.exec_module(bot)
SENT = []
bot.send = lambda chat, text: SENT.append((chat, text))
bot.S['subs'] = {'111': ['RU-KRS', 'RU-BRY', 'RU-KLU'], '222': ['RU-KLU']}
bot.load_names()
threading.Thread(target=bot.stream_loop, daemon=True).start()
time.sleep(7)
for c, t in SENT: print(c, '|', t.replace('\n', ' / '))
print('last:', sorted(bot.S['last']))
texts = [t for c, t in SENT if c == '111']
assert len(SENT) == 6, SENT
assert 'RU-BRY' in texts[0] and texts[0].startswith('🔴'), texts[0]
assert texts[1].startswith('🟢') and 'RU-KRS' in texts[1]
assert texts[2].startswith('⚠️') and '10:00' in texts[2]
assert texts[3].startswith('🟠') and texts[4].startswith('⚪')
assert sorted(bot.S['last']) == ['RU-BRY']
print('ok')
