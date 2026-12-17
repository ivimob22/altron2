# Альтрон — инструкция для Claude

Если человек просит установить Альтрона, сделай это сам, коротко отчитываясь на его языке (по умолчанию русский).

## Установка
1. macOS / Linux: `./install.sh`. Windows: `powershell -ExecutionPolicy Bypass -File install.ps1`.
   Скрипт создаёт `venv`, ставит пакеты, копирует `config/config.example.yaml` в `config/config.yaml`
   (существующий не трогает) и запускает `python -m altron doctor`.
2. Вход в Anthropic, если `doctor` пишет «❌ ключ Anthropic»: попроси человека самому выполнить
   `ant auth login` (браузерный вход в Claude Console, ключ не нужен) — либо положить ключ из
   console.anthropic.com в `config/anthropic.key` (`chmod 600`). Никогда не выводи и не читай вслух ключ.
3. Если человек хочет автозапуск: `./install.sh --autostart` (Windows: `install.ps1 -Autostart`).
4. Запуск: `./altron.sh` (Windows: `altron.cmd`) — откроется http://127.0.0.1:7777.

Скажи человеку: браузер один раз спросит доступ к микрофону — нужно разрешить; голос работает в Chrome, Edge и Safari.

## Разработка
- Тесты: `venv/bin/pip install -r requirements-dev.txt && venv/bin/python -m pytest`.
  Сеть и ключ не нужны: Claude подменяется записанными ответами (`tests/conftest.py`).
- История разговора для Claude только дописывается: системная подсказка (`prompts.SYSTEM_PROMPT`)
  и набор инструментов не зависят от хозяина и времени, а всё меняющееся идёт блоком `<context>`
  в сообщении хозяина. Не вставляй в `SYSTEM_PROMPT` дату, профиль или воспоминания.
- Новый инструмент: функция и запись `Tool(...)` в `altron/tools.py`, тест в `tests/test_tools.py`.
