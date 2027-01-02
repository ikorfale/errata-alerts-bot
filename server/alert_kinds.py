#!/usr/bin/env python3
"""alert_kinds.py — which dangers an alert names and when each began (31.12). A regional page can declare aviation danger, drone danger and
missile danger one after another. The feed keeps one start for the whole alert (since) and, where the region's own page decides everything,
kinds_since: {aviation|uav|missile|air_raid: start}. Oryol 29-31.12 read 'drone danger since 11:03' while drones were declared 10 h later."""
import calendar, time
ORDER = ('missile', 'uav', 'aviation', 'air_raid')

def named(a):
    """[(kind, start or None)], missile first. Without kinds_since: the plain uav/missile flags with the alert's own start."""
    ks = {k: t for k, t in (a.get('kinds_since') or {}).items() if k in ORDER}
    if a.get('missile') and 'missile' not in ks: ks['missile'] = a.get('since')      # added to the alert by another rule
    if a.get('uav') and not {'uav', 'aviation', 'air_raid'} & set(ks): ks['uav'] = a.get('since')
    return [(k, ks[k]) for k in ORDER if k in ks] or [('uav', a.get('since'))]

def names(a): return [k for k, _ in named(a)]

def newly_drones(old, new):
    """The page has now declared drone danger in a region we had announced only as aviation danger (the flags do not change)."""
    return 'uav' in names(new) and bool(old.get('kinds_since')) and 'uav' not in names(old)

def ts(iso): return calendar.timegm(time.strptime(iso[:19], '%Y-%m-%dT%H:%M:%S'))
def one_start(a):
    t = [ts(x) for _, x in named(a) if x]
    return len(t) < 2 or max(t) - min(t) < 60

def official_late(a, minutes=10):
    """[(kind, time)]: dangers the region's own page declared at least `minutes` after the start we show, which came from news relays (Bryansk
    1.01.2027: 14:03Z and 22:30Z). Two dangers under one shared start: we cannot tell whose start it is, so nothing is said."""
    if a.get('source') != 'official' or (a.get('missile') and a.get('uav') and not a.get('kinds_since')): return []
    shown = dict(named(a)); os = a.get('official_since') or {}
    return [(k, os[k]) for k in ORDER if os.get(k) and shown.get(k) and ts(os[k]) - ts(shown[k]) >= minutes * 60]

def relay_only(a):
    """Dangers only the news relays named in a region whose own page declared another one (02.01.2027, #1424): source says 'official' for the
    whole region. Nothing when we cannot tell (no official_since or no kinds_since)."""
    os = a.get('official_since') or {}
    if a.get('source') != 'official' or not os or not a.get('kinds_since'): return []
    return [k for k in names(a) if k not in os]

def msk(iso, now=None):
    """Moscow time; with the date when it is not today's, so an alert from two days ago does not read as this morning's."""
    m = time.gmtime(ts(iso) + 3 * 3600); n = time.gmtime((now or time.time()) + 3 * 3600)
    return time.strftime('%H:%M' if m[:3] == n[:3] else '%H:%M %d.%m', m)
