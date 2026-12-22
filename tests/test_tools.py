from __future__ import annotations

import datetime as dt

import pytest

from altron.events import EventBus
from altron.scheduler import ReminderLoop
from altron.storage import now_local
from altron.tools import ToolContext, run_tool, validate, BY_NAME


def ctx(cfg, store, **kw):
    return ToolContext(cfg=cfg, store=store, **kw)


def test_memory_search_matches_word_forms(store):
    store.add_fact("Хозяин живёт в Ташкенте и работает дизайнером")
    store.add_fact("У хозяина есть кошка Муся")
    assert store.search_facts("какая погода в Ташкенте")[0]["text"].startswith("Хозяин живёт")
    assert store.search_facts("как зовут кошку")[0]["text"] == "У хозяина есть кошка Муся"
    _, new = store.add_fact("У хозяина есть кошка Муся")
    assert new is False


def test_validate_rejects_bad_input():
    schema = BY_NAME["add_reminder"].schema
    assert validate(schema, {"text": "x", "in_minutes": 5}) is None
    assert "text" in validate(schema, {"when": "x"})
    assert "repeat" in validate(schema, {"text": "x", "repeat": "hourly"})
    assert "неизвестный" in validate(schema, {"text": "x", "oops": 1})
    assert validate(schema, {"text": "x", "in_minutes": True}) is not None
    assert validate(schema, "not a dict") is not None


def test_reminders_fire_and_repeat(cfg, store):
    c = ctx(cfg, store)
    out, err = run_tool(c, "add_reminder", {"text": "выпить воды", "in_minutes": 1})
    assert not err and "#1" in out
    out, err = run_tool(c, "add_reminder", {"text": "вчера", "when": "2001-01-01T10:00"})
    assert err and "прошло" in out
    store.add_reminder("зарядка", now_local() - dt.timedelta(minutes=1), repeat="daily")

    bus = EventBus()
    q = bus.subscribe()
    fired = ReminderLoop(store, bus).tick()
    assert [r["text"] for r in fired] == ["зарядка"]
    assert q.get_nowait()["message"].startswith("⏰")
    pending = {r["text"]: r for r in store.list_reminders()}
    assert set(pending) == {"выпить воды", "зарядка"}             # ежедневное перенесено на завтра
    assert dt.datetime.fromisoformat(pending["зарядка"]["due"]) > now_local()

    out, err = run_tool(c, "cancel_reminder", {"reminder_id": 1})
    assert not err
    assert run_tool(c, "cancel_reminder", {"reminder_id": 1})[1] is True


def test_files_stay_inside_workspace(cfg, store):
    c = ctx(cfg, store)
    out, err = run_tool(c, "write_file", {"path": "notes/список.txt", "content": "молоко\n"})
    assert not err
    run_tool(c, "write_file", {"path": "notes/список.txt", "content": "хлеб\n", "append": True})
    assert run_tool(c, "read_file", {"path": "notes/список.txt"})[0] == "молоко\nхлеб\n"
    assert "notes/" in run_tool(c, "list_files", {})[0]
    for bad in ("../secret.txt", "/etc/passwd", "notes/../../x"):
        out, err = run_tool(c, "read_file", {"path": bad})
        assert err and "рабочей папки" in out


def test_profile_and_weather(cfg, store):
    calls = []

    def fake_get(url):
        calls.append(url)
        if "geocoding" in url:
            return {"results": [{"name": "Ташкент", "country": "Узбекистан", "latitude": 41.3, "longitude": 69.3}]}
        return {"current": {"temperature_2m": 5, "apparent_temperature": 2, "relative_humidity_2m": 70,
                            "wind_speed_10m": 3, "weather_code": 3},
                "daily": {"time": ["2026-12-17"], "temperature_2m_min": [1], "temperature_2m_max": [7],
                          "precipitation_probability_max": [20], "weather_code": [61]}}

    c = ctx(cfg, store, http_get=fake_get)
    assert run_tool(c, "get_weather", {})[1] is True                 # город ещё неизвестен
    out, err = run_tool(c, "update_profile", {"name": "Алмас", "city": "Ташкент", "address": "ты"})
    assert not err and store.profile()["city"] == "Ташкент"
    out, err = run_tool(c, "get_weather", {})
    assert not err and "пасмурно" in out and "Ташкент" in out
    assert "Ташкент" not in calls[0]  # город в URL закодирован


