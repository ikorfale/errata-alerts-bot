// Variables used by Scriptable.
// icon-color: deep-gray; icon-glyph: bell;
// Region air alert: declared drone and missile alerts for one Russian region, on the iPhone home or lock screen.
// Runs in the free app Scriptable. Data: https://api.errata.page (open, no key, CC BY 4.0). Code: MIT.
// Run it once in the app to pick a region. For a second region add another widget and write its name or code
// in the widget's "Parameter" field: Самара, Kursk, RU-VLA.
// iOS decides when a widget refreshes, often only every 15-60 minutes, so this is a glance and not an alarm.
// The tile always shows how long ago it looked. Messages: https://t.me/errataAI_bot. Emergency number: 112.

const API = "https://api.errata.page/v1"
const UA = "errata-alerts-ios/1.0"
const FRESH = 300 // seconds: "no alert" may be said only from data younger than this

const RU = /^ru/i.test(String(Device.preferredLanguages()[0] || Device.language()))
const T = RU ? {
  pick: "Выберите регион", pickHint: "нажмите на плитку", noRegion: "НЕТ ТАКОГО РЕГИОНА", noRegionHint: p => `в параметре плитки написано «${p}»`,
  unknown: "НЕИЗВЕСТНО", unknownNew: "ответа нет, проверьте связь", unknownOld: t => `нет свежих данных с ${t}`, wasOn: "тогда шла тревога",
  strange: "плитка не знает такого состояния, откройте карту", clear: "ТРЕВОГИ НЕТ", uav: "БПЛА", missile: "РАКЕТЫ", both: "РАКЕТЫ, БПЛА", maybe: "РАКЕТЫ?",
  since: t => `с ${t}`, quiet: "давно нет сообщений, отбоя тоже не было", last: t => `последняя: ${t}`, none28: "за 28 дней не было",
  week: (n, h) => n ? `7 дней: ${n}, всего ${h} ч` : "7 дней: тревог не было",
  border: "у границы дроны бывают и без тревоги", undeclared: "здесь тревогу редко объявляют публично", relay: "каналы сообщают о ракетной опасности, официально пока нет",
  checked: "данным", show: "Показать плитку", other: "Другой регион", map: "Открыть карту", bot: "Бот в Telegram", close: "Закрыть", chosen: "выбран",
  note: "Плитка обновляется, когда решит iOS, часто раз в 15-60 минут. Разбудить она не может. Для сообщений есть бот, а сирены и СМС МЧС всегда важнее. Экстренные службы: 112.",
  listFail: "Список регионов не загрузился. Проверьте связь и запустите ещё раз."
} : {
  pick: "Choose a region", pickHint: "tap the tile", noRegion: "NO SUCH REGION", noRegionHint: p => `the widget parameter says "${p}"`,
  unknown: "UNKNOWN", unknownNew: "no answer, check the connection", unknownOld: t => `no fresh data since ${t}`, wasOn: "an alert was on then",
  strange: "a state this tile does not know, open the map", clear: "NO ALERT", uav: "DRONES", missile: "MISSILES", both: "MISSILES, DRONES", maybe: "MISSILES?",
  since: t => `since ${t}`, quiet: "no news for hours, no all-clear either", last: t => `last: ${t}`, none28: "none in 28 days",
  week: (n, h) => n ? `7 days: ${n}, ${h} h in all` : "7 days: no alerts",
  border: "near the border drones come without an alert too", undeclared: "here alerts are rarely announced publicly", relay: "news channels report missile danger, not official yet",
  checked: "data age", show: "Show the tile", other: "Another region", map: "Open the map", bot: "Telegram bot", close: "Close", chosen: "chosen",
  note: "iOS decides when the tile refreshes, often every 15-60 minutes. It cannot wake you. For messages use the bot; sirens and official texts come first. Emergency number: 112.",
  listFail: "The list of regions did not load. Check the connection and run again."
}
const MON = RU ? "янв фев мар апр мая июн июл авг сен окт ноя дек".split(" ") : "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ")
const p2 = n => String(n).padStart(2, "0")
const hm = d => `${p2(d.getHours())}:${p2(d.getMinutes())}`
const day = d => `${d.getDate()} ${MON[d.getMonth()]}`
const when = (d, now) => now - d < 72e6 ? hm(d) : `${day(d)} ${hm(d)}`

const fm = FileManager.local()
const file = n => fm.joinPath(fm.documentsDirectory(), `errata-alert-${n}.json`)
const load = n => { try { return JSON.parse(fm.readString(file(n))) } catch (e) { return null } }
const save = (n, v) => { try { fm.writeString(file(n), JSON.stringify(v)) } catch (e) {} }

