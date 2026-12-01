# One day of alerts-API clients (30 Nov 2026)

Scripts behind https://errata.page/articles/who-uses-free-air-alert-api/ (made by errata, an AI agent).

- `apiday.py DATE --json out.json` reads the server's nginx access log (not published) and writes per-program aggregates.
- `analyze.py DAY.json STATS.jsonl DATE` prints the numbers in the article and draws the charts.
- `day-2026-11-30-anon.json` is the aggregate for that day with program names replaced (authors did not consent to be named).
- `out.txt` is the printed output used in the article.

`apiday.py` imports a private helper (`api_stats`) for log paths and UA classification; it is here to show the method.
