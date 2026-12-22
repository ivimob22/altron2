"""Нейросеть JARVIS MiniBrain на PyTorch. Нужна только для обучения (и для работы на CUDA, если её выбрали).

    буквенные куски слова → среднее их векторов = вектор слова
    векторы слов → свёртки по 1, 2 и 3 словам подряд → самое сильное срабатывание каждого фильтра
    → скрытый слой → оценка каждого намерения

Свёртки видят порядок слов («как открыть браузер» — вопрос, «открой браузер» — команда), а таблица векторов
обучается с нуля на примерах: ни готовых языковых моделей, ни интернета не нужно.
"""
from __future__ import annotations

from typing import Any

import torch
from torch import nn

DEFAULT_ARCH: dict[str, Any] = {"buckets": 16384, "dim": 48, "filters": 64, "kernels": [1, 2, 3], "hidden": 96,
                                "dropout": 0.4}


class IntentNet(nn.Module):
    def __init__(self, n_labels: int, arch: dict[str, Any] | None = None):
        super().__init__()
        a = self.arch = {**DEFAULT_ARCH, **(arch or {})}
        self.embed = nn.Embedding(a["buckets"], a["dim"], padding_idx=0)
        nn.init.normal_(self.embed.weight, std=0.1)
        with torch.no_grad():
            self.embed.weight[0].zero_()
        self.convs = nn.ModuleList(nn.Conv1d(a["dim"], a["filters"], k, padding=k - 1) for k in a["kernels"])
        self.hidden = nn.Linear(a["filters"] * len(a["kernels"]), a["hidden"])
        self.out = nn.Linear(a["hidden"], n_labels)
        self.drop = nn.Dropout(a["dropout"])
        # Какие строки таблицы встречались при обучении: незнакомым кускам — нули, а не случайные числа.
        self.register_buffer("touched", torch.zeros(a["buckets"], dtype=torch.bool), persistent=False)

    def forward(self, ids: torch.Tensor) -> torch.Tensor:
        """ids: (фразы, слова, куски), 0 — пустое место. Возвращает оценки намерений (до softmax)."""
        if self.training:
            self.touched[ids.reshape(-1)] = True
        mask = ids != 0
        count = mask.sum(-1, keepdim=True)
        tokens = self.embed(ids).sum(2) / count.clamp(min=1)          # вектор слова
        length = (count.squeeze(-1) > 0).sum(1)                        # сколько слов во фразе
        x = tokens.transpose(1, 2)
        pooled = []
        for conv in self.convs:
            y = conv(x)
            k = conv.kernel_size[0]
            # Окна, целиком лежащие на добивке, не считаются: ответ не зависит от соседей по пачке.
            pos = torch.arange(y.shape[2], device=y.device)[None, :]
            y = y.masked_fill((pos >= (length[:, None] + k - 1))[:, None, :], float("-inf"))
            pooled.append(torch.relu(y.amax(2)))
        h = torch.relu(self.hidden(self.drop(torch.cat(pooled, 1))))
        return self.out(self.drop(h))

    def forget_untouched(self) -> None:
        with torch.no_grad():
            self.embed.weight[~self.touched] = 0

    # ---------- веса ↔ numpy: файл модели без pickle, его читает и лёгкая версия без PyTorch ----------
    def to_arrays(self) -> dict[str, Any]:
        out = {"embed": self.embed.weight, "hidden_w": self.hidden.weight, "hidden_b": self.hidden.bias,
               "out_w": self.out.weight, "out_b": self.out.bias}
        for k, conv in zip(self.arch["kernels"], self.convs):
            out[f"conv{k}_w"], out[f"conv{k}_b"] = conv.weight, conv.bias
        return {name: t.detach().cpu().numpy() for name, t in out.items()}

    def load_arrays(self, arrays: dict[str, Any]) -> "IntentNet":
        def put(param: torch.Tensor, name: str) -> None:
            param.copy_(torch.as_tensor(arrays[name], dtype=torch.float32))
        with torch.no_grad():
            put(self.embed.weight, "embed")
            put(self.hidden.weight, "hidden_w")
            put(self.hidden.bias, "hidden_b")
            put(self.out.weight, "out_w")
            put(self.out.bias, "out_b")
            for k, conv in zip(self.arch["kernels"], self.convs):
                put(conv.weight, f"conv{k}_w")
                put(conv.bias, f"conv{k}_b")
        return self


def batch_ids(features: list[list[tuple[int, ...]]]) -> torch.Tensor:
    """Признаки фраз → одна таблица (фразы, слова, куски), добитая нулями."""
    n_words = max(1, max((len(f) for f in features), default=1))
    n_parts = max(1, max((len(w) for f in features for w in f), default=1))
    ids = torch.zeros(len(features), n_words, n_parts, dtype=torch.long)
    for i, f in enumerate(features):
        for j, w in enumerate(f):
            ids[i, j, :len(w)] = torch.tensor(w)
    return ids
