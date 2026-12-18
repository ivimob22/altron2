"""Подтверждение хозяином потенциально опасных действий (закрыть чужое окно, нажать кнопку в программе).

Инструмент спрашивает через ask(): в открытом окне Альтрона появляется вопрос «Разрешить?», и
инструмент ждёт ответа. Ответить может только человек в окне (POST /api/confirm) — модель сама
себе разрешение дать не может. Если окно Альтрона не открыто, просьба из Telegram или терминала,
или никто не ответил вовремя — действие не выполняется.
"""
from __future__ import annotations

import threading
import uuid
from typing import Any

TIMEOUT = 90.0


class Confirmations:
    def __init__(self, bus: Any):
        self.bus = bus
        self._lock = threading.Lock()
        self._pending: dict[str, dict] = {}

    def ask(self, text: str, timeout: float = TIMEOUT) -> tuple[bool, str]:
        """(разрешено ли, почему нет). Блокирует, пока человек не ответит или не выйдет время."""
        if self.bus is None or self.bus.listeners == 0:
            return False, "окно Альтрона не открыто — подтвердить некому"
        cid = uuid.uuid4().hex[:12]
        item = {"event": threading.Event(), "ok": False, "text": text}
        with self._lock:
            self._pending[cid] = item
        self.bus.publish({"type": "confirm", "id": cid, "text": text, "timeout": int(timeout)})
        answered = item["event"].wait(timeout)
        with self._lock:
            self._pending.pop(cid, None)
        self.bus.publish({"type": "confirm_done", "id": cid})
        if not answered:
            return False, "хозяин не ответил вовремя"
        return (True, "") if item["ok"] else (False, "хозяин не разрешил")

    def answer(self, cid: str, ok: bool) -> bool:
        with self._lock:
            item = self._pending.get(cid)
        if not item:
            return False
        item["ok"] = bool(ok)
        item["event"].set()
        return True

    def pending(self) -> list[dict]:
        with self._lock:
            return [{"id": k, "text": v["text"]} for k, v in self._pending.items()]
