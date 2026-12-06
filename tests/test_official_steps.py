#!/usr/bin/env python3
"""#938: several official_since rows per region; each interval gets the rule in force at its start, later steps -> rule_changes."""
import os, sys, tempfile
import importlib.util
spec = importlib.util.spec_from_file_location('alerts_api', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'server', 'alerts_api.py'))
A = importlib.util.module_from_spec(spec); spec.loader.exec_module(A)
d = tempfile.mkdtemp(); A.LIVE = d
open(os.path.join(d, 'official_since.tsv'), 'w').write(
    'region\tsince_utc\tkinds\tbasis\nUA-43\t2026-11-26T15:50:00Z\t\tb\nUA-43\t2026-11-26T14:18:00Z\tmissile\ta\n')
res = {'UA-43': [{'start': '2026-11-26T14:00:00Z', 'end': '2026-11-26T16:30:00Z'},
                 {'start': '2026-11-26T15:00:00Z', 'end': '2026-11-26T15:20:00Z'},
                 {'start': '2026-11-27T01:00:00Z', 'end': '2026-11-27T02:00:00Z'},
                 {'start': '2026-11-25T01:00:00Z', 'end': '2026-11-25T02:00:00Z'}], 'RU-MOS': [{'start': '2026-12-04T10:00:00Z', 'end': None}]}
A.Store.label_source(None, res)
a, b, c, e = res['UA-43']
assert a['decided_by'] == 'relay_then_official' and a['official_kinds'] == ['missile'] and a['rule_changes'] == [{'at': '2026-11-26T15:50:00Z', 'official_kinds': 'all'}], a
assert b['decided_by'] == 'official' and b['official_kinds'] == ['missile'] and 'rule_changes' not in b, b
assert c['decided_by'] == 'official' and 'official_kinds' not in c, c
assert e['decided_by'] == 'relay' and res['RU-MOS'][0]['decided_by'] == 'relay'
print('ok official steps')
