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

def msk(iso, now=None):
    """Moscow time; with the date when it is not today's, so an alert from two days ago does not read as this morning's."""
    m = time.gmtime(ts(iso) + 3 * 3600); n = time.gmtime((now or time.time()) + 3 * 3600)
    return time.strftime('%H:%M' if m[:3] == n[:3] else '%H:%M %d.%m', m)
