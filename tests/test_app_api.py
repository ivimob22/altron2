"""API для окна настроек своей модели и для своего окна Джарвиса. Сети нет: Ollama подменена."""
from __future__ import annotations

import json
import threading
import urllib.error

import pytest
from fastapi.testclient import TestClient

from altron import hardware, providers
from altron.brain import Brain
from altron.events import EventBus
from altron.scheduler import Services
from altron.server import create_app

from .conftest import FakeHttp, FakeStream

GiB = 2**30
RTX4060 = [hardware.Gpu("NVIDIA GeForce RTX 4060", 8 * GiB, int(4.0 * GiB), int(4.0 * GiB))]  # 4B уже загружена
RAM16 = hardware.Memory(16 * GiB, 11 * GiB)

TAGS = {"models": [{"name": "qwen3.5:4b-q4_K_M", "size": int(3.1 * GiB),
                    "details": {"parameter_size": "4.7B", "quantization_level": "Q4_K_M"}}]}
PS = {"models": [{"name": "qwen3.5:4b-q4_K_M", "size": int(3.6 * GiB), "size_vram": int(3.6 * GiB)}]}


@pytest.fixture
def make_client(cfg, store, monkeypatch):
    monkeypatch.setattr(hardware, "gpus", lambda *a, **k: RTX4060)
    monkeypatch.setattr(hardware, "memory", lambda: RAM16)

    def make(routes=None, stream=None, model="qwen3.5:4b-q4_K_M"):
        http = FakeHttp([], routes={"/api/version": {"version": "0.30.2"}, "/api/tags": TAGS, "/api/ps": PS,
                                    "/api/show": {"capabilities": ["completion", "tools", "thinking"]},
                                    "/api/generate": {"done": True}, **(routes or {})})
        bus = EventBus()
        brain = Brain(cfg, store, bus, http=http, stream=stream or FakeStream([]))
        if model:
            brain.set_ollama("http://127.0.0.1:11434", model)
        app = create_app(cfg, store, brain, bus)
        return TestClient(app, base_url="http://127.0.0.1:7777"), brain, http, app
    return make


def sse_events(text: str) -> list[dict]:
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ")]


def test_status_reports_model_state_and_mode(make_client):
    client, brain, _, _ = make_client()
    st = client.get("/api/status").json()
    assert st["ollama"] == {"state": "idle", "message": ""}
    assert st["app"] == {"window": False, "can_quit": False, "tray": False, "widget": False}
    ollama = next(p for p in st["providers"] if p["id"] == "ollama")
    assert ollama["mode"] == "fast" and ollama["first"] is True
    assert ollama["settings"]["num_ctx"] == 8192 and ollama["settings"]["keep_alive"] == "10m"
    assert ollama["recommended"] == providers.OLLAMA_RECOMMENDED


def test_settings_saved_from_window(make_client, store):
    client, brain, _, _ = make_client()
    r = client.post("/api/ollama/settings", json={"mode": "smart", "num_ctx": "6144", "temperature": "0,5",
                                                  "keep_alive": "-1", "top_p": ""})
    assert r.status_code == 200
    s = r.json()["settings"]
    assert (s["mode"], s["num_ctx"], s["temperature"], s["keep_alive"], s["top_p"]) == ("smart", 6144, 0.5, -1, None)
    assert brain.ollama_settings().mode == "smart"
    bad = client.post("/api/ollama/settings", json={"num_ctx": "много", "mode": "fast"})
    assert bad.status_code == 400 and "num_ctx" in bad.json()["detail"]
    assert brain.ollama_settings().mode == "smart"  # при ошибке не сохраняется ничего


def test_state_on_rtx_4060(make_client):
    client, _, _, _ = make_client()
    st = client.post("/api/ollama/state", json={}).json()
    assert st["ok"] is True and st["version"] == "0.30.2" and st["version_ok"] is True
    assert st["loaded"][0]["gpu_percent"] == 100
    rec = {r["model"]: r for r in st["recommended"]}
    main, smart = rec[providers.OLLAMA_RECOMMENDED], rec[providers.OLLAMA_SMART_RECOMMENDED]
    assert main["installed"] is True and main["fit"]["verdict"] == "gpu"
    assert smart["installed"] is False and smart["fit"]["verdict"] == "partial"   # 9B целиком в 8 ГБ не обещаем
    assert smart["size"] == providers.RECOMMENDED_SIZES[providers.OLLAMA_SMART_RECOMMENDED]
    assert st["hardware"]["gpus"][0]["name"].startswith("NVIDIA")


def test_state_when_ollama_is_off_or_old(make_client):
    client, _, _, _ = make_client(routes={"/api/version": urllib.error.URLError("refused")})
    st = client.post("/api/ollama/state", json={}).json()
    assert st["ok"] is False and "Ollama" in st["error"]
    client, _, _, _ = make_client(routes={"/api/version": {"version": "0.12.3"}})
    st = client.post("/api/ollama/state", json={}).json()
    assert st["ok"] is True and st["version_ok"] is False


