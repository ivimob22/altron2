"""Сквозные сценарии Джарвиса 2.3 через настоящий мозг (Claude подменён записанными ответами), сервер и окно:

1. найти сведения в документе → пересказать → предложить сохранить факты → сохранить после подтверждения;
2. посмотреть на экран → разрешение → разбор ошибки → объяснение → предложение сохранить решение;
3. отчёт о состоянии ПК по мониторингу → документ в рабочей папке → виден на главной.
"""
from __future__ import annotations

import io
import queue
import threading

import pytest
from fastapi.testclient import TestClient

from altron import monitor, vision
from altron.brain import Brain
from altron.documents import DocLibrary
from altron.events import EventBus
from altron.server import create_app
from tests.conftest import FakeClaude, message_stream

pytest.importorskip("docx")


def tool(tid, name, args):
    return message_stream([{"type": "tool_use", "id": tid, "name": name, "input": args}], "tool_use", msg_id=tid)


def text(t, mid="m-end"):
    return message_stream([{"type": "text", "text": t}], "end_turn", msg_id=mid)


class Window:
    """Открытое окно Джарвиса: слушает события и отвечает на карточки так, как нажал бы хозяин."""

    def __init__(self, client: TestClient, bus: EventBus, answer):
        self.client, self.events, self.cards = client, [], []
        self.q = bus.subscribe()
        self.answer = answer
        self.t = threading.Thread(target=self.loop, daemon=True)
        self.t.start()

    def loop(self):
        while True:
            try:
                ev = self.q.get(timeout=20)
            except queue.Empty:
                return
            if ev is None or ev.get("type") == "_stop":
                return
            self.events.append(ev)
            if ev.get("type") == "confirm":
                self.cards.append(ev)
                ok, extra = self.answer(self, ev)
                r = self.client.post("/api/confirm", json={"id": ev["id"], "ok": ok, "extra": extra})
                assert r.status_code == 200

    def close(self, bus):
        bus.publish({"type": "_stop"})
        self.t.join(5)


def setup(cfg, store, responses):
    fake = FakeClaude(responses)
    bus = EventBus()
    brain = Brain(cfg, store, bus, client=fake.client)
    client = TestClient(create_app(cfg, store, brain, bus), base_url="http://127.0.0.1:7777")
    return brain, bus, client, fake


def tool_results(request):
    return [b for m in request["messages"] if m["role"] == "user" for b in m["content"]
            if isinstance(b, dict) and b.get("type") == "tool_result"]


def test_document_to_summary_to_memory_after_confirmation(cfg, store):
    DocLibrary(cfg, store).create("Отчёт ALTRON.docx", "# Отчёт\n\nРелиз ALTRON назначен на 20 июня. "
                                  "Бюджет проекта — 5000 долларов.\n\n## Риски\nМало тестировщиков.")
    brain, bus, client, fake = setup(cfg, store, [
        tool("t1", "documents", {"search": "релиз и бюджет", "paths": ["Отчёт ALTRON.docx"]}),
        tool("t2", "propose_memories", {"facts": ["Релиз ALTRON назначен на 20 июня",
                                                  "Бюджет проекта ALTRON — 5000 долларов"], "reason": "из отчёта"}),
        text("Релиз — 20 июня, бюджет — 5000 долларов. Отметьте, что сохранить в память."),
    ])
    win = Window(client, bus, lambda w, ev: (True, {}))
    events = list(brain.run(None, "Найди в отчёте сроки релиза и бюджет, перескажи и предложи запомнить", "web"))
    win.close(bus)
    # 1) документ ушёл в Claude только после разрешения в окне
    assert [c["kind"] for c in win.cards] == ["docs"] and "Отчёт ALTRON.docx" in win.cards[0]["text"]
    found = tool_results(fake.requests[1])[0]["content"]
    assert "20 июня" in str(found) and "Отчёт ALTRON.docx" in str(found)
    # 2) пересказ пришёл, а память пока пуста — сохраняет только хозяин
    assert events[-1]["type"] == "done" and "20 июня" in events[-1]["text"]
    proposal = next(e for e in win.events if e["type"] == "memory_proposal")
    assert len(proposal["facts"]) == 2 and not store.all_facts()
    # 3) хозяин отметил один факт и нажал «Сохранить»
    chosen = proposal["facts"][0]
    r = client.post("/api/memory", json={"text": chosen["text"], "category": chosen["category"],
                                         "topic": chosen["topic"], "source": proposal["source"]}).json()
    fact = r["fact"]
    assert fact["text"] == "Релиз ALTRON назначен на 20 июня" and fact["category"] == "projects"
    assert fact["topic"] == "ALTRON" and fact["source"]
    assert [h["action"] for h in DocLibrary(cfg, store).history()][0] == "search"


