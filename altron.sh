#!/usr/bin/env bash
# Запуск Альтрона: ./altron.sh (окно чата), ./altron.sh chat (терминал), ./altron.sh doctor (проверка)
cd "$(dirname "$0")"
if [ ! -x venv/bin/python ]; then
  echo "Сначала выполните ./install.sh"
  exit 1
fi
exec venv/bin/python -m altron "$@"
