"""29.12: airports and bridge. Real posts (texts as published), state rules, and the promises of the notes: unreadable = unknown, no record != open, no cause."""
import json, os, sys, tempfile, datetime as dt
D = tempfile.mkdtemp(); os.environ['ALERTS_LIVE_DIR'] = os.environ['ALERTS_DATA_DIR'] = D   # its own data: 40 made-up closures (30 min to 20 h) at Kazan
_z = lambda t: t.strftime('%Y-%m-%dT%H:%M:%SZ'); _n = dt.datetime.now(dt.timezone.utc)
with open(D + '/transport_posts.jsonl', 'w') as f:
    for i in range(40):
        a = _n - dt.timedelta(days=50 - i)
        for k, st, t in ((0, 'closed', a), (1, 'open', a + dt.timedelta(minutes=30 * (i + 1)))): f.write(json.dumps({'src': 'favt_info', 'id': 2 * i + k + 1, 'ts': _z(t), 'state': st, 'ids': ['KZN'], 'unknown': [], 'hours': {}}) + '\n')
json.dump({'updated': _z(_n), 'health': {}}, open(D + '/transport.json', 'w'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); import transport as T, transport_api as X
P = T.parse_air
r = P('⛔️ Аэропорты\n— КАЗАНЬ\n— САРАНСК\n— УЛЬЯНОВСК (Баратаевка)\n— ЧЕБОКСАРЫ\n✈️ВВЕДЕНЫ временные ограничения на прием и выпуск воздушных судов.'); assert (r['state'], r['ids'], r['unknown']) == ('closed', ['KZN', 'SKX', 'ULV', 'CSY'], []), r
r = P('⬜️ Аэропорт ГЕЛЕНДЖИК ✈️СНЯТЫ дополнительные временные ограничения* на прием и выпуск воздушных судов. *Согласно действующему NOTAM, аэропорт Геленджик принимает регулярные рейсы с 8:30 до 20:00.'); assert r['state'] == 'open' and r['hours'] == {'GDZ': ['08:30', '20:00']}, r
assert P('▫️Аэропорт КРАСНОДАР (Пашковский) ✈️ВВЕДЕНЫ дополнительные* временные ограничения на прием и выпуск воздушных судов.')['state'] == 'closed'
assert P('Аэропорты — ПЕНЗА — САРАТОВ (Гагарин) ВВЕДЕНЫ временные ограниченияна прием и выпуск воздушных судов.')['ids'] == ['PEZ', 'GSV']
assert P('🟡 Аэропорты ВНУКОВО, ДОМОДЕДОВО И ЖУКОВСКИЙ (Раменское) принимают и отправляют рейсыпо согласованию с соответствующими органами')['ids'] == ['VKO', 'DME', 'ZIA']
assert P('▫Аэропорт Астрахань (Нариманово) ВВЕДЕНЫ временные ограничения на прием и выпуск воздушных судов')['ids'] == ['ASF']
assert P('Временные ограничения на маршрутах воздушного движения для полетов в/из Калининграда СНЯТЫ. Ограничения вводили') is None
assert P('Аэропорт НОВЫЙ ГОРОД ВВЕДЕНЫ временные ограничения на прием и выпуск')['unknown'], 'a new airport must be noticed, not dropped'
assert P('Аэропорт ОРСК СНЯТЫ ограничения')['ids'] == ['OSW'] and P('Аэропорт КИРОВ (Победилово) СНЯТЫ ограничения')['ids'] == ['KVX']
B = T.parse_bridge
assert B('Движение автотранспорта по Крымскому мосту временно перекрыто.')['state'] == 'closed' and B('Движение автотранспорта по Крымскому мосту возобновлено.')['state'] == 'open'
r = B('15:00 В очереди на ручной досмотр со стороны Тамани находится 90 транспортных средств. В очереди на ручной досмотр со стороны Керчи находится 1 250 транспортных средств. Время ожидания около часа. Чтобы получать информацию'); assert r == {'queue': {'taman': 90, 'kerch': 1250}, 'wait': {'kerch': 'около часа'}}, r
assert B('Со стороны Керчи очереди перед пунктом ручного досмотра нет. В очереди на ручной досмотр со стороны Тамани находится 80 транспортных средств.')['queue'] == {'taman': 80, 'kerch': 0}
R = lambda i, h, st, ids: {'src': T.AIR, 'id': i, 'ts': f'2026-12-01T{h:02d}:00:00Z', 'state': st, 'ids': ids, 'unknown': [], 'hours': {}}
iv, _ = T.intervals([R(1, 1, 'closed', ['KZN']), R(2, 2, 'closed', ['KZN']), R(3, 3, 'by_agreement', ['KZN']), R(4, 5, 'open', ['*']), R(5, 6, 'open', ['UFA'])])
assert [(x['state'], x['start'][11:13], x['end'][11:13]) for x in iv['KZN']] == [('closed', '01', '03'), ('by_agreement', '03', '05')] and iv['UFA'] == []
assert T.expect([10] * 5, [10] * 5, 0) is None and T.expect([], list(range(1, 101)), 0)['basis'] == 'all_airports'
assert X.airports_api('/api/v1/airports', {'airport': ['ZZZ']}, {}, set())[0] == 400
z = lambda t: t.strftime('%Y-%m-%dT%H:%M:%SZ'); n = X.now(); X.load()
X.C['j'] = {'health': {s: {'ok_at': z(n)} for s in (T.AIR, T.BRIDGE)}}; X.load_ = X.load; X.load = lambda: X.C
X.C['iv']['KZN'] = [{'state': 'closed', 'start': z(n - dt.timedelta(minutes=90)), 'end': None, 'confirmed': z(n), 'url': 'u'}]
r = X.airports_api('/api/v1/airports', {'lang': ['ru']}, {}, set()); k = [a for a in r['airports'] if a['id'] == 'KZN'][0]; assert k['state'] == 'closed' and k['minutes_so_far'] == 90 and k['usual_remaining']['closures'] >= 12 and 'Казань' in X.line('airports', 'ru')
X.C['iv'].pop('OVB', None); assert X.airport('OVB', 'en')['state'] == 'no_record'
X.C['j'] = {'health': {s: {'ok_at': z(n - dt.timedelta(minutes=11))} for s in (T.AIR, T.BRIDGE)}}
r = X.airports_api('/api/v1/airports', {'all': ['1'], 'lang': ['ru']}, {}, set()); assert {a['state'] for a in r['airports']} == {'unknown'} and 'неизвестно' in X.line('airports', 'ru') and X.bridge_api({}, {})['state'] == 'unknown'
for t in (X.NOTE['ru'], X.NOTE['en'], X.BNOTE['ru'], X.BNOTE['en']): assert not any(w in t.lower() for w in ('дрон', 'бпла', 'drone', 'uav', 'атак', 'attack'))
print('ok transport')
