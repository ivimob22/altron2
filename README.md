# Альтрон — личный ИИ-помощник с голосом и памятью

Альтрон слушает и отвечает голосом, помнит важное о вас, ставит напоминания, смотрит погоду,
ищет в интернете, ведёт заметки в своей папке и знает, как себя чувствует компьютер.
Думает через Claude (Anthropic). Работает на **macOS, Windows и Linux**: окно чата открывается
в браузере на http://127.0.0.1:7777, а при желании Альтрон отвечает и в Telegram.

```
«Альтрон, напомни в шесть вечера позвонить маме»   → ставит напоминание и напомнит голосом
«Альтрон, какая завтра погода?»                     → погода для вашего города
«Запомни, что я не ем острое»                       → запомнит и учтёт в следующий раз
«Что нового про запуск Starship?»                   → поищет в интернете и назовёт источник
«Запиши список покупок: молоко, хлеб, яйца»         → сохранит файл в рабочей папке
```

## Windows: готовый Altron.exe (проще всего)

1. Откройте вкладку **Actions** этого репозитория → последний зелёный запуск **build** → внизу в разделе
   **Artifacts** скачайте **Altron-windows**. Если есть раздел **Releases** — можно взять `Altron-windows.zip` оттуда.
2. Распакуйте архив в любую папку, например `Документы\Altron`, и дважды щёлкните **Altron.exe**.
   Если Windows покажет «Система Windows защитила ваш компьютер» — «Подробнее» → «Выполнить в любом случае».
3. Откроется браузер. Вставьте ключ Anthropic в поле вверху окна — и можно разговаривать.

Чёрное окно Altron.exe не закрывайте: пока оно открыто, Альтрон работает. Память и настройки хранятся
в папках `data` и `config` рядом с exe.

Сборку делает [`.github/workflows/build.yml`](.github/workflows/build.yml): тесты на Windows, macOS и Linux,
затем PyInstaller собирает `Altron.exe` и проверяет, что он запускается. Тег `v*` (например `v0.1.0`)
публикует архив в Releases.

## Установка из исходников

Нужен Python 3.10+ и вход в Anthropic: `ant auth login` (браузерный вход в Claude Console,
ключ создавать не нужно) или ключ API из console.anthropic.com в файле `config/anthropic.key`.

**macOS / Linux**

```bash
git clone https://github.com/ivimob22/altron2.git ~/Altron
```

```bash
cd ~/Altron && ./install.sh
```

```bash
./altron.sh
```

