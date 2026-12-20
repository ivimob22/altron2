"""Главная панель и API разделов: раскладка виджетов переживает перезапуск, данные виджетов настоящие,
задачи, документы, память и зрение через API окна."""
from __future__ import annotations

import io

import pytest
from fastapi.testclient import TestClient

from altron import dashboard, monitor, vision
from altron.brain import Brain
from altron.events import EventBus
from altron.server import create_app
from altron.storage import Store
from tests.conftest import FakeClaude, message_stream


@pytest.fixture
def client(cfg, store):
    fake = FakeClaude([message_stream([{"type": "text", "text": "Готово."}], "end_turn")])
    bus = EventBus()
    brain = Brain(cfg, store, bus, client=fake.client)
    return TestClient(create_app(cfg, store, brain, bus), base_url="http://127.0.0.1:7777")


def test_layout_validation_and_defaults():
    lay = dashboard.clean_layout({"mode": "compact", "theme": "altron", "widgets": [
        {"id": "tasks", "size": "l"}, {"id": "tasks", "size": "s"}, {"id": "nope"}, {"id": "cpu", "size": "xxl", "hidden": 0}]})
    ids = [w["id"] for w in lay["widgets"]]
    assert lay["mode"] == "compact" and lay["theme"] == "altron"
    assert ids[:2] == ["tasks", "cpu"] and len(ids) == len(dashboard.WIDGETS) and len(set(ids)) == len(ids)
    assert lay["widgets"][0]["size"] == "l" and lay["widgets"][1]["size"] == "s"     # неверный размер → свой
    assert dashboard.clean_layout("мусор") == dashboard.default_layout()
    assert dashboard.clean_layout({"mode": "огромный"})["mode"] == "extended"


def test_widget_state_survives_restart(cfg, client):
    lay = client.get("/api/dashboard").json()["layout"]
    lay["mode"] = "compact"
    lay["widgets"] = list(reversed(lay["widgets"]))
    lay["widgets"][0]["hidden"] = True
    lay["widgets"][1]["size"] = "l"
    saved = client.post("/api/dashboard/layout", json=lay).json()["layout"]
    # «перезапуск»: новая база на том же файле, новое приложение
    s2 = Store(cfg.db_path)
    try:
        again = dashboard.load_layout(s2)
    finally:
        s2.close()
    assert again == saved and again["mode"] == "compact" and again["widgets"][0]["hidden"] is True
    assert again["widgets"][1]["size"] == "l"
    assert client.post("/api/dashboard/layout", json={"widgets": "нет"}).status_code == 400
    assert client.post("/api/dashboard/reset").json()["layout"] == dashboard.default_layout()


def test_widget_data_is_real(cfg, store, client, monkeypatch):
    monkeypatch.setattr(monitor, "snapshot", lambda **kw: {
        "cpu": {"percent": 12.5, "cores": 6, "threads": 12},
        "ram": {"total": 16 * 2**30, "available": 8 * 2**30, "used": 8 * 2**30, "percent": 50.0},
        "gpus": [{"name": "RTX 4060", "total": 8 * 2**30, "used": 2 * 2**30, "free": 6 * 2**30, "util": 30}],
        "ollama": []})
    store.add_task("Купить молоко", due="2026-12-20")
    import datetime as dt
    store.add_reminder("Позвонить маме", dt.datetime.now() + dt.timedelta(hours=1))
    (cfg.workspace / "заметка.md").write_text("# Привет", encoding="utf-8")
    store.create_chat("c1", "Разговор о погоде")
    data = client.get("/api/dashboard/data").json()
    d = data["data"]
    assert d["tasks"]["items"][0]["text"] == "Купить молоко"
    assert d["reminders"]["items"][0]["text"] == "Позвонить маме"
    assert d["documents"]["items"][0]["path"] == "заметка.md"
    assert d["chats"]["items"][0]["title"] == "Разговор о погоде"
    assert d["cpu"]["cpu"]["percent"] == 12.5 and d["vram"]["vram"]["percent"] == 25.0
    assert d["pc"]["ram"]["percent"] == 50.0
    assert d["model"]["brain"] == "claude" and d["model"]["ready"]
    assert d["weather"]["need_city"]                                  # города нет — честно говорим
    assert data["header"]["greeting"] in ("Доброе утро", "Добрый день", "Добрый вечер", "Доброй ночи")
    only = client.get("/api/dashboard/data?ids=tasks,нет").json()["data"]
    assert list(only) == ["tasks"]


def test_weather_widget_uses_profile_city_and_caches(cfg, store, monkeypatch):
    calls = []

    def weather(city):
        calls.append(city)
        return {"place": city, "current": {"temp": -3}, "days": []}
    board = dashboard.Dashboard(cfg, store, Brain(cfg, store), weather=weather)
    store.update_profile(city="Казань")
    assert board.data(["weather"])["weather"]["current"]["temp"] == -3
    board.data(["weather"])
    assert calls == ["Казань"]                                         # 15 минут из кэша

    def broken(city):
        raise OSError("нет сети")
    board2 = dashboard.Dashboard(cfg, store, Brain(cfg, store), weather=broken)
    assert "нет сети" in board2.data(["weather"])["weather"]["error"]


def test_tasks_api(client):
    tid = client.post("/api/tasks", json={"text": "Сделать отчёт", "due": "2026-12-31", "priority": 2}).json()["id"]
    assert client.get("/api/tasks").json()[0]["text"] == "Сделать отчёт"
    assert client.patch(f"/api/tasks/{tid}", json={"done": True}).json()["ok"]
    assert client.get("/api/tasks").json() == []
    assert client.get("/api/tasks?done=true").json()[0]["done"] == 1
    assert client.post("/api/tasks", json={"text": " "}).status_code == 400
    assert client.post("/api/tasks", json={"text": "x", "due": "завтра"}).status_code == 400
    assert client.patch("/api/tasks/999", json={"done": True}).status_code == 404
    assert client.delete(f"/api/tasks/{tid}").json()["ok"]


