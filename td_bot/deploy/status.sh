#!/bin/bash
DIR=/Users/bas/td-bot-live; LABEL=nl.baas.tdbot
cd "$DIR" || exit 1
echo "=== $(date '+%d.%m.%Y %H:%M:%S %Z') ==="
echo "td-bot processes: $(pgrep -f '[Pp]ython -m td_bot.main' | wc -l | tr -d ' ')  pids: $(pgrep -f '[Pp]ython -m td_bot.main' | tr '\n' ' ')"
echo "his bot (live_bot_v20) processes: $(pgrep -f '[Pp]ython.*live_bot_v20\.py' | wc -l | tr -d ' ')"
launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1 && echo "LaunchAgent $LABEL: loaded" || echo "LaunchAgent $LABEL: not loaded"
[ -f STOP ] && echo "STOP present"
grep -h '^TD_MODE' .env 2>/dev/null || echo "TD_MODE not set (=paper)"
./venv/bin/python - <<'PY'
import json, glob
for f in glob.glob("state/state_*.json"):
    s = json.load(open(f))
    n, w = s.get("trades", 0), s.get("wins", 0)
    print(f, "| heartbeat", s.get("heartbeat"), "| own_equity", round(s.get("own_equity", 250), 2), "| realized", round(s.get("realized", 0), 2),
          "| fees", round(s.get("fees", 0), 2), "| trades", n, "wins", w, "| killed", s.get("killed"), "halt_day", s.get("halt_day"))
    for k, p in s.get("positions", {}).items():
        print("  OPEN", k, "dir", p["dir"], "entry", p["entry"], "SL", round(p["sl"], 6), "TP", round(p["tp"], 6), "notional", round(p["notional"], 2))
PY
echo "--- last log ---"; tail -n 5 logs/tdbot.log 2>/dev/null
