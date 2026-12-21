# Runs ru-air-alert.be on desktop Berry against a mock of the AWTRIX NG script API (no clock needed).
# berry test/mock_test.be   (from examples/awtrix-ng)
import string
var cfg = {"region": "RU-SPE, ru-len", "every": 30, "alarm": true, "quiet": false}
var pending = nil
var reqs = []
var notes = []
var drawn = []
class Store def get(k) return cfg.find(k) end def set(k, v) cfg[k] = v end end
class Http def get(url, cb, opts) reqs.push(url) pending = cb end end
class Re def search(p, s) return string.find(s, p) >= 0 ? [p] : nil end end
store = Store()
http = Http()
re = Re()
notify = def (spec) notes.push(spec["text"]) return true end
clear = def () end
font = def (n) end
width = def () return 32 end
text_ink_width = def (s) return size(s) * 4 end
text = def (x, y, s, c) drawn.push(s) return size(s) * 4 end

var fails = 0
def check(cond, what)
  if !cond print("FAIL " + what) fails += 1 else print("ok   " + what) end
end

var app = compile("ru-air-alert.be", "file")()
check(app.url == "https://api.errata.page/v1/simple?detail=1&region=RU-SPE,ru-len", "region cleaned into url: " + app.url)
check(app.period == 60, "refresh floor 60 s")
app.draw()
check(drawn[-1] == "...", "placeholder before first answer")
app.loop()
check(size(reqs) == 1, "first loop fetches")
app.loop()
check(size(reqs) == 1, "no second request while in flight or before period")
def answer(body, st) var cb = pending pending = nil cb(body, st) end
answer("clear\n", 200)
check(app.label == "CLEAR" && size(notes) == 0, "first answer clear, no notification")
def tick(n) for i: 1 .. n app.loop() end end
tick(60) answer("uav\n", 200)
check(app.label == "UAV" && notes[-1] == "UAV DANGER", "clear -> uav notifies")
tick(60) answer("missile\n", 200)
check(app.label == "MISSILE" && notes[-1] == "MISSILE DANGER", "uav -> missile notifies")
tick(60) answer(nil, 0)
tick(60) answer(nil, 0)
check(app.label == "MISSILE", "two failures keep last state")
tick(60) answer(nil, 0)
check(app.label == "NO LINK", "third failure shows NO LINK, never CLEAR")
tick(60) answer("clear\n", 200)
check(app.label == "CLEAR" && notes[-1] == "ALL CLEAR", "missile -> clear: all clear")
var n = size(notes)
tick(60) answer("stale\n", 200)
check(app.label == "OLD DATA" && size(notes) == n, "stale shown, not notified")
tick(60) answer("ERR unknown region RU-XXX\n", 400)
check(app.label == "REGION?", "400 shows REGION?")
cfg["quiet"] = true
tick(60) answer("clear\n", 200)
check(app.should_show() == false, "quiet mode skips while clear")
cfg["region"] = ""
var app2 = compile("ru-air-alert.be", "file")()
check(app2.url == "https://api.errata.page/v1/simple?detail=1&region=", "empty region does not crash")
check(app.on_button("select") == true && app.ticks == 0, "select forces refresh")
print(fails == 0 ? "ALL OK" : str(fails) + " FAILED")
