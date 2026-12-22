"""JARVIS MiniBrain: фраза → решение.

Нейросеть называет намерение и уверенность, а здесь решается, можно ли выполнять: намерение должно быть из списка
известных действий, уверенность — не ниже порога, а сама фраза — одной ясной просьбой. Во всех остальных случаях
ничего не выполняется: фраза уходит большой модели или Джарвис честно говорит, что не понял.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from . import intents, slots
from .classifier import Classifier, Prediction
from .evaluator import NOT_COMMANDS
from .textproc import words

MAX_COMMAND_WORDS = 20                    # команда короче; длинный рассказ — не команда, даже если похож


@dataclass(frozen=True)
class Decision:
    text: str
    intent: str
    title: str
    confidence: float
    top: tuple[tuple[str, float], ...]
    threshold: float
    ms: float
    plan: Callable[[intents.Env], intents.Plan] | None    # что делать; None — не выполнять
    reason: str = ""                                       # почему не выполнять

    def public(self) -> dict[str, Any]:
        return {"text": self.text, "intent": self.intent, "title": self.title, "confidence": round(self.confidence, 4),
                "top": [{"intent": n, "confidence": round(p, 4)} for n, p in self.top], "threshold": self.threshold,
                "ms": round(self.ms, 2), "run": self.plan is not None, "reason": self.reason}


class MiniBrain:
    def __init__(self, classifier: Classifier, catalog: dict[str, dict]):
        """catalog — намерения датасета: названия и действия своих команд."""
        self.classifier, self.catalog = classifier, catalog

    def action(self, intent: str) -> Callable[[intents.Env], intents.Plan] | None:
        """Действие намерения. Незнакомое имя (например, удалённая команда) ничего не запускает."""
        info = self.catalog.get(intent)
        if info is None or intent in NOT_COMMANDS:
            return None
        if info.get("builtin"):
            return intents.HANDLERS.get(intent)
        return intents.custom_plan(info.get("action") or {}, info.get("title") or intent)

    def decide(self, text: str, threshold: float | None = None) -> Decision:
        p: Prediction = self.classifier.predict(text)
        limit = self.classifier.threshold if threshold is None else threshold
        plan, reason = self._check(text, p, limit)
        return Decision(text, p.intent, (self.catalog.get(p.intent) or {}).get("title") or p.intent, p.confidence, p.top,
                        limit, p.ms, plan, reason)

    def _check(self, text: str, p: Prediction, limit: float) -> tuple[Callable | None, str]:
        if p.intent in NOT_COMMANDS:
            return None, "это не команда" if p.intent == "GENERAL_QUESTION" else "фраза непонятна"
        if p.confidence < limit:
            return None, f"уверенность {p.confidence:.0%} ниже порога {limit:.0%}"
        run = self.action(p.intent)
        if run is None:
            return None, "для этого намерения нет действия"
        if len(words(text)) > MAX_COMMAND_WORDS and p.intent not in intents.FREE_TEXT:
            return None, "слишком длинная фраза для команды"
        if p.intent not in intents.FREE_TEXT and slots.negated(text):
            return None, "в просьбе отрицание"
        if p.intent in intents.FREE_TEXT and slots.negated(" ".join(slots.tidy(text).split()[:3])):
            return None, "в просьбе отрицание"
        if p.intent not in intents.ALLOW_COMPOUND and slots.compound(text) and not slots.joined(text, p.intent):
            return None, "в фразе несколько просьб"
        return run, ""
