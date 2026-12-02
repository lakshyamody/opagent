#!/bin/bash
# pigeon: control the Pigeon live agent
ROOT="$HOME/.pigeon-live"
LABEL="com.trypigeon.live"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
PY="$ROOT/venv/bin/python"
DOM="gui/$(id -u)"
export PYTHONPATH="$ROOT/app"

port_of() { "$PY" -c "import json,sys;print(json.load(open('$ROOT/config.json'))['accounts'][sys.argv[1]]['port'])" "$1"; }

case "${1:-help}" in
  login)
    # one Chrome window per account, each with its own profile folder and sign-in
    for A in $("$PY" -c "import json;print(' '.join(json.load(open('$ROOT/config.json'))['accounts']))"); do
      cd "$ROOT/app" && "$PY" -c "
import json; from pigeon.li import launch_chrome
c=json.load(open('$ROOT/config.json'))['accounts']['$A']
launch_chrome(c['port'], c['profile_dir'], 'https://www.linkedin.com/login')
print('$A window open on port', c['port'])"
    done ;;
  test)
    cd "$ROOT/app" && "$PY" -m pigeon --config "$ROOT/config.json" --once --dry-run && \
      echo && echo "Dry run done. What it would have sent is in ~/Pigeon/logs/agent.log (lines with [dry run])." ;;
  once)
    cd "$ROOT/app" && "$PY" -m pigeon --config "$ROOT/config.json" --once ;;
  start)
    launchctl bootout "$DOM/$LABEL" 2>/dev/null
    launchctl bootstrap "$DOM" "$PLIST" && echo "Started. It keeps running and starts again after a restart." ;;
  stop)
    launchctl bootout "$DOM/$LABEL" && echo "Stopped." ;;
  restart)
    launchctl kickstart -k "$DOM/$LABEL" && echo "Restarted." ;;
  status)
    launchctl print "$DOM/$LABEL" 2>/dev/null | grep -E "state =|pid =" || echo "Not running (pigeon start)."
    cat "$HOME/Pigeon/status.json" 2>/dev/null; echo
    tail -n 15 "$HOME/Pigeon/logs/agent.log" 2>/dev/null ;;
  dashboard|dash)
    open "http://127.0.0.1:8787" ;;
  logs)
    tail -f "$HOME/Pigeon/logs/agent.log" ;;
  config)
    open -e "$ROOT/config.json" ;;
  *)
    echo "pigeon dashboard | login | test | start | stop | restart | status | logs | config | once" ;;
esac
