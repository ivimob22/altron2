from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from altron.brain import Brain
from altron.events import EventBus
from altron.server import WEB, create_app

from .conftest import FakeClaude, message_stream


@pytest.fixture
def app_client(cfg, store):
    fake = FakeClaude([message_stream([{"type": "text", "text": "Готово."}], "end_turn")])
    bus = EventBus()
    brain = Brain(cfg, store, bus, client=fake.client)
    return TestClient(create_app(cfg, store, brain, bus), base_url="http://127.0.0.1:7777"), fake


def test_index_and_status(app_client):
    client, _ = app_client
    r = client.get("/")
    assert r.status_code == 200 and "Джарвис" in r.text
    st = client.get("/api/status").json()
    assert st["model"] == "claude-opus-5-5" and st["credentials"] is True
    assert client.get("/static/app.js").status_code == 200


def test_plasma_lab_page(app_client):
    client, _ = app_client
    r = client.get("/lab")
    assert r.status_code == 200 and "Plasma Core Lab" in r.text
    for name in ("plasma-core.js", "plasma-lab.js", "plasma-lab.css"):
        assert client.get(f"/static/{name}").status_code == 200
    for param in ("density", "speed", "glow", "turbulence", "particles", "size"):
        assert f'data-param="{param}"' in r.text
    for state in ("idle", "listening", "thinking", "speaking", "error"):
        assert f'data-state="{state}"' in r.text


def test_plasma_core_is_procedural():
    """Ядро рисуется кодом: ни картинок, ни GIF, ни видео."""
    for name in ("plasma-core.js", "plasma-lab.js", "plasma-lab.css", "plasma-lab.html"):
        text = (WEB / name).read_text(encoding="utf-8")
        assert not re.search(r"\.(png|jpe?g|gif|webp|mp4|webm)\b|<video|<img", text, re.I), name


def test_plasma_core_knows_every_window_state():
    core = (WEB / "plasma-core.js").read_text(encoding="utf-8")
    for state in ("idle", "listening", "processing", "thinking", "executing", "speaking", "error"):
        assert re.search(rf"^\s+{state}:\s+look\(", core, re.M), state
    assert "window.AltronCore = api" in core            # окно Джарвиса зовёт ядро прежним именем


def test_window_uses_plasma_core(app_client):
    """Окно Джарвиса рисует плазменное ядро и ведёт в лабораторию; старого ядра нет."""
    client, _ = app_client
    page = client.get("/").text
    assert '<script src="/static/plasma-core.js">' in page
    assert 'src="/static/core.js"' not in page and not (WEB / "core.js").exists()
    assert page.index("plasma-core.js") < page.index("app.js")   # app.js берёт window.AltronCore при загрузке
    assert 'id="openLab" href="/lab"' in page
    assert page.count('class="orb') >= 3


def test_chat_stream(app_client, store):
    client, fake = app_client
    r = client.post("/api/chat", json={"text": "Сделай что-нибудь", "voice": True})
    assert r.status_code == 200
    evs = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
    assert evs[0]["type"] == "chat" and evs[-1] == {"type": "done", "text": "Готово.", "brain": "claude",
                                                        "model": "claude-opus-5-5"}
    chats = client.get("/api/chats").json()
    assert chats[0]["id"] == evs[0]["id"]
    msgs = client.get(f"/api/chats/{evs[0]['id']}").json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"] and msgs[0]["channel"] == "voice"