**Windows** (PowerShell, в папке проекта)

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1
```

```powershell
.\altron.cmd
```

Запуск при входе в систему: `./install.sh --autostart` (macOS — launchd, Linux — systemd)
или `install.ps1 -Autostart` (Windows — папка «Автозагрузка»).

Проще всего — открыть папку в Claude Code и сказать «установи Альтрона»: инструкция для него в [CLAUDE.md](CLAUDE.md).

## Как пользоваться

- **Текстом** — в окне чата. Слева — все разговоры, внизу — «Память и напоминания».
- **Голосом всё время** — кнопка «🎙 Микрофон» вверху. Альтрон отвечает только на фразы, которые
  начинаются с его имени: «Альтрон, …». После ответа 8 секунд можно продолжать без имени.
  «Стоп» или щелчок по шару — замолчать.
- **Одной фразой** — кнопка 🎤 рядом с полем ввода: скажите просьбу без имени.
- **🔊** — включить или выключить озвучку ответов.
- **В терминале** — `./altron.sh chat`.

При первом разговоре Альтрон познакомится: спросит имя, город, язык и как обращаться — на «ты» или на «вы».

Голос работает в Chrome, Edge и Safari (Firefox пока не умеет распознавать речь). Распознавание
и озвучку делает сам браузер, поэтому ничего тяжёлого скачивать не нужно.

## Настройки

`config/config.yaml` (создаётся установщиком из [config/config.example.yaml](config/config.example.yaml)):

| Параметр | Что делает |
|---|---|
| `model`, `effort` | модель Claude (по умолчанию `claude-opus-5-5`) и глубина размышлений `low`…`max` |
| `web_search` | поиск и чтение страниц в интернете (инструменты Anthropic, оплачиваются отдельно) |
| `fallbacks` | если модель откажется отвечать, Anthropic передаст запрос резервной модели |
| `workspace` | папка, где Альтрон читает и пишет файлы; за её пределы он не выходит |
| `voice.wake_words` | на какие имена отзываться |
| `voice.lang` | язык распознавания и озвучки (`ru-RU`, `uz-UZ`, `en-US`…) |
| `server.host`, `server.token` | доступ с телефона в домашней сети: `host: 0.0.0.0` и обязательно `token` |
| `telegram` | бот в Telegram (см. ниже) |

Все данные — память, профиль, разговоры, напоминания — в одном файле `data/altron.db`.
Ключи, настройки и данные перечислены в `.gitignore` и не попадают в git.

### Telegram

1. Создайте бота у [@BotFather](https://t.me/BotFather) и положите токен в `config/telegram.key`.
2. В `config/config.yaml`: `telegram: {enabled: true, allowed_user_ids: []}` и перезапустите Альтрона.
3. Напишите боту `/start` — он ответит вашим Telegram ID. Впишите его в `allowed_user_ids` и перезапустите.

Чужим людям бот не отвечает. Напоминания, поставленные в Telegram, приходят туда же;
остальные — в окно чата, а если оно закрыто — тоже в Telegram.

## Как это устроено

```
браузер (чат, микрофон, озвучка) ──SSE── server.py ── brain.py ── Claude API
                                             │            │
                       scheduler.py ─ события ┘        tools.py ─ storage.py (SQLite)
                       telegram_bot.py ──────────────────┘
```

- `brain.py` — разговор с Claude: потоковый ответ, вызов инструментов, повтор после паузы
  долгого поиска, сжатие слишком длинных разговоров в краткое содержание.
- `tools.py` — 13 инструментов (память, профиль, напоминания, погода Open-Meteo, файлы,
  состояние компьютера, открыть ссылку) плюс поиск и чтение страниц на стороне Anthropic.
- `storage.py` — память с полнотекстовым поиском SQLite FTS5 (находит «Ташкенте» по «Ташкент»).
- `server.py` — FastAPI; пускает только запросы с этого компьютера (проверка Host и Origin),
  а при доступе из сети — только с токеном.
- `web/` — окно чата без фреймворков: markdown, голос через Web Speech API, анимированный шар-«лицо».

Проверка: `pip install -r requirements-dev.txt && pytest` — тесты гоняют настоящий SDK Anthropic
на записанных ответах, без сети и без ключа.

## Чем отличается от [Nzxt20/altron](https://github.com/Nzxt20/altron)

Идея взята оттуда, код написан с нуля (у оригинала нет лицензии, поэтому копировать его нельзя).

| | Nzxt20/altron | этот Альтрон |
|---|---|---|
| Системы | только Mac на Apple Silicon | macOS, Windows, Linux |
| Объём | ~100 тыс. строк, 240 модулей | ~2,5 тыс. строк вместе с интерфейсом |
| Распознавание речи | Whisper на Маке (~2 ГБ моделей) | в браузере, без загрузок |
| Установка | ~6 ГБ, 5–15 минут | ~80 МБ, около минуты |
| Офлайн-режим | да, через Ollama | нет, нужен интернет |
| Управление Маком, почта, календарь, Blender, Unreal | да | нет |
| Лицензия | не указана | MIT |

## English (short)

Altron is a personal voice assistant powered by Claude. It runs on macOS, Windows and Linux:
`./install.sh && ./altron.sh` (or `install.ps1` + `altron.cmd` on Windows) opens a chat at
http://127.0.0.1:7777 with an always-on mic that answers phrases starting with "Altron".
It remembers facts about you, sets reminders, checks the weather, searches the web, keeps notes in
its own folder and can also answer in Telegram. Sign in with `ant auth login` or put an API key in
`config/anthropic.key`. The UI and prompts are in Russian; set `voice.lang` and talk to it in your language.

Лицензия — [MIT](LICENSE).
