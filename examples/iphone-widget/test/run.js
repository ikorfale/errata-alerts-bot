// Runs the widget against a strict fake of Scriptable: any member that docs.scriptable.app does not list throws.
//   node run.js            made answers, no network
//   node run.js --live     also all 85 regions in both languages through the real API (about a minute)
//   node run.js --html F   writes a rough picture of the tiles for the eye
const fs = require("fs"), path = require("path"), vm = require("vm")
const M = JSON.parse(fs.readFileSync(path.join(__dirname, "scriptable-members.json")))
const SRC = fs.readFileSync(process.env.SRC || path.join(__dirname, "../region-air-alert.js"), "utf8")
const LIVE = process.argv.includes("--live"), UA = "errata-check/1.0"
let bad = 0, n = 0
const ok = (name, c, got) => { n++; if (!c) { bad++; console.log("FAIL", name, got === undefined ? "" : JSON.stringify(got).slice(0, 400)) } }

const strict = (kind, o) => new Proxy(o, {
  get(t, k) { if (typeof k === "symbol" || k in t || ["then", "kids", "rel", "sp", "acts", "t"].includes(k)) return t[k]; if (M[kind].prop.includes(k)) return undefined; throw new Error(`${kind}.${String(k)} does not exist`) },
  set(t, k, v) { if (k !== "t" && !M[kind].prop.includes(k)) throw new Error(`${kind}.${String(k)} cannot be set`); if (v === undefined) throw new Error(`${kind}.${k} = undefined`); t[k] = v; return true }
})
const checkMethods = (kind, o) => { for (const k of Object.keys(o)) if (typeof o[k] === "function" && !M[kind].method.includes(k)) throw new Error(`fake ${kind}.${k} is not in the docs`); return o }