def test_open_url_only_http(cfg, store):
    opened = []
    c = ctx(cfg, store, open_browser=opened.append)
    assert run_tool(c, "open_url", {"url": "file:///etc/passwd"})[1] is True
    assert run_tool(c, "open_url", {"url": "https://example.com"})[1] is False
    assert opened == ["https://example.com"]


def test_unknown_tool_and_crash(cfg, store):
    assert run_tool(ctx(cfg, store), "nope", {}) == ("Нет инструмента nope", True)
    out, err = run_tool(ctx(cfg, store, http_get=lambda u: 1 / 0), "get_weather", {"city": "X"})
    assert err and "ZeroDivisionError" in out


# ---------- сайты, программы, файлы ----------
from altron.apps import App, find  # noqa: E402

CATALOG = [
    App("Telegram Desktop", "TelegramDesktop.exe", "appid"),
    App("Google Chrome", "Chrome", "appid"),
    App("Microsoft Word", "Word", "appid"),
    App("WordPad", "wordpad", "appid"),
    App("Блокнот (Notepad)", "notepad.exe", "command"),
]


def apps_ctx(cfg, store, launched):
    return ctx(cfg, store, list_apps=lambda: CATALOG, launch_app=launched.append,
               open_path=launched.append, open_browser=launched.append)


def test_find_app_by_name():
    assert find(CATALOG, "telegram")[0].name == "Telegram Desktop"
    assert find(CATALOG, "БЛОКНОТ")[0].target == "notepad.exe"
    app, similar = find(CATALOG, "word")
    assert app.name == "Microsoft Word" and [a.name for a in similar] == ["Microsoft Word", "WordPad"]
    assert find(CATALOG, "wordpad")[0].name == "WordPad"
    assert find(CATALOG, "photoshop") == (None, [])


SPOKEN = [App(n, n, "appid") for n in (
    "Claude", "Claude Code", "Telegram Desktop", "Google Chrome", "Discord", "Steam", "Spotify", "Microsoft Word",
    "WordPad", "Visual Studio Code", "Adobe Photoshop 2024", "WhatsApp", "Minecraft Launcher", "Python 3.12 (64-bit)",
    "Notepad++", "Блокнот (Notepad)", "Yandex", "Яндекс Музыка", "Counter-Strike 2")]


@pytest.mark.parametrize("heard, name", [
    ("клод код", "Claude Code"), ("клауд код", "Claude Code"), ("cloud code", "Claude Code"), ("клод", "Claude"),
    ("телеграм", "Telegram Desktop"), ("хром", "Google Chrome"), ("дискорд", "Discord"), ("стим", "Steam"),
    ("спотифай", "Spotify"), ("ворд", "Microsoft Word"), ("вс код", "Visual Studio Code"), ("фотошоп", "Adobe Photoshop 2024"),
    ("ватсап", "WhatsApp"), ("майнкрафт", "Minecraft Launcher"), ("питон", "Python 3.12 (64-bit)"),
    ("нотепад плюс плюс", "Notepad++"), ("notepad", "Блокнот (Notepad)"), ("яндекс", "Yandex"), ("кс", "Counter-Strike 2"),
])
def test_find_app_by_sound(heard, name):
    """Русская речь пишет английские названия кириллицей — программа всё равно находится."""
    app, similar = find(SPOKEN, heard)
    assert app is not None and app.name == name, (heard, [a.name for a in similar])


def test_unsure_match_offers_choices_best_first():
    app, similar = find([App("Яндекс Браузер", "yb", "appid"), App("Яндекс Музыка", "ym", "appid"),
                         App("Steam", "steam", "appid")], "яндекс")
    assert app is None and {a.name for a in similar} == {"Яндекс Браузер", "Яндекс Музыка"}
    assert find(SPOKEN, "фортнайт") == (None, [])


def test_console_apps_are_found_only_from_known_list(tmp_path, monkeypatch):
    from altron import apps as apps_mod
    exe = tmp_path / "claude.exe"
    exe.write_bytes(b"")
    found = apps_mod.console_apps(which=lambda cmd: str(exe) if cmd == "claude" else None)
    assert found == [App("Claude Code", str(exe), "console")]
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "nobody"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "nobody"))
    assert apps_mod.console_apps(which=lambda cmd: None) == []


