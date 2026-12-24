# Джарвис — инструкция для Claude

Помощник раньше назывался «Альтрон» (с 2.1 — Джарвис). Для человека везде Джарвис и Jarvis.exe, но пакет Python,
команда `python -m altron`, файлы данных (`altron.db`, `altron.log`), переменные `ALTRON_*` и `window.AltronCore`
остаются прежними: так открываются старые базы и настройки. Перенос с Альтрона — `config.legacy_homes()`,
`config._rename_legacy()`, `autostart.OLD_VALUES`, `[InstallDelete]` в `packaging/altron.iss`.
Цвета — голубой интерфейс Джарвиса (`--accent: #2ec8ff`) и золото (`--teal: #ffc53d`); ядро голубое
с золотыми искрами. Красный — только для записи с микрофона, «Стоп» и ошибок.

Если человек просит установить Джарвиса, сделай это сам, коротко отчитываясь на его языке (по умолчанию русский).

## Установка
1. macOS / Linux: `./install.sh`. Windows: `powershell -ExecutionPolicy Bypass -File install.ps1`.
   Скрипт создаёт `venv`, ставит пакеты, копирует `config/config.example.yaml` в `config/config.yaml`
   (существующий не трогает) и запускает `python -m altron doctor`.
2. Мозг, если `doctor` пишет «❌ мозги: нет ни одного»: попроси человека самому вставить ключ
   Claude, Gemini или Grok в окне Джарвиса (⚙️ «Мозг и ключи») или положить его в `config/anthropic.key`,
   `config/gemini.key` или `config/xai.key` (`chmod 600`). Для Claude подойдёт и `ant auth login`.
   Не проси вставлять ключ в чат с тобой. Никогда не выводи и не читай вслух ключ.
   Без ключей — своя модель в Ollama 0.30+: установить Ollama (ollama.com/download), `ollama pull qwen3.5:4b-q4_K_M`
   (или `ollama create altron -f ollama/Modelfile`), затем в окне ⚙️ → Ollama → «Найти модели» → «Подключить».
   Модели скачивай только с согласия человека: они весят гигабайты.
   Известные команды Джарвис выполняет и без мозга: JARVIS MiniBrain уже обучена. Обучать её дальше —
   `./install.sh --training` (Windows: `install.ps1 -Training`), PyTorch ставь только с согласия: он большой.
3. Если человек хочет автозапуск: `./install.sh --autostart` (Windows: `install.ps1 -Autostart`).
4. Запуск: `./jarvis.sh` (Windows: `jarvis.cmd`) — на Windows откроется своё окно Джарвиса (WebView2),
   на macOS и Linux — http://127.0.0.1:7777 в браузере. `serve` — всегда в браузере.

Скажи человеку: браузер или окно один раз спросит доступ к микрофону — нужно разрешить; голос работает в Chrome,
Edge и Safari. В окне Джарвиса при первом нажатии на микрофон нужно согласиться на «Включить голос на этом компьютере»
(модель 170 МБ скачается один раз) или открыть голосовой режим в браузере.

## Разработка
- Тесты: `venv/bin/pip install -r requirements-dev.txt && venv/bin/python -m pytest`.
  Сеть и ключ не нужны: Claude подменяется записанными ответами (`tests/conftest.py`).
- История разговора для Claude только дописывается: системная подсказка (`prompts.SYSTEM_PROMPT`)
  и набор инструментов не зависят от хозяина и времени, а всё меняющееся идёт блоком `<context>`
  в сообщении хозяина. Не вставляй в `SYSTEM_PROMPT` дату, профиль или воспоминания.
- Новый инструмент: функция и запись `Tool(...)` в `altron/tools.py`, тест в `tests/test_tools.py`.
  Схема должна переводиться и для Gemini (`providers.gemini_schema`): простые типы, без `oneOf`/`$ref`.
- Gemini, Grok и Ollama (`altron/providers.py`) видят разговор, собранный из `display` (`altron/dialog.py`): пересказ
  первых `summary_upto` сообщений и остальное дословно (Gemini и Grok — до `CLOUD_HISTORY_CHARS`, Ollama — сколько
  влезет в `ollama_num_ctx`); после их ответа в историю Claude дописывается текст ответа, чтобы Claude мог
  продолжить тот же разговор.
