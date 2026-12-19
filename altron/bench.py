"""Замер скорости своей модели на этом компьютере: «altron bench».

Что меряется (для каждой модели — основной и, по желанию, модели для SMART):
- загрузка модели в память (холодный старт: модель сначала выгружается);
- время до первого токена (TTFT) и скорость генерации, ток/с — по нескольким ответам;
- видеопамять и оперативная память до и после загрузки, доля модели в видеокарте;
- время инструментов Джарвиса, которые ничего не меняют (system_info, recall, list_reminders).

Ничего не скачивается: если модели нет в Ollama, замер честно говорит об этом и пропускает её.
После замера модель возвращается в то состояние, в каком была (загружена или нет).
Результат печатается таблицей и сохраняется в data/bench/bench-ГГГГММДД-ЧЧММСС.json.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import time
from pathlib import Path
from typing import Any, Callable

from . import hardware, monitor, providers
from .providers import OllamaSettings, ProviderError

PROMPTS = [
    "Ответь одним предложением: чем полезен голосовой помощник на компьютере?",
    "Назови три способа сэкономить электричество дома. Коротко, списком.",
    "Переведи на английский: «Напомни мне завтра в девять позвонить маме».",
]
SAFE_TOOLS = [("system_info", {}), ("recall", {"query": "чай"}), ("list_reminders", {})]


def _ram() -> dict | None:
    try:
        import psutil  # noqa: PLC0415
    except ImportError:
        return None
    vm = psutil.virtual_memory()
    ollama_rss = 0
    for p in psutil.process_iter(["name", "memory_info"]):
        name = (p.info.get("name") or "").lower()
        if name.startswith("ollama") and p.info.get("memory_info"):
            ollama_rss += p.info["memory_info"].rss
    return {"used": vm.total - vm.available, "total": vm.total, "ollama_rss": ollama_rss}


def _vram(gpus: Callable[[], list]) -> int | None:
    lst = gpus()
    return sum(g.used for g in lst) if lst else None


def one_answer(s: OllamaSettings, model: str, prompt: str, *, key: str, think: bool | None,
               stream: Callable = providers.stream_ndjson) -> monitor.Generation:
    """Один ответ без инструментов и без истории: чистая скорость модели с настройками Джарвиса."""
    body: dict[str, Any] = {"model": model, "stream": True, "keep_alive": s.keep_alive, "options": s.options(),
                            "messages": [{"role": "system", "content": "Ты — Джарвис, голосовой помощник. Отвечай кратко."},
                                         {"role": "user", "content": prompt}]}
    if think is not None:
        body["think"] = think
    started = time.monotonic()
    first = None
    last: dict = {}
    for chunk in stream(f"{providers.ollama_base(s.url)}/api/chat", providers._ollama_headers(key), body):
        if not isinstance(chunk, dict):
            continue
        if chunk.get("error"):
            raise ProviderError(str(chunk["error"]))
        msg = chunk.get("message") or {}
        if first is None and (msg.get("content") or msg.get("thinking")):
            first = time.monotonic()
        if chunk.get("done"):
            last = chunk
    return monitor.generation_from_chunk(model, last, started=started, first_token=first, num_ctx=s.num_ctx)


def bench_model(s: OllamaSettings, model: str, *, key: str = "", runs: int = 3, smart: bool = False,
                request: Callable = providers.request_json, stream: Callable = providers.stream_ndjson,
                gpus: Callable[[], list] = hardware.gpus, ram: Callable[[], dict | None] = _ram) -> dict:
    url = s.url
    out: dict[str, Any] = {"model": model, "mode": "smart" if smart else "fast", "num_ctx": s.num_ctx}
    installed = providers.ollama_models(url=url, key=key, request=request)
    if not any(providers.same_model(model, m) for m in installed):
        out["error"] = f"модель не скачана — её можно скачать в окне Джарвиса или «ollama pull {model}»"
        return out
    version = providers.ollama_version(url=url, key=key, request=request)
    caps = providers.ollama_capabilities(url=url, model=model, key=key, request=request)
    think = providers.think_param(version, caps, want=smart)
    out.update(ollama=version, think=think)
    was_loaded = any(providers.same_model(model, m["name"]) for m in providers.ollama_ps(url=url, key=key, request=request))

    providers.ollama_unload(url=url, model=model, key=key, request=request)   # холодный старт
    time.sleep(0.5)
    vram0, ram0 = _vram(gpus), ram()
    out["load_ms"] = providers.ollama_load(url=url, model=model, key=key, keep_alive=s.keep_alive,
                                           options=s.options(smart), request=request)
    vram1, ram1 = _vram(gpus), ram()
    ps = [m for m in providers.ollama_ps(url=url, key=key, request=request) if providers.same_model(model, m["name"])]
    if ps:
        out.update(size=ps[0]["size"], size_vram=ps[0]["size_vram"], gpu_percent=ps[0]["gpu_percent"])
    if vram0 is not None and vram1 is not None:
        out["vram_used_before"], out["vram_used_after"] = vram0, vram1
    if ram0 and ram1:
        out["ram_used_before"], out["ram_used_after"] = ram0["used"], ram1["used"]
        out["ollama_rss"] = ram1["ollama_rss"]

    s_run = dataclasses.replace(s, mode="smart" if smart else "fast")
    gens = [one_answer(s_run, model, PROMPTS[i % len(PROMPTS)], key=key, think=think, stream=stream)
            for i in range(max(1, runs))]
    out["runs"] = [{"ttft_ms": g.ttft_ms, "tokens": g.tokens, "tokens_per_s": g.tokens_per_s,
                    "prompt_tokens": g.prompt_tokens, "total_ms": g.total_ms} for g in gens]
    ttfts = [g.ttft_ms for g in gens if g.ttft_ms is not None]
    speeds = [g.tokens_per_s for g in gens if g.tokens_per_s]
    out["ttft_ms"] = round(sum(ttfts) / len(ttfts), 1) if ttfts else None
    out["tokens_per_s"] = round(sum(speeds) / len(speeds), 1) if speeds else None
    vram2 = _vram(gpus)
    if vram2 is not None:
        out["vram_used_peak"] = max(v for v in (vram1, vram2) if v is not None)
    if not was_loaded:
        providers.ollama_unload(url=url, model=model, key=key, request=request)
    return out


def bench_tools(cfg: Any, store: Any) -> list[dict]:
    """Время инструментов Джарвиса, которые только читают (ничего не создают и не меняют)."""
    from .tools import ToolContext, run_tool  # noqa: PLC0415

    ctx = ToolContext(cfg=cfg, store=store, source="cli")
    out = []
    for name, args in SAFE_TOOLS:
        started = time.monotonic()
        _, err = run_tool(ctx, name, args)
        out.append({"name": name, "ms": round((time.monotonic() - started) * 1000, 1), "ok": not err})
    return out


def _gb(n: int | None) -> str:
    return "—" if n is None else f"{n / hardware.GiB:.1f} ГБ"


def _ms(v: float | None) -> str:
    return "—" if v is None else (f"{v / 1000:.1f} с" if v >= 1000 else f"{v:.0f} мс")


def report(result: dict) -> str:
    lines = [f"Замер Джарвиса · {result['at']}",
             f"Компьютер: {result['hardware_text']}"]
    for m in result["models"]:
        lines.append("")
        head = f"{m['model']} ({m['mode'].upper()}, num_ctx {m['num_ctx']})"
        if m.get("error"):
            lines.append(f"{head}: {m['error']}")
            continue
        lines.append(head)
        lines.append(f"  загрузка в память:   {_ms(m.get('load_ms'))}")
        lines.append(f"  первый токен (TTFT): {_ms(m.get('ttft_ms'))}  (среднее по {len(m.get('runs', []))} ответам)")
        lines.append(f"  скорость:            {m.get('tokens_per_s') or '—'} ток/с")
        if m.get("size"):
            lines.append(f"  модель в памяти:     {_gb(m['size'])}, в видеокарте {m.get('gpu_percent', 0)}%")
        if m.get("vram_used_after") is not None:
            lines.append(f"  видеопамять занята:  {_gb(m.get('vram_used_before'))} → {_gb(m.get('vram_used_after'))}"
                         f" (пик {_gb(m.get('vram_used_peak'))})")
        if m.get("ram_used_after") is not None:
            lines.append(f"  оперативная память:  {_gb(m.get('ram_used_before'))} → {_gb(m.get('ram_used_after'))}"
                         + (f"; Ollama {_gb(m['ollama_rss'])}" if m.get("ollama_rss") else ""))
    if result.get("tools"):
        lines.append("")
        lines.append("Инструменты: " + ", ".join(f"{t['name']} {_ms(t['ms'])}" + ("" if t["ok"] else " (ошибка)")
                                                  for t in result["tools"]))
    return "\n".join(lines)


def run(cfg: Any, store: Any, s: OllamaSettings, *, key: str = "", models: list[str] | None = None,
        smart: bool = False, runs: int = 3, save_dir: Path | None = None, **io: Any) -> dict:
    """Замерить модели и инструменты. io — подмены для тестов: request, stream, gpus, ram."""
    gpus = io.get("gpus", hardware.gpus)
    mem = io.get("mem", hardware.memory)()
    gl = gpus()
    hw = ", ".join(f"{g.name} {_gb(g.total)}" for g in gl) or "видеокарты NVIDIA нет"
    if mem:
        hw += f"; оперативная память {_gb(mem.total)}"
    if models:
        targets = [(m, smart) for m in models]
    else:
        targets = [(s.model, False)] + ([(s.smart_model or s.model, True)] if smart else [])
    result: dict[str, Any] = {"at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "hardware_text": hw,
                              "gpus": [{"name": g.name, "total": g.total} for g in gl],
                              "ram_total": mem.total if mem else None, "models": [], "tools": []}
    for model, sm in targets:
        if not model:
            result["models"].append({"model": "(не выбрана)", "mode": "smart" if sm else "fast", "num_ctx": s.num_ctx,
                                     "error": "своя модель не подключена — выберите её в окне Джарвиса"})
            continue
        try:
            result["models"].append(bench_model(s, model, key=key, runs=runs, smart=sm, gpus=gpus,
                                                **{k: v for k, v in io.items() if k in ("request", "stream", "ram")}))
        except ProviderError as e:
            result["models"].append({"model": model, "mode": "smart" if sm else "fast", "num_ctx": s.num_ctx,
                                     "error": e.message})
    result["tools"] = bench_tools(cfg, store)
    if save_dir is not None:
        save_dir.mkdir(parents=True, exist_ok=True)
        path = save_dir / f"bench-{dt.datetime.now():%Y%m%d-%H%M%S}.json"
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        result["saved_to"] = str(path)
    return result
