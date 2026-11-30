# Fake alerts API for testing bot.py: /v1/stream sends a scripted sequence, /v1/region and /v1/regions answer.
import json, sys, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
CONN = [0]
REG = {'RU-KRS': {'region': 'RU-KRS', 'state': 'clear', 'cleared_at': '2026-11-30T20:05:00Z'},
       'RU-BRY': {'region': 'RU-BRY', 'state': 'uav+missile', 'since': '2026-11-30T20:00:00Z', 'source': 'official', 'source_url': 'https://t.me/x'},
       'RU-KLU': {'region': 'RU-KLU', 'state': 'clear'}}
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def j(self, o):
        b = json.dumps(o).encode(); self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        p = self.path
        if p.startswith('/v1/regions'):
            return self.j({'regions': [{'code': k, 'name_ru': k + '-ru', 'name_en': k + '-en'} for k in ('RU-KRS', 'RU-BRY', 'RU-KLU')]})
        if p.startswith('/v1/region/'):
            return self.j(REG.get(p.split('/')[-1], {'state': 'clear'}))
        if p.startswith('/v1/stream'):
            CONN[0] += 1; n = CONN[0]
            self.send_response(200); self.send_header('Content-Type', 'text/event-stream'); self.end_headers()
            def e(ev, o): self.wfile.write(f'event: {ev}\ndata: {json.dumps(o)}\n\n'.encode()); self.wfile.flush(); time.sleep(0.2)
            self.wfile.write(b'retry: 10000\n\n')
            if n == 1:
                e('state', {'active': [{'region': 'RU-KRS', 'state': 'uav', 'since': '2026-11-30T19:00:00Z', 'stale': False, 'source': 'relay'},
                                       {'region': 'RU-KLU', 'state': 'uav', 'since': '2026-11-30T18:00:00Z', 'stale': False, 'source': 'relay'}]})
                e('notice', {'text': 'hello'})
                self.wfile.write(b': keepalive\n\n'); self.wfile.flush()
                e('change', {'at': 'x', 'region': 'RU-BRY', 'from': 'clear', 'to': 'uav+missile', 'source': 'official'})
                e('change', {'at': 'x', 'region': 'RU-KRS', 'from': 'uav', 'to': 'clear', 'source': 'relay', 'ended': 'all_clear', 'cleared_at': '2026-11-30T20:05:00Z'})
                e('retraction', {'region': 'RU-BRY', 'type': 'retraction', 'window_from': '2026-11-30T07:00:00Z', 'window_to': '2026-11-30T07:54:00Z', 'reason': 'ad post misread'})
                return            # server closes: client must reconnect
            # 2nd connection: KLU gone while we were away (no all-clear), BRY now only uav
            e('state', {'active': [{'region': 'RU-BRY', 'state': 'uav', 'since': '2026-11-30T20:00:00Z', 'stale': False, 'source': 'official', 'source_url': 'https://t.me/x'}]})
            time.sleep(30)
ThreadingHTTPServer(('127.0.0.1', int(sys.argv[1])), H).serve_forever()
