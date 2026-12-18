"""Своя модель в Ollama: поток ответа, инструменты, модели без инструментов, сбои. Сети нет."""
from __future__ import annotations

import json
import urllib.error

import pytest
from fastapi.testclient import TestClient

from altron.brain import Brain
from altron.events import EventBus
from altron.providers import HttpError, ProviderError, ThinkFilter, ollama_base
from altron.server import create_app

from .conftest import FakeHttp, FakeStream

GEMINI_KEY = "AIzaSy" + "g" * 33


def texts(evs):
    return "".join(e["text"] for e in evs if e["type"] == "text")


def say(*pieces, done=True):
    out = [{"model": "altron", "message": {"role": "assistant", "content": p}, "done": False} for p in pieces]
    if done:
        out.append({"model": "altron", "message": {"role": "assistant", "content": ""}, "done": True})
    return out


def call(name, args):
    # Так присылает настоящая Ollama 0.40: id вызова, аргументы объектом (или строкой — тоже поймём).
    return [{"model": "altron", "message": {"role": "assistant", "content": "", "thinking": "думаю",
                                           "tool_calls": [{"id": "call_7brlkwot", "function": {
                                               "index": 0, "name": name, "arguments": args}}]},
             "done": False},
            {"model": "altron", "message": {"role": "assistant", "content": ""}, "done": True}]


@pytest.fixture
def ollama_brain(cfg, store):
    def make(responses, http=None):
        stream = FakeStream(responses)
        brain = Brain(cfg, store, EventBus(), http=http or FakeHttp([]), stream=stream)
        brain.set_ollama("localhost:11434", "altron")
        return brain, stream
    return make


def test_base_url_is_normalized():
    assert ollama_base("") == "http://127.0.0.1:11434"
    assert ollama_base("localhost:11434/") == "http://localhost:11434"
    assert ollama_base("http://192.168.1.5:11434/api") == "http://192.168.1.5:11434"
    assert ollama_base("https://ollama.com/v1/") == "https://ollama.com"
    with pytest.raises(ProviderError):
        ollama_base("ftp://example.com")


def test_think_blocks_are_hidden_even_when_split():
    f = ThinkFilter()
    out = "".join(f.feed(c) for c in ["<thi", "nk>считаю…", "</th", "ink>\n\nОтвет: ", "4 <", "b> и всё"]) + f.flush()
    assert out == "Ответ: 4 <b> и всё"
    f = ThinkFilter()
    assert f.feed("<think>без конца") + f.flush() == ""


def test_not_connected_until_model_chosen(cfg, store):
    brain = Brain(cfg, store, EventBus(), http=FakeHttp([]), stream=FakeStream([]))
    assert not brain.available("ollama")
    cfg.data["ollama_model"] = "qwen3"            # из config.yaml
    assert brain.available("ollama") and brain.ollama_model() == "qwen3"
    brain.set_ollama("", "")                       # отключили в окне — важнее config.yaml
    assert not brain.available("ollama")


def test_ollama_streams_answer_and_uses_tools(ollama_brain, store):
    brain, stream = ollama_brain([
        call("remember", {"fact": "Хозяин любит чай"}),
        say("<think>надо ответить коротко</think>", "Запомнил: ", "ты любишь чай."),
    ])
    evs = list(brain.run(None, "Запомни, что я люблю чай", "web"))
    assert [e["text"] for e in evs if e["type"] == "text"] == ["Запомнил: ", "ты любишь чай."]  # по кусочкам
    assert [e["label"] for e in evs if e["type"] == "tool"] == ["Запоминаю"]
    assert evs[-1] == {"type": "done", "text": "Запомнил: ты любишь чай.", "brain": "ollama"}
    assert store.list_facts()[0]["text"] == "Хозяин любит чай"

    first, second = stream.calls
    assert first["url"] == "http://localhost:11434/api/chat" and first["headers"] == {}
    body = first["body"]
    assert body["model"] == "altron" and body["stream"] is True and body["options"]["num_ctx"] == 8192
    assert body["messages"][0]["role"] == "system" and "поиска в интернете" in body["messages"][0]["content"]
    assert body["messages"][1]["content"].startswith("<context>")
    assert {t["function"]["name"] for t in body["tools"]} >= {"remember", "open_url", "add_reminder"}
    assistant, tool = second["body"]["messages"][-2:]
    assert assistant["tool_calls"][0]["function"]["name"] == "remember"
    assert tool["role"] == "tool" and tool["tool_name"] == "remember" and "Запомнил" in tool["content"]
    assert tool["tool_call_id"] == "call_7brlkwot"

    # разговор продолжается: модель видит прошлые сообщения, а Claude потом увидит ответ Ollama
    chat = store.get_chat(evs[0]["id"])
    assert chat["api_messages"][-1]["content"] == [{"type": "text", "text": "Запомнил: ты любишь чай."}]
    stream.responses.append(say("Чай."))
    list(brain.run(evs[0]["id"], "Что я люблю?", "web"))
    roles = [m["role"] for m in stream.calls[-1]["body"]["messages"]]
    assert roles == ["system", "user", "assistant", "user"]


