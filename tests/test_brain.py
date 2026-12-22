from __future__ import annotations

import json

import pytest

from altron.brain import BINDING_BETA, FALLBACK_BETA
from altron.prompts import SYSTEM_PROMPT

from .conftest import message_stream


def events_of(gen):
    return list(gen)


def test_plain_answer_streams_and_is_saved(make_brain, store):
    brain, fake = make_brain([message_stream([{"type": "text", "text": "Привет! Я Джарвис."}], "end_turn")])
    evs = events_of(brain.run(None, "Привет", channel="web"))
    kinds = [e["type"] for e in evs]
    assert kinds[0] == "chat" and kinds[-1] == "done"
    assert "".join(e["text"] for e in evs if e["type"] == "text") == "Привет! Я Джарвис."
    cid = evs[0]["id"]

    req = fake.requests[0]
    assert req["model"] == "claude-opus-5-5"
    assert req["system"] == SYSTEM_PROMPT
    assert req["thinking"] == {"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}}
    assert req["output_config"] == {"effort": "medium"}
    assert req["cache_control"] == {"type": "ephemeral"}
    assert req["fallbacks"] == "default"
    assert "temperature" not in req
    betas = fake.headers[0]["anthropic-beta"]
    assert FALLBACK_BETA in betas and BINDING_BETA in betas
    names = [t["name"] for t in req["tools"]]
    assert {"remember", "add_reminder", "get_weather", "web_search", "web_fetch"} <= set(names)
    assert all(t.get("eager_input_streaming") for t in req["tools"] if "input_schema" in t)
    # первая встреча: профиль пуст — модель об этом знает из <context>
    first = req["messages"][0]["content"]
    assert first[0]["text"].startswith("<context>") and "первая встреча" in first[0]["text"]
    assert first[1]["text"] == "Привет"

    chat = store.get_chat(cid)
    assert [m["role"] for m in chat["api_messages"]] == ["user", "assistant"]
    assert chat["display"][-1]["text"] == "Привет! Я Джарвис."
    assert chat["title"] == "Привет"


@pytest.mark.usefixtures("without_minibrain")
def test_tool_round_trip_keeps_history_append_only(make_brain, store):
    brain, fake = make_brain([
        message_stream([
            {"type": "thinking", "signature": "sig-1"},
            {"type": "tool_use", "id": "toolu_1", "name": "remember", "input": {"fact": "Хозяин любит кофе без сахара"}},
        ], "tool_use"),
        message_stream([{"type": "text", "text": "Запомнил: кофе без сахара."}], "end_turn", msg_id="msg_2"),
        message_stream([{"type": "text", "text": "Ты любишь кофе без сахара."}], "end_turn", msg_id="msg_3"),
    ])
    evs = events_of(brain.run(None, "Запомни, что я пью кофе без сахара", channel="voice"))
    cid = evs[0]["id"]
    assert any(e["type"] == "tool" and e["name"] == "remember" for e in evs)
    assert store.search_facts("кофе")[0]["text"] == "Хозяин любит кофе без сахара"

    second = fake.requests[1]["messages"]
    assert second[0] == fake.requests[0]["messages"][0]          # история не переписывается
    assert second[1]["content"][0] == {"type": "thinking", "thinking": "", "signature": "sig-1"}
    result = second[2]["content"][0]
    assert result["type"] == "tool_result" and result["tool_use_id"] == "toolu_1" and "is_error" not in result
    assert "озвучен" in fake.requests[0]["messages"][0]["content"][0]["text"]

    # следующий ход: найденный факт приходит в <context>, а прежняя история отправляется байт в байт
    events_of(brain.run(cid, "Какой кофе я пью?", channel="web"))
    third = fake.requests[2]["messages"]
    assert third[:4] == second + [fake.requests[2]["messages"][3]]
    assert json.dumps(third[:3]) == json.dumps(second)
    assert "кофе без сахара" in third[4]["content"][0]["text"]


def test_invalid_tool_input_returns_error_result(make_brain):
    brain, fake = make_brain([
        message_stream([{"type": "tool_use", "id": "toolu_x", "name": "add_reminder", "input": {"when": "завтра"}}],
                       "tool_use"),
        message_stream([{"type": "text", "text": "Уточни, о чём напомнить."}], "end_turn"),
    ])
    events_of(brain.run(None, "напомни завтра", channel="web"))
    res = fake.requests[1]["messages"][2]["content"][0]
    assert res["is_error"] is True and "text" in res["content"]


def test_refusal_is_not_added_to_history(make_brain, store):
    brain, fake = make_brain([message_stream([{"type": "text", "text": ""}], "refusal"),
                              message_stream([{"type": "text", "text": "Привет!"}], "end_turn")])
    evs = events_of(brain.run(None, "что-то запрещённое", channel="web"))
    cid = evs[0]["id"]
    assert "помочь не могу" in evs[-1]["text"]
    assert store.get_chat(cid)["api_messages"] == []             # ни отказа, ни просьбы: иначе отказы повторялись бы
    assert events_of(brain.run(cid, "привет", channel="web"))[-1]["text"] == "Привет!"
    assert "запрещённое" not in json.dumps(fake.requests[1]["messages"], ensure_ascii=False)
    assert "запрещённое" in store.get_chat(cid)["display"][0]["text"]   # в окне разговор остаётся целым


def test_api_error_is_reported(make_brain):
    brain, _ = make_brain([(401, {"type": "error", "error": {"type": "authentication_error", "message": "bad key"}})])
    evs = events_of(brain.run(None, "привет", channel="web"))
    err = [e for e in evs if e["type"] == "error"]
    assert err and "Ключ Anthropic" in err[0]["message"]
    assert evs[-1]["type"] == "done"


def test_fallbacks_can_be_disabled(make_brain, cfg):
    cfg.data["fallbacks"] = False
    cfg.data["web_search"] = False
    brain, fake = make_brain([message_stream([{"type": "text", "text": "ок"}], "end_turn")])
    events_of(brain.run(None, "привет"))
    assert "fallbacks" not in fake.requests[0]
    assert FALLBACK_BETA not in fake.headers[0]["anthropic-beta"]
    assert not any(t["name"].startswith("web_") for t in fake.requests[0]["tools"])


@pytest.mark.usefixtures("without_minibrain")
def test_stop_after_tool_call_keeps_claude_history_valid(make_brain, store):
    brain, fake = make_brain([
        message_stream([{"type": "tool_use", "id": "toolu_9", "name": "remember", "input": {"fact": "Хозяин любит чай"}}],
                       "tool_use"),
        message_stream([{"type": "text", "text": "Не должен понадобиться."}], "end_turn", msg_id="msg_2"),
        message_stream([{"type": "text", "text": "Хорошо."}], "end_turn", msg_id="msg_3"),
    ])
    assert brain.stop("нет-такого") is False                     # никто не отвечает — нечего останавливать
    gen = brain.run(None, "Я люблю чай, сохрани это себе", channel="web")  # без «запомни»: сохраняет только модель
    evs = []
    for ev in gen:
        evs.append(ev)
        if ev["type"] == "tool" and ev["name"] == "remember":
            assert brain.stop(evs[0]["id"]) is True               # «Стоп», пока инструмент ещё не запущен
    cid = evs[0]["id"]
    assert evs[-2] == {"type": "tool", "name": "stopped", "label": "Остановлено"}
    assert evs[-1]["type"] == "done"
    assert not store.list_facts()                                # инструмент не выполнен
    assert len(fake.requests) == 1                               # следующего шага к модели не было
    hist = store.get_chat(cid)["api_messages"]
    assert [m["role"] for m in hist] == ["user", "assistant", "user", "assistant"]
    assert hist[2]["content"][0]["tool_use_id"] == "toolu_9" and hist[2]["content"][0]["is_error"]
    assert "остановил" in hist[3]["content"][0]["text"]
    assert store.get_chat(cid)["display"][-1]["tools"][-1] == "Остановлено"

    # следующий ход идёт как обычно, история только дописывается
    assert events_of(brain.run(cid, "Ладно, не надо", channel="web"))[-1]["text"] == "Не должен понадобиться."
    assert fake.requests[1]["messages"][:4] == hist

def test_fast_speed_uses_light_model_without_long_thinking(make_brain, store):
    store.set_setting("speed", "fast")
    brain, fake = make_brain([message_stream([{"type": "text", "text": "Быстро."}], "end_turn")])
    events_of(brain.run(None, "привет"))
    assert fake.requests[0]["model"] == "claude-haiku-5-5"
    assert fake.requests[0]["output_config"] == {"effort": "low"}


def test_smart_speed_thinks_deeper(make_brain, store):
    store.set_setting("speed", "smart")
    brain, fake = make_brain([message_stream([{"type": "text", "text": "Подумал."}], "end_turn")])
    events_of(brain.run(None, "привет"))
    assert fake.requests[0]["model"] == "claude-opus-5-5"
    assert fake.requests[0]["output_config"] == {"effort": "high"}


def test_unavailable_fast_model_hands_over_to_main_model(make_brain, store):
    store.set_setting("speed", "fast")
    brain, fake = make_brain([
        (404, {"type": "error", "error": {"type": "not_found_error", "message": "model: claude-haiku-5-5"}}),
        message_stream([{"type": "text", "text": "Ответила основная."}], "end_turn"),
        message_stream([{"type": "text", "text": "И снова она."}], "end_turn"),
    ])
    evs = events_of(brain.run(None, "привет"))
    assert [r["model"] for r in fake.requests] == ["claude-haiku-5-5", "claude-opus-5-5"]
    assert fake.requests[1]["output_config"] == {"effort": "low"}
    assert any(e["type"] == "tool" and e["name"] == "notice" for e in evs)
    assert not any(e["type"] == "error" for e in evs)
    assert evs[-1]["text"] == "Ответила основная."
    # Второй раз недоступную модель уже не просим.
    cid = evs[0]["id"]
    events_of(brain.run(cid, "ещё"))
    assert fake.requests[2]["model"] == "claude-opus-5-5"


def test_main_model_error_is_not_retried(make_brain, store):
    brain, fake = make_brain([(404, {"type": "error", "error": {"type": "not_found_error", "message": "нет"}})])
    evs = events_of(brain.run(None, "привет"))
    assert len(fake.requests) == 1
    assert "не найдена" in [e for e in evs if e["type"] == "error"][0]["message"]


def test_empty_summary_does_not_erase_history(make_brain, store, monkeypatch):
    from altron import brain as brain_mod
    brain, fake = make_brain([message_stream([{"type": "text", "text": "Ок."}], "end_turn")])
    monkeypatch.setattr(brain_mod, "COMPACT_AT_CHARS", 10)
    monkeypatch.setattr(brain, "_summarize", lambda display, previous: "")
    cid = store.create_chat()
    old = [{"role": "user", "content": "старое"}, {"role": "assistant", "content": "помню"}]
    store.save_chat(cid, api_messages=old, summary="прежнее")
    list(brain.run(cid, "привет"))
    chat = store.get_chat(cid)
    assert chat["api_messages"][:2] == old and chat["summary"] == "прежнее"