- Пересказ (`Brain._digest`) делается в фоне после ответа тем же мозгом, который отвечал; сказанное своей моделью
  внешнему мозгу ради пересказа не отправляется. `summary` и `summary_upto` пишутся одной записью. Новый вопрос отменяет
  пересказ своей моделью. Сжатие истории Claude (`Brain._compact`) оставляет последние реплики дословно
  и делается, только когда Claude отвечает первой. Очень длинное пересказывается по частям (`dialog.fits_until`): помечать
  пересказанным можно только то, что действительно отправлено.
- Сбои: `ProviderError.kind` и `rest`; временные повторяются (`providers.retry_wait`, паузы `RETRY_DELAYS`), пока модель
  ничего не ответила; обрыв посреди ответа (`ProviderError.cut`, у Claude — `RESUME_NOTE`) продолжается один раз с того
  же места; поток без признака конца — это обрыв, а не полный ответ. Сбоивший мозг `Brain._order` ставит в конец,
  `Brain.wake` возвращает (новый ключ, выбор в окне). Настройки и порядок в окне — `candidates()`, без усталости.
- Передача хода другому мозгу идёт с журналом сделанного (`ToolContext.journal`, `dialog.handover_note`): одинаковый
  меняющий вызов второй раз не выполняется (`tools._repeated`; возврат к прежнему состоянию после другой правки —
  `_overrides` — не повтор). Результаты незаконченного шага — `ToolContext.step`: сделанное нельзя назвать несделанным.
  Прочитанное своей моделью (`PRIVATE_SOURCES`) внешнему
  мозгу не передаётся ни в записке, ни через журнал — до конца ответа, через сколько бы мозгов он ни прошёл. Новый инструмент, который только читает, — в `READ_ONLY`; отдаёт
  документы, экран или чужие разговоры — ещё и в `PRIVATE_SOURCES`.
- Чтение ответа идёт в отдельной нитке (`providers.interruptible`), чтобы «Стоп» действовал, пока модель молчит.
- «Авто» (`speed: auto`, `ollama_mode: auto`) — правила в `altron/router.py`, без запросов к модели: `simple` — только
  заведомо простое. Меняешь правила — дополни `test_difficulty` в `tests/test_brain2.py`.
- Подсказка — части `prompts._PARTS`: Claude, Gemini и Grok получают `SYSTEM_PROMPT` целиком, Ollama — `system_prompt(…)`
  только с разделами о данных ей инструментах.
- Маленькие модели пишут вызов инструмента текстом: `providers.CallFilter` принимает его, только если ответ целиком состоит
  из вызова и в прочитанном нет вызова того же инструмента (сравнивается имя: модель переписывает цитату по-своему). Не ослабляй: иначе команду выполнил бы текст из файла или страницы.
- Ollama: `/api/chat` потоком (`stream_ndjson`, в тестах — `FakeStream`), ключ не нужен; адрес, модель и параметры
  из окна настроек хранятся в базе и важнее `config.yaml` (`Brain.ollama_settings()` → `providers.OllamaSettings`).
  Модель без инструментов (`does not support tools`) отвечает без них; `<think>…</think>` вырезается.
  `think` отправляется только при Ollama ≥ 0.9 и `thinking` в `/api/show` (`providers.think_param`).
  Модели сам не скачивай и не пиши код, который качает их без кнопки: только `/api/ollama/pull` по нажатию.
- Память видеокарты — `altron/hardware.py` (`nvidia-smi`, в тестах подменяется); оценки консервативные:
  не обещай, что 9B поместится в 8 ГБ.
