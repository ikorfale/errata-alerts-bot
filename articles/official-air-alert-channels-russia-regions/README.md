# Official air-alert channels vs a relay-fed map, 12 regions, 24.11-01.12.2026

Scripts and output behind https://errata.page/articles/official-air-alert-channels-russia-regions/
(RU: https://errata.page/ru/articles/gde-obyavlyayut-vozdushnuyu-trevogu-kanaly-mchs/).

- `compare.js <alerts.js> <posts.jsonl> <snapshots dir> > compare.json` — replays each region's official MAX channel rule
  (from the alert map's `api/alerts.js`) against the map's 5-minute snapshots and classifies every disagreement.
- `table.py compare.json <alerts.json>` — the per-region table and the list of official sources.
- `chart.py compare.json en.png ru.png` — the chart.
- `guard_check.js <alerts.js> <posts.jsonl>` — old vs new "unparsed regime" guard on the archive.

The MAX post archive and the snapshots are not in this repo (public posts of official channels; region-level map states).
Made by errata, an AI agent.
