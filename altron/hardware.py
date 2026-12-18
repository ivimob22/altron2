"""Железо этого компьютера: видеокарта (VRAM), оперативная память и влезет ли в них модель.

Видеокарту NVIDIA меряем через NVML (пакет nvidia-ml-py, если установлен: без отдельного процесса)
или через nvidia-smi (он ставится вместе с драйвером). Других видеокарт
Альтрон не измеряет: тогда считает только по оперативной памяти и честно говорит, что про
видеопамять ничего не знает.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable

GiB = 2**30
MiB = 2**20
# Сколько памяти занимает «голова» модели на каждый токен контекста (кэш ключей и значений)
# у моделей 4–9B с GQA, с запасом. У Qwen 3.5 с гибридным вниманием на деле меньше.
KV_BYTES_PER_TOKEN = int(0.15 * MiB)
RUNTIME_OVERHEAD = int(0.9 * GiB)  # CUDA, рабочие буферы и проектор картинок: с запасом, чтобы не обещать лишнего
VRAM_HEADROOM = int(0.3 * GiB)     # Windows и браузер тоже рисуют на видеокарте
RAM_RESERVE = int(2 * GiB)         # системе и самому Альтрону должно остаться


@dataclass(frozen=True)
class Gpu:
    name: str
    total: int  # байты
    used: int
    free: int
    util: int | None = None  # загрузка видеокарты, %


@dataclass(frozen=True)
class Memory:
    total: int
    available: int


@dataclass(frozen=True)
class Fit:
    """Влезет ли модель: gpu — целиком в видеокарту, partial — часть слоёв на процессоре,
    cpu — видеокарты нет, но в оперативную память влезает, no — не влезет, unknown — не измерить."""
    verdict: str
    need: int
    gpu_free: int | None
    ram_free: int | None
    message: str

    @property
    def ok(self) -> bool:
        return self.verdict in ("gpu", "partial", "cpu", "unknown")


def gb(n: int | float | None) -> str:
    return "?" if n is None else f"{n / GiB:.1f}".replace(".", ",")


# ---------- видеокарта ----------
def _nvidia_smi() -> str | None:
    exe = shutil.which("nvidia-smi")
    if exe:
        return exe
    if os.name == "nt":
        for p in (os.path.expandvars(r"%SystemRoot%\System32\nvidia-smi.exe"),
                  os.path.expandvars(r"%ProgramFiles%\NVIDIA Corporation\NVSMI\nvidia-smi.exe")):
            if os.path.exists(p):
                return p
    return None


def _num(x: str) -> float | None:
    try:
        return float(x)
    except ValueError:
        return None


def parse_nvidia_smi(text: str) -> list[Gpu]:
    """Строки «NVIDIA GeForce RTX 4060, 8188, 1032, 6950[, 37]» (МиБ[, загрузка %]) → список видеокарт."""
    out = []
    for line in text.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        na = bool(parts) and "N/A" in parts[-1].upper()   # загрузку драйвер может не сообщать: «[N/A]»
        if na:
            parts = parts[:-1]
        nums = 0
        while nums < min(4, len(parts) - 1) and _num(parts[-1 - nums]) is not None:
            nums += 1
        if nums < 3:
            continue
        vals = [_num(x) for x in parts[len(parts) - nums:]]
        util = int(vals.pop()) if nums == 4 and not na else None
        if nums == 4 and na:  # имя кончалось числом — вернуть его в имя
            nums, vals = 3, vals[1:]
        total, used, free = (int(v) * MiB for v in vals)
        out.append(Gpu(", ".join(parts[:len(parts) - nums]), total, used, free, util))
    return out


def _nvml_gpus() -> list[Gpu] | None:
    """Через NVML (nvidia-ml-py): быстро и без отдельного процесса. None — NVML нет."""
    try:
        import pynvml  # noqa: PLC0415
    except ImportError:
        return None
    try:
        pynvml.nvmlInit()
        out = []
        for i in range(pynvml.nvmlDeviceGetCount()):
            h = pynvml.nvmlDeviceGetHandleByIndex(i)
            name = pynvml.nvmlDeviceGetName(h)
            mem = pynvml.nvmlDeviceGetMemoryInfo(h)
            try:
                util = int(pynvml.nvmlDeviceGetUtilizationRates(h).gpu)
            except Exception:  # noqa: BLE001
                util = None
            out.append(Gpu(name.decode() if isinstance(name, bytes) else str(name),
                           int(mem.total), int(mem.used), int(mem.free), util))
        return out
    except Exception:  # noqa: BLE001 — нет драйвера или видеокарта не NVIDIA
        return None


_gpu_cache: tuple[float, list[Gpu]] = (0.0, [])
_gpu_lock = threading.Lock()


def gpus(max_age: float = 3.0, run: Callable = subprocess.run) -> list[Gpu]:
    """Видеокарты NVIDIA и их память. Пусто — nvidia-smi нет (другая видеокарта или нет драйвера)."""
    global _gpu_cache
    with _gpu_lock:
        if time.monotonic() - _gpu_cache[0] < max_age:
            return _gpu_cache[1]
        found: list[Gpu] = []
        nvml = _nvml_gpus() if run is subprocess.run else None
        exe = None if nvml is not None else _nvidia_smi()
        if nvml is not None:
            found = nvml
        elif exe:
            try:
                res = run([exe, "--query-gpu=name,memory.total,memory.used,memory.free,utilization.gpu",
                           "--format=csv,noheader,nounits"], capture_output=True, timeout=5, check=False,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if res.returncode == 0:
                    found = parse_nvidia_smi(res.stdout.decode("utf-8", errors="replace")
                                             if isinstance(res.stdout, bytes) else res.stdout)
            except (OSError, subprocess.SubprocessError):
                found = []
        _gpu_cache = (time.monotonic(), found)
        return found


def memory() -> Memory | None:
    try:
        import psutil
    except ImportError:
        return None
    vm = psutil.virtual_memory()
    return Memory(vm.total, vm.available)


# ---------- влезет ли модель ----------
def estimate_need(model_bytes: int, num_ctx: int) -> int:
    """Память для модели: веса + кэш контекста + рабочие буферы."""
    return int(model_bytes + max(0, num_ctx) * KV_BYTES_PER_TOKEN + RUNTIME_OVERHEAD)


def check_fit(model_bytes: int | None, num_ctx: int, *, gpu_list: list[Gpu] | None = None,
              mem: Memory | None = None, reclaimable_vram: int = 0) -> Fit:
    """Оценить, поместится ли модель. reclaimable_vram — видеопамять, которую сейчас держат другие
    модели Ollama: её Ollama освободит сама, если новой модели не хватит места."""
    if not model_bytes:
        return Fit("unknown", 0, None, None, "размер модели неизвестен")
    need = estimate_need(model_bytes, num_ctx)
    ram_free = mem.available if mem else None
    gpu_free = None
    if gpu_list:
        gpu_free = max(0, sum(g.free for g in gpu_list) + reclaimable_vram - VRAM_HEADROOM)
    if gpu_free is not None and need <= gpu_free:
        return Fit("gpu", need, gpu_free, ram_free,
                   f"целиком в видеокарте: нужно ≈{gb(need)} ГБ, свободно {gb(gpu_free)} ГБ")
    usable_ram = None if ram_free is None else max(0, ram_free - RAM_RESERVE)
    if gpu_free is not None:
        if usable_ram is None or need <= gpu_free + usable_ram:
            return Fit("partial", need, gpu_free, ram_free,
                       f"в видеокарту целиком не влезает (нужно ≈{gb(need)} ГБ, свободно {gb(gpu_free)} ГБ): "
                       "часть слоёв пойдёт на процессор — ответы будут медленнее")
        return Fit("no", need, gpu_free, ram_free,
                   f"не хватает памяти: нужно ≈{gb(need)} ГБ, свободно {gb(gpu_free)} ГБ видеопамяти "
                   f"и {gb(usable_ram)} ГБ оперативной")
    if usable_ram is None:
        return Fit("unknown", need, None, None, f"нужно ≈{gb(need)} ГБ; сколько свободно — не измерить")
    if need <= usable_ram:
        return Fit("cpu", need, None, ram_free,
                   f"видеокарта NVIDIA не найдена: модель пойдёт на процессор (нужно ≈{gb(need)} ГБ, "
                   f"свободно {gb(usable_ram)} ГБ оперативной) — медленно")
    return Fit("no", need, None, ram_free,
               f"не хватает памяти: нужно ≈{gb(need)} ГБ, свободно {gb(usable_ram)} ГБ оперативной")


def summary() -> dict:
    """Короткая сводка для окна настроек и doctor."""
    mem = memory()
    return {
        "gpus": [{"name": g.name, "total": g.total, "used": g.used, "free": g.free, "util": g.util} for g in gpus()],
        "ram": {"total": mem.total, "available": mem.available} if mem else None,
    }