def test_open_app_and_list_apps(cfg, store):
    launched = []
    c = apps_ctx(cfg, store, launched)
    out, err = run_tool(c, "open_app", {"name": "Telegram"})
    assert not err and out == "Открыл Telegram Desktop" and launched == [CATALOG[0]]
    out, err = run_tool(c, "open_app", {"name": "ворд"})                       # сказано по-русски
    assert not err and out == "Открыл Microsoft Word" and launched[-1] == CATALOG[2]
    two = ctx(cfg, store, list_apps=lambda: [App("Яндекс Браузер", "yb", "appid"), App("Яндекс Музыка", "ym", "appid")],
              launch_app=launched.append)
    out, err = run_tool(two, "open_app", {"name": "яндекс"})
    assert err and "Яндекс Браузер" in out and "Яндекс Музыка" in out and len(launched) == 2
    out, err = run_tool(c, "open_app", {"name": "Photoshop"})
    assert err and "list_apps" in out
    out, err = run_tool(c, "list_apps", {"query": "google"})
    assert not err and out == "Google Chrome"
    assert "Telegram Desktop" in run_tool(c, "list_apps", {})[0]


def test_apps_can_be_switched_off(cfg, store):
    cfg.data["allow_open_apps"] = False
    launched = []
    out, err = run_tool(apps_ctx(cfg, store, launched), "open_app", {"name": "Telegram"})
    assert err and "выключен" in out and launched == []


def test_open_site_and_file(cfg, store):
    launched = []
    c = apps_ctx(cfg, store, launched)
    assert run_tool(c, "open_url", {"url": "https://www.youtube.com"}) == ("Открыл https://www.youtube.com", False)
    assert run_tool(c, "open_url", {"url": "file:///etc/passwd"})[1] is True
    run_tool(c, "write_file", {"path": "заметки/список.txt", "content": "хлеб"})
    out, err = run_tool(c, "open_file", {"path": "заметки/список.txt"})
    assert not err and launched[-1] == cfg.workspace / "заметки" / "список.txt"
    assert run_tool(c, "open_file", {})[0] == "Открыл рабочую папку"
    out, err = run_tool(c, "open_file", {"path": "../../etc"})
    assert err and "рабочей папки" in out


def test_whole_numbers_from_other_models_are_accepted(cfg, store):
    fid, _ = store.add_fact("Хозяин любит чай")
    out, err = run_tool(ctx(cfg, store), "forget", {"fact_id": float(fid)})
    assert not err and store.list_facts() == []
    assert run_tool(ctx(cfg, store), "forget", {"fact_id": 1.5})[1] is True


# ---------- окна Windows (поддельные) ----------
import threading  # noqa: E402

from altron import winctl  # noqa: E402
from altron.confirm import Confirmations  # noqa: E402
from altron.providers import gemini_schema  # noqa: E402


class FakeWindows:
    def __init__(self):
        self.wins = [winctl.Window(101, "Документ — Блокнот", "notepad.exe", active=True),
                     winctl.Window(202, "Jarvis — Google Chrome", "chrome.exe"),
                     winctl.Window(303, "Загрузки — Google Chrome", "chrome.exe", minimized=True)]
        self.done, self.opened, self.clicked = [], [], []

    def windows(self):
        return self.wins

    def act(self, hwnd, action):
        self.done.append((hwnd, action))

    def open_uri(self, uri):
        self.opened.append(uri)

    def controls(self, hwnd):
        return [("Сохранить", "Button"), ("Файл", "MenuItem")]

    def click(self, hwnd, name):
        self.clicked.append((hwnd, name))


def win_ctx(cfg, store, answer=None):
    fake = FakeWindows()
    return ctx(cfg, store, windows=lambda: fake, confirm=answer), fake


def test_windows_listed_and_switched(cfg, store):
    c, fake = win_ctx(cfg, store)
    out, err = run_tool(c, "list_windows", {})
    assert not err and "#101: Документ — Блокнот — notepad.exe (активное)" in out and "(свёрнуто)" in out
    assert run_tool(c, "list_windows", {"query": "chrome"})[0].count("#") == 2
    assert run_tool(c, "active_window", {})[0].startswith("#101")
    out, err = run_tool(c, "window_action", {"window": "блокнот", "action": "minimize"})
    assert not err and fake.done == [(101, "minimize")]
    out, err = run_tool(c, "window_action", {"window": "Chrome", "action": "focus"})
    assert err and "несколько окон" in out and "#202" in out          # неоднозначно — спрашиваем номер
    assert not run_tool(c, "window_action", {"window": "#303", "action": "restore"})[1]
    assert run_tool(c, "window_action", {"window": "#1", "action": "explode"})[1]     # нет такого действия


