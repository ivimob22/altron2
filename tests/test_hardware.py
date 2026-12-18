"""Видеокарта, память и «влезет ли модель» — на цифрах RTX 4060 8 ГБ и 16 ГБ оперативной."""
from __future__ import annotations

import subprocess

from altron import hardware
from altron.hardware import GiB, MiB, Gpu, Memory, check_fit, parse_nvidia_smi

RTX_4060 = [Gpu("NVIDIA GeForce RTX 4060", 8188 * MiB, 900 * MiB, 7288 * MiB)]
RAM = Memory(16 * GiB, 9 * GiB)


def test_nvidia_smi_output_is_parsed():
    gpus = parse_nvidia_smi("NVIDIA GeForce RTX 4060, 8188, 1032, 6950\nмусор\n")
    assert gpus == [Gpu("NVIDIA GeForce RTX 4060", 8188 * MiB, 1032 * MiB, 6950 * MiB)]
    # с загрузкой видеокарты (utilization.gpu) и «[N/A]», как пишут некоторые драйверы
    assert parse_nvidia_smi("RTX 4060, 8188, 1032, 6950, 37")[0].util == 37
    assert parse_nvidia_smi("RTX 4060, 8188, 1032, 6950, [N/A]")[0].util is None


def test_gpus_without_nvidia_smi_is_empty(monkeypatch):
    monkeypatch.setattr(hardware, "_nvidia_smi", lambda: None)
    monkeypatch.setattr(hardware, "_gpu_cache", (0.0, []))
    assert hardware.gpus(max_age=0) == []

    def fake_run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, b"NVIDIA GeForce RTX 4060, 8188, 900, 7288\n", b"")
    monkeypatch.setattr(hardware, "_nvidia_smi", lambda: "nvidia-smi")
    assert hardware.gpus(max_age=0, run=fake_run) == RTX_4060


def test_4b_fits_in_rtx_4060_and_9b_does_not():
    small = check_fit(int(3.1 * GiB), 4096, gpu_list=RTX_4060, mem=RAM)
    assert small.verdict == "gpu" and small.ok
    big = check_fit(int(6.1 * GiB), 4096, gpu_list=RTX_4060, mem=RAM)
    assert big.verdict == "partial" and big.ok and "процессор" in big.message
    # видеокарту занимает 9B: для 4B её освободит сама Ollama
    busy = [Gpu("x", 8 * GiB, int(6.5 * GiB), int(1.5 * GiB))]
    assert check_fit(int(3.1 * GiB), 4096, gpu_list=busy, mem=RAM).verdict == "partial"
    assert check_fit(int(3.1 * GiB), 4096, gpu_list=busy, mem=RAM, reclaimable_vram=6 * GiB).verdict == "gpu"
    # даже на пустой 8 ГБ видеокарте 9B целиком не обещаем
    empty = [Gpu("x", 8 * GiB, int(0.3 * GiB), int(7.7 * GiB))]
    assert check_fit(int(6.1 * GiB), 4096, gpu_list=empty, mem=RAM).verdict == "partial"


def test_no_gpu_and_no_memory():
    assert check_fit(int(3.1 * GiB), 4096, gpu_list=[], mem=RAM).verdict == "cpu"
    tight = check_fit(int(6.1 * GiB), 4096, gpu_list=[], mem=Memory(16 * GiB, 5 * GiB))
    assert tight.verdict == "no" and not tight.ok
    assert check_fit(None, 4096).verdict == "unknown"