def test_documents_api(cfg, client):
    pytest.importorskip("docx")
    r = client.post("/api/documents/create", json={"path": "Итоги", "content": "# Итоги\nВсё сделано.", "format": "docx"})
    assert r.status_code == 200 and r.json()["doc"]["path"] == "Итоги.docx"
    lst = client.get("/api/documents").json()
    assert lst["items"][0]["format"] == "Word" and lst["external"] == "ask" and lst["active"]["external"] is True
    prev = client.get("/api/documents/preview", params={"path": "Итоги.docx"}).json()
    assert "Всё сделано" in prev["parts"][0]["text"]
    assert client.get("/api/documents/search", params={"q": "сделано"}).json()["items"][0]["path"] == "Итоги.docx"
    up = client.post("/api/documents/upload?name=" + "заметки.txt", content="привет мир".encode())
    assert up.json()["doc"]["path"] == "заметки.txt"
    assert client.post("/api/documents/upload?name=вирус.exe", content=b"MZ").status_code == 400
    exp = client.post("/api/documents/export", json={"path": "Итоги", "content": "Второй", "format": "docx"}).json()
    assert exp["doc"]["path"] == "Итоги (2).docx"                         # имя не перезаписывается
    assert client.get("/api/documents/file", params={"path": "заметки.txt"}).content == "привет мир".encode()
    assert client.get("/api/documents/preview", params={"path": "../x"}).status_code == 400
    assert client.delete("/api/documents", params={"path": "заметки.txt"}).json()["ok"]
    hist = [h["action"] for h in client.get("/api/documents/history").json()]
    assert {"create", "upload", "delete", "open", "search"} <= set(hist)
    assert client.post("/api/documents/settings", json={"external": "never"}).json()["external"] == "never"
    assert client.post("/api/documents/settings", json={"external": "x"}).status_code == 400


def test_memory_api(client, store):
    r = client.post("/api/memory", json={"text": "Хозяин живёт в Москве", "category": "personal"}).json()
    assert r["new"] and r["fact"]["category"] == "personal"
    bad = client.post("/api/memory", json={"text": "пароль от банка 1234"})
    assert bad.status_code == 400 and "не сохраняю" in bad.json()["detail"]
    fid = r["id"]
    upd = client.patch(f"/api/memory/{fid}", json={"topic": "Дом / Город", "priority": 2, "expires": "2030-01-01"}).json()
    assert upd["topic"] == "Дом/Город" and upd["priority"] == 2
    assert client.patch(f"/api/memory/{fid}", json={"text": "ключ sk-ant-abcdefghijklmnopqrst"}).status_code == 400
    assert client.get("/api/memory?q=город где живу").json()[0]["id"] == fid
    assert client.get("/api/memory/graph").json()["nodes"][0]["id"] == "root"
    assert client.get(f"/api/memory/{fid}/related").json()["fact"]["id"] == fid
    st = client.get("/api/memory/stats").json()
    assert st["total"] == 1 and st["by_category"]["personal"] == 1
    exp = client.get("/api/memory/export")
    assert exp.headers["content-disposition"].startswith("attachment") and "Москве" in exp.text
    store.delete_fact(fid)
    assert client.post("/api/memory/import", json={"data": exp.json(), "mode": "merge"}).json()["added"] == 1
    assert client.post("/api/memory/settings", json={"auto": False}).json()["auto"] is False
    client.post("/api/memory/backup")
    name = client.get("/api/memory/backups").json()[0]["name"]
    assert client.post("/api/memory/restore", json={"name": name}).status_code == 200
    assert client.post("/api/memory/restore", json={"name": "../../etc"}).status_code == 400


def test_vision_api(client, store):
    Image = pytest.importorskip("PIL.Image")
    buf = io.BytesIO()
    Image.new("RGB", (640, 480), (0, 0, 0)).save(buf, "PNG")
    shot = client.post("/api/vision/upload?source=upload", content=buf.getvalue()).json()
    assert shot["width"] == 640
    img = client.get(f"/api/vision/shot/{shot['id']}")
    assert img.headers["content-type"] == "image/jpeg"
    info = client.get("/api/vision").json()
    assert info["target"]["brain"] == "claude" and info["target"]["external"] is True
    assert "ocr" in info["modes"]
    assert client.post("/api/vision/upload", content=b"xx").status_code == 400
    assert client.post("/api/vision/settings", json={"quality": 70}).json()["settings"]["quality"] == 70
    saved = client.post("/api/vision/save", json={"shot_id": shot["id"], "name": "проба"}).json()
    assert saved["path"] == "Снимки/проба.png"
    assert client.delete(f"/api/vision/shot/{shot['id']}").json()["ok"]
    assert client.get(f"/api/vision/shot/{shot['id']}").status_code == 400
    vision.SHOTS.clear()


def test_vision_capture_uses_screen_grab(client, monkeypatch):
    Image = pytest.importorskip("PIL.Image")
    buf = io.BytesIO()
    Image.new("RGB", (1920, 1080), (9, 9, 9)).save(buf, "PNG")
    calls = []
    monkeypatch.setattr(vision, "grab_screen", lambda hide_window=True: calls.append(hide_window) or buf.getvalue())
    out = client.post("/api/vision/capture").json()
    assert out["width"] == 1920 and calls == [True]
    vision.SHOTS.clear()


def test_confirm_answer_carries_choice(client):
    assert client.post("/api/confirm", json={"id": "nope", "ok": True, "extra": {"shot_id": "x"}}).status_code == 404