def test_dangerous_window_actions_need_owner(cfg, store):
    c, fake = win_ctx(cfg, store)                                         # спросить негде (Telegram, терминал)
    out, err = run_tool(c, "window_action", {"window": "#101", "action": "close"})
    assert err and "подтвердить" in out and fake.done == []
    asked = []
    c, fake = win_ctx(cfg, store, answer=lambda text: (asked.append(text), (False, "хозяин не разрешил"))[1])
    out, err = run_tool(c, "click_control", {"window": "#101", "control": "Сохранить"})
    assert err and "не разрешил" in out and fake.clicked == [] and "Сохранить" in asked[0]
    c, fake = win_ctx(cfg, store, answer=lambda text: (True, ""))
    assert not run_tool(c, "window_action", {"window": "#101", "action": "close"})[1]
    assert not run_tool(c, "click_control", {"window": "#101", "control": "Сохранить"})[1]
    assert fake.done == [(101, "close")] and fake.clicked == [(101, "Сохранить")]
    assert "Сохранить (Button)" in run_tool(c, "window_controls", {"window": "блокнот"})[0]


def test_settings_pages_only_from_list(cfg, store):
    c, fake = win_ctx(cfg, store)
    assert not run_tool(c, "open_windows_settings", {"page": "sound"})[1]
    out, err = run_tool(c, "open_windows_settings", {"page": "ms-settings:anything"})
    assert err and fake.opened == ["ms-settings:sound"]


def test_window_control_can_be_switched_off(cfg, store):
    c, _ = win_ctx(cfg, store)
    store.set_setting("window_control", "0")
    out, err = run_tool(c, "list_windows", {})
    assert err and "выключено" in out
    store.set_setting("window_control", "1")
    cfg.data["allow_window_control"] = False
    assert run_tool(c, "active_window", {})[1]


def test_windows_tools_outside_windows_are_explained(cfg, store, monkeypatch):
    monkeypatch.setattr(winctl.sys, "platform", "linux")
    out, err = run_tool(ctx(cfg, store), "list_windows", {})
    assert err and "только в Windows" in out


def test_window_tool_schemas_work_for_gemini():
    for name in ("window_action", "open_windows_settings", "click_control"):
        g = gemini_schema(BY_NAME[name].schema)
        assert g["type"] == "OBJECT" and "oneOf" not in str(g) and "$ref" not in str(g)
    assert gemini_schema(BY_NAME["open_windows_settings"].schema)["properties"]["page"]["enum"][0] == "display"


def test_owner_confirms_in_window():
    bus = EventBus()
    q = bus.subscribe()
    conf = Confirmations(bus)
    result = {}
    t = threading.Thread(target=lambda: result.update(r=conf.ask("Закрыть окно?", timeout=5)))
    t.start()
    ev = q.get(timeout=2)
    assert ev["type"] == "confirm" and ev["text"] == "Закрыть окно?"
    assert conf.answer("чужой", True) is False
    assert conf.answer(ev["id"], True) is True
    t.join(5)
    assert result["r"] == (True, "") and q.get(timeout=1) == {"type": "confirm_done", "id": ev["id"]}
    assert conf.ask("ещё?", timeout=0.05) == (False, "хозяин не ответил вовремя")
    assert Confirmations(EventBus()).ask("никого нет") == (False, "окно Джарвиса не открыто — подтвердить некому")


# ---------- Джарвис 2.3: память, документы, задачи ----------
class FakeRequest:
    """Карточка «Разрешить?» в окне: отвечает заранее заданным ответом и запоминает вопросы."""

    def __init__(self, ok=True, extra=None):
        self.ok, self.extra, self.asked = ok, extra or {}, []

    def __call__(self, kind, text, payload=None, timeout=90):
        self.asked.append({"kind": kind, "text": text, "payload": payload or {}})
        return (self.ok, "" if self.ok else "хозяин не разрешил", dict(self.extra))


