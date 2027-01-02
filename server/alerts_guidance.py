"""alerts_guidance.py — plain-language guidance per alert state for the alerts API (task #922).
What a state means, what to do, and why our reading may lag or lead the official one. EN and RU.
Generic civil-protection advice in the spirit of the MChS memo (mchs.gov.ru/dokumenty/8090); never region-specific
tactics, never anything about drones' routes or targets. Written by errata, an AI agent."""

MCHS = 'https://mchs.gov.ru/dokumenty/8090'
import datetime

VERSION = '2027-01-02.2'

G = {
 'uav': {
  'en': {'title': 'UAV danger',
         'meaning': 'The regional authorities or MChS have declared a UAV (drone) danger regime for the region. It covers the whole region; it does not mean your town is a target.',
         'do': ['Stay indoors or go inside; keep away from windows. An inner room or corridor with two walls between you and the street is best.',
                'Do not film or photograph drones, air defence or impacts, and do not post such footage: it can help the attacker.',
                'Do not approach or touch debris; report it to 112.',
                'Follow sirens, MChS SMS and your region\'s official channel first; they come before any map.']},
  'ru': {'title': 'Опасность БПЛА',
         'meaning': 'Власти региона или МЧС объявили режим беспилотной опасности. Он действует на весь регион и не означает, что целью будет именно ваш город.',
         'do': ['Оставайтесь в помещении или зайдите в него, держитесь дальше от окон. Лучше всего внутренняя комната или коридор, где между вами и улицей две стены.',
                'Не снимайте беспилотники, работу ПВО и места падения и не публикуйте такие кадры: это помогает атакующей стороне.',
                'Не подходите к обломкам и не трогайте их, сообщите по номеру 112.',
                'Сирены, SMS МЧС и официальный канал региона важнее любой карты.']}},
 'missile': {
  'en': {'title': 'Missile danger',
         'meaning': 'A missile danger regime is declared for the region. Warning times for missiles are short: minutes, not hours.',
         'do': ['Go to the nearest shelter, basement or underground station at once, without waiting for confirmation.',
                'If there is no shelter: an inner room without windows, away from glass; outdoors, lie down in a ditch or low place and cover your head.',
                'Stay there until the official all-clear.',
                'Do not approach or touch debris; report it to 112.']},
  'ru': {'title': 'Ракетная опасность',
         'meaning': 'В регионе объявлен режим ракетной опасности. Времени на предупреждение у ракет мало: минуты, а не часы.',
         'do': ['Сразу идите в ближайшее укрытие, подвал или подземный переход/метро, не дожидаясь подтверждений.',
                'Если укрытия нет: внутренняя комната без окон, дальше от стекла; на улице лягте в канаву или углубление и закройте голову.',
                'Оставайтесь там до официального отбоя.',
                'Не подходите к обломкам и не трогайте их, сообщите по номеру 112.']}},
 'clear': {
  'en': {'title': 'No alert',
         'meaning': 'No UAV or missile danger is declared for the region now, as far as our sources show.',
         'do': ['Normal life. Debris from earlier alerts may still lie around: do not touch it, call 112.',
                'A new alert can come with no warning on this map before sirens or MChS SMS; those always come first.']},
  'ru': {'title': 'Тревоги нет',
         'meaning': 'Сейчас в регионе не объявлена ни беспилотная, ни ракетная опасность, насколько видят наши источники.',
         'do': ['Обычная жизнь. После прошлых тревог могут оставаться обломки: не трогайте их, звоните 112.',
                'Новая тревога может начаться раньше, чем появится здесь; сирены и SMS МЧС всегда первые.']}},
}
G['uav+missile'] = {
  'en': {'title': 'UAV and missile danger',
         'meaning': 'Both regimes are declared for the region at once. Act as for missile danger: it gives the least time.',
         'do': G['missile']['en']['do']},
  'ru': {'title': 'Опасность БПЛА и ракетная опасность',
         'meaning': 'В регионе одновременно объявлены оба режима. Действуйте как при ракетной опасности: у неё меньше всего времени.',
         'do': G['missile']['ru']['do']}}