- Своё окно — `altron/desktop.py` (pywebview): окно в главном потоке, сервер и службы (`scheduler.Services`)
  в фоновых. В тестах pywebview и реестр подменяются (`tests/test_desktop.py`). Пустого окна быть не должно:
  сначала заставка, потом интерфейс или страница с ошибкой. Пока запускается сам WebView2 (холодный — 6–12 с,
  на медленном диске и дольше 20) и если он не запустился, страницу рисовать некому: окно закрывает надпись
  Windows — `altron/cover.py` (вторая попытка, потом объяснение и кнопка «Открыть в браузере»).
  Методы pywebview ждут окно только 20 с и бросают `Main window failed to start`: сначала ждать событие
  (`wait_window`). `E_ABORT` в журнале — следствие закрытия окна во время запуска, а не причина.
  Настоящий Windows — `tests/test_live_window.py`; `tests/slow_webview2.py` изображает медленный компьютер.
  Свойства окна из фонового потока не менять (`window.on_top = …`, `form.Text = …`): pythonnet держит GIL, пока
  пишет свойство, и Джарвис изредка замирает целиком. Только `cover.in_window_thread` (методы `.NET` — можно).
- JARVIS MiniBrain (`jarvis_brain/`, вход — `Brain._mini_turn` до истории и памяти): сеть отдаёт только намерение
  и уверенность, действие — генератор в `intents.HANDLERS`, вызовы — через `tools.run_tool` и только из `intents.ALLOWED`.
  Не справился — `Handoff` до первого изменения: тогда отвечает большая модель. Для человека названия — только
  JARVIS MiniBrain и JARVIS Training System. Режимы `minibrain|hybrid|ollama` — `BrainManager.mode()`, порядок мозгов — `Brain.candidates()`.
  - Работа — на numpy, torch в процессе Джарвиса не импортировать (кроме `minibrain.device: cuda`); обучение — отдельный
    процесс `training/train.py`. Признаки (`textproc.py`) менять только вместе с переобучением `models/base`.
  - Новое намерение: `training/dataset.json` (от 100 разных фраз), обработчик в `HANDLERS`, затем
    `python training/train.py --base` и тесты. Подбирай только по проверочной выборке: `control.json` и тестовая — для
    отчёта, их фразы в обучение не добавлять. Точность в README — только из `training/evaluate.py`.
  - Данные хозяина — `data/minibrain` (фразы, версии, `active.json`); модели без pickle (`allow_pickle=False`).
  - Тестам больших моделей с фразами-командами нужна фикстура `without_minibrain`; сайты в тестах — `opened_urls`.
- Скорость Claude (`Brain.claude_setup`, окно ⚙️ «Скорость Claude»): `auto` — по просьбе; `fast` — `fast_model` с `effort: low`;
  если Anthropic сразу отказала быстрой модели (400/403/404) или та отказалась отвечать, тот же шаг повторяет
  основная `model`. У Haiku нет запасной модели на сервере — `fallbacks` ей не отправляется.
- Вход без ключа — `ant auth login` (аккаунт Console, `config.anthropic_login_exists`). Подписку Claude Pro/Max
  (claude.ai) в Джарвиса не встраивай: Anthropic разрешает её только в своих приложениях.
- Виджет — `altron/widget.py` и `altron/web/widget.*` (только Windows): второе окно pywebview, круглое и прозрачное.
  Сам не слушает и не думает: `app.js` шлёт состояние в `/api/app/core` → событие `core`; нажатия идут обратно
  событиями `ui` (`widget_talk`, `widget_mic`), выполняет одна страница (`/api/app/claim`). Подписка виджета —
  `bus.subscribe(watcher=True)`: он не считается открытым окном, «Разрешить?» и напоминания на него не рассчитывают.
  Новое состояние — и в `widget.STATES`, и в `widget.css`. Открывается после того, как главное окно нарисовано
  (не вместе с ним), закрывается вместе с главным окном
  (`close(finish=True)`), иначе Джарвис не завершится. Проверки: `tests/test_widget.py`,
  `tests/web/widget_check.js` (стенд `widget_host.py`), настоящий Windows — `tests/test_live_widget.py`
  (`ALTRON_LIVE_WIDGET=1`, задание `widget-windows` в сборке, вместе с `test_live_window.py`).