def test_foreign_host_and_origin_are_blocked(app_client):
    client, _ = app_client
    assert client.get("/api/status", headers={"host": "evil.example:7777"}).status_code == 403
    r = client.post("/api/chat", json={"text": "x"}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/api/profile", json={"name": "Алмас"}, headers={"origin": "http://127.0.0.1:7777"})
    assert r.status_code == 200 and r.json()["name"] == "Алмас"


def test_token_required_when_set(cfg, store):
    cfg.data["server"]["token"] = "s3cret"
    bus = EventBus()
    client = TestClient(create_app(cfg, store, Brain(cfg, store, bus, client=object()), bus),
                        base_url="http://127.0.0.1:7777")
    assert client.get("/api/status").status_code == 401
    assert client.get("/?token=s3cret").status_code == 200
    assert client.get("/api/status").status_code == 200          # дальше — по cookie
    assert client.get("/api/status", headers={"x-altron-token": "s3cret"}).status_code == 200


def test_memory_and_reminders_api(app_client, store):
    client, _ = app_client
    fid, _ = store.add_fact("Хозяин любит чай")
    assert client.get("/api/memory").json()[0]["text"] == "Хозяин любит чай"
    assert client.delete(f"/api/memory/{fid}").json() == {"ok": True}
    assert client.get("/api/reminders").json() == []


def test_key_can_be_saved_from_window(app_client, cfg):
    client, _ = app_client
    assert client.post("/api/key", json={"key": "hello"}).status_code == 400
    key = "sk-ant-api03-" + "x" * 40
    assert client.post("/api/key", json={"key": f"  {key}\n"}).json()["ok"] is True
    assert (cfg.config_dir / "anthropic.key").read_text() == key
    assert key not in client.get("/api/status").text


def test_several_keys_and_brain_choice(app_client, cfg):
    client, _ = app_client
    gemini_key = "AIzaSy" + "g" * 33
    xai_key = "xai-" + "k" * 40
    assert client.post("/api/key", json={"provider": "grok", "key": "sk-wrong-" + "x" * 30}).status_code == 400
    assert client.post("/api/key", json={"provider": "gemini", "key": gemini_key}).status_code == 200
    assert client.post("/api/key", json={"provider": "grok", "key": xai_key}).status_code == 200
    st = client.get("/api/status")
    assert gemini_key not in st.text and xai_key not in st.text      # ключи обратно не отдаются
    info = {p["id"]: p for p in st.json()["providers"]}
    assert info["gemini"]["saved_key"] and info["grok"]["saved_key"] and info["gemini"]["model"]
    assert st.json()["brain"] == "auto"

    r = client.post("/api/settings", json={"brain": "grok"}).json()
    assert r["ok"] and r["brain"] == "grok" and r["speed"] == "normal"
    assert client.get("/api/status").json()["brain"] == "grok"
    assert client.post("/api/settings", json={"brain": "skynet"}).status_code == 400

    assert client.delete("/api/key/gemini").json()["ok"] is True
    assert not (cfg.config_dir / "gemini.key").exists()
    assert client.delete("/api/key/skynet").status_code == 404


def test_stop_and_tools_endpoints(app_client):
    client, _ = app_client
    assert client.post("/api/chat/stop", json={"chat_id": "abc"}).json() == {"ok": False}  # никто не отвечает
    assert client.post("/api/chat/stop", json={}).status_code == 422
    info = client.get("/api/tools").json()
    from altron.tools import TOOLS
    assert {t["name"] for t in info["tools"]} == {t.name for t in TOOLS}
    assert all(t["group"] != "Другое" for t in info["tools"])     # у каждого инструмента есть раздел
    search = next(t for t in info["tools"] if t["name"] == "internet_search")
    assert not search["enabled"] and "ключ" in search["off_reason"]
    assert info["stats"] == [] and info["recent"] == []


def test_speed_choice(app_client, store):
    client, _ = app_client
    assert client.get("/api/status").json()["speed"] == "normal"
    r = client.post("/api/settings", json={"speed": "fast"})
    assert r.status_code == 200 and r.json()["speed"] == "fast"
    claude = next(p for p in r.json()["providers"] if p["id"] == "claude")
    assert claude["model"] == "claude-haiku-5-5"
    assert store.get_setting("speed") == "fast"
    assert client.post("/api/settings", json={"speed": "turbo"}).status_code == 400
    # «Авто»: в карточке — основная модель, какая ответит на самом деле, решает просьба.
    r = client.post("/api/settings", json={"speed": "auto"}).json()
    assert r["speed"] == "auto" and next(p for p in r["providers"] if p["id"] == "claude")["model"] == "claude-opus-5-5"
    client.post("/api/settings", json={"speed": "fast"})
    # Смена скорости не трогает выбор мозга.
    assert client.post("/api/settings", json={"brain": "auto"}).json()["speed"] == "fast"


def test_other_sites_cannot_frame_the_window(app_client):
    """Чужая страница не может вложить Джарвиса в себя и подставить щелчок по «Разрешить»."""
    client, _ = app_client
    for path in ("/", "/lab", "/api/status"):
        h = client.get(path).headers
        assert h["x-frame-options"] == "DENY" and "frame-ancestors 'none'" in h["content-security-policy"]
        assert h["x-content-type-options"] == "nosniff"


def test_failed_brain_is_shown_and_new_key_wakes_it(cfg, store):
    fake = FakeClaude([(401, {"type": "error", "error": {"type": "authentication_error", "message": "bad"}})])
    bus = EventBus()
    brain = Brain(cfg, store, bus, client=fake.client)
    client = TestClient(create_app(cfg, store, brain, bus), base_url="http://127.0.0.1:7777")

    def claude():
        return next(p for p in client.get("/api/status").json()["providers"] if p["id"] == "claude")
    assert claude()["resting"] == ""
    client.post("/api/chat", json={"text": "Привет"})
    assert "Ключ Anthropic" in claude()["resting"]
    client.post("/api/key", json={"provider": "claude", "key": "sk-ant-api03-" + "z" * 40})
    assert claude()["resting"] == ""
