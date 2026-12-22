"""Зрение: снимок только по разрешению, просмотр и область, анализ разными моделями, отказ модели без зрения."""
from __future__ import annotations

import io
import threading

import pytest

from altron import vision
from altron.brain import Brain
from altron.events import EventBus
from altron.tools import ToolContext, run_tool
from tests.conftest import FakeClaude, FakeHttp

Image = pytest.importorskip("PIL.Image")


def png(w=800, h=600, color=(200, 30, 30)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture(autouse=True)
def clean_shots():
    vision.SHOTS.clear()
    yield
    vision.SHOTS.clear()


def test_prepare_crops_resizes_and_compresses():
    jpg, w, h = vision.prepare(png(4000, 2000), crop=[100, 100, 2000, 1000], max_side=1000, quality=70)
    assert (w, h) == (1000, 500) and jpg[:3] == b"\xff\xd8\xff"
    with pytest.raises(vision.VisionError, match="маленькая"):
        vision.prepare(png(), crop=[0, 0, 2, 2])
    with pytest.raises(vision.VisionError, match="не картинка"):
        vision.SHOTS.add(b"not an image", "upload")


def test_shots_live_in_memory_only(cfg):
    shot = vision.SHOTS.add(png(), "screen")
    assert vision.SHOTS.get(shot.id).width == 800
    assert not list(cfg.workspace.rglob("*.png"))              # на диск ничего не пишется
    path = vision.save_shot(cfg, shot, "ошибка")                 # только по кнопке «Сохранить»
    assert path == "Снимки/ошибка.png" and (cfg.workspace / path).exists()
    assert vision.SHOTS.drop(shot.id)
    with pytest.raises(vision.VisionError, match="устарел"):
        vision.SHOTS.get(shot.id)


def test_settings_validation(store):
    s = vision.save_settings(store, {"max_side": 1024, "quality": 60, "brain": "gemini"})
    assert s["max_side"] == 1024 and s["brain"] == "gemini"
    with pytest.raises(vision.VisionError):
        vision.save_settings(store, {"brain": "чужой"})
    with pytest.raises(vision.VisionError):
        vision.save_settings(store, {"unknown": 1})


def claude_brain(cfg, store, answer="На экране ошибка 0x80070005: нет доступа."):
    fake = FakeClaude([(200, {"id": "m1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
                              "content": [{"type": "text", "text": answer}], "stop_reason": "end_turn",
                              "usage": {"input_tokens": 1, "output_tokens": 1}})])
    return Brain(cfg, store, EventBus(), client=fake.client), fake


def test_claude_sees_the_image(cfg, store):
    brain, fake = claude_brain(cfg, store)
    jpg, _, _ = vision.prepare(png())
    text, provider, model = vision.analyze(brain, jpg, "что за ошибка?", "error", "claude", "claude-opus-5-5")
    assert provider == "claude" and "0x80070005" in text
    content = fake.requests[0]["messages"][0]["content"]
    assert content[0]["type"] == "image" and content[0]["source"]["media_type"] == "image/jpeg"
    assert "Решение:" in content[1]["text"] and "что за ошибка?" in content[1]["text"]


def test_gemini_and_grok_get_the_image(cfg, store, monkeypatch):
    monkeypatch.setattr(cfg, "provider_key", lambda p: "k")
    http = FakeHttp([{"candidates": [{"content": {"parts": [{"text": "График растёт"}]}}]},
                     {"choices": [{"message": {"content": "Кнопка «ОК» внизу"}}]}])
    brain = Brain(cfg, store, EventBus(), http=http)
    jpg, _, _ = vision.prepare(png())
    assert vision.analyze(brain, jpg, "", "chart", "gemini", "gemini-x")[0] == "График растёт"
    assert http.calls[0]["body"]["contents"][0]["parts"][0]["inline_data"]["mime_type"] == "image/jpeg"
    assert vision.analyze(brain, jpg, "", "ui", "grok", "grok-4")[0] == "Кнопка «ОК» внизу"
    assert http.calls[1]["body"]["messages"][0]["content"][0]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_ollama_model_without_vision_is_refused_with_suggestion(cfg, store):
    http = FakeHttp([], routes={"/api/show": {"capabilities": ["completion", "tools"]}})
    brain = Brain(cfg, store, EventBus(), http=http)
    brain.set_ollama("http://127.0.0.1:11434", "qwen3.5:4b-q4_K_M")
    with pytest.raises(vision.VisionError, match="не видит картинки") as e:
        vision.analyze(brain, vision.prepare(png())[0], "", "general", "ollama", "qwen3.5:4b-q4_K_M")
    assert "qwen2.5vl" in str(e.value)                     # подсказка: какая модель подойдёт
    http.routes["/api/show"] = {"capabilities": ["completion", "vision"]}
    http.routes["/api/chat"] = {"message": {"content": "<think>хм</think>Текст: Привет"}}
    assert vision.analyze(brain, vision.prepare(png())[0], "", "ocr", "ollama", "gemma3:4b")[0] == "Текст: Привет"
    assert http.calls[-1]["body"]["messages"][0]["images"]


def test_no_brain_at_all_says_what_to_do(cfg, store):
    brain = Brain(cfg, store, EventBus())
    with pytest.raises(vision.VisionError, match="видит картинки"):
        vision.pick(brain)


def answer_requests(bus: EventBus, reply):
    """Окно Джарвиса: отвечает на вопросы-карточки (подтверждения) функцией reply(событие) → (ok, extra)."""
    q = bus.subscribe()
    seen = []

    def loop():
        while True:
            ev = q.get(timeout=10)
            if ev is None:
                return
            if ev.get("type") == "confirm":
                seen.append(ev)
                ok, extra = reply(ev)
                brain_ref["brain"].confirmations.answer(ev["id"], ok, extra)
            if ev.get("type") == "stop":
                return
    brain_ref: dict = {}
    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return brain_ref, seen, lambda: bus.publish({"type": "stop"})


def test_look_at_screen_needs_permission_and_shows_the_shot(cfg, store):
    brain, fake = claude_brain(cfg, store)
    bus = brain.bus
    ref, seen, stop = answer_requests(bus, lambda ev: (True, {"shot_id": vision.SHOTS.add(png(1600, 900), "screen").id,
                                                              "crop": [0, 0, 800, 450]}))
    ref["brain"] = brain
    ctx = ToolContext(cfg=cfg, store=store, bus=bus, confirm=brain.confirmations.ask,
                      request=brain.confirmations.request, brain="claude", brain_obj=brain, chat_id="c1")
    out, err = run_tool(ctx, "look_at_screen", {"question": "что за ошибка", "mode": "error"})
    stop()
    assert not err, out
    assert "0x80070005" in out and "800×450" in out              # отправлена выделенная область
    assert seen[0]["kind"] == "screenshot" and "Anthropic" in seen[0]["payload"]["where"]
    assert not vision.SHOTS._items                              # снимок не остаётся в памяти
    hist = vision.history(store)
    assert hist[0]["mode"] == "error" and hist[0]["chat_id"] == "c1" and hist[0]["width"] == 800


def test_look_at_screen_refused_or_from_telegram(cfg, store):
    brain, fake = claude_brain(cfg, store)
    ref, seen, stop = answer_requests(brain.bus, lambda ev: (False, {}))
    ref["brain"] = brain
    ctx = ToolContext(cfg=cfg, store=store, bus=brain.bus, confirm=brain.confirmations.ask,
                      request=brain.confirmations.request, brain="claude", brain_obj=brain)
    out, err = run_tool(ctx, "look_at_screen", {"question": "?"})
    stop()
    assert err and "не разрешил" in out and not fake.requests      # ничего никуда не ушло
    tg = ToolContext(cfg=cfg, store=store, source="telegram:1", brain="claude", brain_obj=brain)
    out, err = run_tool(tg, "look_at_screen", {})
    assert err and "Telegram" in out


def test_analyze_image_from_workspace_asks_before_sending(cfg, store):
    brain, fake = claude_brain(cfg, store, "Это кот.")
    (cfg.workspace / "кот.png").write_bytes(png())
    ref, seen, stop = answer_requests(brain.bus, lambda ev: (True, {}))
    ref["brain"] = brain
    ctx = ToolContext(cfg=cfg, store=store, bus=brain.bus, confirm=brain.confirmations.ask,
                      request=brain.confirmations.request, brain="claude", brain_obj=brain)
    out, err = run_tool(ctx, "analyze_image", {"path": "кот.png"})
    stop()
    assert not err and "Это кот." in out
    assert seen and seen[0]["kind"] == "docs" and seen[0]["payload"]["paths"] == ["кот.png"]
    out, err = run_tool(ctx, "analyze_image", {"path": "../x.png"})
    assert err


def test_thinking_model_is_asked_not_to_think_about_pictures(cfg, store):
    brain = Brain(cfg, store, EventBus(), http=None)
    http = FakeHttp([], routes={"/api/version": {"version": "0.30.0"},
                                "/api/show": {"capabilities": ["vision", "thinking", "completion"]},
                                "/api/chat": {"message": {"content": "Кот"}}})
    brain._http = http
    brain.set_ollama("http://127.0.0.1:11434", "qwen3.5:4b-q4_K_M")
    assert vision.analyze(brain, vision.prepare(png())[0], "", "general", "ollama", "qwen3.5:4b-q4_K_M")[0] == "Кот"
    assert [c["body"]["think"] for c in http.calls if c["url"].endswith("/api/chat")] == [False]