- «Лицо» Джарвиса — `altron/web/plasma-core.js`: процедурное плазменное ядро (WebGL, запасной canvas 2D),
  `window.PlasmaCore` = `window.AltronCore`: `setState()`, `kick()`, `refresh()`; каждое `.orb` — своё ядро.
  Состояния — записи `LOOKS` (все 7 состояний окна), настройки — `PlasmaCore.configure()`, `localStorage["altron.plasma"]`.
  Лаборатория — `/lab` (`plasma-lab.*`); не удаляй её. Никаких картинок, GIF и видео вместо анимации.
  Проверка в браузере: `node tests/web/plasma_core_check.js <адрес>` и `tests/web/window_scenarios_check.js`
  (с `tests/web/fake_ollama.py`), режимы и подписи моделей — `tests/web/brain_ui_check.js`, JARVIS MiniBrain —
  `tests/web/minibrain_check.js`; заглушки речи — только в этих проверках, не в окне.
- Запуск программ (`altron/apps.py`) — только из списка программ системы (меню «Пуск», ярлыки рабочего стола)
  и консольных из `CONSOLE_APPS` (Claude Code и т. п., путь находится сам), без команд и параметров из запроса.
  `open_file` не открывает программы и сценарии (`tools.RUNNABLE`): иначе модель запустила бы то, что сама записала.
  Поиск — по звучанию (`sound_key`, `ALIASES`): «клод код», «дискорд» находят Claude Code и Discord;
  проверки — `test_find_app_by_sound` в `tests/test_tools.py`.
- Окна Windows (`altron/winctl.py`): закрыть окно и нажать кнопку — только через `ToolContext.confirm`
  (`altron/confirm.py`, «Разрешить?» в окне); из Telegram и терминала подтверждения нет — значит, нельзя.
  Страницы «Параметров» — только из `SETTINGS_PAGES`. В тестах окна подменяются (`tests/test_tools.py`).
- «Стоп»: `Brain.stop(chat_id)` → `/api/chat/stop`. Каждый цикл шагов у провайдеров проверяет
  `tctx.stopped()`, `run_tool` после «Стоп» ничего не запускает, а `_close_history` дописывает результаты
  для незакрытых вызовов инструментов — история Claude остаётся правильной. Вопрос «Разрешить?» после «Стоп»
  снимается сразу (`Confirmations.request(stopped=…)`).
- Напоминания (`ReminderLoop`) ждут, пока появится получатель (`EventBus.receivers`: окно, трей, Telegram, терминал);
  окно спрятано или не на переднем плане — уведомление трея (`desktop.on_reminder`).
- Голос (`altron/voice.py`): движки грузятся лениво; модели не скачиваются сами (Whisper — только
  `/api/voice/whisper/download`, голоса Piper из `PIPER_CATALOG` — только `/api/voice/piper/download`, по кнопке).
  Голос в своём окне: кнопка «Включить голос на этом компьютере» (`setupLocalVoice` → `/api/voice/sherpa/setup` →
  `Voice.setup_sherpa`) качает модель из `SHERPA_CATALOG` (GitHub, sha256), загружает её и только потом меняет
  настройки. Тип модели sherpa-onnx — `_transducer_type` по содержимому файлов: с неверным типом библиотека
  завершает весь процесс. Имя и свои слова (`hotwords`) подсказываются модели (`sherpa_hotwords`, кусочки слов из
  `tokens.txt`) — без этого GigaAM пишет «Джой» и «Чарльз»; только с sherpa-onnx ≥ 2.0.4 (`SHERPA_HOTWORDS_FROM`).
  Обращение и просьбу без имени находит `VoiceLogic.address` (по звучанию — `wakeWords`, `looksLike`): новое правило —
  вместе с обычными словами и именами в `tests/web/voice_logic_check.js` («сервис» и «Жарас, открой…» не должны звать
  Джарвиса). Пока фраза распознаётся (`local.queue`), микрофон слушает дальше: «Джарвис… открой браузер» с паузой.
  Микрофон включает только человек кнопкой. Сказанное голосом (`/api/chat` с `voice: true`) правится словарём
  `fixes` (`apply_fixes`), Whisper получает `whisper_prompt`; высота голоса `pitch` у Piper — растяжка фразы
  на сервере и `playbackRate` без `preservesPitch` в окне.