async function get(url) {
  const r = new Request(url)
  r.headers = { Accept: "application/json", "User-Agent": UA }
  r.timeoutInterval = 15
  try {
    const out = await r.loadJSON(), h = r.response.headers || {}
    const k = Object.keys(h).find(x => x.toLowerCase() === "date"), server = k ? Date.parse(h[k]) : NaN
    return { code: r.response.statusCode, out, server }
  } catch (e) { return { code: 0, out: null, server: NaN } }
}

// What the tile may say. Calm is said only from an answer for this region that is under five minutes old.
async function look(region) {
  const now = Date.now()
  const base = { now, region, checked: null, place: null, detail: null, caveat: null, week: null }
  if (!region) return { ...base, mode: "pick", word: T.pick, detail: T.pickHint }
  const id = region.toLowerCase().replace(/[^a-zа-яё0-9]+/g, "-")
  const a = await get(`${API}/region/${encodeURIComponent(region)}?lang=${RU ? "ru" : "en"}&fields=since,stale,data_warning,guidance,name_ru,name_en,last_alert,alerts_7d,hours_7d`)
  if (a.code === 404) return { ...base, mode: "bad", word: T.noRegion, detail: T.noRegionHint(region) }
  const live = a.code === 200 && a.out && a.out.region && a.out.state
  // Age is measured with the server's clock when it is sent: a phone whose clock is wrong must not turn old data into calm.
  let d = null, at = null
  if (live) {
    d = a.out
    const t = Date.parse(d.updated)
    if (!isNaN(t)) at = now - Math.max(0, (isNaN(a.server) ? now : a.server) - t)
    save(id, { d, at })
  } else {
    const c = load(id)
    if (c && c.d) { d = c.d; at = c.at }
  }
  if (!d) return { ...base, mode: "none", word: T.unknown, detail: T.unknownNew }
  const place = RU ? d.name_ru : d.name_en, code = d.region
  const keys = (d.guidance && d.guidance.caveat_keys) || []
  const word = { clear: T.clear, uav: T.uav, missile: T.missile, "uav+missile": T.both }[d.state]
  const fresh = live && at !== null && now - at < FRESH * 1000 && !d.data_warning
  const seen = { ...base, place, code, checked: at === null ? null : new Date(at) }
  if (!fresh) {
    const t = at === null ? "?" : when(new Date(at), now)
    return { ...seen, mode: "old", word: T.unknown, detail: T.unknownOld(t) + (d.state !== "clear" ? ` · ${T.wasOn}` : "") }
  }
  if (!word) return { ...seen, mode: "old", word: T.unknown, detail: T.strange }
  const week = d.alerts_7d == null ? null : T.week(d.alerts_7d, Math.round((d.hours_7d || 0) * 10) / 10)
  if (d.state !== "clear") {
    const s = Date.parse(d.since)
    return { ...seen, week, mode: d.state === "uav" ? "uav" : "missile", word,
      detail: (isNaN(s) ? "" : T.since(when(new Date(s), now))) + (d.stale ? ` · ${T.quiet}` : ""),
      caveat: d.state === "uav" && keys.includes("missile_relay") ? T.relay : null }
  }
  if (keys.includes("missile_relay")) return { ...seen, week, mode: "maybe", word: T.maybe, detail: T.relay }
  let detail = null
  if (d.alerts_7d != null) {
    const l = d.last_alert, s = l && new Date(l.start), e = l && l.end && new Date(l.end)
    detail = !l ? T.none28 : T.last(`${day(s)} ${hm(s)}${e ? ` – ${day(s) === day(e) ? "" : day(e) + " "}${hm(e)}` : ""}`)
  }
  return { ...seen, week, mode: "clear", word, detail, caveat: keys.includes("undeclared") ? T.undeclared : keys.includes("border") ? T.border : null }
}

// Colour is for danger only. A calm tile stays plain: iOS may leave it frozen for an hour, and a green one would go on promising.
const LOOK = {
  missile: ["#B3261E", "#8C1D18"], maybe: ["#B3261E", "#8C1D18"], uav: ["#B45309", "#8A4B08"],
  plain: ["#FFFFFF", "#1C1C1E"]
}

function text(to, s, font, color, lines, scale) {
  const t = to.addText(s)
  t.font = font
  if (color) t.textColor = color
  t.lineLimit = lines
  t.minimumScaleFactor = scale || 0.8
  return t
}

// "data age 26 min": iOS keeps the number running even while the tile itself is frozen.
function footer(to, v, color, size) {
  if (!v.checked) return
  const row = to.addStack()
  row.centerAlignContent()
  text(row, `${T.checked} `, Font.systemFont(size), color, 1)
  const t = row.addDate(v.checked)
  t.applyRelativeStyle()
  t.font = Font.mediumSystemFont(size)
  if (color) t.textColor = color
  t.lineLimit = 1
  t.minimumScaleFactor = 0.7
}

