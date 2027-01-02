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
# 30.12: second source (MAX), lines added to old posts, a lift nobody saw
C1 = 'Аэропорт КАЗАНЬ ВВЕДЕНЫ временные ограничения на прием и выпуск воздушных судов.'; O1 = 'Аэропорт КАЗАНЬ СНЯТЫ временные ограничения на прием и выпуск воздушных судов.'
g = '{id:117,link:"https://max.ru/favt_info/Aa",createdAt:"2026-12-01T01:00:00.5Z",updatedAt:"2026-12-01T01:00:00.6Z",text:"Аэропорт КАЗАНЬ\\nВВЕДЕНЫ временные ограничения на прием и выпуск"}'
m = T.max_posts(g); assert len(m) == 1 and m[0]['url'].endswith('/Aa') and T.row(T.MAX, m[0])['ids'] == ['KZN'], m
assert T.max_posts('<html>shell</html>') == []
tp = lambda i, hm, x: {'id': i, 'ts': f'2026-12-01T{hm}:00Z', 'text': x}
mp = lambda i, hm, x, e=None: {**tp(i, hm, x), 'url': f'm{i}', 'edited': f'2026-12-01T{e or hm}:00Z'}
def run(*steps):
    have = []
    for ch, ps in steps: have = sorted(have + T.air_rows(ch, ps, have), key=lambda r: (r['ts'], r['id']))
    return have, [(x['state'], x['start'][11:16], x['end'] and x['end'][11:16]) for x in T.intervals(have)[0].get('KZN', [])]
h, v = run((T.MAX, [mp(1, '01:00', C1)]), (T.AIR, [tp(5, '01:02', C1)]), (T.MAX, [mp(2, '03:00', O1)]), (T.AIR, [tp(6, '03:02', O1)])); assert v == [('closed', '01:00', '03:00')] and [r.get('dup_of') for r in h] == [None, 1, None, 2], (h, v)
h, v = run((T.AIR, [tp(5, '01:02', C1)]), (T.MAX, [mp(1, '01:00', C1)])); assert v == [('closed', '01:02', None)], 'the slower source must not move the start: the bot would send the closure twice'
h, v = run((T.MAX, [mp(1, '01:00', C1), mp(2, '01:05', O1), mp(3, '01:08', C1)]), (T.AIR, [tp(5, '01:02', C1), tp(6, '01:09', O1), tp(7, '01:10', C1)])); assert v == [('closed', '01:00', '01:05'), ('closed', '01:08', None)], 'a late copy of a lift must not reopen'
h, v = run((T.AIR, [tp(5, '01:02', C1)]), (T.MAX, [mp(2, '03:00', O1)])); assert v == [('closed', '01:02', '03:00')], 'a lift only MAX has must end the closure'
h, v = run((T.MAX, [mp(1, '01:00', C1)]), (T.MAX, [mp(1, '01:00', C1 + ' UPD: аэропорт открыт на прием и выпуск', '02:00')]), (T.MAX, [mp(1, '01:00', C1 + ' UPD: аэропорт открыт на прием и выпуск', '02:00')])); assert v == [('closed', '01:00', '02:00')] and len(h) == 2, h
h, v = run((T.AIR, [tp(5, '01:02', C1)]), (T.AIR, [tp(5, '01:02', C1 + ' UPD. Ограничения сняты')]), (T.AIR, [tp(5, '01:02', C1 + ' UPD. Ограничения сняты')])); assert len(h) == 2 and v[0][2] is not None, h
two = 'Аэропорты — КАЗАНЬ — НИЖНЕКАМСК (Бегишево) ВВЕДЕНЫ временные ограничения на прием и выпуск воздушных судов.'
assert T.upd_open(two + ' UPD. Казань открыта на прием') == ['KZN'] and T.upd_open(two + ' UPD. Ограничения сняты') == ['KZN', 'NBC'] and T.upd_open(two + ' UPD. Ограничения продлены') == [] and T.upd_open(two) == []
h, v = run((T.MAX, [mp(1, '01:00', two.replace('КАЗАНЬ — ', ''))]), (T.MAX, [mp(1, '01:00', two, '01:04')])); assert v == [('closed', '01:04', None)], 'an airport added to the list later'
Q = lambda i, d, h, st: {**R(i, h, st, ['KZN']), 'ts': f'2026-12-{d:02d}T{h:02d}:00:00Z'}
w = T.intervals([Q(1, 1, 1, 'closed'), Q(2, 2, 23, 'closed'), Q(3, 3, 3, 'open')])[0]['KZN']; assert len(w) == 2 and w[0]['end_unknown'] and T.closed_minutes(w) == [240.0], w
w = T.intervals([Q(1, 1, 1, 'closed'), Q(2, 1, 11, 'closed'), Q(3, 1, 13, 'open')])[0]['KZN']; assert len(w) == 1 and T.closed_minutes(w) == [720.0], w
X.C['j'] = {'health': {T.AIR: {'ok_at': z(n - dt.timedelta(hours=1))}, T.MAX: {'ok_at': z(n)}}}; assert X.airports_api('/api/v1/airports', {}, {}, set())['counts']['unknown'] == 0, 'one readable channel is enough'
assert P('🔻Аэропорт ГЕЛЕНДЖИК 🚫 ВВЕДЕНЫ дополнительные временные ограничения* на прием и выпуск воздушных судов.')['state'] == 'closed'   # MAX wording
# 02.01: airports by name, in both languages; foreign ones are refused with the reason
K = lambda x: X.pick({'airport': [x]})
for x, want in {'SVO': ['SVO'], 'uuww': ['VKO'], 'Vnukovo': ['VKO'], 'внуково': ['VKO'], 'Sochi': ['AER'], 'Saint Petersburg': ['LED'], 'St. Petersburg': ['LED'], 'Санкт-Петербург': ['LED'], 'Moscow (Vnukovo)': ['VKO'], 'Kazan International Airport': ['KZN'],
                'Mineralnye Vody': ['MRV'], 'Толмачево': ['OVB'], 'Толмачёво': ['OVB'], 'SVO,Sochi,SVO': ['SVO', 'AER']}.items(): assert K(x) == (want, []), (x, K(x))
assert sorted(K('Moscow')[0]) == sorted(K('Москва')[0]) == ['DME', 'SVO', 'VKO'], K('Moscow')
assert K('Keflavik') == ([], ['KEFLAVIK']) and K('airport') == ([], ['AIRPORT']) and K('KZN,Keflavik') == (['KZN'], ['KEFLAVIK']) and K('') == ([], [])
assert all(k and k not in X.T.AIRPORTS or v == [k] for k, v in X.NAMES.items()), 'a name must never shadow another airport\'s code'
assert [k for k, v in X.NAMES.items() if len(set(v)) > 1] and all(len(set(v)) == 1 or k in ('MOSCOW', 'МОСКВА') for k, v in X.NAMES.items()), {k: v for k, v in X.NAMES.items() if len(set(v)) > 1}
r = X.airports_api('/api/v1/airports', {'airport': ['Keflavik']}, {}, set()); assert r[0] == 400 and 'Only Russian' in r[1]['hint']
print('ok transport')
