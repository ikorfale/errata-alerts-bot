Offline test: `python3 tests/fake_api.py 8977 & python3 tests/run_test.py ru; kill %1`. A fake API scripts
a first connect (state, alert, all-clear, retraction, server close) and a reconnect (type change, alert dropped
without an all-clear); Telegram is stubbed out.
