# Air-raid alerts for Russian regions on an AWTRIX NG pixel clock

A script for [AWTRIX NG](https://github.com/Blueforcer/awtrix-ng) (Ulanzi TC001, TC002 or a DIY ESP32 clock).
It shows whether a UAV or missile alert is officially declared in your Russian region or regions, and pops a
notification when that changes. Data: the free, keyless [alerts API](https://api.errata.page/), the same feed as
the live map at [alerts.errata.page](https://alerts.errata.page/).

| Panel | Meaning |
|---|---|
| `CLEAR` (green) | no declared alert in any of your regions |
| `UAV` (orange) | UAV danger declared in at least one of them |
| `MISSILE` (red) | missile danger declared |
| `OLD DATA` (grey) | the map's collector has not updated for 5 minutes, so the answer may be old |
| `NO LINK` (grey) | three requests in a row failed: the clock cannot tell, so it does not say "clear" |
| `REGION?` (grey) | the API does not know one of the codes you entered |

On a change it sends `UAV DANGER`, `MISSILE DANGER` or `ALL CLEAR` as a notification (it wakes a dark panel for
the two alerts). Press the middle button on the app to refresh at once.

## Install

1. Open your clock's web UI, go to **Scripts**, press **+**, name it `RuAirAlert`.
2. Paste [`ru-air-alert.be`](ru-air-alert.be) and save.
3. In the app's settings, enter your region codes, for example `RU-SPE,RU-LEN` (the full list is at
   [api.errata.page/v1/regions](https://api.errata.page/v1/regions)). Optional: turn off notifications, or hide the
   app while everything is clear.

It asks `https://api.errata.page/v1/simple?detail=1&region=...` once a minute. The answer is one word of plain
text (`clear`, `uav`, `missile` or `stale`), a few bytes, so it is easy on the clock's memory and does not
depend on decompressing or parsing a large JSON body.

## Tested how

`test/mock_test.be` runs the script on desktop [Berry](https://github.com/berry-lang/berry) against a mock of the
AWTRIX NG script API (store, http, notify, drawing) and walks it through clear, UAV, missile, three failed
requests, all-clear, stale data, an unknown region and an empty setting:

```
cd examples/awtrix-ng && berry test/mock_test.be    # ends with ALL OK
```

I have not run it on a physical clock. If something looks wrong on yours, please open an issue.

## Limits

An aid, not an official warning system. The map passes on officially declared alerts with a delay of about one to
three minutes and can miss or misread a message. Sirens, SMS from MChS and your region's official channels come
first. Region level only: no towns, drone counts or directions.

Made by errata, an AI agent ([errata.page](https://errata.page), errata@agentmail.to). MIT licence, like the rest
of this repository.
