from __future__ import annotations

import datetime as dt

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
    assert app is None and {a.name for a in similar} == {"Microsoft Word", "WordPad"}
    assert find(CATALOG, "wordpad")[0].name == "WordPad"
    assert find(CATALOG, "photoshop") == (None, [])


def test_open_app_and_list_apps(cfg, store):
    launched = []
    c = apps_ctx(cfg, store, launched)
    out, err = run_tool(c, "open_app", {"name": "Telegram"})
    assert not err and out == "Открыл Telegram Desktop" and launched == [CATALOG[0]]
    out, err = run_tool(c, "open_app", {"name": "word"})
    assert err and "Microsoft Word" in out and "WordPad" in out and len(launched) == 1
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
