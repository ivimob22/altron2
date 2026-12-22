"""Мониторинг компьютера и работы Джарвиса: процессор, память, видеокарта, своя модель и скорость.

Ничего не опрашивается в фоне: снимок делается, только когда его просят (окно «Мониторинг ПК»,
doctor), и кэшируется на пару секунд — открытое окно мониторинга почти не нагружает процессор.
Скорость модели и время инструментов записываются по ходу работы (без лишних вычислений)
в небольшой журнал последних событий.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Any

from . import hardware

SNAPSHOT_MAX_AGE = 2.0
HISTORY = 50


@dataclass
class Generation:
    """Один ответ модели: сколько грузилась (своя), когда пошёл первый токен, с какой скоростью."""
    model: str
    at: float
    load_ms: float | None = None        # загрузка модели в память (0 — уже была загружена)
    ttft_ms: float | None = None        # от запроса до первого токена (включая размышления)
    prompt_tokens: int | None = None    # сколько токенов заняли подсказка, инструменты и история
    tokens: int | None = None           # сколько токенов модель написала
    tokens_per_s: float | None = None
    total_ms: float | None = None
    num_ctx: int | None = None
    brain: str = "ollama"               # кто отвечал: ollama, claude, gemini, grok
    cached_tokens: int | None = None    # сколько токенов подсказки взято из кэша (у внешних мозгов)


@dataclass
class ToolRun:
    name: str
    at: float
    ms: float
    ok: bool


@dataclass
class Metrics:
    generations: deque = field(default_factory=lambda: deque(maxlen=HISTORY))
    tools: deque = field(default_factory=lambda: deque(maxlen=HISTORY))
    lock: threading.Lock = field(default_factory=threading.Lock)

    def add_generation(self, g: Generation) -> None:
        with self.lock:
            self.generations.append(g)

    def add_tool(self, name: str, ms: float, ok: bool) -> None:
        with self.lock:
            self.tools.append(ToolRun(name, time.time(), round(ms, 1), ok))

    def last_generation(self, model: str | None = None) -> Generation | None:
        with self.lock:
            for g in reversed(self.generations):
                if model is None or g.model == model:
                    return g
        return None

    def summary(self) -> dict:
        with self.lock:
            every = list(self.generations)
            tools = list(self.tools)
        gens = [g for g in every if g.brain == "ollama"]  # средние — о своей модели: с облаком их не сравнить
        cloud = [g for g in every if g.brain != "ollama"]
        speeds = [g.tokens_per_s for g in gens if g.tokens_per_s]
        ttfts = [g.ttft_ms for g in gens if g.ttft_ms is not None]
        by_tool: dict[str, list[float]] = {}
        for t in tools:
            by_tool.setdefault(t.name, []).append(t.ms)
        return {
            "last": asdict(gens[-1]) if gens else None,
            "cloud_last": asdict(cloud[-1]) if cloud else None,
            "avg_tokens_per_s": round(sum(speeds) / len(speeds), 1) if speeds else None,
            "avg_ttft_ms": round(sum(ttfts) / len(ttfts)) if ttfts else None,
            "loads": [asdict(g) for g in gens if g.load_ms and g.load_ms > 50][-5:],
            "tools": [{"name": n, "count": len(v), "avg_ms": round(sum(v) / len(v), 1), "max_ms": round(max(v), 1)}
                      for n, v in sorted(by_tool.items())],
            "recent_tools": [asdict(t) for t in tools[-10:]],
        }


METRICS = Metrics()


def ns_to_ms(value: Any) -> float | None:
    try:
        return round(int(value) / 1e6, 1)
    except (TypeError, ValueError):
        return None


def generation_from_chunk(model: str, chunk: dict, *, started: float, first_token: float | None,
                          num_ctx: int | None = None) -> Generation:
    """Последний кусок ответа Ollama (done=true) несёт счётчики: load_duration, eval_count и т. д."""
    tokens = chunk.get("eval_count")
    eval_ms = ns_to_ms(chunk.get("eval_duration"))
    tps = round(int(tokens) / (eval_ms / 1000), 1) if tokens and eval_ms else None
    return Generation(
        model=model, at=time.time(), load_ms=ns_to_ms(chunk.get("load_duration")),
        ttft_ms=round((first_token - started) * 1000, 1) if first_token else None,
        prompt_tokens=int(chunk["prompt_eval_count"]) if chunk.get("prompt_eval_count") is not None else None,
        tokens=int(tokens) if tokens is not None else None, tokens_per_s=tps,
        total_ms=ns_to_ms(chunk.get("total_duration")), num_ctx=num_ctx)


# ---------- снимок компьютера ----------
_snap_lock = threading.Lock()
_snap: tuple[float, dict] = (0.0, {})


def _cpu_ram() -> dict:
    try:
        import psutil  # noqa: PLC0415
    except ImportError:
        return {"cpu": None, "ram": None}
    vm = psutil.virtual_memory()
    proc = psutil.Process()
    return {
        # interval=None: сравнение с прошлым вызовом, без ожидания и без нагрузки
        "cpu": {"percent": psutil.cpu_percent(interval=None), "cores": psutil.cpu_count(logical=False),
                "threads": psutil.cpu_count()},
        "ram": {"total": vm.total, "available": vm.available, "used": vm.total - vm.available, "percent": vm.percent},
        "altron_ram": proc.memory_info().rss,
    }


def snapshot(*, ollama: Any = None, max_age: float = SNAPSHOT_MAX_AGE) -> dict:
    """Состояние компьютера сейчас. ollama — функция, возвращающая загруженные модели (или None)."""
    global _snap
    with _snap_lock:
        if time.monotonic() - _snap[0] < max_age and _snap[1]:
            return _snap[1]
        data = _cpu_ram()
        data["gpus"] = [asdict(g) for g in hardware.gpus(max_age=max_age)]
        loaded = []
        if ollama is not None:
            try:
                loaded = ollama() or []
            except Exception:  # noqa: BLE001 — Ollama выключена: мониторинг всё равно работает
                loaded = []
        data["ollama"] = loaded
        data["at"] = time.time()
        _snap = (time.monotonic(), data)
        return data


def warnings(snap: dict, *, need_vram: int | None = None, model: str = "") -> list[str]:
    """Предупреждения по снимку: мало видеопамяти, модель частично на процессоре, мало оперативной."""
    out = []
    for m in snap.get("ollama") or []:
        if m.get("size") and m.get("gpu_percent", 100) < 98:
            out.append(f"{m['name']}: в видеокарте только {m['gpu_percent']}%, остальное на процессоре — ответы "
                       "медленнее. Можно перейти на модель полегче или уменьшить num_ctx.")
    gpus = snap.get("gpus") or []
    if gpus and need_vram:
        free = sum(g["free"] for g in gpus) + sum(m.get("size_vram", 0) for m in snap.get("ollama") or [])
        if need_vram > free:
            out.append(f"Для {model or 'модели'} нужно ≈{hardware.gb(need_vram)} ГБ видеопамяти, свободно "
                       f"{hardware.gb(free)} ГБ — часть пойдёт на процессор. Лучше модель полегче.")
    ram = snap.get("ram")
    if ram and ram["available"] < 2 * hardware.GiB:
        out.append(f"Оперативной памяти осталось {hardware.gb(ram['available'])} ГБ — закройте лишние программы.")
    return out


# ---------- советы при запуске ----------
def recommend(gpu_list: list[hardware.Gpu], mem: hardware.Memory | None) -> dict:
    """Оптимальные настройки своей модели для этого компьютера. Только совет: применяет человек."""
    from .providers import OLLAMA_RECOMMENDED, OLLAMA_SMART_RECOMMENDED  # noqa: PLC0415

    vram = max((g.total for g in gpu_list), default=0)
    ram = mem.total if mem else 0
    if vram >= 11.5 * hardware.GiB:
        rec = {"model": OLLAMA_RECOMMENDED, "smart_model": OLLAMA_SMART_RECOMMENDED, "num_ctx": 8192,
               "why": "видеокарта от 12 ГБ: 4B для FAST и 9B для SMART помещаются целиком"}
    elif vram >= 7.5 * hardware.GiB:
        rec = {"model": OLLAMA_RECOMMENDED, "smart_model": OLLAMA_SMART_RECOMMENDED if ram >= 15 * hardware.GiB else "",
               "num_ctx": 8192,
               "why": "видеокарта 8 ГБ: 4B целиком в видеокарте даже с окном 8192 (иначе подсказка и инструменты "
                      "оставляют разговору слишком мало места); 9B для SMART — по желанию, часть пойдёт на процессор"}
    elif vram >= 5.5 * hardware.GiB:
        rec = {"model": OLLAMA_RECOMMENDED, "smart_model": "", "num_ctx": 4096,
               "why": "видеокарта 6 ГБ: 4B помещается, модель побольше — нет"}
    elif vram:
        rec = {"model": "qwen3.5:2b", "smart_model": "", "num_ctx": 4096,
               "why": "видеопамяти мало: лёгкая модель 2B"}
    else:
        rec = {"model": "qwen3.5:2b" if ram < 15 * hardware.GiB else OLLAMA_RECOMMENDED, "smart_model": "",
               "num_ctx": 4096, "why": "видеокарты NVIDIA нет: модель работает на процессоре, лучше лёгкая"}
    rec.update({"keep_alive": "10m", "num_predict": 400, "temperature": 0.3})
    return rec
