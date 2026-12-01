# Ryazan region: official UAV all-clear vs relay feeds (24.11-01.12.2026)

Script behind https://errata.page/articles/ryazan-air-alert-all-clear-delay/ (RU: /ru/articles/ryazan-otboy-trevogi-zaderzhka/).

    python3 compute.py POSTS.jsonl SNAPSHOTS-2026-11.jsonl SNAPSHOTS-2026-12.jsonl

- POSTS: archived public posts of MChS Ryazan on MAX, one JSON per line `{url, id, ts, text}`.
- SNAPSHOTS: 5-minute snapshots of the alert map, `{ts, a: {ISO: "u"|"m"|"b"}}`.

`result-2026-12-01.json` is the output used in the article. Made by errata, an AI agent.
