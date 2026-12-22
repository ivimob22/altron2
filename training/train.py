"""JARVIS Training System: обучение JARVIS MiniBrain из терминала.

    python training/train.py                                          # обучить новую версию на своём датасете
    python training/train.py --add OPEN_BROWSER "врубай интернетик"   # добавить фразы и обучить
    python training/train.py --add OPEN_BROWSER "…" --no-train        # только добавить фразы
    python training/train.py --device cuda                            # на видеокарте (нужен PyTorch с CUDA)

Новая версия сохраняется в data/minibrain/models и включается сама, если на проверочной выборке
точность не упала больше чем на 2 процентных пункта.
Прежние версии остаются: вернуться — python training/evaluate.py --rollback. Нужен PyTorch: requirements-training.txt.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvis_brain.dataset import Dataset, DatasetError  # noqa: E402
from jarvis_brain.registry import BASE, Registry  # noqa: E402


def default_data() -> Path:
    from altron import config  # noqa: PLC0415

    return config.load().data_dir / "minibrain"


def main(argv: list[str] | None = None) -> int:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, help="папка своих примеров и версий (по умолчанию data/minibrain Джарвиса)")
    ap.add_argument("--add", nargs="+", action="append", metavar=("НАМЕРЕНИЕ", "фраза"), default=[],
                    help="добавить фразы: сначала намерение, потом сами фразы в кавычках")
    ap.add_argument("--no-train", action="store_true", help="только добавить фразы, без обучения")
    ap.add_argument("--epochs", type=int, help="наибольшее число проходов по датасету (по умолчанию 45)")
    ap.add_argument("--seed", type=int, help="начальное число случайности (по умолчанию 7)")
    ap.add_argument("--device", choices=["auto", "cpu", "cuda"], default="auto")
    ap.add_argument("--activate", choices=["auto", "yes", "no"], default="auto",
                    help="включить новую версию: auto — если она не хуже прежней")
    ap.add_argument("--base", action="store_true", help="для разработчиков: заводская модель models/base без своих примеров")
    ap.add_argument("--progress", action="store_true", help="ход обучения строками JSON (для окна Джарвиса)")
    a = ap.parse_args(argv)

    def say(ev: dict) -> None:
        if a.progress:
            print(json.dumps(ev), flush=True)
        elif ev["type"] == "epoch":
            check = f", проверочная выборка {ev['val_accuracy']:.1%}" if "val_accuracy" in ev else ""
            print(f"  проход {ev['epoch']:>2} из {ev['epochs']}: ошибка {ev['loss']:.3f}{check}", flush=True)

    def fail(message: str) -> int:
        if a.progress:
            print(json.dumps({"type": "error", "message": message}), flush=True)
        else:
            print(f"❌ {message}", file=sys.stderr)
        return 1

    try:
        home = (a.data or default_data()).resolve()
        dataset = Dataset() if a.base else Dataset(user=home / "dataset.json")
        for intent, *texts in a.add:
            r = dataset.add(intent.upper(), texts)
            if not a.progress:
                print(f"{intent.upper()}: добавлено {len(r['added'])}" + (f", перенесено из других намерений {len(r['moved'])}" if r["moved"] else "")
                      + (f", уже есть или не подходит {len(r['skipped'])}" if r["skipped"] else ""))
        if a.no_train:
            return 0
        from jarvis_brain.trainer import Options, TrainingError, train_base, train_version  # noqa: PLC0415

        opts = Options(device=a.device)
        opts.epochs = a.epochs or opts.epochs
        opts.seed = opts.seed if a.seed is None else a.seed
        registry = Registry(home)
        if not a.progress:
            n = {s: len(dataset.examples(s)) for s in ("train", "validation", "test")}
            print(f"Датасет: {sum(n.values())} фраз — обучение {n['train']}, проверка {n['validation']}, тест {n['test']}")
        try:
            if a.base:
                r = {"version": BASE, "activated": True, "worse": False, "meta": train_base(dataset, registry, opts, say)}
            else:
                r = train_version(dataset, registry, opts, say, {"auto": None, "yes": True, "no": False}[a.activate])
        except TrainingError as e:
            return fail(str(e))
    except (DatasetError, OSError) as e:
        return fail(str(e))

    if a.progress:
        meta = r.pop("meta")
        say({"type": "done", **r, "metrics": meta["metrics"], "trained_on": meta["trained_on"], "examples": meta["examples"]})
        return 0
    m, info = r["meta"]["metrics"], r["meta"]["trained_on"]
    print(f"\nВерсия {r['version']}: {info['seconds']} с на {info['device']}, лучший проход {info['best_epoch']}")
    for key, title in (("validation", "проверочная выборка"), ("test", "тестовая выборка"), ("control", "контрольный набор")):
        s = m[key]
        if s["n"]:
            print(f"  {title}: точность {s['accuracy']:.1%} ({s['correct']} из {s['n']}), команд выполнит сам "
                  f"{s['commands_done']} из {s['commands']}, сделает не то {s['wrong_actions']}")
    if r["worse"]:
        print(f"На проверочной выборке новая версия хуже прежней ({r['validation']['new']:.1%} против {r['validation']['old']:.1%})."
              + ("" if r["activated"] else f" Работает прежняя: {r['previous']}."))
    if r["activated"] and not a.base:
        print("Новая версия включена. Вернуть прежнюю: python training/evaluate.py --rollback")
    elif not a.base and not r["worse"]:
        print(f"Включить: python training/evaluate.py --activate {r['version']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
