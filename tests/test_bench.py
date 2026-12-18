"""«altron bench»: замер своей модели без сети — Ollama подменена записанными ответами."""
from __future__ import annotations

from altron import bench, hardware
from altron.providers import OllamaSettings

from .conftest import FakeHttp, FakeStream

GiB = 2**30


def answer(tokens=40, eval_ms=500, prompt=120):
    return [{"message": {"role": "assistant", "content": "Готово"}, "done": False},
            {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": tokens,
             "eval_duration": eval_ms * 1_000_000, "prompt_eval_count": prompt, "total_duration": 900_000_000}]


def fake_ollama(loaded=False):
    state = {"loaded": loaded}

    def generate(body):
        state["loaded"] = body.get("keep_alive") != 0
        return {"done": True, "load_duration": 1_800_000_000 if state["loaded"] else 0}

    def ps(_body):
        return {"models": [{"name": "qwen3.5:4b-q4_K_M", "size": 3 * GiB, "size_vram": 3 * GiB}]} if state["loaded"] else {"models": []}

    http = FakeHttp([], routes={"/api/version": {"version": "0.30.2"},
                                "/api/tags": {"models": [{"name": "qwen3.5:4b-q4_K_M", "size": 3 * GiB}]},
                                "/api/show": {"capabilities": ["completion", "tools", "thinking"]},
                                "/api/generate": generate, "/api/ps": ps})
    return http, state


def test_bench_measures_cold_load_speed_and_restores_state(cfg, store):
    http, state = fake_ollama(loaded=False)
    stream = FakeStream([answer(40, 500), answer(60, 1000)])
    vram = iter([1 * GiB, 1 * GiB, 4 * GiB, 4 * GiB + 200 * 2**20])   # первый — для строки «Компьютер»
    gpu = lambda: [hardware.Gpu(name="RTX 4060", total=8 * GiB, used=next(vram), free=0)]  # noqa: E731
    s = OllamaSettings(url="http://127.0.0.1:11434", model="qwen3.5:4b-q4_K_M")
    r = bench.run(cfg, store, s, runs=2, request=http, stream=stream, gpus=gpu,
                  ram=lambda: {"used": 6 * GiB, "total": 16 * GiB, "ollama_rss": 3 * GiB}, mem=lambda: None,
                  save_dir=cfg.data_dir / "bench")
    m = r["models"][0]
    assert m["load_ms"] == 1800 and m["gpu_percent"] == 100 and m["think"] is False   # FAST: без размышлений
    assert m["tokens_per_s"] == 70.0                     # (80 + 60) / 2
    assert len(m["runs"]) == 2 and m["runs"][0]["prompt_tokens"] == 120
    assert m["vram_used_before"] == 1 * GiB and m["vram_used_after"] == 4 * GiB
    # тот же num_ctx и при загрузке, и в ответах — Ollama не перезагружает модель
    loads = [c for c in http.calls if c["url"].endswith("/api/generate")]
    assert loads[0]["body"]["keep_alive"] == 0                          # сначала выгрузка (холодный старт)
    assert loads[1]["body"]["options"]["num_ctx"] == stream.calls[0]["body"]["options"]["num_ctx"] == 4096
    assert loads[-1]["body"]["keep_alive"] == 0 and state["loaded"] is False   # была выгружена — выгружена и осталась
    assert not any("/api/pull" in c["url"] for c in http.calls)          # ничего не скачивается
    assert {t["name"] for t in r["tools"]} == {"system_info", "recall", "list_reminders"}
    assert any((cfg.data_dir / "bench").glob("bench-*.json")) and r["saved_to"].endswith(".json")
    text = bench.report(r)
    assert "RTX 4060 8.0 ГБ" in text and "пик 4.2 ГБ" in text
    assert "70.0 ток/с" in text and "загрузка в память:   1.8 с" in text


def test_bench_skips_missing_model_and_keeps_loaded_model(cfg, store):
    http, state = fake_ollama(loaded=True)
    s = OllamaSettings(url="http://127.0.0.1:11434", model="qwen3.5:4b-q4_K_M", smart_model="qwen3.5:9b-q4_K_M")
    r = bench.run(cfg, store, s, smart=True, runs=1, request=http, stream=FakeStream([answer()]),
                  gpus=lambda: [], ram=lambda: None, mem=lambda: None)
    fast, smart = r["models"]
    assert fast["mode"] == "fast" and "error" not in fast
    assert smart["model"] == "qwen3.5:9b-q4_K_M" and "не скачана" in smart["error"]
    assert state["loaded"] is True                       # модель была в памяти до замера — там и осталась
    assert "не скачана" in bench.report(r)
