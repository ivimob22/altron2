"""Фоновые службы Джарвиса: напоминания, Telegram-бот и подготовка своей модели в Ollama.

ReminderLoop раз в пару секунд проверяет, не пора ли о чём-то напомнить. Services запускает
всё фоновое одним вызовом и так же останавливает при выходе — и в окне, и в браузерном режиме.
"""
from __future__ import annotations

import logging
import sys
import threading
import time
from typing import Any

from .brain import describe_due
from .events import EventBus
from .storage import Store

log = logging.getLogger("altron")


class ReminderLoop(threading.Thread):
    def __init__(self, store: Store, bus: EventBus, interval: float = 2.0):
        super().__init__(name="altron-reminders", daemon=True)
        self.store, self.bus, self.interval = store, bus, interval
        self._halt = threading.Event()  # не _stop: так называется метод самого Thread

    def tick(self) -> list[dict]:
        if not self.bus.receivers:
            return []  # напомнить некому (окно ещё не открылось): подождёт, а не пропадёт
        fired = self.store.take_due_reminders()
        for r in fired:
            self.bus.publish({
                "type": "reminder", "id": r["id"], "text": r["text"], "due": r["due"],
                "repeat": r["repeat"], "source": r["source"], "message": describe_due(r),
            })
        return fired

    def maintenance(self) -> list[dict]:
        """Раз в час: факты, у которых истёк срок хранения (хозяин или Джарвис задали «хранить до»), удаляются."""
        removed = self.store.purge_expired_facts()
        if removed:
            log.info("память: удалено фактов с истёкшим сроком: %d", len(removed))
            self.bus.publish({"type": "memory_changed", "removed": [f["id"] for f in removed]})
        return removed

    def run(self) -> None:
        last_maintenance = 0.0
        while not self._halt.wait(self.interval):
            try:
                self.tick()
                if time.monotonic() - last_maintenance > 3600:
                    last_maintenance = time.monotonic()
                    self.maintenance()
            except Exception:  # noqa: BLE001 — сбой одной проверки не должен останавливать напоминания
                log.exception("проверка напоминаний")

    def stop(self) -> None:
        self._halt.set()


class Services:
    """Всё фоновое разом: start() — после запуска сервера, stop() — при выходе (повторный вызов ничего не делает)."""

    def __init__(self, cfg: Any, store: Store, brain: Any, bus: EventBus, prepare_model: bool = True):
        self.cfg, self.store, self.brain, self.bus = cfg, store, brain, bus
        self.prepare_model = prepare_model
        self.reminders: ReminderLoop | None = None
        self.telegram: Any = None
        self.started = False
        self.stopped = False
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self.started:
                return
            self.started = True
        self.reminders = ReminderLoop(self.store, self.bus)
        self.reminders.start()
        if self.cfg.get("telegram.enabled"):
            if self.cfg.telegram_token:
                from .telegram_bot import TelegramBot
                self.telegram = TelegramBot(self.cfg, self.store, self.brain, self.bus)
                self.telegram.start()
                print("Telegram: бот запущен.")
            else:
                print("Telegram включён, но нет токена: положите его в config/telegram.key.", file=sys.stderr)
        if self.prepare_model:
            # Проверить свою модель и заранее загрузить её в память — в фоне, чтобы окно не ждало.
            threading.Thread(target=self._prepare_model, name="altron-ollama-warmup", daemon=True).start()
            threading.Thread(target=self._prepare_minibrain, name="jarvis-minibrain-warmup", daemon=True).start()

    def _prepare_model(self) -> None:
        try:
            self.brain.ollama_prepare()
        except Exception:  # noqa: BLE001 — подготовка модели не должна ронять Джарвиса
            log.exception("не удалось подготовить модель Ollama")

    def _prepare_minibrain(self) -> None:
        try:
            self.brain.minibrain.warmup()
        except Exception:  # noqa: BLE001 — без MiniBrain Джарвис работает как раньше
            log.exception("не удалось подготовить JARVIS MiniBrain")

    def stop(self) -> None:
        with self._lock:
            if not self.started or self.stopped:
                return
            self.stopped = True
        if self.reminders:
            self.reminders.stop()
        if self.telegram:
            self.telegram.stop()
        self.bus.close()
        try:
            self.brain.minibrain.close()          # прервать обучение, если оно идёт
        except Exception:  # noqa: BLE001
            log.exception("не удалось остановить обучение MiniBrain")
        try:
            self.brain.ollama_release()
        except Exception:  # noqa: BLE001
            log.exception("не удалось выгрузить модель Ollama")
