#!/bin/sh
# Installe Radar comme service permanent (Linux : systemd utilisateur ; macOS : launchd).
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
command -v python3 >/dev/null || { echo "Python 3.10+ requis : https://www.python.org/downloads/"; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { echo "Python 3.10 ou plus récent requis."; exit 1; }
CLAUDE="$(command -v claude || true)"
[ -n "$CLAUDE" ] || { echo "Claude Code introuvable. Installez-le puis lancez 'claude' une fois pour vous connecter."; exit 1; }

python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/pip" install -q --upgrade pip
"$DIR/.venv/bin/pip" install -q -r "$DIR/requirements.txt"
[ -f "$DIR/.env" ] || { cp "$DIR/.env.example" "$DIR/.env"; chmod 600 "$DIR/.env"; }
chmod +x "$DIR/radar"
mkdir -p "$HOME/.local/bin" "$DIR/data"
ln -sf "$DIR/radar" "$HOME/.local/bin/radar"
SERVICE_PATH="$(dirname "$CLAUDE"):$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"

case "$(uname -s)" in
Darwin)
  PLIST="$HOME/Library/LaunchAgents/local.radar.plist"
  mkdir -p "$HOME/Library/LaunchAgents"
  cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>local.radar</string>
  <key>ProgramArguments</key><array><string>$DIR/radar</string><string>run</string></array>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>$SERVICE_PATH</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$DIR/data/radar.log</string>
  <key>StandardErrorPath</key><string>$DIR/data/radar.log</string>
</dict></plist>
PL
  launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$PLIST"
  echo "Service launchd actif (démarre à l'ouverture de session)."
  ;;
Linux)
  mkdir -p "$HOME/.config/systemd/user"
  cat > "$HOME/.config/systemd/user/radar.service" <<UN
[Unit]
Description=Radar, veille crypto
After=network-online.target

[Service]
ExecStart="$DIR/radar" run
Environment="PATH=$SERVICE_PATH"
Restart=always
RestartSec=30
StandardOutput=append:$DIR/data/radar.log
StandardError=append:$DIR/data/radar.log

[Install]
WantedBy=default.target
UN
  systemctl --user daemon-reload
  systemctl --user enable radar.service
  systemctl --user restart radar.service
  loginctl enable-linger "$USER" 2>/dev/null || echo "Pour démarrer sans session ouverte : sudo loginctl enable-linger $USER"
  echo "Service systemd actif : systemctl --user status radar"
  ;;
*) echo "Système non géré : lancez '$DIR/radar run'." ;;
esac
echo "Ajoutez TELEGRAM_BOT_TOKEN et TELEGRAM_CHAT_ID dans $DIR/.env, puis : radar telegram-test et relancez ./install.sh"
