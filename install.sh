#!/usr/bin/env bash
# Установка Джарвиса на macOS или Linux.
#   ./install.sh              — пакеты и настройки
#   ./install.sh --autostart  — ещё и запуск при входе в систему
#   ./install.sh --training   — ещё и PyTorch, чтобы обучать JARVIS MiniBrain (сотни мегабайт и больше)
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$(pwd)"

AUTOSTART=0
TRAINING=0
for arg in "$@"; do
  case "$arg" in
    --autostart) AUTOSTART=1 ;;
    --training) TRAINING=1 ;;
    *) echo "Неизвестный параметр: $arg"; exit 2 ;;
  esac
done

PY=""
for cand in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$cand" >/dev/null 2>&1 && "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
    PY="$cand"; break
  fi
done
if [ -z "$PY" ]; then
  echo "Нужен Python 3.10 или новее."
  echo "  macOS:  brew install python@3.12   (или https://www.python.org/downloads/)"
  echo "  Ubuntu: sudo apt install python3 python3-venv"
  exit 1
fi
echo "→ Python: $("$PY" --version)"

if [ ! -x venv/bin/python ]; then
  echo "→ Создаю окружение venv"
  "$PY" -m venv venv
fi
echo "→ Ставлю пакеты"
venv/bin/python -m pip install --quiet --upgrade pip
venv/bin/python -m pip install --quiet -r requirements.txt
# Голос без браузера: только движок (≈20 МБ). Модель скачивается потом, кнопкой в окне и с согласия.
venv/bin/python -m pip install --quiet "sherpa-onnx>=2.0.4" ||
  echo "→ Распознавание речи на этом компьютере не поставилось — голос будет работать через браузер"
if [ "$TRAINING" = 1 ]; then
  echo "→ Ставлю PyTorch для обучения JARVIS MiniBrain"
  venv/bin/python -m pip install --quiet -r requirements-training.txt
fi

mkdir -p config
if [ ! -f config/config.yaml ]; then
  cp config/config.example.yaml config/config.yaml
  echo "→ Создал config/config.yaml"
fi
chmod 600 config/*.key 2>/dev/null || true

if [ "$AUTOSTART" = 1 ]; then
  case "$(uname -s)" in
    Darwin)
      PLIST="$HOME/Library/LaunchAgents/com.altron.assistant.plist"
      mkdir -p "$(dirname "$PLIST")" "$ROOT/data"
      cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.altron.assistant</string>
  <key>ProgramArguments</key>
  <array>
    <string>$ROOT/venv/bin/python</string><string>-m</string><string>altron</string>
    <string>serve</string><string>--no-browser</string>
  </array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$ROOT/data/altron.log</string>
  <key>StandardErrorPath</key><string>$ROOT/data/altron.log</string>
</dict>
</plist>
PLIST
      launchctl unload "$PLIST" >/dev/null 2>&1 || true
      launchctl load "$PLIST"
      echo "→ Автозапуск включён (launchd). Выключить: launchctl unload $PLIST && rm $PLIST"
      ;;
    Linux)
      UNIT="$HOME/.config/systemd/user/altron.service"
      mkdir -p "$(dirname "$UNIT")"
      cat > "$UNIT" <<UNIT
[Unit]
Description=Jarvis — личный ИИ-помощник
After=network-online.target

[Service]
WorkingDirectory=$ROOT
ExecStart=$ROOT/venv/bin/python -m altron serve --no-browser
Restart=on-failure

[Install]
WantedBy=default.target
UNIT
      systemctl --user daemon-reload
      systemctl --user enable --now altron.service
      echo "→ Автозапуск включён (systemd). Выключить: systemctl --user disable --now altron"
      ;;
    *) echo "Автозапуск для этой системы не поддерживается — запускайте ./jarvis.sh" ;;
  esac
fi

echo
venv/bin/python -m altron doctor || true
echo
echo "Готово. Запуск: ./jarvis.sh  → откроется http://127.0.0.1:7777"
