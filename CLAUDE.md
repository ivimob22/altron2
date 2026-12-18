# Альтрон — инструкция для Claude

Если человек просит установить Альтрона, сделай это сам, коротко отчитываясь на его языке (по умолчанию русский).

## Установка
1. macOS / Linux: `./install.sh`. Windows: `powershell -ExecutionPolicy Bypass -File install.ps1`.
   Скрипт создаёт `venv`, ставит пакеты, копирует `config/config.example.yaml` в `config/config.yaml`
   (существующий не трогает) и запускает `python -m altron doctor`.
2. Мозг, если `doctor` пишет «❌ мозги: нет ни одного»: попроси человека самому вставить ключ
   Claude, Gemini или Grok в окне Альтрона (⚙️ «Мозг и ключи») или положить его в `config/anthropic.key`,
   `config/gemini.key` или `config/xai.key` (`chmod 600`). Для Claude подойдёт и `ant auth login`.
   Не проси вставлять ключ в чат с тобой. Никогда не выводи и не читай вслух ключ.
   Без ключей — своя модель в Ollama: установить Ollama (ollama.com/download), `ollama pull qwen3`
   (или `ollama create altron -f ollama/Modelfile`), затем в окне ⚙️ → Ollama → «Найти модели» → «Подключить».
3. Если человек хочет автозапуск: `./install.sh --autostart` (Windows: `install.ps1 -Autostart`).
4. Запуск: `./altron.sh` (Windows: `altron.cmd`) — откроется отдельное окно Альтрона
   (Chrome или Edge в режиме приложения, `altron/window.py`) с адресом http://127.0.0.1:7777.

Скажи человеку: браузер один раз спросит доступ к микрофону — нужно разрешить; голос работает в Chrome, Edge и Safari.

## Разработка
- Тесты: `venv/bin/pip install -r requirements-dev.txt && venv/bin/python -m pytest`.
  Сеть и ключ не нужны: Claude подменяется записанными ответами (`tests/conftest.py`).
- История разговора для Claude только дописывается: системная подсказка (`prompts.SYSTEM_PROMPT`)
  и набор инструментов не зависят от хозяина и времени, а всё меняющееся идёт блоком `<context>`
  в сообщении хозяина. Не вставляй в `SYSTEM_PROMPT` дату, профиль или воспоминания.
- Новый инструмент: функция и запись `Tool(...)` в `altron/tools.py`, тест в `tests/test_tools.py`.
  Схема должна переводиться и для Gemini (`providers.gemini_schema`): простые типы, без `oneOf`/`$ref`.
- Gemini, Grok и Ollama (`altron/providers.py`) видят разговор, собранный из `display` (последние 40 сообщений,
  у Ollama — сколько влезет в `ollama_num_ctx`); после их ответа в историю Claude дописывается текст ответа,
  чтобы Claude мог продолжить тот же разговор.
- Ollama: `/api/chat` потоком (`stream_ndjson`, в тестах — `FakeStream`), ключ не нужен; адрес и модель
  из окна настроек хранятся в базе (`Brain.ollama_url/ollama_model`) и важнее `config.yaml`.
  Модель без инструментов (`does not support tools`) отвечает без них; `<think>…</think>` вырезается.
- Скорость Claude (`Brain.claude_setup`, окно ⚙️ «Скорость Claude»): `fast` — `fast_model` с `effort: low`;
  если Anthropic сразу отказала быстрой модели (400/403/404), тот же шаг повторяет основная `model`.
- Вход без ключа — `ant auth login` (аккаунт Console, `config.anthropic_login_exists`). Подписку Claude Pro/Max
  (claude.ai) в Альтрона не встраивай: Anthropic разрешает её только в своих приложениях.
- «Лицо» Альтрона — `altron/web/core.js` (canvas): `AltronCore.setState()` и `AltronCore.kick()`.
- Запуск программ (`altron/apps.py`) — только из списка программ системы, без команд и параметров.