def test_allow_docs_from_documents_panel_needs_no_second_question(cfg, store):
    DocLibrary(cfg, store).create("план.md", "Купить сервер в январе.")
    brain, bus, client, fake = setup(cfg, store, [tool("t1", "read_document", {"path": "план.md"}),
                                                  text("План: сервер в январе.")])
    win = Window(client, bus, lambda w, ev: (False, {}))
    list(brain.run(None, "Перескажи план", "web", allow_docs=["план.md"]))
    win.close(bus)
    assert not win.cards and "сервер в январе" in str(tool_results(fake.requests[1])[0]["content"])


def png(w, h):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 30, 30)).save(buf, "PNG")
    return buf.getvalue()


def test_screen_error_explained_and_solution_offered_for_memory(cfg, store, monkeypatch):
    pytest.importorskip("PIL")
    monkeypatch.setattr(vision, "grab_screen", lambda hide_window=True: png(1920, 1080))
    analysis = {"id": "v1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
                "content": [{"type": "text", "text": "Ошибка: «Python не найден». Решение: установить Python и "
                                                     "отметить Add to PATH."}],
                "stop_reason": "end_turn", "usage": {"input_tokens": 1, "output_tokens": 1}}
    brain, bus, client, fake = setup(cfg, store, [
        tool("t1", "look_at_screen", {"question": "что за ошибка", "mode": "error"}),
        (200, analysis),
        tool("t2", "propose_memories", {"facts": ["Ошибку «Python не найден» решили установкой Python с Add to PATH"]}),
        text("Это значит, что Python не установлен. Установите его с галочкой Add to PATH. Сохранить решение?"),
    ])

    def owner(w, ev):
        assert ev["kind"] == "screenshot"
        shot = w.client.post("/api/vision/capture").json()          # хозяин нажал «Сделать снимок»
        assert w.client.get(f"/api/vision/shot/{shot['id']}").status_code == 200   # и увидел его
        return True, {"shot_id": shot["id"], "crop": [0, 0, 960, 540]}             # выделил область
    win = Window(client, bus, owner)
    events = list(brain.run(None, "Посмотри на экран, что за ошибка?", "web"))
    win.close(bus)
    assert win.cards and "Anthropic" in win.cards[0]["payload"]["where"]
    image_req = fake.requests[1]
    assert image_req["messages"][0]["content"][0]["type"] == "image"           # картинка ушла одним запросом
    assert "Python не найден" in str(tool_results(fake.requests[2])[0]["content"])
    # в историю разговора Claude попал текст, а не картинка
    assert "image" not in str(store.get_chat(events[0]["id"])["api_messages"])
    assert any(e["type"] == "memory_proposal" for e in win.events) and not store.all_facts()
    assert "Add to PATH" in events[-1]["text"]
    hist = vision.history(store)
    assert hist[0]["width"] == 960 and "Python" in hist[0]["answer"]
    assert not vision.SHOTS._items


def test_pc_report_saved_and_shown_on_dashboard(cfg, store, monkeypatch):
    pytest.importorskip("fpdf")
    monkeypatch.setattr(monitor, "snapshot", lambda **kw: {
        "cpu": {"percent": 7.0, "cores": 6, "threads": 12},
        "ram": {"total": 16 * 2**30, "available": 10 * 2**30, "used": 6 * 2**30, "percent": 37.5},
        "gpus": [], "ollama": []})
    report = "# Состояние ПК\n\n| Показатель | Значение |\n|---|---|\n| Процессор | 7% |\n| Память | 37,5% |\n"
    brain, bus, client, fake = setup(cfg, store, [
        tool("t1", "system_info", {}),
        tool("t2", "create_document", {"path": "Отчёты/Состояние ПК", "format": "pdf", "content": report,
                                       "title": "Отчёт о компьютере"}),
        text("Отчёт сохранён: Отчёты/Состояние ПК.pdf."),
    ])
    win = Window(client, bus, lambda w, ev: (True, {}))
    list(brain.run(None, "Сделай отчёт о состоянии ПК в PDF", "web"))
    win.close(bus)
    assert "Процессор" in str(tool_results(fake.requests[1])[0]["content"])     # данные мониторинга — настоящие
    pdf = cfg.workspace / "Отчёты" / "Состояние ПК.pdf"
    assert pdf.exists() and pdf.read_bytes()[:4] == b"%PDF"
    assert any(e["type"] == "documents_changed" for e in win.events)
    docs = client.get("/api/dashboard/data?ids=documents").json()["data"]["documents"]["items"]
    assert docs[0]["path"] == "Отчёты/Состояние ПК.pdf"
    assert "Процессор" in DocLibrary(cfg, store).read("Состояние ПК.pdf")
