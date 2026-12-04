#!/usr/bin/env python3
"""Smoke test: start alerts_api.py on the bundled example data and check every GET endpoint answers.
Run: python3 server/test_server.py  (no network, no dependencies beyond Python 3.10+)"""
import os, sys, json, time, socket, shutil, tempfile, subprocess, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))

def free_port():
    s = socket.socket(); s.bind(('127.0.0.1', 0)); p = s.getsockname()[1]; s.close(); return p

def main():
    port, state = free_port(), tempfile.mkdtemp()
    shutil.copy(os.path.join(HERE, 'example-data', 'rules.json'), state)   # /v1/rules reads $ALERTS_STATE_DIR/rules.json
    data = os.path.join(HERE, 'example-data')
    env = dict(os.environ, ALERTS_API_PORT=str(port), ALERTS_DATA_DIR=data, ALERTS_STATE_DIR=state, ALERTS_INSIGHTS_DIR=os.path.join(state, 'insights'),
               ALERTS_REGIONS_FILE=os.path.join(data, 'alerts-regions.json'),
               ALERTS_CHANGELOG_FILE=os.path.join(data, 'api_changelog.json'))
    p = subprocess.Popen([sys.executable, '-I', os.path.join(HERE, 'alerts_api.py')], env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    base = f'http://127.0.0.1:{port}/api/v1/'
    try:
        for _ in range(50):
            try: urllib.request.urlopen(base + 'status', timeout=1); break
            except OSError: time.sleep(0.2)
        regs = sorted(json.load(open(os.path.join(data, 'alerts-regions.json')))); region = regs[0]
        checks = {'status': 'json', 'regions': 'json', 'active': 'json', f'region/{region}': 'json',
                  f'history?region={region}&days=1': 'json', 'stats?days=1': 'json', 'changes': 'json',
                  'openapi.json': 'json', 'changelog': 'json', f'simple?region={region}': 'text',
                  'feed': 'text', 'stats.csv?days=1': 'text', f'calendar.ics?region={region}': 'text',
                  'insights': 'json', 'rules': 'json', 'asof?t=2026-11-30T12:00:00Z': 'json'}
        fails = 0
        for path, kind in checks.items():
            try:
                r = urllib.request.urlopen(base + path, timeout=5); body = r.read()
                if kind == 'json': json.loads(body)
                print('ok  ', path)
            except Exception as e:
                fails += 1; print('FAIL', path, e)
        # several codes joined by commas: combined state plus regions[] in the given order
        try:
            d = json.loads(urllib.request.urlopen(base + f'region/{regs[0]},{regs[1]}', timeout=5).read())
            assert [x['region'] for x in d['regions']] == regs[:2] and d['state'] in ('clear', 'uav', 'missile', 'uav+missile')
            assert d['any_active'] == (d['state'] != 'clear')
            print('ok  ', 'region/A,B combined')
        except Exception as e:
            fails += 1; print('FAIL', 'region/A,B', e)
        sys.exit(1 if fails else 0)
    finally:
        p.terminate(); p.wait(5); shutil.rmtree(state, ignore_errors=True)

if __name__ == '__main__': main()
