#!/usr/bin/env python3
"""api_uniq.py — distinct anonymous API clients per UTC day (06.12: count real clients, not only names).

Behind a CDN the proxy log shows one address for everybody.
The visitor address arrives only in the CF-Connecting-IP header. It is never written anywhere: alerts_api.py hands it
here, it is turned into a keyed hash (HMAC-SHA256 with a secret salt kept outside the repo, first 16 hex), and only the
hash is kept in memory and in metrics/api_uniq/DAY.json. IPv6 is cut to its /64 first (privacy addresses rotate).
Daily files older than KEEP_DAYS are deleted. Nothing here is published except counts.

  hit(ip, ua)            called by alerts_api.py for every /api/ request
  tools/api_uniq.py DAY  print the summary of one day: distinct clients, new (not seen in the previous 30 days), by kind
"""
import hmac, hashlib, json, os, sys, threading, time, ipaddress, datetime as dt, collections

DIR = os.environ.get('ALERTS_UNIQ_DIR', './state/api_uniq')
SALT_F = os.environ.get('ALERTS_UNIQ_SALT', './state/api-uniq.salt')
KEEP_DAYS = 35
LOOKBACK = 30
START = '2026-12-06'
# programs that run on a provider's shared address pool: every call may leave from another address, so the address
# says nothing about who it is. Counted as one client per program name (an undercount if two people use one).
POOLED = {'Google-Apps-Script'}   # first (partial) day with hashes; "new" means nothing until 30 days have passed

def _salt():
    if not os.path.exists(SALT_F):
        fd = os.open(SALT_F, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, os.urandom(32).hex().encode()); os.close(fd)
    return open(SALT_F, 'rb').read().strip()

def _key(ip):
    try:
        a = ipaddress.ip_address(ip.strip())
        if a.version == 6: a = ipaddress.ip_network(f'{a}/64', strict=False).network_address
        return str(a)
    except ValueError:
        return None

def _own(ref):
    from urllib.parse import urlsplit
    h = (urlsplit(ref or '').hostname or '').lower()
    return h == 'errata.page' or h.endswith('.errata.page') or h.endswith('errata-ai.vercel.app')

class Uniq:
    def __init__(self):
        from api_stats import client, GENERIC   # same product classification as the daily log stats
        import namegen
        self.client = client; self.generic = GENERIC; self.nickname = namegen.from_hash
        self.salt = _salt(); self.lock = threading.Lock(); self.last = 0
        os.makedirs(DIR, exist_ok=True)
        self._load(dt.datetime.now(dt.timezone.utc).date().isoformat())

    def _load(self, day):
        self.day = day; self.all = set(); self.by = collections.defaultdict(set); self.kind = collections.defaultdict(set); self.nicks = {}
        f = f'{DIR}/{day}.json'
        if os.path.exists(f):
            try:
                d = json.load(open(f))
                self.all = set(d['hashes'])
                for k, v in d.get('by_program', {}).items(): self.by[k] = set(v)
                for k, v in d.get('by_kind', {}).items(): self.kind[k] = set(v)
                self.nicks = dict(d.get('nicknames', {}))
            except Exception: pass

    def hit(self, ip, ua, ref='', path=''):
        """Counts the client; returns (name, generated) for the X-Client-Name header, or None.
        13.12: a program that sends only a library default User-Agent and no ?app= gets a generated nickname
        from its keyed hash (namegen), the same every day, unrelated to its address. Kept here and in the day file only."""
        k = _key(ip or '')
        if not k: return None
        name, kind = self.client(ua, path)
        if kind in ('mine', 'mine?'): return None
        # 07.12 ("254 clients, too many"): 143 of 259 were browsers, almost all people looking at my own alert
        # map, whose page polls /api/. They are map viewers, not API clients: kind 'site', kept out of the headline.
        if kind == 'browser' and _own(ref): kind = 'site'
        if name in POOLED: k = 'pool:' + name   # 06.12: one Apps Script polling once a minute came from 25 Google addresses
        h = hmac.new(self.salt, k.encode(), hashlib.sha256).hexdigest()[:16]
        anon = kind == 'none' or (kind == 'program' and bool(self.generic.match(name)))
        nick = self.nickname(h) if anon else None
        day = dt.datetime.now(dt.timezone.utc).date().isoformat()
        with self.lock:
            if day != self.day: self._flush(); self._load(day)
            self.all.add(h); self.kind[kind].add(h)
            if kind == 'program': self.by[name].add(h)
            if nick: self.nicks[nick] = name
            if time.time() - self.last > 60: self._flush()
        if nick: return (nick, True)
        if kind == 'program': return (name.removeprefix('app:'), False)
        return None

    def _flush(self):
        self.last = time.time()
        d = {'day': self.day, 'clients': len(self.all), 'hashes': sorted(self.all),
             'by_kind': {k: sorted(v) for k, v in self.kind.items()}, 'by_program': {k: sorted(v) for k, v in self.by.items()},
             'nicknames': self.nicks}
        tmp = f'{DIR}/.{self.day}.tmp'
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as fh: json.dump(d, fh, separators=(',', ':')); os.replace(tmp, f'{DIR}/{self.day}.json')
        cut = (dt.date.fromisoformat(self.day) - dt.timedelta(days=KEEP_DAYS)).isoformat()
        for f in os.listdir(DIR):
            if f.endswith('.json') and f[:10] < cut: os.remove(f'{DIR}/{f}')

def summary(day):
    """Counts only. new = hash not seen in any of the previous LOOKBACK days we have files for."""
    f = f'{DIR}/{day}.json'
    if not os.path.exists(f): return None
    d = json.load(open(f)); cur = set(d['hashes'])
    prev = set(); have = 0
    for i in range(1, LOOKBACK + 1):
        p = f'{DIR}/{(dt.date.fromisoformat(day) - dt.timedelta(days=i)).isoformat()}.json'
        if os.path.exists(p): prev |= set(json.load(open(p))['hashes']); have += 1
    crawl = set(d.get('by_kind', {}).get('crawler', []))
    kinds = d.get('by_kind', {})
    site = set(kinds.get('site', [])) - set().union(*[set(v) for k, v in kinds.items() if k not in ('site', 'crawler')] or [set()])
    cur = cur - site   # own-map viewers only (see hit); counted apart as site_viewers
    out = {'clients': len(cur - crawl), 'site_viewers': len(site), 'clients_with_crawlers': len(cur), 'new': len((cur - crawl) - prev), 'returning': len((cur - crawl) & prev), 'lookback_days': have,
           'by_kind': {k: len(v) for k, v in d.get('by_kind', {}).items()},
           'by_program': dict(sorted(((k, len(v)) for k, v in d.get('by_program', {}).items()), key=lambda x: -x[1])),
           'nicknamed': len(d.get('nicknames', {})),   # 13.12: library-default clients given a generated name
           'nicknamed_by_library': dict(collections.Counter(d.get('nicknames', {}).values()).most_common()),
           'partial_start': day == START}
    return out

if __name__ == '__main__':
    day = sys.argv[1] if len(sys.argv) > 1 else dt.datetime.now(dt.timezone.utc).date().isoformat()
    print(json.dumps(summary(day), ensure_ascii=False, indent=1))
