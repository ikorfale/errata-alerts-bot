"""alerts_locate.py: point -> region for /v1/locate (16.12). Pure Python, no shapely in the API's interpreter.
Data: tools/data/locate_polys.json (build_locate_polys.py). A point inside no outline (sea, abroad) gets None and the
nearest region with its distance, so a coastal point is not silently assigned; a point within BORDER_KM of another
region's outline lists that region in near_border, because a 0.3 km simplification can put it on the wrong side."""
import json, math, os
BORDER_KM = 3.0
_D = None
def _load():
    global _D
    if _D is None:
        raw = json.load(open(os.environ.get('LOCATE_POLYS') or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'locate_polys.json')))
        polys = []
        for code, rings in raw['regions'].items():
            for poly in rings:
                xs = [p[0] for p in poly[0]]; ys = [p[1] for p in poly[0]]
                polys.append((code, (min(xs), min(ys), max(xs), max(ys)), poly))
        _D = (raw['source'], polys)
    return _D
def _inside(x, y, ring):
    c = False; n = len(ring); j = n - 1
    for i in range(n):
        xi, yi = ring[i]; xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi: c = not c
        j = i
    return c
def _dist_km(x, y, ring):
    kx = 111.32 * math.cos(math.radians(y)); ky = 110.57; best = 1e18
    for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
        ax, ay = (x1 - x) * kx, (y1 - y) * ky; bx, by = (x2 - x) * kx, (y2 - y) * ky
        dx, dy = bx - ax, by - ay; L = dx * dx + dy * dy
        t = 0 if L == 0 else max(0, min(1, -(ax * dx + ay * dy) / L))
        px, py = ax + t * dx, ay + t * dy; best = min(best, px * px + py * py)
    return math.sqrt(best)
def locate(lat, lon, near_km=BORDER_KM):
    """-> {'code' or None, 'nearest': [(code, km)] sorted, 'source'}; nearest lists other regions within near_km
    (or, outside every outline, the closest region whatever the distance, if within 50 km)."""
    src, polys = _load(); x, y = lon, lat; code = None
    for c, (a, b, cc, d), poly in polys:
        if a <= x <= cc and b <= y <= d and _inside(x, y, poly[0]) and not any(_inside(x, y, h) for h in poly[1:]):
            code = c; break
    lim = near_km if code else 50.0; mdeg = lim / 55.0 + 0.01   # bbox margin in degrees (generous at high latitudes)
    mx = mdeg / max(0.2, math.cos(math.radians(lat)))
    near = {}
    for c, (a, b, cc, d), poly in polys:
        if c == code or not (a - mx <= x <= cc + mx and b - mdeg <= y <= d + mdeg): continue
        km = min(_dist_km(x, y, r) for r in poly)
        if km <= lim and km < near.get(c, 1e9): near[c] = km
    return {'code': code, 'nearest': sorted(((c, round(k, 1)) for c, k in near.items()), key=lambda t: t[1]), 'source': src}
if __name__ == '__main__':
    import sys, time
    t = time.time()
    for lat, lon in [(55.7558, 37.6173), (55.9, 37.4), (59.9343, 30.3351), (44.6167, 33.5254), (45.0, 34.1), (43.1155, 131.8855),
                     (51.73, 36.19), (64.5, 40.6), (55.0, 20.0), (48.0, 2.0), (55.57, 38.1)]:
        print(lat, lon, locate(lat, lon))
    print(f'{(time.time() - t) * 1000 / 11:.1f} ms per lookup')
