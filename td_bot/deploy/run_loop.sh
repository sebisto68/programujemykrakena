#!/bin/bash
# launchd entry (wrapped by caffeinate -is). Exits 0 when STOP is present -> launchd does not respawn.
DIR=/Users/bas/td-bot-live
cd "$DIR" || exit 1
mkdir -p logs state
[ -f STOP ] && { echo "$(date) STOP present, not starting" >> logs/loop.log; exit 0; }
echo "$(date) starting td-bot" >> logs/loop.log
exec "$DIR/venv/bin/python" -m td_bot.main
