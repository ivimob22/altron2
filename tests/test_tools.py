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
