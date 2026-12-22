"""Обучение JARVIS MiniBrain. Нужен PyTorch (requirements-training.txt); работает на процессоре и на CUDA.

Сеть каждый раз учится с нуля на всём датасете: это занимает около минуты, зато старые команды не забываются,
когда добавляются новые. Учится она только на выборке train; лучшие веса, температуру и порог уверенности выбирает
validation; на test модель лишь оценивается — эти числа и показываются как качество.

Во время обучения фразы немного меняются: одна программа, город или песня подставляется вместо другой, появляются
опечатки, пропадают слова. Так сеть учится понимать команду, а не заучивать примеры.
"""
from __future__ import annotations

import datetime as dt
import math
import os
import random
import re
import shutil
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from .dataset import Dataset, DatasetError, Example, load_control
from .registry import BASE, Registry
from .textproc import featurize, words

Progress = Callable[[dict], None]
MIN_PER_INTENT = 3
WORSE_BY = 0.02        # новая версия хуже прежней на проверочной выборке больше чем на 2 п. п. — сама не включится
VOWELS, CONSONANTS = "аеиоуыяюэ", "бвгджзклмнпрстфхцчш"
LETTERS = "абвгдежзийклмнопрстуфхцчшщъыьэюя"


class TrainingError(RuntimeError):
    """Обучить не получилось — причина понятна человеку."""


@dataclass
class Options:
    epochs: int = 45
    patience: int = 12
    batch: int = 64
    lr: float = 2e-3
    weight_decay: float = 0.02
    smoothing: float = 0.02
    seed: int = 7
    device: str = "auto"         # auto — видеокарта, если PyTorch её видит, иначе процессор


def pick_device(want: str) -> str:
    try:
        import torch  # noqa: PLC0415
    except ImportError:
        raise TrainingError("для обучения нужен PyTorch: pip install -r requirements-training.txt") from None
    if want not in ("auto", "cpu", "cuda"):
        raise TrainingError("device: auto, cpu или cuda")
    if want == "cpu":
        return "cpu"
    if torch.cuda.is_available():
        return "cuda"
    if want == "cuda":
        raise TrainingError("PyTorch не видит CUDA: установлена сборка для процессора или нет драйвера NVIDIA. "
                            "Обучение работает и на процессоре (device: auto)")
    return "cpu"


# ---------- изменение фраз при обучении ----------
class Augmenter:
    def __init__(self, examples: list[Example], dataset: Dataset, rng: random.Random):
        self.rng = rng
        self.examples = examples
        self.pools: list[list[str]] = []           # чем можно заменить название в примере
        self.parts: list[tuple[str, str] | None] = []
        lists = {k: [" ".join(words(v)) for v in vals] for k, vals in dataset.entities.items()}
        intents = dataset.intents
        for e in examples:
            text, found, pool = " ".join(words(e.text)), None, []
            for kind in intents.get(e.intent, {}).get("entities") or []:
                for value in sorted(lists.get(kind) or [], key=len, reverse=True):
                    m = re.search(rf"(?<!\w){re.escape(value)}(?!\w)", text) if value else None
                    if m:
                        found, pool = (text[:m.start()], text[m.end():]), lists[kind]
                        break
                if found:
                    break
            self.parts.append(found)
            self.pools.append(pool)

    def nonsense(self) -> str:
        """Слово, которого нет: чтобы незнакомое название программы или бессмыслица не сбивали сеть."""
        r = self.rng
        return "".join(r.choice(CONSONANTS) + r.choice(VOWELS) + (r.choice(CONSONANTS) if r.random() < 0.35 else "")
                       for _ in range(r.randint(1, 4)))

    def typo(self, text: str) -> str:
        r = self.rng
        i = r.randrange(len(text))
        if text[i] == " " or len(text) < 5:
            return text
        kind = r.randrange(4)
        if kind == 0:
            return text[:i] + text[i + 1:]
        if kind == 1:
            return text[:i] + r.choice(LETTERS) + text[i + 1:]
        if kind == 2:
            return text[:i] + text[i] + text[i:]
        return text[:i] + text[i + 1:i + 2] + text[i] + text[i + 2:]

    def variant(self, i: int) -> str:
        r = self.rng
        text = self.examples[i].text
        if self.parts[i] and r.random() < 0.6:
            before, after = self.parts[i]
            name = self.nonsense() if r.random() < 0.15 else r.choice(self.pools[i])
            text = f"{before}{name}{after}"
        if r.random() < 0.15:
            text = self.typo(text)
        ws = text.split()
        if len(ws) > 3 and r.random() < 0.1:
            ws.pop(r.randrange(1, len(ws)))     # первое слово чаще всего и есть команда
            text = " ".join(ws)
        if r.random() < 0.06:
            text = f"{text} пожалуйста" if r.random() < 0.6 else f"пожалуйста {text}"
        return text

    def gibberish(self) -> str:
        return " ".join(self.nonsense() for _ in range(self.rng.randint(1, 6)))