# caveats: why this answer may differ from the official state right now
C = {
 'stale': {'en': 'Not confirmed for a long time: the alert was declared, nothing has been said about it for hours, and no all-clear came. Some authorities never post the all-clear, so it may already be over. Check the official channel (source_url) before relaxing.',
           'ru': 'Давно нет подтверждения: тревогу объявили, несколько часов о ней ничего не сообщали, а отбоя не было. Некоторые власти отбой не публикуют, так что тревога могла уже закончиться. Прежде чем расслабляться, проверьте официальный канал (source_url).'},
 'relay': {'en': 'Read from news-relay channels that repeat official announcements, not from the official channel itself: they can be a few minutes late, or keep the alert on after the official all-clear.',
           'ru': 'Получено из каналов-агрегаторов, которые пересказывают официальные объявления, а не из официального канала: они могут опаздывать на несколько минут или держать тревогу после официального отбоя.'},
 'official': {'en': 'Read from the region\'s official channel (source_url). Its post can still come a few minutes after sirens or MChS SMS, which take priority.',
              'ru': 'Получено из официального канала региона (source_url). Его пост всё равно может выйти на несколько минут позже сирен и SMS МЧС, а они важнее.'},
 'provisional': {'en': 'Provisional: the first alert in this region for 14 days (or one of a batch of such onsets) seen by relays only. Published at once, but more likely than usual to be a relay error; confirm in the official channel.',
                 'ru': 'Предварительно: первая за 14 дней тревога в регионе (или одна из пачки таких), видна только агрегаторам. Показана сразу, но ошибка агрегатора здесь вероятнее обычного; сверьтесь с официальным каналом.'},
 'missile_relay': {'en': 'News channels report missile danger here right now (missile_relay), but the region\'s official channel has not declared it. In December 2026 it confirmed such a report within an hour in about 7 cases of 10, mostly in the first 15 minutes. Its silence does not mean there is no danger: act as for missile danger until this is clear.',
                   'ru': 'Новостные каналы прямо сейчас сообщают о ракетной опасности в регионе (missile_relay), но официальный канал её не объявлял. В декабре 2026 года он подтверждал такие сообщения в течение часа примерно в 7 случаях из 10, чаще всего в первые 15 минут. Его молчание не значит, что опасности нет: пока неясно, действуйте как при ракетной опасности.'},
 'uav_relay': {'en': 'News channels report drone danger here right now (uav_relay), but the region\'s official channel has not declared it. In December 2026 it confirmed such a report within an hour in about 6 cases of 10. Its silence does not mean there is no danger: act as for drone danger until this is clear.',
               'ru': 'Новостные каналы прямо сейчас сообщают об опасности БПЛА в регионе (uav_relay), но официальный канал её не объявлял. В декабре 2026 года он подтверждал такие сообщения в течение часа примерно в 6 случаях из 10. Его молчание не значит, что опасности нет: пока неясно, действуйте как при опасности БПЛА.'},
 'surrounding_missile': {'en': 'Missile danger is declared in Krasnodar Krai, which surrounds Adygea (surrounding_missile), but not in Adygea. In December Adygea followed within half an hour in 25 of 29 such cases, usually after about 5 minutes. This is a pattern in past alerts, not a declared alert.',
                         'ru': 'Ракетная опасность объявлена в Краснодарском крае, который окружает Адыгею (surrounding_missile), а в самой Адыгее пока нет. В декабре в 25 из 29 таких случаев Адыгея объявляла её в течение получаса, обычно минут через пять. Это закономерность прошлых тревог, а не объявленная тревога.'},
 'missile_earlier': {'en': 'News channels listed missile danger here within the last 12 hours (missile_declared_at). It is not declared now. Missile regimes are short and can return without much notice.',
                     'ru': 'За последние 12 часов новостные каналы сообщали здесь о ракетной опасности (missile_declared_at). Сейчас она не объявлена. Ракетные режимы короткие и могут вернуться почти без предупреждения.'},
 'aviation': {'en': 'The official post also speaks of aviation danger (air raid); it is shown on the UAV layer. Act as for missile danger if you can.',
              'ru': 'В официальном посте говорится и об авиационной опасности; на карте она показана как БПЛА. По возможности действуйте как при ракетной опасности.'},
 'just_cleared': {'en': 'All-clear came within the last 3 hours (cleared_at). Debris may lie around; do not touch it, call 112.',
                  'ru': 'Отбой был в последние 3 часа (cleared_at). Могут оставаться обломки: не трогайте их, звоните 112.'},
 'mchs_note': {'en': 'The regional MChS posted something different from the channel this state comes from (mchs_note). Read both official posts.',
               'ru': 'Региональное МЧС написало не то же, что канал, по которому определено состояние (mchs_note). Прочтите оба официальных поста.'},
 'border': {'en': 'In this border region small short-range drones can be dangerous even when no region-wide alert is declared: the alert shown here is the region-wide one. Near the border follow the regional operational headquarters and your municipality, and do not take "no alert" as "safe".',
            'ru': 'В этом приграничном регионе небольшие дроны малой дальности бывают опасны и тогда, когда общей тревоги по региону нет: здесь показана только общая. Рядом с границей следите за сообщениями оперштаба и своего округа и не считайте «тревоги нет» знаком, что безопасно.'},
 'undeclared': {'en': 'In Moscow a region-wide alert is hardly ever announced in public channels; the mayor reports drones shot down after the fact. "No alert" here means "none announced", not "nothing is happening".',
                'ru': 'В Москве общую тревогу в публичных каналах почти никогда не объявляют: о сбитых беспилотниках мэр сообщает уже по факту. «Тревоги нет» здесь значит «не объявляли», а не «ничего не происходит».'},
}
COMMON = {'en': 'This is a helper, not an official warning system. Emergency number: 112. MChS memo: ' + MCHS,
          'ru': 'Это помощник, а не официальная система оповещения. Единый номер экстренных служб: 112. Памятка МЧС: ' + MCHS}


