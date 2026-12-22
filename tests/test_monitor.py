"""Мониторинг: скорость своей модели, время инструментов, снимок компьютера, советы и сокращение истории."""
from __future__ import annotations

import pytest

from altron import hardware, monitor, providers
from altron.brain import Brain, trim_history
from altron.events import EventBus
from altron.tools import ToolContext, run_tool

from .conftest import FakeHttp, FakeStream

GiB = 2**30
ROUTES = {"/api/version": {"version": "0.30.2"}, "/api/show": {"capabilities": ["completion", "tools"]}}


def final(prompt_tokens=900, tokens=120):
    """Последний кусок ответа настоящей Ollama: счётчики в наносекундах."""
    return {"model": "altron", "message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop",
            "total_duration": 2_600_000_000, "load_duration": 12_000_000, "prompt_eval_count": prompt_tokens,
            "prompt_eval_duration": 300_000_000, "eval_count": tokens, "eval_duration": 2_000_000_000}


def piece(text):
    return {"model": "altron", "message": {"role": "assistant", "content": text}, "done": False}


@pytest.fixture
def brain(cfg, store):
    def make(responses, routes=None):
        stream = FakeStream(responses)
        b = Brain(cfg, store, EventBus(), http=FakeHttp([], routes={**ROUTES, **(routes or {})}), stream=stream)
        b.set_ollama("127.0.0.1:11434", "altron")
        store.set_setting("brain", "ollama")
        return b, stream
    return make


def test_generation_speed_is_recorded(brain):
    b, _ = brain([[piece("Привет"), piece("!"), final()]])
    evs = list(b.run(None, "Привет", "web"))
    assert evs[-1]["type"] == "done"
    g = monitor.METRICS.last_generation("altron")
    assert (g.load_ms, g.prompt_tokens, g.tokens, g.tokens_per_s, g.num_ctx) == (12.0, 900, 120, 60.0, 8192)
    assert g.ttft_ms is not None and g.ttft_ms >= 0
    summary = monitor.METRICS.summary()
    assert summary["avg_tokens_per_s"] == 60.0 and summary["last"]["model"] == "altron"


def test_tool_time_is_recorded(cfg, store):
    ctx = ToolContext(cfg=cfg, store=store)
    out, err = run_tool(ctx, "remember", {"fact": "любит чай"})
    assert not err
    run_tool(ctx, "remember", {"fact": {"a": 1}})  # неверные аргументы — инструмент не запускался
    tools = monitor.METRICS.summary()["tools"]
    assert [(t["name"], t["count"]) for t in tools] == [("remember", 1)]
    assert tools[0]["avg_ms"] >= 0


def test_load_reports_time_and_sends_same_context(cfg):
    http = FakeHttp([{"done": True, "load_duration": 4_200_000_000}])
    ms = providers.ollama_load(url="127.0.0.1:11434", model="altron", options={"num_ctx": 8192}, request=http)
    assert ms == 4200.0
    assert http.calls[0]["body"]["options"] == {"num_ctx": 8192}
    assert monitor.METRICS.summary()["loads"][0]["load_ms"] == 4200.0


def test_history_drops_empty_errors_and_shortens_old_answers():
    long = "слово " * 300
    msgs = [{"role": "user", "text": "первый"}, {"role": "assistant", "text": long},
            {"role": "user", "text": "второй"}, {"role": "assistant", "text": "", "error": "сбой"},
            {"role": "assistant", "text": "Начало", "error": "сбой"},   # начало оборванного ответа хозяин прочитал
            {"role": "user", "text": "третий"}, {"role": "assistant", "text": long},
            {"role": "user", "text": "четвёртый"}, {"role": "assistant", "text": "ok"}]
    out = trim_history(msgs, 100_000)
    assert [m["text"][:7] for m in out] == ["первый", "слово с", "второй", "Начало", "третий", "слово с", "четвёрт", "ok"]
    assert out[1]["text"].endswith("[…]") and len(out[1]["text"]) < 620   # старый длинный ответ сокращён
    assert out[5]["text"] == long.strip()                                   # последние — целиком
    small = trim_history(msgs, 700)
    assert small[-1]["text"] == "ok" and sum(len(m["text"]) for m in small) <= 700
    # последний длинный ответ не влезает целиком — передаётся сокращённым, а не пропадает
    cut = trim_history(msgs[:7], 1000)
    assert [m["text"][:6] for m in cut] == ["слово ", "второй", "Начало", "третий", "слово "]
    assert cut[0]["text"].endswith("[…]") and cut[-1]["text"].endswith("[…]")
    assert sum(len(m["text"]) for m in cut) <= 1000


