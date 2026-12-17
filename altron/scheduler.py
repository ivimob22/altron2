"""Фоновый цикл напоминаний: раз в пару секунд проверяет, не пора ли о чём-то напомнить."""
from __future__ import annotations

import threading

from .brain import describe_due
from .events import EventBus
from .storage import Store


class ReminderLoop(threading.Thread):
    def __init__(self, store: Store, bus: EventBus, interval: float = 2.0):
        super().__init__(name="altron-reminders", daemon=True)
        self.store, self.bus, self.interval = store, bus, interval
        self._stop = threading.Event()

    def tick(self) -> list[dict]:
        fired = self.store.take_due_reminders()
        for r in fired:
            self.bus.publish({
                "type": "reminder", "id": r["id"], "text": r["text"], "due": r["due"],
                "repeat": r["repeat"], "source": r["source"], "message": describe_due(r),
            })
        return fired

    def run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.tick()
            except Exception:  # noqa: BLE001 — сбой одной проверки не должен останавливать напоминания
                pass

    def stop(self) -> None:
        self._stop.set()
