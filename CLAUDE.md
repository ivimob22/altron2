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
   Без ключей — своя модель в Ollama 0.30+: установить Ollama (ollama.com/download), `ollama pull qwen3.5:4b-q4_K_M`
   (или `ollama create altron -f ollama/Modelfile`), затем в окне ⚙️ → Ollama → «Найти модели» → «Подключить».
   Модели скачивай только с согласия человека: они весят гигабайты.
3. Если человек хочет автозапуск: `./install.sh --autostart` (Windows: `install.ps1 -Autostart`).
4. Запуск: `./altron.sh` (Windows: `altron.cmd`) — на Windows откроется своё окно Альтрона (WebView2),
   на macOS и Linux — http://127.0.0.1:7777 в браузере. `serve` — всегда в браузере.

Скажи человеку: браузер или окно один раз спросит доступ к микрофону — нужно разрешить; голос работает в Chrome,
Edge и Safari. Если в окне Альтрона распознавание речи не работает, там есть кнопка «Открыть голосовой режим в браузере».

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
- Ollama: `/api/chat` потоком (`stream_ndjson`, в тестах — `FakeStream`), ключ не нужен; адрес, модель и параметры
  из окна настроек хранятся в базе и важнее `config.yaml` (`Brain.ollama_settings()` → `providers.OllamaSettings`).
  Модель без инструментов (`does not support tools`) отвечает без них; `<think>…</think>` вырезается.
  `think` отправляется только при Ollama ≥ 0.9 и `thinking` в `/api/show` (`providers.think_param`).
  Модели сам не скачивай и не пиши код, который качает их без кнопки: только `/api/ollama/pull` по нажатию.
- Память видеокарты — `altron/hardware.py` (`nvidia-smi`, в тестах подменяется); оценки консервативные:
  не обещай, что 9B поместится в 8 ГБ.
- Своё окно — `altron/desktop.py` (pywebview): окно в главном потоке, сервер и службы (`scheduler.Services`)
  в фоновых. В тестах pywebview и реестр подменяются (`tests/test_desktop.py`). Пустого окна быть не должно:
  сначала заставка, потом интерфейс или страница с ошибкой.
- «Лицо» Альтрона — `altron/web/core.js` (canvas): `AltronCore.setState()` и `AltronCore.kick()`.
- Запуск программ (`altron/apps.py`) — только из списка программ системы, без команд и параметров.
