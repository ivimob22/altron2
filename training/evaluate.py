"""JARVIS Training System: проверка и версии JARVIS MiniBrain. PyTorch не нужен.

    python training/evaluate.py                             # точность и ошибки действующей версии
    python training/evaluate.py --phrase "открой браузер"   # как модель поймёт фразу (ничего не выполняется)
    python training/evaluate.py --versions                  # все версии
    python training/evaluate.py --rollback                  # вернуться к предыдущей версии
    python training/evaluate.py --activate v0002            # включить выбранную
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvis_brain.classifier import Classifier, ModelError  # noqa: E402
from jarvis_brain.dataset import Dataset, DatasetError, load_control  # noqa: E402
from jarvis_brain.evaluator import evaluate, format_report  # noqa: E402
from jarvis_brain.registry import Registry  # noqa: E402

TITLES = {"validation": "Проверочная выборка (по ней выбирались веса и порог)", "test": "Тестовая выборка (в обучении не участвует)",
          "control": "Контрольный набор (фразы вне датасета)"}


def main(argv: list[str] | None = None) -> int:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, help="папка своих примеров и версий (по умолчанию data/minibrain Джарвиса)")
    ap.add_argument("--version", help="какую версию проверить (по умолчанию действующую)")
    ap.add_argument("--phrase", nargs="+", help="проверить фразы, ничего не выполняя")
    ap.add_argument("--errors", type=int, default=15, help="сколько ошибок показать")
    ap.add_argument("--json", action="store_true", help="полный отчёт в JSON")
    ap.add_argument("--versions", action="store_true", help="список версий")
    ap.add_argument("--activate", metavar="ВЕРСИЯ", help="включить версию")
    ap.add_argument("--rollback", action="store_true", help="вернуться к предыдущей версии")
    a = ap.parse_args(argv)
    try:
        if a.data is None:
            from altron import config  # noqa: PLC0415

            a.data = config.load().data_dir / "minibrain"
        registry = Registry(a.data.resolve())
        if a.rollback:
            print(f"Работает версия {registry.rollback()}.")
            return 0
        if a.activate:
            print(f"Работает версия {registry.activate(a.activate)}.")
            return 0
        if a.versions:
            for v in registry.versions():
                t = (v["metrics"] or {}).get("test") or {}
                print(f"{'▶' if v['active'] else ' '} {v['id']:<6} {(v['created'] or '')[:16].replace('T', ' ')}  "
                      f"примеров {(v['examples'] or {}).get('total', '?')}, тест "
                      + (f"{t['accuracy']:.1%} ({t['correct']} из {t['n']})" if t.get("n") else "—"))
            return 0
        vid = a.version or registry.active()
        clf = Classifier(registry.path(vid))
        if a.phrase:
            for text in a.phrase:
                p = clf.predict(text)
                rest = ", ".join(f"{n} {c:.1%}" for n, c in p.top[1:])
                sure = "уверен" if p.confidence >= clf.threshold else f"не уверен (порог {clf.threshold:.0%})"
                print(f"«{text}» → {p.intent} {p.confidence:.1%}, {sure}; ещё: {rest}; {p.ms:.2f} мс")
            return 0
        dataset = Dataset(user=a.data.resolve() / "dataset.json")
        reports = {k: evaluate(clf, load_control() if k == "control" else dataset.examples(k)) for k in TITLES}
        if a.json:
            print(json.dumps({"version": vid, **reports}, ensure_ascii=False, indent=1))
            return 0
        print(f"Версия {vid}\n")
        print("\n\n".join(format_report(TITLES[k], r, a.errors) for k, r in reports.items()))
        return 0
    except (ModelError, DatasetError, OSError) as e:
        print(f"❌ {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
