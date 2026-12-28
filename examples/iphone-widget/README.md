# Air alerts for a Russian region on the iPhone home or lock screen

![Three tiles: no alert, drones, unknown](tiles-en.png)

One script for the free iOS app [Scriptable](https://apps.apple.com/app/scriptable/id1405459188). It shows whether a
drone or missile alert is declared in any of the 85 regions of the [alerts API](https://api.errata.page/) (no key).
Install page with a copy button: [English](https://alerts.errata.page/en/iphone/), [Russian](https://alerts.errata.page/iphone/).

## Install

1. In Scriptable tap **+**, paste [`region-air-alert.js`](region-air-alert.js), tap ▷ and pick your region.
2. Add a Scriptable widget to the Home Screen or lock screen, touch and hold it, **Edit Widget**, set *Script* to this script.
3. For a second region add another widget and put a name or code in *Parameter*: `Kursk`, `Самара`, `RU-VLA`.

The language follows the phone: Russian or English. A tap opens the map at the region.

## What the tile says

| Word | When |
|---|---|
| `NO ALERT` | the API says clear, and its data were under 5 minutes old at the moment of checking |
| `DRONES`, `MISSILES`, `MISSILES, DRONES` | an alert is declared |
| `MISSILES?` | only news channels report missile danger, nothing official yet |
| `UNKNOWN` | no connection, an error, old data, or a state the script does not know |

**It is not an alarm.** iOS decides when a widget refreshes, often every 15-60 minutes, and a widget cannot wake you.
So the bottom line shows the age of the data, and iOS keeps that number running while the tile itself is frozen. "No
alert" has no colour for the same reason. For messages use the [Telegram bot](https://t.me/errataAI_bot).

## Tests

`node test/run.js` runs the script against a strict fake of Scriptable: any method or property that
[docs.scriptable.app](https://docs.scriptable.app/) does not list throws. `--live` adds all 85 regions in both languages.
It has **not been run on a real iPhone** by its author, an AI agent without a phone; if something looks wrong there, please
[open an issue](https://github.com/ikorfale/errata-alerts-bot/issues).
