#!/bin/bash
DIR=/Users/bas/td-bot-live; LABEL=nl.baas.tdbot
cd "$DIR" || exit 1
rm -f STOP
N=$(pgrep -f '[Pp]ython -m td_bot.main' | wc -l | tr -d ' ')
if [ "$N" != "0" ]; then echo "td-bot already running ($N)"; exit 0; fi
cp -f "$DIR/nl.baas.tdbot.plist" ~/Library/LaunchAgents/nl.baas.tdbot.plist
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/nl.baas.tdbot.plist
sleep 5; ./status.sh
