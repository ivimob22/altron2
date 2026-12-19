#!/usr/bin/env bash
# Запуск Джарвиса: ./jarvis.sh (окно чата), ./jarvis.sh chat (терминал), ./jarvis.sh doctor (проверка)
cd "$(dirname "$0")"
if [ ! -x venv/bin/python ]; then
  echo "Сначала выполните ./install.sh"
  exit 1
fi
exec venv/bin/python -m altron "$@"
