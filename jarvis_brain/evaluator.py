"""Оценка модели: точность, путаница намерений и список ошибок. Считает та же сеть, что работает в Джарвисе."""
from __future__ import annotations

from collections import Counter
from typing import Any, Iterable

from .classifier import Classifier, Prediction
from .dataset import Example

NOT_COMMANDS = {"GENERAL_QUESTION", "UNKNOWN_INTENT"}    # ничего не выполняют: отвечает большая модель


def accepted(p: Prediction, threshold: float) -> bool:
    """Выполнит ли Джарвис команду сам: это команда и сеть уверена."""
    return p.intent not in NOT_COMMANDS and p.confidence >= threshold


def evaluate(clf: Classifier, examples: Iterable[Example], threshold: float | None = None) -> dict[str, Any]:
    t = clf.threshold if threshold is None else threshold
    rows = [(e, clf.predict(e.text)) for e in examples]
    n = len(rows)
    tp, fp, fn, total = Counter(), Counter(), Counter(), Counter()
    confusion: Counter = Counter()
    errors = []
    commands = done = wrong = 0
    for e, p in rows:
        total[e.intent] += 1
        took = accepted(p, t)
        commands += e.intent not in NOT_COMMANDS
        done += took and p.intent == e.intent
        wrong += took and p.intent != e.intent
        if p.intent == e.intent:
            tp[e.intent] += 1
            continue
        fp[p.intent] += 1
        fn[e.intent] += 1
        confusion[(e.intent, p.intent)] += 1
        errors.append({"text": e.text, "intent": e.intent, "predicted": p.intent,
                       "confidence": round(p.confidence, 4), "executed": took})
    per = {}
    for name in sorted(total):
        precision = tp[name] / (tp[name] + fp[name]) if tp[name] + fp[name] else 0.0
        recall = tp[name] / total[name]
        per[name] = {"n": total[name], "precision": round(precision, 4), "recall": round(recall, 4),
                     "f1": round(2 * precision * recall / (precision + recall), 4) if precision + recall else 0.0}
    errors.sort(key=lambda x: (not x["executed"], -x["confidence"]))
    return {
        "n": n, "correct": sum(tp.values()), "accuracy": round(sum(tp.values()) / n, 4) if n else None,
        "macro_f1": round(sum(v["f1"] for v in per.values()) / len(per), 4) if per else None,
        "threshold": t,
        "commands": commands,                       # фраз-команд в выборке
        "commands_done": done,                      # распознаны верно и уверенно — выполнит сам
        "wrong_actions": wrong,                     # уверенно, но неверно — сделал бы не то
        "per_intent": per,
        "confusion": [{"intent": a, "predicted": b, "count": c} for (a, b), c in confusion.most_common()],
        "errors": errors,
    }


def summary(report: dict[str, Any]) -> dict[str, Any]:
    """Главные числа без списков — для файла модели и таблицы версий."""
    return {k: report[k] for k in ("n", "correct", "accuracy", "macro_f1", "commands", "commands_done", "wrong_actions")}


def format_report(title: str, r: dict[str, Any], errors: int = 15) -> str:
    """Отчёт для терминала."""
    if not r["n"]:
        return f"{title}: примеров нет — оценивать нечего."
    lines = [f"{title}: {r['n']} фраз",
             f"  точность            {r['accuracy']:.1%} ({r['correct']} из {r['n']}), macro-F1 {r['macro_f1']:.3f}",
             f"  команды выполнит сам {r['commands_done']} из {r['commands']} (порог уверенности {r['threshold']:.2f})",
             f"  сделает не то        {r['wrong_actions']}"]
    weak = sorted(((k, v) for k, v in r["per_intent"].items() if v["f1"] < 0.9), key=lambda x: x[1]["f1"])
    if weak:
        lines.append("  слабые намерения: " + ", ".join(f"{k} F1={v['f1']:.2f} (n={v['n']})" for k, v in weak[:8]))
    if r["errors"]:
        lines.append(f"  ошибки ({len(r['errors'])}):")
        lines += [f"    {'!' if e['executed'] else ' '} «{e['text']}» — {e['intent']}, сеть: {e['predicted']} "
                  f"({e['confidence']:.0%})" for e in r["errors"][:errors]]
        if len(r["errors"]) > errors:
            lines.append(f"    … и ещё {len(r['errors']) - errors}")
    return "\n".join(lines)
