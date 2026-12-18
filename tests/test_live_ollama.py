"""Живые проверки с настоящей Ollama. В обычном прогоне и в CI пропускаются: модели там нет и качать её нельзя.

Запуск на своём компьютере (модель должна быть уже скачана — тесты ничего не скачивают):

    ALTRON_LIVE_OLLAMA=1 venv/bin/python -m pytest -q -rs tests/test_live_ollama.py
    # ещё и замер скорости с порогами для RTX 4060 8 ГБ:
    ALTRON_LIVE_OLLAMA=1 ALTRON_LIVE_PERF=1 venv/bin/python -m pytest -q -s tests/test_live_ollama.py

Переменные: ALTRON_LIVE_OLLAMA_URL (по умолчанию http://127.0.0.1:11434),
ALTRON_LIVE_MODEL (по умолчанию qwen3.5:4b-q4_K_M).
"""
from __future__ import annotations

import os

import pytest

from altron import bench, monitor, providers
from altron.brain import Brain
from altron.events import EventBus

pytestmark = pytest.mark.skipif(not os.environ.get("ALTRON_LIVE_OLLAMA"),
                                reason="живая Ollama: включается ALTRON_LIVE_OLLAMA=1")
URL = os.environ.get("ALTRON_LIVE_OLLAMA_URL", "http://127.0.0.1:11434")
MODEL = os.environ.get("ALTRON_LIVE_MODEL", providers.OLLAMA_RECOMMENDED)


@pytest.fixture(scope="module")
def live():
    try:
        version = providers.ollama_version(url=URL)
        installed = providers.ollama_models(url=URL)
    except providers.ProviderError as e:
        pytest.skip(f"Ollama не отвечает: {e.message}")
    if not any(providers.same_model(MODEL, m) for m in installed):
        pytest.skip(f"модели {MODEL} нет в Ollama — скачайте её сами (тесты ничего не скачивают)")
    return version


@pytest.fixture
def brain(cfg, store, live):
    b = Brain(cfg, store, EventBus())
    b.set_ollama(URL, MODEL)
    store.set_setting("brain", "ollama")
    return b


def test_preload_and_unload(live):
    providers.ollama_unload(url=URL, model=MODEL)
    load_ms = providers.ollama_load(url=URL, model=MODEL, options={"num_ctx": 4096})
    assert load_ms is not None
    assert any(providers.same_model(MODEL, m["name"]) for m in providers.ollama_ps(url=URL))
    providers.ollama_unload(url=URL, model=MODEL)


def test_answer_streams_and_records_speed(brain):
    evs = list(brain.run(None, "Ответь одним словом: готово", "web"))
    text = "".join(e["text"] for e in evs if e["type"] == "text")
    assert text.strip() and "<think>" not in text
    assert evs[-1]["type"] == "done" and evs[-1].get("brain") == "ollama"
    g = monitor.METRICS.last_generation(MODEL)
    assert g and g.tokens and g.ttft_ms is not None


def test_tool_call_remember(brain, store):
    caps = providers.ollama_capabilities(url=URL, model=MODEL) or set()
    if "tools" not in caps:
        pytest.skip(f"{MODEL} не умеет инструменты")
    evs = list(brain.run(None, "Запомни, пожалуйста: я люблю зелёный чай.", "web"))
    assert any(e["type"] == "tool" and e.get("name") == "remember" for e in evs), evs
    assert any("чай" in f["text"] for f in store.list_facts())


def test_stop_cuts_live_answer(brain):
    gen = brain.run(None, "Перечисли подробно двадцать городов России с описанием каждого.", "web")
    cid, parts = None, []
    for ev in gen:
        cid = cid or ev.get("id")
        if ev["type"] == "text":
            parts.append(ev["text"])
            if len(parts) == 5:
                brain.stop(cid)
    assert len(parts) <= 6                       # после «Стоп» поток к модели закрыт


@pytest.mark.skipif(not os.environ.get("ALTRON_LIVE_PERF"), reason="замер скорости: ALTRON_LIVE_PERF=1")
def test_rtx4060_performance(cfg, store, live):
    """Пороги — для RTX 4060 8 ГБ и модели 4B q4_K_M с num_ctx 4096; на другом железе — только отчёт."""
    s = providers.OllamaSettings(url=URL, model=MODEL)
    r = bench.run(cfg, store, s, runs=3, save_dir=cfg.data_dir / "bench")
    print("\n" + bench.report(r))
    m = r["models"][0]
    assert "error" not in m, m
    if not any("4060" in g["name"] for g in r["gpus"]):
        pytest.skip("пороги заданы для RTX 4060 — здесь только отчёт выше")
    assert m["gpu_percent"] == 100, "4B должна целиком помещаться в 8 ГБ"
    assert m["load_ms"] < 15_000
    assert m["ttft_ms"] < 2_000
    assert m["tokens_per_s"] > 25
    assert all(t["ms"] < 3_000 for t in r["tools"])
