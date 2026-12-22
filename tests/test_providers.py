"""Gemini, Grok и переключение между «мозгами». Сети нет: ответы записаны заранее."""
from __future__ import annotations

import json

import pytest

from altron.brain import Brain
from altron.events import EventBus
from altron.providers import HttpError, gemini_schema, gemini_tools, openai_tools
from altron.tools import BY_NAME

from .conftest import FakeHttp, message_stream

GEMINI_KEY = "AIzaSy" + "g" * 33
XAI_KEY = "xai-" + "k" * 40


def put_key(cfg, name, key):
    (cfg.config_dir / name).write_text(key, encoding="utf-8")


def texts(evs):
    return "".join(e["text"] for e in evs if e["type"] == "text")


def gemini_text(text):
    return {"candidates": [{"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": "STOP"}]}


def test_gemini_schema_is_converted():
    s = gemini_schema(BY_NAME["update_profile"].schema)
    assert s["type"] == "OBJECT" and "additionalProperties" not in s
    assert s["properties"]["address"] == {"type": "STRING", "enum": ["ты", "вы"]}
    decls = {d["name"]: d for d in gemini_tools()[0]["functionDeclarations"]}
    assert "parameters" not in decls["list_reminders"]          # инструмент без параметров
    assert decls["add_reminder"]["parameters"]["required"] == ["text"]
    assert decls["add_reminder"]["parameters"]["properties"]["in_minutes"]["type"] == "NUMBER"
    assert {"open_app", "list_apps", "open_url"} <= set(decls)
    assert all(t["type"] == "function" for t in openai_tools())


@pytest.mark.usefixtures("without_minibrain")
def test_gemini_answers_and_uses_tools(cfg, store):
    put_key(cfg, "gemini.key", GEMINI_KEY)
    http = FakeHttp([
        {"candidates": [{"content": {"role": "model", "parts": [
            {"functionCall": {"name": "remember", "args": {"fact": "Хозяин любит чай"}},
             "thoughtSignature": "c2ln"}]}}]},
        gemini_text("Запомнил: ты любишь чай."),
    ])
    brain = Brain(cfg, store, EventBus(), http=http)
    evs = list(brain.run(None, "Запомни, что я люблю чай", "web"))
    assert texts(evs) == "Запомнил: ты любишь чай."
    assert evs[-1]["brain"] == "gemini"
    assert store.list_facts()[0]["text"] == "Хозяин любит чай"

    first, second = http.calls
    assert first["headers"] == {"x-goog-api-key": GEMINI_KEY}
    assert "gemini-flash-latest:generateContent" in first["url"]
    assert first["body"]["contents"][0]["parts"][0]["text"].startswith("<context>")
    assert "поиска в интернете" in first["body"]["systemInstruction"]["parts"][0]["text"]
    model_turn, answer = second["body"]["contents"][1:]
    assert model_turn["parts"][0]["thoughtSignature"] == "c2ln"   # ответ модели уходит обратно как есть
    fr = answer["parts"][0]["functionResponse"]
    assert answer["role"] == "user" and fr["name"] == "remember" and "Запомнил" in fr["response"]["result"]

    # история для Claude тоже дописана: разговор можно продолжить любым мозгом
    chat = store.get_chat(evs[0]["id"])
    assert [m["role"] for m in chat["api_messages"]] == ["user", "assistant"]
    assert chat["api_messages"][1]["content"] == [{"type": "text", "text": "Запомнил: ты любишь чай."}]
    assert chat["display"][-1]["brain"] == "gemini"

    # второй ход: Gemini видит прошлый разговор
    http.responses.append(gemini_text("Чай."))
    list(brain.run(evs[0]["id"], "Что я люблю?", "web"))
    contents = http.calls[-1]["body"]["contents"]
    assert [c["role"] for c in contents] == ["user", "model", "user"]
    assert contents[0]["parts"][0]["text"] == "Запомни, что я люблю чай"


@pytest.mark.usefixtures("without_minibrain")
def test_grok_tool_calls(cfg, store):
    put_key(cfg, "xai.key", XAI_KEY)
    call = {"id": "call_1", "type": "function",
            "function": {"name": "add_reminder", "arguments": json.dumps({"text": "Позвонить маме", "in_minutes": 30})}}
    http = FakeHttp([
        {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [call]},
                      "finish_reason": "tool_calls"}]},
        {"choices": [{"message": {"role": "assistant", "content": "Напомню через полчаса."}, "finish_reason": "stop"}]},
    ])
    brain = Brain(cfg, store, EventBus(), http=http)
    evs = list(brain.run(None, "Напомни через полчаса позвонить маме", "web"))
    assert texts(evs) == "Напомню через полчаса."
    assert [e["label"] for e in evs if e["type"] == "tool"] == ["Ставлю напоминание"]
    assert store.list_reminders()[0]["text"] == "Позвонить маме"
    first, second = http.calls
    assert first["url"] == "https://api.x.ai/v1/chat/completions"
    assert first["headers"] == {"Authorization": f"Bearer {XAI_KEY}"}
    assert first["body"]["messages"][0]["role"] == "system"
    tool_msg = second["body"]["messages"][-1]
    assert tool_msg["role"] == "tool" and tool_msg["tool_call_id"] == "call_1"
    assert second["body"]["messages"][-2]["tool_calls"] == [call]


