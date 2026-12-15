#!/bin/bash
# Stops td-bot ONLY. Does not touch positions or orders on the exchange. Does not touch nl.baas.krakenbot.
DIR=/Users/bas/td-bot-live; LABEL=nl.baas.tdbot
cd "$DIR" || exit 1
touch STOP
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null
sleep 2
for p in $(pgrep -f '[Pp]ython -m td_bot.main'); do kill "$p" 2>/dev/null; done
sleep 1; echo "td-bot processes: $(pgrep -f '[Pp]ython -m td_bot.main' | wc -l | tr -d ' ')"
