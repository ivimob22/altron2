"""Работа обученной сети: фраза → намерение и уверенность.

Обычно считает numpy: сеть маленькая, ответ занимает доли миллисекунды, PyTorch не нужен, видеопамять остаётся
для Ollama. Если в настройках выбрана CUDA (minibrain.device: cuda) и PyTorch установлен — те же веса считает
видеокарта. Файлы модели — model.json и weights.npz: только числа, без pickle, поэтому чужая модель не может
выполнить код.
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from .registry import META, WEIGHTS, ModelError
from .textproc import featurize

FORMAT = 1
UNKNOWN = "UNKNOWN_INTENT"


@dataclass(frozen=True)
class Prediction:
    intent: str
    confidence: float
    top: tuple[tuple[str, float], ...]    # три самых вероятных намерения
    ms: float


def shapes(arch: dict[str, Any], n_labels: int) -> dict[str, tuple[int, ...]]:
    a = arch
    out = {"embed": (a["buckets"], a["dim"]), "hidden_w": (a["hidden"], a["filters"] * len(a["kernels"])),
           "hidden_b": (a["hidden"],), "out_w": (n_labels, a["hidden"]), "out_b": (n_labels,)}
    for k in a["kernels"]:
        out[f"conv{k}_w"], out[f"conv{k}_b"] = (a["filters"], a["dim"], k), (a["filters"],)
    return out


class NumpyNet:
    """Тот же расчёт, что в model.IntentNet.forward, для одной фразы (совпадение проверяет тест)."""

    device = "cpu"

    def __init__(self, arch: dict[str, Any], arrays: dict[str, np.ndarray]):
        self.arch = arch
        self.w = arrays
        # свёртка как умножение на матрицу: (фильтры, слова в окне × размер вектора)
        self.conv = {k: arrays[f"conv{k}_w"].transpose(0, 2, 1).reshape(arch["filters"], -1) for k in arch["kernels"]}

    def logits(self, features: list[tuple[int, ...]]) -> np.ndarray:
        w, dim = self.w, self.arch["dim"]
        tokens = np.stack([w["embed"][list(f)].mean(0) for f in features]) if features else np.zeros((1, dim), np.float32)
        pooled = []
        for k, conv in self.conv.items():
            pad = np.zeros((k - 1, dim), np.float32)
            x = np.concatenate([pad, tokens, pad]) if k > 1 else tokens
            windows = np.stack([x[i:i + k].reshape(-1) for i in range(len(x) - k + 1)])
            pooled.append(np.maximum((windows @ conv.T + w[f"conv{k}_b"]).max(0), 0))
        h = np.maximum(w["hidden_w"] @ np.concatenate(pooled) + w["hidden_b"], 0)
        return w["out_w"] @ h + w["out_b"]


class TorchNet:
    """Расчёт на PyTorch — для CUDA."""

    def __init__(self, arch: dict[str, Any], arrays: dict[str, np.ndarray], n_labels: int, device: str):
        import torch  # noqa: PLC0415

        from .model import IntentNet, batch_ids  # noqa: PLC0415

        self.torch, self.batch_ids, self.device = torch, batch_ids, device
        self.net = IntentNet(n_labels, arch).load_arrays(arrays).to(device).eval()

    def logits(self, features: list[tuple[int, ...]]) -> np.ndarray:
        with self.torch.inference_mode():
            return self.net(self.batch_ids([features]).to(self.device))[0].float().cpu().numpy()


def softmax(x: np.ndarray, temperature: float = 1.0) -> np.ndarray:
    z = np.asarray(x, dtype=np.float64) / temperature
    z = np.exp(z - z.max())
    return z / z.sum()


class Classifier:
    def __init__(self, folder: Path, device: str = "cpu"):
        self.folder = Path(folder)
        try:
            self.meta: dict[str, Any] = json.loads((self.folder / META).read_text(encoding="utf-8"))
            if self.meta.get("format") != FORMAT:
                raise ModelError(f"формат модели {self.meta.get('format')} не поддерживается")
            self.labels: list[str] = [str(x) for x in self.meta["labels"]]
            self.arch: dict[str, Any] = self.meta["arch"]
            with np.load(self.folder / WEIGHTS, allow_pickle=False) as z:
                arrays = {n: np.asarray(z[n], dtype=np.float32) for n in z.files}
            for name, shape in shapes(self.arch, len(self.labels)).items():
                if name not in arrays or arrays[name].shape != shape or not np.isfinite(arrays[name]).all():
                    raise ModelError(f"веса {name} повреждены")
            self.temperature = float(self.meta.get("temperature", 1.0))
            self.threshold = float(self.meta.get("threshold", 0.7))
            if not (self.temperature > 0 and math.isfinite(self.temperature)):
                raise ModelError("неверная temperature")
        except ModelError:
            raise
        except Exception as e:  # noqa: BLE001 — нет файла, битый zip, нет поля: причина одна — модель не прочитать
            raise ModelError(f"модель {self.folder.name} не читается: {type(e).__name__}: {e}") from None
        self.net: NumpyNet | TorchNet = (NumpyNet(self.arch, arrays) if device == "cpu"
                                         else TorchNet(self.arch, arrays, len(self.labels), device))

    @property
    def device(self) -> str:
        return self.net.device

    def logits(self, text: str) -> np.ndarray:
        return self.net.logits(featurize(text, self.arch["buckets"]))

    def predict(self, text: str) -> Prediction:
        started = time.perf_counter()
        features = featurize(text, self.arch["buckets"])
        if not features:                       # одни знаки или пусто — понимать нечего
            return Prediction(UNKNOWN, 1.0, ((UNKNOWN, 1.0),), 0.0)
        p = softmax(self.net.logits(features), self.temperature)
        best = np.argsort(-p)[:3]
        top = tuple((self.labels[i], float(p[i])) for i in best)
        return Prediction(top[0][0], top[0][1], top, (time.perf_counter() - started) * 1000)


def save_model(folder: Path, arrays: dict[str, np.ndarray], meta: dict[str, Any]) -> None:
    """Записать модель. Половинная точность: файл вдвое меньше, на ответах не сказывается."""
    folder.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(folder / WEIGHTS, **{k: np.asarray(v, dtype=np.float16) for k, v in arrays.items()})
    (folder / META).write_text(json.dumps({"format": FORMAT, **meta}, ensure_ascii=False, indent=1), encoding="utf-8")