def test_grok_unknown_model_switches_to_available_one(cfg, store):
    put_key(cfg, "xai.key", XAI_KEY)
    http = FakeHttp([
        HttpError(404, '{"error": "model not found"}'),
        {"data": [{"id": "grok-imagine-image", "created": 9}, {"id": "grok-9", "created": 5},
                  {"id": "grok-8", "created": 3}]},
        {"choices": [{"message": {"content": "Привет!"}}]},
    ])
    brain = Brain(cfg, store, EventBus(), http=http)
    assert texts(brain.run(None, "Привет", "web")) == "Привет!"
    assert http.calls[1]["url"].endswith("/models") and http.calls[2]["body"]["model"] == "grok-9"


def test_claude_without_money_hands_over_to_gemini(make_brain, cfg, store):
    put_key(cfg, "gemini.key", GEMINI_KEY)
    brain, fake = make_brain([(401, {"type": "error", "error": {"type": "authentication_error",
                                                                  "message": "invalid x-api-key"}})])
    brain._http = http = FakeHttp([gemini_text("Отвечает Gemini.")])
    evs = list(brain.run(None, "Привет", "web"))
    labels = [e["label"] for e in evs if e["type"] == "tool"]
    assert labels == ["Claude не ответил — спрашиваю Gemini"]
    assert texts(evs) == "Отвечает Gemini." and not [e for e in evs if e["type"] == "error"]
    assert len(fake.requests) == 1 and len(http.calls) == 1


def test_next_brain_finishes_without_repeating_what_is_done(cfg, store):
    put_key(cfg, "gemini.key", GEMINI_KEY)
    put_key(cfg, "xai.key", XAI_KEY)
    again = {"id": "c1", "type": "function", "function": {
        "name": "add_reminder", "arguments": json.dumps({"text": "Чай", "in_minutes": 5})}}
    busy = HttpError(503, '{"error": {"message": "overloaded"}}')
    http = FakeHttp([
        {"candidates": [{"content": {"role": "model", "parts": [
            {"text": "Ставлю."}, {"functionCall": {"name": "add_reminder", "args": {"text": "Чай", "in_minutes": 5}}}]}}]},
        busy, busy, busy,                          # Gemini упал посреди ответа, повторы не помогли
        {"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [again]}}]},
        {"choices": [{"message": {"role": "assistant", "content": "Напомню через пять минут."}}]},
    ])
    brain = Brain(cfg, store, EventBus(), http=http)
    evs = list(brain.run(None, "Напомни про чай", "web"))
    assert not [e for e in evs if e["type"] == "error"]
    assert evs[-1]["text"] == "Ставлю.\n\nНапомню через пять минут." and evs[-1]["brain"] == "grok"
    assert len(store.list_reminders()) == 1        # Grok попросил то же самое — второй раз не поставлено
    told = http.calls[4]["body"]["messages"][-1]["content"]
    assert "Уже выполнено" in told and "add_reminder" in told and "Ставлю." in told
    assert "Уже сделано" in http.calls[5]["body"]["messages"][-1]["content"]


def test_chosen_brain_answers_first_and_missing_key_is_explained(cfg, store):
    put_key(cfg, "gemini.key", GEMINI_KEY)
    put_key(cfg, "xai.key", XAI_KEY)
    store.set_setting("brain", "grok")
    http = FakeHttp([{"choices": [{"message": {"content": "Я Grok."}}]}])
    brain = Brain(cfg, store, EventBus(), http=http)
    assert brain.candidates() == (["grok", "gemini"], "")
    assert texts(brain.run(None, "Кто ты?", "web")) == "Я Grok."
    assert "x.ai" in http.calls[0]["url"]

    store.set_setting("brain", "claude")
    order, note = brain.candidates()
    assert order == ["gemini", "grok"] and note == "У Claude нет ключа — отвечает Gemini"


def test_no_keys_at_all(cfg, store):
    brain = Brain(cfg, store, EventBus(), http=FakeHttp([]))
    evs = list(brain.run(None, "Привет", "web"))
    assert "Нет ни одного мозга" in [e for e in evs if e["type"] == "error"][0]["message"]
    assert evs[-1]["type"] == "done"


def test_claude_continues_after_gemini_turn(make_brain, cfg, store):
    """Gemini ответил, потом появился Claude: он видит весь разговор в правильном порядке."""
    put_key(cfg, "gemini.key", GEMINI_KEY)
    brain = Brain(cfg, store, EventBus(), http=FakeHttp([gemini_text("Привет от Gemini.")]))
    cid = list(brain.run(None, "Привет", "web"))[0]["id"]
    claude, fake = make_brain([message_stream([{"type": "text", "text": "А теперь Claude."}], "end_turn")])
    store.set_setting("brain", "claude")
    evs = list(claude.run(cid, "А ты кто?", "web"))
    assert texts(evs) == "А теперь Claude."
    msgs = fake.requests[0]["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert msgs[1]["content"][0]["text"] == "Привет от Gemini."