def test_remember_with_category_topic_and_secret_refusal(cfg, store):
    c = ctx(cfg, store, user_text="запомни")
    out, err = run_tool(c, "remember", {"fact": "Хозяин делает проект ALTRON", "topic": "ALTRON/Разработка",
                                        "expires_days": 30, "priority": 2})
    assert not err and "проекты" in out and "ALTRON/Разработка" in out and "до " in out
    f = store.all_facts()[0]
    assert f["category"] == "projects" and f["priority"] == 2 and f["expires"] and f["source"].startswith("разговор")
    out, err = run_tool(c, "remember", {"fact": "Пароль от почты: hunter2"})
    assert err and "не сохраняю" in out and len(store.all_facts()) == 1
    out, err = run_tool(c, "remember", {"fact": "Хозяин делает проект ALTRON"})
    assert not err and "уже помню" in out
    out, _ = run_tool(c, "recall", {"query": "какой у меня проект", "category": "projects"})
    assert "ALTRON" in out and "проекты" in out


def test_auto_memory_off_allows_only_explicit_requests(cfg, store):
    store.set_setting("memory_auto", "0")
    out, err = run_tool(ctx(cfg, store, user_text="я люблю чай"), "remember", {"fact": "Хозяин любит чай"})
    assert err and "выключил" in out and not store.all_facts()
    out, err = run_tool(ctx(cfg, store, user_text="Запомни, что я люблю чай"), "remember", {"fact": "Хозяин любит чай"})
    assert not err and store.all_facts()


def test_propose_memories_shows_card_and_saves_nothing(cfg, store):
    bus = EventBus()
    q = bus.subscribe()
    store.add_fact("Хозяин живёт в Москве")
    c = ctx(cfg, store, bus=bus, request=FakeRequest(), chat_id="c1")
    out, err = run_tool(c, "propose_memories", {"facts": ["Сервер проекта стоит в Казани", "Хозяин живёт в Москве",
                                                          "Пин-код карты 1234"], "reason": "из отчёта"})
    assert not err and "Показал хозяину 1" in out and "уже есть" in out and "секретные данные" in out
    assert "1234" not in out                                  # сам секрет обратно не повторяется
    ev = q.get_nowait()
    assert ev["type"] == "memory_proposal" and [f["text"] for f in ev["facts"]] == ["Сервер проекта стоит в Казани"]
    assert len(store.all_facts()) == 1                       # сохраняет только хозяин
    out, err = run_tool(ctx(cfg, store, source="telegram:1"), "propose_memories", {"facts": ["Хозяин любит горы"]})
    assert not err and "Спроси хозяина" in out


def test_documents_tools_and_consent_for_external_ai(cfg, store):
    pytest.importorskip("docx")
    local = ctx(cfg, store)
    out, err = run_tool(local, "create_document", {"path": "Отчёт", "content": "# Отчёт\nПрибыль 100 рублей.",
                                                   "format": "docx"})
    assert not err and "Отчёт.docx" in out
    out, err = run_tool(local, "documents", {})
    assert "Отчёт.docx — Word" in out
    # своей модели на этом компьютере — без вопросов
    out, err = run_tool(local, "read_document", {"path": "отчёт"})
    assert not err and "Прибыль 100" in out
    # внешней модели — только с разрешения, один раз на документ в разговоре
    req = FakeRequest(ok=False)
    ext = ctx(cfg, store, brain="claude", request=req)
    out, err = run_tool(ext, "read_document", {"path": "Отчёт.docx"})
    assert err and "не отправлено" in out and "Прибыль" not in out
    assert req.asked[0]["kind"] == "docs" and "Anthropic" in req.asked[0]["text"]
    req.ok = True
    out, err = run_tool(ext, "read_document", {"path": "Отчёт.docx"})
    assert not err and "Прибыль 100" in out
    out, err = run_tool(ext, "documents", {"search": "прибыль"})
    assert not err and "Прибыль" in out and len(req.asked) == 2          # повторно не спрашивает
    # из Telegram спросить негде — нельзя
    out, err = run_tool(ctx(cfg, store, brain="gemini", source="telegram:1"), "read_document", {"path": "Отчёт.docx"})
    assert err and "разрешить" in out
    # хозяин запретил совсем
    store.set_setting("docs_external", "never")
    out, err = run_tool(ctx(cfg, store, brain="grok", request=FakeRequest()), "read_document", {"path": "Отчёт.docx"})
    assert err and "запретил" in out
    store.set_setting("docs_external", "always")
    out, err = run_tool(ctx(cfg, store, brain="grok"), "read_document", {"path": "Отчёт.docx"})
    assert not err