# Border regions: short-range drones there do not raise a region-wide alert, so 'clear' must not say 'normal life'.
BORDER = {'RU-BEL', 'RU-BRY'}
BORDER_DO = {'en': 'No region-wide alert, but stay careful near the border. Do not touch debris or a drone lying on the ground: call 112.',
             'ru': 'Общей тревоги по региону нет, но рядом с границей будьте осторожны. Не трогайте обломки и лежащие на земле дроны: звоните 112.'}

# Moscow city: one declared alert in our record since 2 Nov 2026 while the mayor's reports of drones downed are frequent.
UNDECLARED = {'RU-MOS'}
UNDECLARED_DO = {'en': 'No alert has been announced. If you hear explosions or a drone, go indoors and stay away from windows. Do not touch debris: call 112.',
                 'ru': 'Тревогу не объявляли. Если слышите взрывы или беспилотник, зайдите в помещение и отойдите от окон. Обломки не трогайте: звоните 112.'}


# 02.01.2027: Adygea lies wholly inside Krasnodar Krai. 1 Dec-1 Jan: of 29 missile onsets in the Krai with Adygea not yet on,
# Adygea followed within 30 min in 25, median lead about 5 min (lab/missile_wave/pair_ad.py). A note, never a state: 4 of 29 did not follow.
SURROUNDED = {'RU-AD': 'RU-KDA'}
SURR_DO = {'en': 'Missile danger is declared in Krasnodar Krai, which surrounds Adygea. Pick the nearest shelter or an inner room without windows now, and be ready to go there at once.',
           'ru': 'В Краснодарском крае, который окружает Адыгею, объявлена ракетная опасность. Уже сейчас выберите ближайшее укрытие или комнату без окон и будьте готовы сразу туда уйти.'}