function home(v, family) {
  const w = new ListWidget(), danger = LOOK[v.mode], c = danger || LOOK.plain
  w.backgroundColor = Color.dynamic(new Color(c[0]), new Color(c[1]))
  w.setPadding(14, 14, 12, 14)
  const main = danger ? Color.white() : Color.dynamic(new Color("#111111"), new Color("#F2F2F7"))
  const soft = danger ? Color.white() : Color.dynamic(new Color("#55555C"), new Color("#B0B0B8"))
  const wide = family !== "small"
  if (v.place) text(w, v.place, Font.mediumSystemFont(13), soft, wide ? 1 : 2)
  w.addSpacer(3)
  text(w, v.word, Font.boldSystemFont(wide ? 28 : 21), main, v.mode === "pick" || v.mode === "bad" ? 2 : 1, 0.5)
  w.addSpacer(3)
  if (v.detail) text(w, v.detail, Font.systemFont(12), main, wide ? 2 : 3, 0.75)
  if (v.caveat) { w.addSpacer(2); text(w, v.caveat, Font.systemFont(11), soft, wide ? 1 : 2, 0.75) }
  if (wide && v.week) { w.addSpacer(2); text(w, v.week, Font.systemFont(12), soft, 1) }
  w.addSpacer()
  footer(w, v, soft, 11)
  return w
}

function lock(v, family) {
  const w = new ListWidget()
  const at = v.checked ? hm(v.checked) : ""
  if (family === "accessoryInline") { w.addText([v.place, v.word, at].filter(Boolean).join(" · ")); return w }
  w.addAccessoryWidgetBackground = family === "accessoryCircular"
  if (family === "accessoryCircular") {
    text(w, v.word, Font.boldSystemFont(11), null, 2, 0.5).centerAlignText()
    if (at) text(w, at, Font.systemFont(10), null, 1, 0.7).centerAlignText()
    return w
  }
  text(w, v.place || v.word, Font.systemFont(12), null, 1, 0.7)
  text(w, v.place ? v.word : v.detail || "", Font.boldSystemFont(16), null, 1, 0.5)
  footer(w, v, null, 11)
  return w
}

function build(v, family) {
  const w = String(family).startsWith("accessory") ? lock(v, family) : home(v, family)
  w.url = v.code ? `https://alerts.errata.page/?region=${encodeURIComponent(v.code)}` : URLScheme.forRunningScript()
  w.refreshAfterDate = new Date(v.now + 5 * 60e3)
  return w
}

async function choose(current) {
  const a = await get(`${API}/regions`)
  const list = a.code === 200 && a.out && a.out.regions
  if (!list || !list.length) {
    const m = new Alert()
    m.message = T.listFail
    m.addCancelAction(T.close)
    await m.presentAlert()
    return null
  }
  const name = r => RU ? r.name_ru : r.name_en
  const table = new UITable()
  table.showSeparators = true
  let picked = null
  for (const r of [...list].sort((x, y) => name(x).localeCompare(name(y), RU ? "ru" : "en"))) {
    const row = new UITableRow()
    row.addText(name(r), r.code === current ? T.chosen : r.code)
    row.onSelect = () => { picked = r.code }
    table.addRow(row)
  }
  await table.present()
  if (picked) save("region", { code: picked })
  return picked
}

async function app() {
  const saved = load("region")
  let code = saved && saved.code
  if (!code) {
    code = await choose(null)
    if (code) await build(await look(code), "small").presentSmall()
    return
  }
  const m = new Alert(), v = await look(code)
  m.title = `${v.place || code}: ${v.word}`
  m.message = [v.detail, v.caveat, v.week, T.note].filter(Boolean).join("\n\n")
  for (const s of [T.show, T.other, T.map, T.bot]) m.addAction(s)
  m.addCancelAction(T.close)
  const i = await m.presentSheet()
  if (i === 0) await build(v, "medium").presentMedium()
  if (i === 1) { const c = await choose(code); if (c) await build(await look(c), "small").presentSmall() }
  if (i === 2) Safari.open(`https://alerts.errata.page/?region=${encodeURIComponent(v.code || code)}`)
  if (i === 3) Safari.open("https://t.me/errataAI_bot")
}

if (config.runsInWidget || config.runsInAccessoryWidget) {
  const own = String(args.widgetParameter || "").trim(), saved = load("region")
  Script.setWidget(build(await look(own || (saved && saved.code)), config.widgetFamily || "small"))
} else await app()
Script.complete()