def test_edit_and_overwrite_documents_need_owner(cfg, store):
    c = ctx(cfg, store)
    run_tool(c, "create_document", {"path": "план.md", "content": "раз"})
    out, err = run_tool(c, "create_document", {"path": "план.md", "content": "два"})
    assert err and "уже есть" in out
    out, err = run_tool(c, "create_document", {"path": "план.md", "content": "два", "overwrite": True})
    assert err and "подтвердить" in out                      # спросить некого — не перезаписываем
    yes = ctx(cfg, store, confirm=lambda text: (True, ""))
    out, err = run_tool(yes, "create_document", {"path": "план.md", "content": "два", "overwrite": True})
    assert not err and (cfg.workspace / "план.md").read_text(encoding="utf-8").startswith("два")
    out, err = run_tool(c, "edit_document", {"path": "план.md", "action": "append", "text": "три"})
    assert not err and "три" in (cfg.workspace / "план.md").read_text(encoding="utf-8")
    out, err = run_tool(c, "edit_document", {"path": "план.md", "action": "rewrite", "text": "всё"})
    assert err                                                 # заменить всё — только с разрешения


def test_task_tool(cfg, store):
    c = ctx(cfg, store)
    out, err = run_tool(c, "task", {"action": "add", "text": "Купить хлеб", "due": "2026-12-25", "priority": 2})
    assert not err and "#1" in out
    assert "Купить хлеб" in run_tool(c, "task", {"action": "list"})[0]
    assert not run_tool(c, "task", {"action": "done", "task_id": 1})[1]
    assert run_tool(c, "task", {"action": "list"})[0] == "Открытых задач нет."
    assert run_tool(c, "task", {"action": "done", "task_id": 99})[1]
    assert run_tool(c, "task", {"action": "add", "text": "x", "due": "завтра"})[1]


def test_ollama_gets_topic_tools_only():
    from altron.tools import TOOLS, tools_for
    base = {t.name for t in tools_for("привет, как дела?")}
    assert "remember" in base and "open_app" in base
    assert not base & {"read_document", "look_at_screen", "click_control", "task"}
    assert {"read_document", "create_document"} <= {t.name for t in tools_for("перескажи договор.pdf")}
    assert "look_at_screen" in {t.name for t in tools_for("посмотри на экран, что за ошибка")}
    assert "window_action" in {t.name for t in tools_for("сверни окно хрома")}
    assert "task" in {t.name for t in tools_for("добавь в список дел")}
    assert len(tools_for("")) < len(TOOLS)


def test_new_tool_schemas_work_for_gemini():
    from altron.providers import gemini_schema
    for name in ("remember", "recall", "propose_memories", "documents", "read_document", "create_document",
                 "edit_document", "task", "look_at_screen", "analyze_image"):
        g = gemini_schema(BY_NAME[name].schema)
        assert g["type"] == "OBJECT" and "additionalProperties" not in g
        assert "oneOf" not in str(g) and "$ref" not in str(g)


# ---------- найдено при проверке проекта ----------
@pytest.mark.parametrize("name", ["x.bat", "x.CMD", "x.vbs", "x.ps1", "x.js", "x.lnk", "x.exe", "x.py", "x.hta", "x.url",
                                  "x.docm", "x.bat.", "x.bat "])
def test_open_file_never_runs_programs(cfg, store, name):
    """Модель может записать файл и открыть его: запуск программ и сценариев так обходил бы список программ."""
    opened = []
    c = ctx(cfg, store, open_path=opened.append)
    cfg.workspace.mkdir(parents=True, exist_ok=True)
    (cfg.workspace / name).write_text("calc", encoding="utf-8")
    out, err = run_tool(c, "open_file", {"path": name})
    assert err and not opened