# ---------- само обучение ----------
def fit(dataset: Dataset, opts: Options, progress: Progress = lambda ev: None) -> tuple[dict, list[str], dict]:
    """Обучить сеть. Возвращает (веса, намерения, сведения об обучении)."""
    device = pick_device(opts.device)
    import torch  # noqa: PLC0415
    from torch import nn  # noqa: PLC0415

    from .model import DEFAULT_ARCH, IntentNet, batch_ids  # noqa: PLC0415

    if device == "cpu":            # сеть маленькая: больше двух потоков почти не ускоряют, но мешают остальным программам
        torch.set_num_threads(min(2, os.cpu_count() or 1))
    train, val = dataset.examples("train"), dataset.examples("validation")
    counts = {n: 0 for n in dataset.intents}
    for e in train:
        counts[e.intent] += 1
    # Намерение без примеров не ломает обучение: оно просто ещё не известно сети.
    few = [n for n, c in counts.items() if 0 < c < MIN_PER_INTENT]
    if few:
        raise TrainingError(f"мало примеров для обучения (нужно хотя бы {MIN_PER_INTENT}): " + ", ".join(few))
    labels = [n for n, c in counts.items() if c]
    if len(labels) < 2:
        raise TrainingError("в датасете нужны хотя бы два намерения с примерами")
    index = {n: i for i, n in enumerate(labels)}
    val = [e for e in val if e.intent in index]

    random.seed(opts.seed)
    torch.manual_seed(opts.seed)
    rng = random.Random(opts.seed)
    buckets = DEFAULT_ARCH["buckets"]
    net = IntentNet(len(labels)).to(device)
    # Редкие намерения чуть весомее: иначе сеть подыгрывала бы самым частым.
    weight = torch.tensor([1 / math.sqrt(counts[n]) for n in labels], device=device)
    loss_fn = nn.CrossEntropyLoss(weight=weight / weight.mean(), label_smoothing=opts.smoothing)
    opt = torch.optim.AdamW(net.parameters(), lr=opts.lr, weight_decay=opts.weight_decay)
    aug = Augmenter(train, dataset, rng)
    unknown = index.get("UNKNOWN_INTENT")
    noise = len(train) // 20 if unknown is not None else 0
    steps = max(1, math.ceil((len(train) + noise) / opts.batch))
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=opts.lr * 2, epochs=opts.epochs, steps_per_epoch=steps)
    val_x = batch_ids([featurize(e.text, buckets) for e in val]).to(device) if val else None
    val_y = torch.tensor([index[e.intent] for e in val], device=device) if val else None

    best: dict[str, Any] | None = None
    best_loss, best_epoch, started = float("inf"), 0, time.monotonic()
    epoch = 0
    for epoch in range(1, opts.epochs + 1):
        rows = [(aug.variant(i), index[e.intent]) for i, e in enumerate(train)]
        rows += [(aug.gibberish(), unknown) for _ in range(noise)]
        rows = [(f, y) for f, y in ((featurize(t, buckets), y) for t, y in rows) if f]
        rng.shuffle(rows)
        net.train()
        total = 0.0
        for s in range(0, len(rows), opts.batch):
            part = rows[s:s + opts.batch]
            x = batch_ids([f for f, _ in part]).to(device)
            y = torch.tensor([y for _, y in part], device=device)
            opt.zero_grad()
            loss = loss_fn(net(x), y)
            loss.backward()
            nn.utils.clip_grad_norm_(net.parameters(), 5.0)
            opt.step()
            if sched.last_epoch < sched.total_steps - 1:
                sched.step()
            total += loss.item() * len(part)
        net.forget_untouched()
        net.eval()
        ev = {"type": "epoch", "epoch": epoch, "epochs": opts.epochs, "loss": round(total / len(rows), 4)}
        if val_x is not None:
            with torch.inference_mode():
                out = net(val_x)
                vloss = nn.functional.cross_entropy(out, val_y).item()
                ev |= {"val_loss": round(vloss, 4), "val_accuracy": round((out.argmax(1) == val_y).float().mean().item(), 4)}
        else:
            vloss = -epoch      # проверять не на чем — берём последнюю эпоху
        if vloss < best_loss:
            best_loss, best_epoch = vloss, epoch
            best = {k: v.detach().clone() for k, v in net.state_dict().items()}
        progress(ev)
        if epoch - best_epoch >= opts.patience:
            break
    assert best is not None
    net.load_state_dict(best)
    info = {"device": torch.cuda.get_device_name(0) if device == "cuda" else "cpu", "epochs": epoch, "best_epoch": best_epoch,
            "seconds": round(time.monotonic() - started, 1), "torch": torch.__version__.split("+")[0],
            "parameters": sum(p.numel() for p in net.parameters())}
    return net.to_arrays(), labels, {**info, "arch": net.arch}