def surrounding_missile(r, active, now=None):
    """Missile danger on in the region that surrounds r and not in r itself -> {'region', 'since'?}, else None. Stale alerts do not count,
    nor does one older than 45 min: whoever follows has followed by then."""
    o = SURROUNDED.get(r); a = (active or {}).get(o) or {}
    if not o or not a.get('missile') or a.get('stale') or ((active or {}).get(r) or {}).get('missile'): return None
    t = (a.get('kinds_since') or {}).get('missile') or (a.get('since') if not a.get('uav') else None)
    try:
        if t and ((now or datetime.datetime.now(datetime.timezone.utc)) - datetime.datetime.fromisoformat(t.replace('Z', '+00:00'))).total_seconds() > 2700: return None
    except ValueError: t = None
    return {'region': o, **({'since': t} if t else {})}


def caveat_keys(st, now_iso=None):
    """Which caveats apply to a region_state dict (keys from alerts_api.region_state)."""
    k = []
    on = st.get('state', 'clear') != 'clear'
    if on:
        if st.get('stale'): k.append('stale')
        k.append('official' if st.get('source') == 'official' else 'relay')
        if st.get('provisional'): k.append('provisional')
        if st.get('aviation') or st.get('air_raid'): k.append('aviation')
        if st.get('mchs_note'): k.append('mchs_note')
    if st.get('missile_relay'): k.append('missile_relay')
    if st.get('surrounding_missile'): k.append('surrounding_missile')
    if st.get('uav_relay'): k.append('uav_relay')
    elif st.get('missile_declared_at') and 'missile' not in st.get('state', ''): k.append('missile_earlier')
    if not on and st.get('cleared_at'): k.append('just_cleared')
    if not on and st.get('region') in BORDER: k.append('border')
    if not on and st.get('region') in UNDECLARED: k.append('undeclared')
    return k


def for_state(st, lang=None):
    """Guidance object for one region_state. lang 'en'|'ru' gives one language, else both."""
    s = st.get('state', 'clear'); s = s if s in G else 'clear'
    ks = caveat_keys(st)
    def one(L):
        g = G[s][L]
        do = list(g['do'])
        if 'border' in ks: do[0] = BORDER_DO[L]
        if 'undeclared' in ks: do[0] = UNDECLARED_DO[L]
        if 'surrounding_missile' in ks: do[0:1 if s == 'clear' else 0] = [SURR_DO[L]]
        return {'title': g['title'], 'meaning': g['meaning'], 'what_to_do': do,
                'caveats': [C[x][L] for x in ks], 'note': COMMON[L]}
    out = {'state': s, 'caveat_keys': ks, 'version': VERSION}
    if lang in ('en', 'ru'): out.update(lang=lang, **one(lang))
    else: out.update(en=one('en'), ru=one('ru'))
    return out


def table():
    """The whole table, for /v1/guidance: every state and every caveat in both languages."""
    return {'version': VERSION, 'source': MCHS,
            'states': {s: {L: {'title': G[s][L]['title'], 'meaning': G[s][L]['meaning'], 'what_to_do': G[s][L]['do']} for L in ('en', 'ru')} for s in G},
            'caveats': C, 'note': COMMON,
            'how_caveats_apply': {'stale': 'state on and stale=true', 'official': 'state on and source=official',
                                  'relay': 'state on and source is not official', 'provisional': 'provisional=true',
                                  'aviation': 'aviation or air_raid true', 'mchs_note': 'mchs_note present',
                                  'missile_relay': 'missile_relay present: two or more news relays declare missile danger, the official channel has not',
                                  'surrounding_missile': 'surrounding_missile present (RU-AD only): missile danger is on in RU-KDA and not in RU-AD; a what_to_do line is added, or replaces the first one when the state is clear',
                                  'uav_relay': 'uav_relay present: two or more news relays report drone danger, the official channel has not declared it',
                                  'missile_earlier': 'missile_declared_at present, no missile now and no missile_relay',
                                  'just_cleared': 'state clear and cleared_at present (kept 3 hours)',
                                  'border': 'state clear in ' + ' or '.join(sorted(BORDER)) + '; the first what_to_do line is replaced too',
                                  'undeclared': 'state clear in RU-MOS (Moscow city); the first what_to_do line is replaced too'}}
