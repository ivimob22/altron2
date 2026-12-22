"""Простая шина событий: напоминания и уведомления расходятся по открытым окнам и в Telegram."""
from __future__ import annotations

import logging
import queue
import threading
from typing import Any, Callable

log = logging.getLogger("altron")


class EventBus:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queues: list[queue.Queue] = []
        self._watchers: list[queue.Queue] = []
        self._handlers: list[Callable[[dict], Any]] = []
        self.closed = False

    def subscribe(self, watcher: bool = False) -> queue.Queue:
        """watcher — тот, кто только смотрит (виджет): события получает, но открытым окном не считается —
        разрешить действие или прочитать напоминание там нельзя."""
        q: queue.Queue = queue.Queue(maxsize=200)
        with self._lock:
            (self._watchers if watcher else self._queues).append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            for queues in (self._queues, self._watchers):
                if q in queues:
                    queues.remove(q)

    def close(self) -> None:
        """Джарвис выключается: открытые потоки событий получают None и сразу завершаются."""
        with self._lock:
            self.closed = True
            queues = self._queues + self._watchers
        for q in queues:
            try:
                q.put_nowait(None)
            except queue.Full:
                pass

    def on(self, handler: Callable[[dict], Any]) -> None:
        """Обработчик, который вызывается на каждое событие (например, отправка в Telegram)."""
        with self._lock:
            self._handlers.append(handler)

    @property
    def listeners(self) -> int:
        with self._lock:
            return len(self._queues)

    @property
    def receivers(self) -> int:
        """Сколько получателей у событий: открытые окна и обработчики (трей, Telegram, терминал)."""
        with self._lock:
            return len(self._queues) + len(self._handlers)

    def publish(self, event: dict) -> None:
        with self._lock:
            queues, handlers = self._queues + self._watchers, list(self._handlers)
        for q in queues:
            try:
                q.put_nowait(event)
            except queue.Full:
                pass
        for h in handlers:
            try:
                h(event)
            except Exception:  # noqa: BLE001 — сбой одного получателя не мешает остальным
                log.exception("обработчик события %s", event.get("type"))