def calibrate(logits: Any, truth: list[int]) -> float:
    """Температура: чтобы уверенность 90% и правда означала около 90% верных ответов."""
    import numpy as np  # noqa: PLC0415

    best, best_nll = 1.0, float("inf")
    for t in np.arange(0.5, 3.01, 0.05):
        z = logits / t
        z = z - z.max(1, keepdims=True)
        logp = z - np.log(np.exp(z).sum(1, keepdims=True))
        nll = -logp[np.arange(len(truth)), truth].mean()
        if nll < best_nll - 1e-6:
            best, best_nll = float(t), nll
    return round(best, 2)


def pick_threshold(clf: Any, val: list[Example]) -> float:
    """Порог уверенности: лишнее действие хуже, чем переспросить (в 5 раз). Среди равных — самый строгий."""
    from .evaluator import NOT_COMMANDS  # noqa: PLC0415

    rows = [(e.intent, clf.predict(e.text)) for e in val]
    best, best_cost = 0.7, float("inf")
    for t in [x / 100 for x in range(50, 91, 5)]:
        cost = 0
        for truth, p in rows:
            took = p.intent not in NOT_COMMANDS and p.confidence >= t
            cost += 5 if took and p.intent != truth else 1 if not took and truth not in NOT_COMMANDS else 0
        if cost <= best_cost:
            best, best_cost = t, cost
    return best


def build(dataset: Dataset, folder: Path, opts: Options, progress: Progress = lambda ev: None) -> dict:
    """Обучить, откалибровать, оценить и записать модель в папку. Возвращает её описание (model.json)."""
    import numpy as np  # noqa: PLC0415

    from .classifier import Classifier, save_model  # noqa: PLC0415
    from .evaluator import evaluate, summary  # noqa: PLC0415

    arrays, labels, info = fit(dataset, opts, progress)
    arch = info.pop("arch")
    examples = dataset.examples()
    meta = {"created": dt.datetime.now().isoformat(timespec="seconds"), "labels": labels, "arch": arch, "temperature": 1.0,
            "threshold": 0.7, "dataset": dataset.digest(), "trained_on": info, "options": asdict(opts),
            "examples": {"total": len(examples), **{s: sum(e.split == s for e in examples) for s in ("train", "validation", "test")}}}
    save_model(folder, arrays, meta)
    progress({"type": "stage", "stage": "evaluate"})
    clf = Classifier(folder)                       # дальше — та же сеть на numpy, что будет работать в Джарвисе
    val = [e for e in examples if e.split == "validation" and e.intent in labels]
    if len(val) >= 20:
        meta["temperature"] = clf.temperature = calibrate(np.stack([clf.logits(e.text) for e in val]),
                                                          [labels.index(e.intent) for e in val])
        meta["threshold"] = clf.threshold = pick_threshold(clf, val)
    meta["metrics"] = {"validation": summary(evaluate(clf, val)),
                       "test": summary(evaluate(clf, [e for e in examples if e.split == "test"])),
                       "control": summary(evaluate(clf, load_control()))}
    save_model(folder, arrays, meta)
    return meta


def train_version(dataset: Dataset, registry: Registry, opts: Options | None = None,
                  progress: Progress = lambda ev: None, activate: bool | None = None) -> dict:
    """Новая версия модели. Включается сама, если не хуже работающей больше чем на WORSE_BY (activate=None)."""
    from .classifier import Classifier, ModelError  # noqa: PLC0415
    from .evaluator import evaluate  # noqa: PLC0415

    registry.home.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".training-", dir=registry.home))
    try:
        meta = build(dataset, tmp, opts or Options(), progress)
        val = dataset.examples("validation")
        new_acc, old_acc, prev = evaluate(Classifier(tmp), val)["accuracy"], None, registry.active()
        try:
            old_acc = evaluate(Classifier(registry.path(prev)), val)["accuracy"]
        except ModelError:
            pass                                      # прежней модели нет или она сломана — сравнивать не с чем
        worse = old_acc is not None and new_acc is not None and new_acc < old_acc - WORSE_BY
        vid = registry.commit(tmp)
    except (DatasetError, TrainingError):
        raise
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
    on = (not worse) if activate is None else activate
    if on:
        registry.activate(vid)
    return {"version": vid, "activated": on, "worse": worse, "previous": prev,
            "validation": {"new": new_acc, "old": old_acc}, "meta": meta}


def train_base(dataset: Dataset, registry: Registry, opts: Options | None = None, progress: Progress = lambda ev: None) -> dict:
    """Заводская модель models/base (для разработчиков): без личных примеров хозяина."""
    folder = registry.builtin / BASE
    tmp = registry.builtin / f".{BASE}-new"
    shutil.rmtree(tmp, ignore_errors=True)
    meta = build(dataset, tmp, opts or Options(), progress)
    shutil.rmtree(folder, ignore_errors=True)
    tmp.rename(folder)
    return meta
