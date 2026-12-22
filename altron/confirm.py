"""Подтверждение хозяином потенциально опасных действий (закрыть чужое окно, нажать кнопку в программе,
отправить документ или снимок экрана внешней модели).

Инструмент спрашивает через ask(): в открытом окне Джарвиса появляется вопрос «Разрешить?», и
инструмент ждёт ответа. Ответить может только человек в окне (POST /api/confirm) — модель сама
себе разрешение дать не может. Если окно Джарвиса не открыто, просьба из Telegram или терминала,
или никто не ответил вовремя — действие не выполняется.
"""
from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Callable

TIMEOUT = 90.0


class Confirmations:
    def __init__(self, bus: Any):
        self.bus = bus
        self._lock = threading.Lock()
        self._pending: dict[str, dict] = {}

    def ask(self, text: str, timeout: float = TIMEOUT, stopped: Callable[[], bool] | None = None) -> tuple[bool, str]:
        """(разрешено ли, почему нет). Блокирует, пока человек не ответит или не выйдет время."""
        ok, why, _ = self.request("confirm", text, timeout=timeout, stopped=stopped)
        return ok, why

    def request(self, kind: str, text: str, payload: dict | None = None,
                timeout: float = TIMEOUT, stopped: Callable[[], bool] | None = None) -> tuple[bool, str, dict]:
        """Вопрос хозяину с подробностями: kind — вид карточки в окне (confirm — «Разрешить?»,
        docs — отправить документ модели, screenshot — снимок с просмотром и выбором области).
        Ответ: (разрешено ли, почему нет, что ещё выбрал хозяин — например, область снимка).
        stopped — нажал ли хозяин «Стоп»: тогда вопрос снимается сразу, а не через полторы минуты."""
        if self.bus is None or self.bus.listeners == 0:
            return False, "окно Джарвиса не открыто — подтвердить некому", {}
        cid = uuid.uuid4().hex[:12]
        item: dict[str, Any] = {"event": threading.Event(), "ok": False, "text": text, "kind": kind,
                                "payload": payload or {}, "extra": {}}
        with self._lock:
            self._pending[cid] = item
        self.bus.publish({"type": "confirm", "id": cid, "kind": kind, "text": text, "payload": payload or {},
                          "timeout": int(timeout)})
        deadline = time.monotonic() + timeout
        answered = halted = False
        while not answered and not halted and (left := deadline - time.monotonic()) > 0:
            answered = item["event"].wait(min(0.25, left))
            halted = bool(stopped and stopped())
        with self._lock:
            self._pending.pop(cid, None)
        self.bus.publish({"type": "confirm_done", "id": cid})
        if halted:
            return False, "хозяин остановил ответ", {}
        if not answered:
            return False, "хозяин не ответил вовремя", {}
        return (True, "", item["extra"]) if item["ok"] else (False, "хозяин не разрешил", item["extra"])

    def answer(self, cid: str, ok: bool, extra: dict | None = None) -> bool:
        with self._lock:
            item = self._pending.get(cid)
        if not item:
            return False
        item["ok"] = bool(ok)
        item["extra"] = dict(extra or {})
        item["event"].set()
        return True

    def pending(self) -> list[dict]:
        with self._lock:
            return [{"id": k, "text": v["text"], "kind": v["kind"], "payload": v["payload"]}
                    for k, v in self._pending.items()]