function world({ param = null, family = null, lang = "ru-RU", files = {}, net, pick = null, sheet = -1, now = null }) {
  const log = { set: null, opened: [], shown: [], alerts: [], rows: [], urls: [], done: 0 }
  const T = () => strict("WidgetText", checkMethods("WidgetText", { centerAlignText() {}, leftAlignText() {}, rightAlignText() {} }))
  const box = kind => {
    const kids = [], self = { kids, addSpacer: x => { kids.push({ sp: x === undefined ? "flex" : x }) },
      addText: s => { if (typeof s !== "string" || !s) throw new Error("addText needs a non-empty string, got " + JSON.stringify(s)); const t = T(); t.text = s; kids.push(t); return t },
      addDate: d => { if (!(d instanceof ctx.Date) || isNaN(d)) throw new Error("addDate needs a valid Date"); const o = checkMethods("WidgetDate", { applyRelativeStyle() { o.rel = true } }); o.date = d; kids.push(o); return strict("WidgetDate", o) },
      addStack: () => { const s = box("WidgetStack"); kids.push(s); return s }, setPadding() {} }
    if (kind === "ListWidget") for (const f of ["Small", "Medium"]) self["present" + f] = async () => { log.shown.push([f, w]) }
    else self.centerAlignContent = () => {}
    checkMethods(kind, self)
    const w = strict(kind, self)
    return w
  }
  const Font = new Proxy({}, { get: (_, k) => { if (!M.Font.static.includes(k)) throw new Error("Font." + String(k)); return s => ({ font: k, s }) } })
  function Color(hex) { if (!/^#[0-9A-F]{6}$/i.test(hex)) throw new Error("bad colour " + hex); this.hex = hex }
  Color.white = () => ({ hex: "#FFFFFF" }); Color.dynamic = (a, b) => ({ hex: a.hex, dark: b.hex })
  const RealDate = Date
  class FakeDate extends RealDate { constructor(...a) { a.length ? super(...a) : super(now || RealDate.now()) } static now() { return now || RealDate.now() } }
  class Request { constructor(u) { this.url = u } async loadJSON() { log.urls.push([this.url, this.headers["User-Agent"]]); const a = await net(this.url); if (!a) throw new Error("offline"); this.response = { statusCode: a.code, headers: a.headers || {} }; if (a.body === undefined) throw new Error("not JSON"); return JSON.parse(JSON.stringify(a.body)) } }
  class Alert { constructor() { return strict("Alert", checkMethods("Alert", { acts: [], addAction(s) { this.acts.push(s) }, addCancelAction() {}, async presentAlert() { log.alerts.push(this); return 0 }, async presentSheet() { log.alerts.push(this); return sheet } })) } }
  class UITableRow { constructor() { return strict("UITableRow", checkMethods("UITableRow", { addText(a, b) { this.t = [a, b] } })) } }
  class UITable { constructor() { const rows = log.rows; return strict("UITable", checkMethods("UITable", { addRow(r) { rows.push(r) }, async present() { const r = rows.find(r => r.t[0] === pick); if (r) r.onSelect() } })) } }
  const fm = checkMethods("FileManager", { joinPath: (a, b) => a + "/" + b, documentsDirectory: () => "/doc", readString: f => { if (!(f in files)) throw new Error("no file"); return files[f] }, writeString: (f, s) => { files[f] = s } })
  const ctx = vm.createContext({ console, Font, Color, Request, Alert, UITable, UITableRow, Date: FakeDate,
    ListWidget: function () { return box("ListWidget") }, FileManager: { local: () => fm }, Device: { preferredLanguages: () => [lang], language: () => lang.slice(0, 2) },
    Safari: { open: u => log.opened.push(u) }, URLScheme: { forRunningScript: () => "scriptable:///run/x" }, args: { widgetParameter: param },
    config: { runsInWidget: !!family && !family.startsWith("accessory"), runsInAccessoryWidget: !!family && family.startsWith("accessory"), widgetFamily: family }, Script: { setWidget: w => { log.set = w }, complete: () => { log.done++ } } })
  return { log, files, run: async () => { await vm.runInContext(`(async()=>{${SRC}\n})()`, ctx); return log } }
}
const words = (w, o = []) => { for (const k of w.kids) { if (k.kids) words(k, o); else if (k.sp === undefined) o.push(k.rel ? "<date>" : k.text) } return o }

const NOW = Date.parse("2026-12-28T11:05:00Z"), iso = t => new Date(t).toISOString()
const ans = (o = {}, h = {}) => ({ code: 200, headers: { Date: new Date(NOW).toUTCString(), ...h }, body: { updated: iso(NOW - 40e3), region: "RU-SAM", state: "clear", name_ru: "Самарская область", name_en: "Samara", alerts_7d: 3, hours_7d: 9.42, last_alert: { start: iso(NOW - 9e7), end: iso(NOW - 8e7), kind: "uav" }, guidance: { caveat_keys: [] }, ...o } })
const W = { ru: { clear: "ТРЕВОГИ НЕТ", unk: "НЕИЗВЕСТНО", uav: "БПЛА", mis: "РАКЕТЫ", both: "РАКЕТЫ, БПЛА", maybe: "РАКЕТЫ?" }, en: { clear: "NO ALERT", unk: "UNKNOWN", uav: "DRONES", mis: "MISSILES", both: "MISSILES, DRONES", maybe: "MISSILES?" } }
const s = iso(NOW - 6e5), CASES = {
  clear: [ans(), "clear"], uav: [ans({ state: "uav", since: s }), "uav"], missile: [ans({ state: "missile", since: s }), "mis"], both: [ans({ state: "uav+missile", since: s }), "both"],
  old_clear: [ans({ updated: iso(NOW - 4e5) }), "unk"], old_alert: [ans({ updated: iso(NOW - 4e6), state: "uav", since: s }), "unk"], warning: [ans({ data_warning: { code: "x" } }), "unk"],
  new_state: [ans({ state: "ballistic" }), "unk"], no_updated: [ans({ updated: null }), "unk"], offline: [null, "unk"], http500: [{ code: 500, body: { error: "x" } }, "unk"], http429: [{ code: 429, body: { error: "x" } }, "unk"], html: [{ code: 502 }, "unk"],
  quiet28: [ans({ last_alert: null, alerts_7d: 0, hours_7d: 0 }), "clear"], stale: [ans({ state: "uav", since: s, stale: true }), "uav"], border: [ans({ guidance: { caveat_keys: ["border"] } }), "clear"], undeclared: [ans({ guidance: { caveat_keys: ["undeclared"] } }), "clear"],
  relay: [ans({ guidance: { caveat_keys: ["missile_relay"] } }), "maybe"], uav_relay: [ans({ state: "uav", since: s, guidance: { caveat_keys: ["missile_relay"] } }), "uav"], bare: [ans({ guidance: undefined, last_alert: undefined, alerts_7d: undefined, hours_7d: undefined }), "clear"] }
const FAMS = ["small", "medium", "large", "accessoryRectangular", "accessoryInline", "accessoryCircular"]

;(async () => {
  const shots = []
  for (const l of ["ru", "en"]) for (const k in CASES) for (const f of FAMS) {
    const g = await world({ param: "Самара", family: f, lang: l, net: async () => CASES[k][0], now: NOW }).run(), t = words(g.set).join(" | "), id = `${l} ${k} ${f}`
    ok(id + " word", t.includes(W[l][CASES[k][1]]), t)
    if (CASES[k][1] !== "clear") ok(id + " never calm", !t.includes(W[l].clear), t)
    if (k !== "offline" && !/^http|html|no_updated/.test(k) && f !== "accessoryInline" && f !== "accessoryCircular") ok(id + " says when it looked", t.includes("<date>"), t)
    ok(id + " finishes, refresh set", g.done === 1 && +g.set.refreshAfterDate === NOW + 3e5, g.done)
    if (f === "small" || f === "medium") shots.push([id, f, g.set])
  }
  const one = async o => { const w = world({ family: "small", lang: "ru", now: NOW, ...o }); return { w, g: await w.run() } }
  let r = await one({ param: "Самара", net: async () => ans() })
  ok("asks for the region by name, own UA", r.g.urls.length === 1 && r.g.urls[0][0].includes("/region/%D0%A1%D0%B0%D0%BC%D0%B0%D1%80%D0%B0?") && r.g.urls[0][1] === "errata-alerts-ios/1.0", r.g.urls)
  ok("tap opens the map at the region", r.g.set.url === "https://alerts.errata.page/?region=RU-SAM", r.g.set.url)
  const files = r.w.files
  r = await one({ param: "Самара", files, net: async () => null, now: NOW + 36e5 }); let t = words(r.g.set).join(" | ")
  ok("offline after a good answer: unknown, with the time", t.includes("НЕИЗВЕСТНО") && t.includes("нет свежих данных с") && !t.includes("ТРЕВОГИ НЕТ"), t)
  r = await one({ param: "Тула", files, net: async () => null }); t = words(r.g.set).join(" | ")
  ok("another region's memory is not used", !t.includes("Самар") && t.includes("НЕИЗВЕСТНО"), t)
  r = await one({ param: "Нарния", net: async () => ({ code: 404, body: { error: "unknown region" } }) }); t = words(r.g.set).join(" | ")
  ok("wrong parameter is named", t.includes("НЕТ ТАКОГО РЕГИОНА") && t.includes("Нарния"), t)
  r = await one({ net: async () => { throw new Error("must not ask") } }); t = words(r.g.set).join(" | ")
  ok("no region: asks to pick, no request", t.includes("Выберите регион") && r.g.urls.length === 0 && r.g.set.url.startsWith("scriptable:"), t)
  // phone clock an hour behind / ahead: age comes from the server's clock
  for (const off of [-36e5, 36e5]) {
    r = await one({ param: "Самара", net: async () => ans(), now: NOW + off }); ok("wrong phone clock, fresh data: calm " + off, words(r.g.set).includes("ТРЕВОГИ НЕТ"), words(r.g.set))
    r = await one({ param: "Самара", net: async () => ans({ updated: iso(NOW - 4e5) }), now: NOW + off }); ok("wrong phone clock, old data: unknown " + off, words(r.g.set).includes("НЕИЗВЕСТНО"), words(r.g.set))
  }
  // in the app: first run picks from the list, second run offers the menu
  const REG = { regions: [{ code: "RU-SAM", name_ru: "Самарская область", name_en: "Samara" }, { code: "RU-MOS", name_ru: "Москва", name_en: "Moscow" }] }
  const net = async u => u.endsWith("/regions") ? { code: 200, body: REG } : ans()
  let w = world({ net, pick: "Самарская область", now: NOW }), g = await w.run()
  ok("first run: list sorted, choice saved, tile shown", g.rows.map(x => x.t[0]).join() === "Москва,Самарская область" && /RU-SAM/.test(w.files["/doc/errata-alert-region.json"]) && g.shown.length === 1 && g.shown[0][0] === "Small", g.shown.length)
  g = await world({ family: "small", net, files: w.files, now: NOW }).run(); ok("widget uses the saved region", g.urls[0][0].includes("/region/RU-SAM?"), g.urls)
  for (const i of [-1, 0, 1, 2, 3]) { g = await world({ net, files: { ...w.files }, sheet: i, pick: "Москва", now: NOW }).run()
    ok("menu " + i, g.alerts[0].acts.length === 4 && g.done === 1 && (i === 0 ? g.shown[0][0] === "Medium" : i === 1 ? g.shown[0][0] === "Small" : i === 2 ? /RU-SAM$/.test(g.opened[0]) : i === 3 ? /errataAI_bot$/.test(g.opened[0]) : !g.opened.length && !g.shown.length), g.opened) }
  g = await world({ net: async () => null, now: NOW }).run(); ok("list failure is said", g.alerts.length === 1 && !g.rows.length && g.done === 1)
  g = await world({ net, pick: null, now: NOW }).run(); ok("closing the list without a choice", g.done === 1 && !g.shown.length)

  if (LIVE) {
    const real = async u => { for (let i = 0; ; i++) { const x = await fetch(u, { headers: { "User-Agent": UA } }); if (x.status === 429 && i < 5) { await new Promise(r => setTimeout(r, 2000)); continue } let b; try { b = await x.json() } catch (e) {} return { code: x.status, headers: Object.fromEntries([...x.headers].map(([k, v]) => [k, v])), body: b } } }
    const R = (await real("https://api.errata.page/v1/regions")).body.regions, act = (await real("https://api.errata.page/v1/active")).body.active, seen = {}
    const jobs = R.flatMap(r => ["ru", "en"].map(l => [r, l]))
    await Promise.all([0, 1, 2, 3].map(async () => { for (let j; (j = jobs.shift());) { const [r, l] = j, q = l === "ru" ? r.name_ru : r.name_en
      const g = await world({ param: q, family: "medium", lang: l, net: real }).run(), t = words(g.set), a = act.find(x => x.region === r.code)
      ok(`live ${l} ${q}: found, right region`, g.set.url.endsWith("=" + r.code), [g.set.url, t]); const word = t[1]; seen[l + " " + word] = (seen[l + " " + word] || 0) + 1
      if (a && t.includes(W[l].clear)) ok(`live ${q} is on alert in /v1/active but calm here`, false, t) } }))
    ok("live: 85 regions", R.length === 85, R.length); console.log("live words:", JSON.stringify(seen), "| on alert in /v1/active:", act.length)
  }
  const h = process.argv.indexOf("--html")
  if (h > 0) {
    const e = x => String(x).replace(/&/g, "&amp;").replace(/</g, "&lt;")
    const draw = (w, dark) => w.kids.map(k => { const c = !k.kids && k.sp === undefined && k.textColor && (dark && k.textColor.dark || k.textColor.hex)
      if (k.kids) return `<div style="display:flex;gap:4px;align-items:center">${draw(k, dark)}</div>`
      if (k.sp !== undefined) return k.sp === "flex" ? '<div style="flex:1"></div>' : `<div style="height:${k.sp}px"></div>`
      return `<div class="t" data-min="${k.minimumScaleFactor || 1}" style="color:${c};font-size:${k.font.s}px;font-weight:${/bold/.test(k.font.font) ? 700 : /medium/.test(k.font.font) ? 500 : 400};-webkit-line-clamp:${k.lineLimit}">${k.rel ? "26 мин" : e(k.text)}</div>` }).join("")
    const tile = ([id, f, w], dark) => `<figure><div class="w" style="width:${f === "small" ? 158 : 338}px;background:${dark ? w.backgroundColor.dark : w.backgroundColor.hex}">${draw(w, dark)}</div><figcaption>${id}</figcaption></figure>`
    const want = ["clear", "border", "both", "uav_relay", "stale", "relay", "old_alert", "undeclared"], pickS = shots.filter(([id]) => want.includes(id.split(" ")[1]))
    fs.writeFileSync(process.argv[h + 1], `<meta charset=utf8><style>body{background:#7d8ea3;margin:16px;font-family:"Inter","Liberation Sans",sans-serif;display:flex;flex-wrap:wrap;gap:14px;width:1130px}figure{margin:0}figcaption{font-size:10px;color:#fff}.w{height:158px;box-sizing:border-box;padding:14px 14px 12px;border-radius:22px;display:flex;flex-direction:column;overflow:hidden}.t{line-height:1.2;display:-webkit-box;-webkit-box-orient:vertical;overflow:hidden}</style>` + pickS.map((x, i) => tile(x, i % 3 === 1)).join("") +
      `<script>for(const t of document.querySelectorAll(".t")){let s=parseFloat(t.style.fontSize),m=s*t.dataset.min;while((t.scrollHeight>t.clientHeight+1||t.scrollWidth>t.clientWidth+1)&&s>m){s-=.5;t.style.fontSize=s+"px"};if(t.scrollHeight>t.clientHeight+1||t.scrollWidth>t.clientWidth+1)t.style.outline="1px dashed yellow"}</script>`)
  }
  console.log(`${n - bad} of ${n} checks pass`); process.exit(bad ? 1 : 0)
})().catch(e => { console.log("CRASH", e.stack.slice(0, 900)); process.exit(1) })
