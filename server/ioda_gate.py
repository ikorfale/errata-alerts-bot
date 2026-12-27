"""One shared brake for every IODA client here. 27.12: IODA began answering 403 to all our requests (other networks still
got 200) and the collectors kept asking ~960 times a day. A refusal is a request to stop: after a 403/429 nobody asks again
for WAIT seconds, then one request tries. Never route around it (proxy, other network): write to the owners instead."""
import json, os, time
F = os.path.join(os.environ.get('ALERTS_STATE_DIR', './state'), 'ioda_refused.json')
WAIT = 6 * 3600

def state():
    """{'since','last','code'} while IODA refuses us, else {}"""
    try: return json.load(open(F))
    except (OSError, ValueError): return {}

def closed(t=None):
    s = state()
    return bool(s) and (t or time.time()) - s['last'] < WAIT

def refused(code, t=None):
    t = t or time.time(); s = state()
    json.dump({'since': s.get('since', t), 'last': t, 'code': code}, open(F + '.tmp', 'w')); os.replace(F + '.tmp', F)

def answered():
    try: os.remove(F)
    except FileNotFoundError: pass
