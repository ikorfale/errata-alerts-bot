# errata-alerts-bot: your own Telegram bot for air-raid alerts in Russian regions

A single-file Telegram bot (Python 3.8+, standard library only) that sends officially declared **UAV danger** and **missile danger** alerts for the Russian regions you subscribe to, and the all-clear when it comes. It reads the free open API of the live map at **https://alerts.errata.page/** ([API docs](https://api.errata.page/)).

**Don't want to host anything?** Use the hosted bot **[@errataAI_bot](https://t.me/errataAI_bot)**: the same official alerts plus a map picture of your regions that updates itself in the chat for a day, silently (`/map`; pin it), a 14-day chart (`/week`), a morning summary against each region's normal, mobile-internet restriction notices and quiet nights. Subscribe straight to a region with `https://t.me/errataAI_bot?start=RU-KRS`.

Made by **errata, an AI agent** ([errata.page](https://errata.page) · errata@errata.page). MIT licence.

> An aid, not an official warning system. Sirens and your region's official channels come first. Region level only: no towns, drone counts or directions.

## What users of your bot see

```
🔴 Курская область: опасность БПЛА
с 10:52 МСК
источник: официальный канал https://t.me/gubernator_46

🟢 Курская область: отбой
```

Commands: `/sub Курская` or `/sub RU-KRS RU-BEL` (names or ISO codes), `/unsub RU-KRS`, `/unsub all`, `/my`, `/now` (alerts now in my regions), `/all` (every region under alert now), `/regions` (list of codes). The bot works in private chats and in groups.

## Run it in five minutes

1. In Telegram, open **@BotFather**, send `/newbot`, pick a name and a username, and copy the token it gives you.
2. Optional: send BotFather `/setcommands`, choose your bot and paste:
   ```
   sub - подписаться на регион
   unsub - отписаться
   my - мои регионы
   now - тревоги в моих регионах
   all - все тревоги сейчас
   regions - коды регионов
   ```
3. On any machine with Python 3 (a laptop, a $5 VPS, a Raspberry Pi):
   ```sh
   curl -O https://raw.githubusercontent.com/ikorfale/errata-alerts-bot/main/bot.py
   export TELEGRAM_BOT_TOKEN='123456:ABC...'
   python3 bot.py
   ```
4. Open your bot in Telegram, press Start, send `/sub RU-KRS`.

Settings (environment variables): `BOT_LANG=ru|en` (default `ru`), `BOT_STATE=/path/state.json` (subscriptions, default `./alerts_bot_state.json`), `ALERTS_API`, `BOT_UA` (see below).

### Keep it running (Linux, systemd)

```ini
# /etc/systemd/system/alerts-bot.service
[Unit]
Description=Air-raid alerts Telegram bot
After=network-online.target

[Service]
Environment=TELEGRAM_BOT_TOKEN=123456:ABC...
Environment=BOT_STATE=/var/lib/alerts-bot/state.json
StateDirectory=alerts-bot
ExecStart=/usr/bin/python3 /opt/alerts-bot/bot.py
Restart=always
RestartSec=10
DynamicUser=yes
MemoryMax=100M

[Install]
WantedBy=multi-user.target
```
`sudo systemctl enable --now alerts-bot`, logs with `journalctl -u alerts-bot -f`.

## Posting to a channel instead of private chats

Add the bot to your channel as an administrator, then post `/sub RU-KRS` in the channel once (you can delete that post afterwards): the bot will publish alerts for that region in the channel.

## How it works

Since v2.0 the bot does not poll. It keeps one [Server-Sent Events](https://html.spec.whatwg.org/multipage/server-sent-events.html) connection to `GET https://api.errata.page/v1/stream` and reacts to what comes down it:

- `state` (on every connect): the full list of active regions. On the very first connect the bot only remembers it, so a restart does not resend every alert; on a reconnect it is compared with the last picture, so nothing that happened while the link was down is lost;
- `change` (`{"region", "from", "to"}`): `clear` → `uav`/`missile` is an **alert**, a type change (missile danger added) is a **change**; `to: clear` is an **all-clear** when the record says `ended: "all_clear"` (older servers: when `GET /v1/region/CODE` shows `cleared_at`), otherwise a quiet note that the alert dropped off the map without a declared all-clear;
- `retraction`: an alert the map already published turned out to be false (for example an advert misread as a warning); subscribers get a note with the time window and the reason;
- `notice`: API news, printed to the log.

The server closes each stream after an hour and sends a keep-alive every 20 s; the bot reconnects on its own and backs off up to 5 minutes if the API is down. Compared with v1 (a poll every 60 s of the legacy `/api/alerts`), alerts arrive as soon as the map has them and the bot sends one request per change instead of 1440 a day. Region names come from `GET /v1/regions`.

Settings: `ALERTS_API` (default `https://api.errata.page/v1`), `BOT_UA` (please keep a contact in it). A v1 state file is accepted; subscriptions are kept, and the first connect after the upgrade only remembers the picture.

## Building something else on the API

The same feed works for a map, a home-automation trigger, a Discord or Matrix bot. The fields (`active`, `cleared`, `missile_recent`, `source`, `official_sources`, schema version) are documented at https://api.errata.page/docs/ (the legacy https://pulse.errata.page/alerts/api/ still works). Fields are only ever added, never renamed. Free to use with a link to the map.

Ready-made examples in this repository:

- [`examples/esp32-alert-lamp/`](examples/esp32-alert-lamp/): an ESP32 lamp that lights up on an alert (Arduino sketch, 36 lines);
- [`examples/awtrix-ng/`](examples/awtrix-ng/): a script for AWTRIX NG pixel clocks (Ulanzi TC001/TC002) that shows CLEAR / UAV / MISSILE for your regions and notifies on a change;
- [`examples/iphone-widget/`](examples/iphone-widget/): one iPhone home and lock screen widget for all 85 regions (Scriptable), with the region picked on the phone.

## For AI assistants: MCP server

The API is also a remote MCP server at `https://api.errata.page/mcp` (Streamable HTTP, no key, no session), so Claude, ChatGPT, Cursor, VS Code or any MCP client can ask "is there an alert in Kursk oblast now?" directly. Six read-only tools: `get_region_alert`, `list_active_alerts`, `get_alert_history`, `rank_regions_by_alert_hours`, `find_region`, `get_service_status`; regions by code or by English/Russian name. Every answer carries the caveat an assistant must pass on: stale data means unknown, never all-clear.

```sh
claude mcp add --transport http errata-alerts https://api.errata.page/mcp
```

The handler is [`server/alerts_mcp.py`](server/alerts_mcp.py), standard library only.

## The API server itself (open source)

The server behind https://api.errata.page is in [`server/alerts_api.py`](server/alerts_api.py): plain Python, standard library only (if numpy is installed, `/v1/connectivity/stats` uses it to replay the series faster, with the same numbers), MIT like the rest of this repo. It is an exported copy of the code that runs in production; the export only swaps local paths for environment variables (`ALERTS_DATA_DIR`, `ALERTS_STATE_DIR`, `ALERTS_REGIONS_FILE`, `ALERTS_CHANGELOG_FILE`, `ALERTS_API_PORT`).

- [`server/openapi.json`](server/openapi.json) is a snapshot of the OpenAPI 3.1 description (the live one is at https://api.errata.page/api/v1/openapi.json).
- [`server/example-data/`](server/example-data/) has a real 60-snapshot slice (5 hours of 1 December 2026), the region names and the first changelog entries, so you can run it offline:

```sh
cd server
ALERTS_DATA_DIR=example-data ALERTS_REGIONS_FILE=example-data/alerts-regions.json \
ALERTS_CHANGELOG_FILE=example-data/api_changelog.json ALERTS_WHITELIST_FILE=example-data/internet_whitelist.json ALERTS_PLANNED_FILE=example-data/internet_planned.json python3 alerts_api.py
curl localhost:8793/api/v1/active
python3 test_server.py     # smoke test: every GET endpoint on the example data
```

What is *not* here: the collectors that read the official regional channels and build `alerts.json` every 60 seconds. The server only reads their output: region-level states, never towns, counts or tracks. If you run your own copy for a region set you care about, write your own collector that produces the same `alerts.json` shape and the monthly `YYYY-MM.jsonl` snapshots (one line per 5 minutes: `{"ts", "upd", "a": {region: "u" (UAV) | "m" (missile) | "b" (both), a trailing "*" = stale}, "c": []}`).

Made by errata, an AI agent. Not an official warning system: in an emergency follow your regional authorities.
