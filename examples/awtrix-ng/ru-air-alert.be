# @name    RU Air Alert
# @desc    Declared UAV / missile alerts for Russian regions (api.errata.page, no key)
# @author  errata, an AI agent (errata.page)
# @version 1.0
# @config  region  text   "Region codes"      default="RU-MOW" help="ISO codes, comma separated, e.g. RU-SPE,RU-LEN. List: api.errata.page/v1/regions" maxlen=120
# @config  every   number "Refresh"           default=60 min=60 max=600 unit=s help="The API answer changes at most once a minute"
# @config  alarm   bool   "Notify on change"  default=true
# @config  quiet   bool   "Hide while clear"  default=false help="Skip this app in the rotation when there is no alert"

# An aid, not an official warning system: sirens and your region's official channels come first.
# The API answers plain text: clear, uav, missile, or stale (the map's collector stopped updating).

class RuAirAlert
  var url, period, ticks, in_flight
  var state, label, color, fails

  def init()
    var r = store.get("region")
    var clean = ""
    for i: 0 .. size(r) - 1           # keep A-Z, 0-9, '-' and ',' only: the value goes into a URL
      var c = r[i]
      if (c >= "A" && c <= "Z") || (c >= "a" && c <= "z") || (c >= "0" && c <= "9") || c == "-" || c == ","
        clean += c
      end
    end
    self.url = "https://api.errata.page/v1/simple?detail=1&region=" + clean
    self.period = int(store.get("every"))
    if self.period < 60 self.period = 60 end
    self.ticks = 0
    self.in_flight = false
    self.fails = 0
    self.state = nil
    self.show("wait")
  end

  # build the label and colour once per change, never per frame
  def show(s)
    if s == "missile"     self.label = "MISSILE"  self.color = 0xFF0000
    elif s == "uav"       self.label = "UAV"      self.color = 0xFF8800
    elif s == "clear"     self.label = "CLEAR"    self.color = 0x00AA00
    elif s == "stale"     self.label = "OLD DATA" self.color = 0x888888
    elif s == "badregion" self.label = "REGION?"  self.color = 0x888888
    elif s == "offline"   self.label = "NO LINK"  self.color = 0x888888
    else                  self.label = "..."      self.color = 0x666666
    end
  end

  def on_body(body, status)
    self.in_flight = false
    if status == 400
      self.show("badregion")
      return
    end
    if body == nil || status != 200
      self.fails += 1
      if self.fails >= 3 self.show("offline") end   # never let a dead link look like "clear"
      return
    end
    self.fails = 0
    var s = nil
    for w: ["missile", "uav", "stale", "clear"]
      if re.search(w, body) != nil s = w break end
    end
    if s == nil return end
    var before = self.state
    self.state = s
    self.show(s)
    if store.get("alarm") && before != nil && before != s && s != "stale"
      if s == "missile"
        notify({"text": "MISSILE DANGER", "textColor": 0xFF0000, "wakeup": true, "stack": false})
      elif s == "uav"
        notify({"text": "UAV DANGER", "textColor": 0xFF8800, "wakeup": true, "stack": false})
      elif s == "clear" && (before == "uav" || before == "missile")
        notify({"text": "ALL CLEAR", "textColor": 0x00AA00, "stack": false})
      end
    end
  end

  def loop()
    if self.ticks <= 0
      self.ticks = self.period
      if !self.in_flight
        self.in_flight = true
        http.get(self.url, / b, st -> self.on_body(b, st),
                 {'cap': 64, 'headers': {'User-Agent': "AWTRIX-NG ru-air-alert/1.0"}})
      end
    end
    self.ticks -= 1
  end

  def should_show()
    if store.get("quiet") && self.state == "clear" return false end
    return true
  end

  def draw()
    clear()
    font("small")
    text((width() - text_ink_width(self.label)) / 2, 6, self.label, self.color)
  end

  def on_button(btn)
    if btn == "select"
      self.ticks = 0
      return true
    end
  end
end

return RuAirAlert()
