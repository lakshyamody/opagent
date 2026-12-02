#!/bin/bash
# Pigeon live agent installer for macOS. Run:  bash ~/pigeon-live/install.sh
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
ROOT="$HOME/.pigeon-live"
APP="$ROOT/app"
LABEL="com.trypigeon.live"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
say() { printf "\n\033[1m%s\033[0m\n" "$*"; }

[ "$(uname)" = "Darwin" ] || { echo "This installer is for macOS."; exit 1; }
[ -d "/Applications/Google Chrome.app" ] || { echo "Google Chrome isn't in /Applications. Install it first."; exit 1; }

PY="$(command -v python3 || true)"
[ -n "$PY" ] || { echo "python3 not found. Install it (brew install python) and run this again."; exit 1; }
"$PY" -c 'import sys; assert sys.version_info >= (3, 9)' || { echo "Need Python 3.9 or newer."; exit 1; }

say "1/6 Copying the agent to $APP"
mkdir -p "$ROOT" "$ROOT/bin" "$ROOT/chrome"
rm -rf "$APP"
mkdir -p "$APP"
cp -R "$SRC/pigeon" "$SRC/prompts" "$SRC/templates" "$APP/"
mkdir -p "$APP/data"
[ -f "$SRC/data/targets.json" ] && cp "$SRC/data/targets.json" "$ROOT/targets.json"   # private prospect list, kept outside the app

say "2/6 Python environment (playwright, openpyxl, reportlab)"
[ -x "$ROOT/venv/bin/python" ] || "$PY" -m venv "$ROOT/venv"
"$ROOT/venv/bin/pip" install -q --upgrade pip
"$ROOT/venv/bin/pip" install -q "playwright>=1.44" "openpyxl>=3.1" "reportlab>=4.0"
# no browser download: the agent drives your own Google Chrome

say "3/6 Settings"
if [ ! -f "$ROOT/config.json" ]; then
  cp "$SRC/config.example.json" "$ROOT/config.json"
  echo "Created $ROOT/config.json"
else
  echo "Kept your existing $ROOT/config.json"
fi
chmod 600 "$ROOT/config.json"
mkdir -p "$HOME/Pigeon"/{logs,reports,trackers,learning,won,demolists/{inbox,review,approved,sent,work}}

say "4/6 The 'pigeon' command"
cp "$SRC/pigeon.sh" "$ROOT/bin/pigeon"
chmod +x "$ROOT/bin/pigeon"
if ! grep -q 'pigeon-live/bin' "$HOME/.zshrc" 2>/dev/null; then
  echo 'export PATH="$HOME/.pigeon-live/bin:$PATH"' >> "$HOME/.zshrc"
fi

say "5/6 Claude Code (for reply triage, demo lists and reports)"
if command -v claude >/dev/null 2>&1; then
  echo "Found: $(command -v claude)"
elif command -v npm >/dev/null 2>&1; then
  npm install -g @anthropic-ai/claude-code && echo "Installed. Run 'claude' once and sign in."
else
  echo "Claude Code isn't installed and npm isn't either. The agent still runs, with simpler rules for spotting call requests."
fi

say "6/6 Background service (launchd, restarts itself, starts at login)"
mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array>
    <string>$ROOT/venv/bin/python</string><string>-m</string><string>pigeon</string>
    <string>--config</string><string>$ROOT/config.json</string>
  </array>
  <key>WorkingDirectory</key><string>$APP</string>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>$PATH:/opt/homebrew/bin:/usr/local/bin:$HOME/.homebrew/bin:$HOME/.local/bin</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>$HOME/Pigeon/logs/launchd.out.log</string>
  <key>StandardErrorPath</key><string>$HOME/Pigeon/logs/launchd.err.log</string>
</dict></plist>
EOF
echo "Written $PLIST (not started yet)"

say "Opening the two LinkedIn windows. Sign in: Lakshya in the first, Thea in the second."
"$ROOT/bin/pigeon" login

cat <<'TXT'

Next:
  1. Sign in to LinkedIn in both new Chrome windows (Lakshya, then Thea). Keep the windows open.
  2. Put your Calendly token and Gmail app password in ~/.pigeon-live/config.json  (pigeon config)
  3. Open a new Terminal tab, then:   pigeon test      (one pass, sends nothing, shows what it would do)
  4. When that looks right:           pigeon start     (runs all the time from now on)

  pigeon status | pigeon logs | pigeon stop
TXT