def test_read_file_asks_before_sending_document_to_external_brain(cfg, store):
    c = ctx(cfg, store)
    run_tool(c, "write_file", {"path": "дневник.txt", "content": "личное"})
    c.brain = "gemini"
    out, err = run_tool(c, "read_file", {"path": "дневник.txt"})
    assert err and "личное" not in out
    asked = []
    c.request = lambda kind, text, payload: (asked.append(kind) or True, "", {})
    assert run_tool(c, "read_file", {"path": "дневник.txt"}) == ("личное", False) and asked == ["docs"]


def test_read_file_understands_windows_encoding(cfg, store):
    cfg.workspace.mkdir(parents=True, exist_ok=True)
    (cfg.workspace / "старый.txt").write_bytes("Привет, мир! Это старый файл.".encode("cp1251"))
    assert "Привет, мир" in run_tool(ctx(cfg, store), "read_file", {"path": "старый.txt"})[0]


def test_write_file_overwrites_document_only_with_permission_and_copy(cfg, store):
    c = ctx(cfg, store)
    run_tool(c, "write_file", {"path": "план.md", "content": "важное"})
    out, err = run_tool(c, "write_file", {"path": "план.md", "content": "пусто"})
    assert err and (cfg.workspace / "план.md").read_text(encoding="utf-8") == "важное"
    c.confirm = lambda text: (True, "")
    assert not run_tool(c, "write_file", {"path": "план.md", "content": "новое"})[1]
    copies = list((cfg.data_dir / "doc_backups").iterdir())
    assert [p.read_text(encoding="utf-8") for p in copies] == ["важное"]


def test_append_keeps_old_windows_text_readable(cfg, store):
    cfg.workspace.mkdir(parents=True, exist_ok=True)
    f = cfg.workspace / "старый.txt"
    f.write_bytes("Список покупок: молоко\n".encode("cp1251"))
    assert not run_tool(ctx(cfg, store), "write_file", {"path": "старый.txt", "content": "хлеб", "append": True})[1]
    assert f.read_text(encoding="utf-8") == "Список покупок: молоко\nхлеб"


def test_search_language_is_a_code(cfg, store, monkeypatch):
    from altron import websearch
    seen = []
    monkeypatch.setattr(websearch, "search", lambda cfg, q, count, lang: seen.append(lang) or ("brave", []))
    for value in ("русский", "English", "казахский", ""):
        store.update_profile(language=value)
        run_tool(ctx(cfg, store), "internet_search", {"query": "погода"})
    assert seen == ["ru", "en", "", "ru"]


def test_unknown_search_language_is_not_sent(cfg):
    from altron import websearch
    from altron.config import save_provider_key
    save_provider_key(cfg, "brave", "BSA-test-key-1234567890")
    urls = []
    websearch.search(cfg, "погода", lang="", http=lambda m, url, *a, **k: urls.append(url) or {})
    assert "search_lang" not in urls[0]


def test_confirmation_ends_when_answer_is_stopped():
    import threading
    import time
    bus = EventBus()
    q = bus.subscribe()
    stop = threading.Event()
    threading.Timer(0.3, stop.set).start()
    started = time.monotonic()
    ok, why, _ = Confirmations(bus).request("confirm", "Закрыть?", timeout=20, stopped=stop.is_set)
    assert not ok and "остановил" in why and time.monotonic() - started < 5
    assert q.get_nowait()["type"] == "confirm" and q.get_nowait()["type"] == "confirm_done"


def test_overdue_reminder_waits_for_someone_to_see_it(store):
    store.add_reminder("таблетки", now_local() - dt.timedelta(minutes=1))
    bus = EventBus()
    loop = ReminderLoop(store, bus, interval=0.05)
    assert loop.tick() == [] and store.list_reminders()     # окна ещё нет — напоминание не пропало
    q = bus.subscribe()
    loop.start()
    assert q.get(timeout=5)["text"] == "таблетки"
    loop.stop()
    loop.join(5)                                             # поток останавливается и его можно дождаться
    assert not loop.is_alive()


def test_telegram_bot_survives_broken_answers(cfg, store):
    from http.client import IncompleteRead
    from altron.telegram_bot import TelegramBot
    bot = TelegramBot(cfg, store, None, EventBus())
    replies = [IncompleteRead(b""), ValueError("не JSON"), [{"update_id": 1}]]

    def call(method, **kw):
        if not replies:
            bot.stop()
            return []
        r = replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    bot.call = call
    bot.RETRY = 0.01
    bot.start()
    bot.join(5)
    assert not bot.is_alive() and not replies