def test_tool_arguments_as_text_are_understood(ollama_brain, store):
    brain, _ = ollama_brain([
        call("add_reminder", json.dumps({"text": "Позвонить маме", "in_minutes": 30})),
        say("Напомню через полчаса."),
    ])
    assert texts(brain.run(None, "Напомни через полчаса позвонить маме", "web")) == "Напомню через полчаса."
    assert store.list_reminders()[0]["text"] == "Позвонить маме"


def test_model_without_tools_still_answers(ollama_brain):
    brain, stream = ollama_brain([
        HttpError(400, '{"error":"registry.ollama.ai/library/gemma2:2b does not support tools"}'),
        say("Привет! Я на своей модели."),
    ])
    evs = list(brain.run(None, "Привет", "web"))
    assert texts(evs) == "Привет! Я на своей модели." and not [e for e in evs if e["type"] == "error"]
    assert [e["label"] for e in evs if e["type"] == "tool"] == ["«altron» не умеет инструменты — отвечаю без них"]
    assert "tools" in stream.calls[0]["body"] and "tools" not in stream.calls[1]["body"]
    assert "инструменты недоступны" in stream.calls[1]["body"]["messages"][0]["content"]


def test_missing_model_is_explained(ollama_brain):
    brain, _ = ollama_brain([HttpError(404, '{"error":"model \\"altron\\" not found, try pulling it first"}')])
    errors = [e["message"] for e in brain.run(None, "Привет", "web") if e["type"] == "error"]
    assert errors == ["Модели «altron» нет в Ollama. Скачай её командой: ollama pull altron"]


def test_ollama_not_running_hands_over_to_next_brain(ollama_brain, cfg, store):
    (cfg.config_dir / "gemini.key").write_text(GEMINI_KEY, encoding="utf-8")
    http = FakeHttp([{"candidates": [{"content": {"role": "model", "parts": [{"text": "Отвечает Gemini."}]}}]}])
    brain, _ = ollama_brain([urllib.error.URLError(ConnectionRefusedError(111, "refused"))], http=http)
    store.set_setting("brain", "ollama")
    assert brain.candidates() == (["ollama", "gemini"], "")
    evs = list(brain.run(None, "Привет", "web"))
    assert [e["label"] for e in evs if e["type"] == "tool"] == ["Ollama не ответил — спрашиваю Gemini"]
    assert texts(evs) == "Отвечает Gemini." and evs[-1]["brain"] == "gemini"

    # без запасного мозга — понятная подсказка, что делать
    (cfg.config_dir / "gemini.key").unlink()
    brain._stream = FakeStream([urllib.error.URLError(ConnectionRefusedError(111, "refused"))])
    errors = [e["message"] for e in brain.run(None, "Привет", "web") if e["type"] == "error"]
    assert "Ollama не отвечает по адресу http://localhost:11434" in errors[0] and "ollama serve" in errors[0]


def test_window_connects_ollama(cfg, store):
    http = FakeHttp([{"models": [{"name": "qwen3:8b"}, {"name": "altron:latest"}]}])
    bus = EventBus()
    brain = Brain(cfg, store, bus, client=object(), http=http, stream=FakeStream([]))
    client = TestClient(create_app(cfg, store, brain, bus), base_url="http://127.0.0.1:7777")

    def ollama():
        return next(p for p in client.get("/api/status").json()["providers"] if p["id"] == "ollama")

    assert ollama()["key"] is False and ollama()["url"] == "http://127.0.0.1:11434"
    r = client.post("/api/ollama/models", json={"url": "127.0.0.1:11434"})
    assert r.json() == {"ok": True, "url": "http://127.0.0.1:11434", "models": ["altron:latest", "qwen3:8b"]}
    assert http.calls[0]["url"] == "http://127.0.0.1:11434/api/tags"

    r = client.post("/api/ollama", json={"url": "127.0.0.1:11434", "model": "altron:latest"})
    assert r.status_code == 200 and r.json()["brain"] == "ollama"
    assert ollama()["key"] is True and ollama()["model"] == "altron:latest"
    assert brain.candidates()[0][0] == "ollama"

    r = client.post("/api/ollama", json={"model": ""})          # отключить
    assert r.json()["brain"] == "auto" and ollama()["key"] is False

    http.responses.append(urllib.error.URLError(ConnectionRefusedError(111, "refused")))
    r = client.post("/api/ollama/models", json={"url": "http://127.0.0.1:11999"})
    assert r.status_code == 400 and "Ollama не отвечает" in r.json()["detail"]
    r = client.post("/api/ollama/models", json={"url": "file:///etc"})
    assert r.status_code == 400