def test_pull_only_on_request_with_progress(make_client):
    total = int(3.1 * GiB)
    stream = FakeStream([[{"status": "pulling manifest"},
                          {"status": "pulling 8eeb", "total": total, "completed": total // 2},
                          {"status": "pulling 8eeb", "total": total, "completed": total},
                          {"status": "success"}]])
    client, _, _, _ = make_client(stream=stream)
    r = client.post("/api/ollama/pull", json={"model": "qwen3.5:9b-q4_K_M"})
    evs = sse_events(r.text)
    assert [e["type"] for e in evs] == ["progress", "progress", "progress", "progress", "done"]
    assert evs[1]["completed"] == total // 2 and evs[-1]["model"] == "qwen3.5:9b-q4_K_M"
    assert stream.calls[0]["body"] == {"model": "qwen3.5:9b-q4_K_M", "stream": True}


def test_pull_reports_errors(make_client):
    client, _, _, _ = make_client(stream=FakeStream([[{"error": "pull model manifest: file does not exist"}]]))
    evs = sse_events(client.post("/api/ollama/pull", json={"model": "qwen9:huge"}).text)
    assert evs[-1]["type"] == "error" and "ollama.com/search" in evs[-1]["message"]
    evs = sse_events(client.post("/api/ollama/pull", json={"model": "rm -rf /"}).text)
    assert evs[-1]["type"] == "error" and "название модели" in evs[-1]["message"]


def test_load_and_unload(make_client):
    client, brain, http, _ = make_client()
    assert client.post("/api/ollama/load").json() == {"ok": True}
    for t in threading.enumerate():
        if t.name == "altron-ollama-load":
            t.join(5)
    assert brain.ollama_state["state"] == "ready"
    loads = [c for c in http.calls if c["url"].endswith("/api/generate")]
    assert loads and loads[0]["body"]["keep_alive"] == "10m"
    assert client.post("/api/ollama/unload").json() == {"ok": True}
    unloads = [c for c in http.calls if c["url"].endswith("/api/generate") and c["body"]["keep_alive"] == 0]
    assert unloads and unloads[0]["body"]["model"] == "qwen3.5:4b-q4_K_M"
    assert brain.ollama_state["state"] == "idle"


def test_load_needs_a_model(make_client):
    client, _, _, _ = make_client(model="")
    assert client.post("/api/ollama/load").status_code == 400


def test_window_show_and_quit(make_client):
    client, _, _, app = make_client()
    assert client.post("/api/app/show").json() == {"ok": False}
    assert client.post("/api/app/quit").status_code == 409
    shown, quit_ = threading.Event(), threading.Event()
    app.state.on_show, app.state.on_quit = shown.set, quit_.set
    assert client.get("/api/status").json()["app"] == {"window": True, "can_quit": True, "tray": False, "widget": False}
    assert client.post("/api/app/show").json() == {"ok": True} and shown.is_set()
    assert client.post("/api/app/quit").json()["ok"] is True
    assert quit_.wait(3)


def test_event_stream_ends_when_altron_stops(make_client):
    client, brain, _, _ = make_client()
    brain.bus.close()
    r = client.get("/api/events")  # не висит: Джарвис выключается — поток заканчивается
    assert r.status_code == 200 and r.text.startswith("retry:")


def test_services_start_once_and_stop_cleanly(cfg, store, make_client):
    _, brain, http, _ = make_client()
    services = Services(cfg, store, brain, brain.bus)
    services.start()
    services.start()  # второй раз ничего не запускает
    for t in threading.enumerate():
        if t.name.startswith("altron-ollama"):
            t.join(5)
    assert brain.ollama_state["state"] == "ready"
    services.stop()
    assert brain.bus.closed
    assert any(c["body"] and c["body"].get("keep_alive") == 0 for c in http.calls)  # модель выгружена
    services.stop()  # повторная остановка безопасна


def test_monitor_shows_pc_model_and_speed(make_client):
    from altron import monitor
    client, _, _, _ = make_client()
    monitor.METRICS.add_generation(monitor.Generation("qwen3.5:4b-q4_K_M", 0, load_ms=0, ttft_ms=420,
                                                      prompt_tokens=1800, tokens=200, tokens_per_s=48.5))
    monitor.METRICS.add_tool("system_info", 35.0, True)
    m = client.get("/api/monitor").json()
    assert m["gpus"][0]["name"] == "NVIDIA GeForce RTX 4060" and m["ram"]["total"] > 0
    assert m["ollama"][0]["gpu_percent"] == 100 and m["model"] == "qwen3.5:4b-q4_K_M"
    assert m["metrics"]["last"]["tokens_per_s"] == 48.5 and m["metrics"]["tools"][0]["name"] == "system_info"
    assert m["warnings"] == []


def test_monitor_without_ollama_still_works(make_client):
    client, _, _, _ = make_client(routes={"/api/ps": urllib.error.URLError("refused"),
                                          "/api/tags": urllib.error.URLError("refused")})
    m = client.get("/api/monitor").json()
    assert m["ollama"] == [] and m["gpus"]


def test_advice_only_suggests(make_client, store):
    client, brain, _, _ = make_client()
    brain.set_ollama_params(num_ctx=4096)
    a = client.get("/api/monitor/advice").json()
    assert a["recommended"]["model"] == providers.OLLAMA_RECOMMENDED and a["recommended"]["num_ctx"] == 8192
    assert a["differs"]["num_ctx"] == 8192
    assert brain.ollama_settings().num_ctx == 4096       # совет ничего не меняет сам


def test_memory_edit_search_and_backup(make_client, store, cfg):
    client, _, _, _ = make_client()
    fid = client.post("/api/memory", json={"text": "Дочь зовут Айгерим", "important": True}).json()["id"]
    assert client.patch(f"/api/memory/{fid}", json={"text": "Дочь хозяина зовут Айгерим"}).json()["important"] == 1
    assert client.patch(f"/api/memory/{fid}", json={"text": " "}).status_code == 400
    assert client.patch("/api/memory/999", json={"important": True}).status_code == 404
    cid = store.create_chat(title="Семья")
    store.save_chat(cid, display=[{"role": "user", "text": "Что подарить Айгерим?"}])
    found = client.get("/api/search", params={"q": "Айгерим"}).json()
    assert found["facts"][0]["id"] == fid and found["chats"][0]["id"] == cid
    path = client.post("/api/memory/backup").json()["path"]
    assert path.endswith(".db") and "backups" in path