def test_history_shrinks_when_prompt_nearly_filled_context(brain, store):
    b, stream = brain([[piece("ok"), final(prompt_tokens=7400)], [piece("ok"), final()]])
    long = "ответ " * 400
    cid = store.create_chat("t")
    store.save_chat(cid, display=[m for i in range(6) for m in (
        {"role": "user", "text": f"вопрос {i}"}, {"role": "assistant", "text": long})])
    s = b.ollama_settings()
    assert b._ollama_budget(s) == s.history_chars()
    list(b.run(cid, "ещё", "web"))
    assert b._ollama_budget(s) < s.history_chars()       # подсказка заняла почти весь num_ctx — урезаем
    sent = stream.calls[0]["body"]["messages"]
    assert sent[-1]["content"].endswith("ещё") and any(m["content"] == "вопрос 5" for m in sent)
    budget = s.history_chars()
    assert sum(len(m["content"]) for m in sent[1:-1]) <= budget + 10
    reduced = b._ollama_budget(s)
    list(b.run(cid, "и ещё", "web"))
    second = stream.calls[1]["body"]["messages"]
    assert sum(len(m["content"]) for m in second[1:-1]) <= reduced + 10 < budget


def test_snapshot_is_cached_and_survives_offline_ollama(monkeypatch):
    monkeypatch.setattr(hardware, "gpus", lambda *a, **k: [hardware.Gpu("RTX 4060", 8 * GiB, 5 * GiB, 3 * GiB, 41)])
    calls = []

    def offline():
        calls.append(1)
        raise providers.ProviderError("Ollama не запущена")
    snap = monitor.snapshot(ollama=offline)
    assert snap["ollama"] == [] and snap["gpus"][0]["util"] == 41
    assert snap["cpu"]["threads"] and snap["ram"]["total"] > 0
    monitor.snapshot(ollama=offline)
    assert len(calls) == 1                       # второй запрос в течение 2 секунд — из кэша


def test_warnings_for_partial_model_and_low_memory():
    snap = {"gpus": [{"free": 1 * GiB}], "ram": {"available": 1 * GiB},
            "ollama": [{"name": "qwen3.5:9b", "size": 7 * GiB, "size_vram": 5 * GiB, "gpu_percent": 71}]}
    w = monitor.warnings(snap, need_vram=8 * GiB, model="qwen3.5:9b")
    assert any("71%" in x for x in w) and any("полегче" in x for x in w) and any("Оперативной" in x for x in w)
    assert monitor.warnings({"gpus": [], "ram": {"available": 8 * GiB}, "ollama": []}) == []


@pytest.mark.parametrize("vram,ram,model,smart", [
    (8, 16, providers.OLLAMA_RECOMMENDED, providers.OLLAMA_SMART_RECOMMENDED),   # RTX 4060 + 16 ГБ
    (8, 8, providers.OLLAMA_RECOMMENDED, ""),
    (4, 16, "qwen3.5:2b", ""),
    (0, 8, "qwen3.5:2b", ""),
])
def test_recommendation_for_this_pc(vram, ram, model, smart):
    gpus = [hardware.Gpu("GPU", vram * GiB, 0, vram * GiB)] if vram else []
    rec = monitor.recommend(gpus, hardware.Memory(ram * GiB, ram * GiB))
    assert (rec["model"], rec["smart_model"]) == (model, smart)
    assert rec["num_ctx"] == 8192 and "9B" in rec["why"] if vram == 8 and ram == 16 else True