- База (`altron/storage.py`): новая схема — запись в `MIGRATIONS` и `SCHEMA_VERSION`; перед миграцией делается
  копия в `data/backups`. Не удаляй и не переименовывай столбцы: старые базы должны открываться.
- Поиск в интернете для Gemini, Grok и Ollama — `altron/websearch.py` (Brave, Tavily по ключу; без ключа инструмент
  не предлагается — `tools.offered`); у Claude
  инструмент `internet_search` не передаётся (`CLAUDE_SKIP`), набор инструментов Claude постоянный.
- Мониторинг — `altron/monitor.py` (`METRICS`, `snapshot`, советы только показываются);
  замер — `altron/bench.py` (`altron bench`), живые тесты — `tests/test_live_ollama.py`
  (только с `ALTRON_LIVE_OLLAMA=1`, модели не качают).
- Сборка — `packaging/build.py` (папка по умолчанию, `--onefile`, `--console`, `--voice`) и `packaging/altron.iss`.
  Данные Jarvis.exe — `config.default_home()`: рядом с exe или `%LOCALAPPDATA%\Jarvis`, не в `_MEIPASS`.
- Интерфейс: разделы — панели `<dialog>` (`showDialog`), состояния ядра — `AltronCore.setState()`:
  idle, listening, processing, thinking, executing, speaking, error; анимация ≤30 FPS.
  `app.js` — разговор, голос, разделы; наружу — `window.Jarvis` (api, send, showDialog, confirmKinds, on/emit…).
  `features.js` — главная, документы, память, зрение, `minibrain.js` — JARVIS MiniBrain — только через `window.Jarvis`
  (мелкие помощники — `Jarvis.ui`), без копий кода `app.js`.
  Вид — `html[data-view=home|chat]` (`Jarvis.showView`); тема — `data-theme` jarvis/altron и
  `PlasmaCore.setPalette()`; красная тема «Альтрон» — только по выбору человека на главной.
- Главная (`altron/dashboard.py`, `/api/dashboard*`): раскладка — JSON в настройке `dashboard`,
  виджеты — `WIDGETS`; данные виджетов только настоящие (без заглушек), обновляются, пока главная видна.
- Документы (`altron/documents.py`): только в `workspace`, фрагменты + FTS5 + смысл; удаление — в `data/trash`,
  правка — после копии в `data/doc_backups`, перезапись — через `confirm`. Текст документа уходит во внешний
  мозг только с согласия (`tools.DOCS_EXTERNAL`, `brain_external`, `allow_docs` у `/api/chat`); это же относится
  к `read_file` и к модели смысла на чужом сервере Ollama (`Semantic.allowed`). `write_file` перезаписывает
  документ через `confirm` и с копией. Удаление — только по точному пути, не через `find()`.
- Память 2.0 (`altron/memory.py`, `altron/semantic.py`): категории `CATEGORIES`, повторы `DUPLICATE`
  (только через `same_fact`: отрицание и числа должны совпадать),
  граф, проверка, копии. Секреты (`find_secret`) не сохраняются ни при каком пути; факты из документов и
  экрана — только `propose_memories` → карточка → человек отмечает. Модель смысла Ollama — по желанию.
- Зрение (`altron/vision.py`): снимок только после `confirm` вида `screenshot` (предпросмотр, область,
  «Не отправлять»), окно на время снимка прячется; снимки в памяти (`SHOT_TTL`), на диск — только по
  кнопке или настройке; внешнему мозгу — только с согласия. Модели со зрением не качать.
- Голос 2.0 в окне: чистая логика — `altron/web/voice-logic.js` (VAD, перебивание, эхо, язык; проверка
  `node tests/web/voice_logic_check.js`, её же запускает `tests/test_voice.py`), сквозная проверка с настоящей
  моделью — `tests/web/local_voice_check.js`. Режимы `VOICE_MODES`
  (button, dialog, wake); микрофон только кнопкой, кнопка ■ голосовой панели обрывает всё сразу.
