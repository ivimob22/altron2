"""Джарвис в Telegram: те же память, напоминания и инструменты, что и в окне чата.

Отвечает только людям из telegram.allowed_user_ids. Остальным говорит их Telegram ID,
чтобы владелец мог при желании добавить их в config/config.yaml.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from typing import Any

from .brain import Brain
from .config import Config
from .events import EventBus
from .storage import Store

API = "https://api.telegram.org/bot{token}/{method}"
LIMIT = 4000
log = logging.getLogger("altron.telegram")


def split_text(text: str, limit: int = LIMIT) -> list[str]:
    parts, rest = [], text.strip()
    while len(rest) > limit:
        cut = rest.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = rest.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    if rest:
        parts.append(rest)
    return parts


class TelegramBot(threading.Thread):
    RETRY = 5.0  # пауза после сбоя связи, сек

    def __init__(self, cfg: Config, store: Store, brain: Brain, bus: EventBus):
        super().__init__(name="altron-telegram", daemon=True)
        self.cfg, self.store, self.brain, self.bus = cfg, store, brain, bus
        self.token = cfg.telegram_token
        self.allowed = {int(x) for x in cfg.get("telegram.allowed_user_ids", []) or []}
        self._halt = threading.Event()
        bus.on(self._on_event)

    # ---------- Telegram API ----------
    def call(self, method: str, net_timeout: float = 40, **params: Any) -> Any:
        data = json.dumps(params).encode("utf-8")
        req = urllib.request.Request(API.format(token=self.token, method=method), data=data,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=net_timeout) as resp:  # noqa: S310 — фиксированный https-адрес
            body = json.loads(resp.read().decode("utf-8"))
        if not body.get("ok"):
            raise RuntimeError(body.get("description", "Telegram API error"))
        return body.get("result")

    def send(self, chat_id: int, text: str) -> None:
        for part in split_text(text or "…"):
            self.call("sendMessage", chat_id=chat_id, text=part)

    # ---------- разговоры ----------
    def _current_chat(self, chat_id: int) -> str | None:
        chats = self.store.list_chats(limit=1, prefix=f"tg-{chat_id}-")
        return chats[0]["id"] if chats else None

    def _new_chat(self, chat_id: int) -> str:
        return self.store.create_chat(f"tg-{chat_id}-{int(time.time())}", title="Telegram")

    def handle(self, message: dict) -> None:
        user_id = (message.get("from") or {}).get("id")
        chat_id = (message.get("chat") or {}).get("id")
        if user_id is None or chat_id is None:
            return
        if user_id not in self.allowed:
            self.send(chat_id, f"Это личный помощник. Ваш Telegram ID: {user_id}.\n"
                               "Владелец может добавить его в config/config.yaml → telegram.allowed_user_ids.")
            return
        text = (message.get("text") or message.get("caption") or "").strip()
        if text in ("/start", "/help"):
            self.send(chat_id, "Привет! Я Джарвис. Пиши — отвечу. /new — начать новый разговор.")
            return
        if text == "/new":
            self._new_chat(chat_id)
            self.send(chat_id, "Начали новый разговор.")
            return
        if not text:
            self.send(chat_id, "Пока понимаю только текст — напиши, пожалуйста, словами.")
            return
        try:
            self.call("sendChatAction", chat_id=chat_id, action="typing")
        except Exception:  # noqa: BLE001 — «печатает…» не так важно
            pass
        cid = self._current_chat(chat_id) or self._new_chat(chat_id)
        _, answer, error = self.brain.ask(cid, text, channel=f"telegram:{chat_id}")
        reply = answer
        if error:
            reply = (answer + "\n\n" if answer else "") + "⚠️ " + error
        self.send(chat_id, reply)

    # ---------- напоминания ----------
    def _on_event(self, event: dict) -> None:
        if event.get("type") != "reminder" or not self.token:
            return
        src = str(event.get("source", ""))
        targets: list[int] = []
        if src.startswith("telegram:"):
            targets = [int(src.split(":", 1)[1])]
        elif self.bus.listeners == 0:  # окно чата закрыто — напомним в Telegram
            targets = sorted(self.allowed)
        for chat_id in targets:
            try:
                self.send(chat_id, event.get("message") or event.get("text", ""))
            except Exception as e:  # noqa: BLE001 — остальным всё равно напомним
                log.warning("напоминание не дошло в Telegram: %s", type(e).__name__)

    # ---------- цикл ----------
    def run(self) -> None:
        offset = 0
        while not self._halt.is_set():
            try:
                updates = self.call("getUpdates", net_timeout=40, offset=offset, timeout=30,
                                    allowed_updates=["message"])
            except Exception as e:  # noqa: BLE001 — обрыв связи или испорченный ответ: бот должен жить дальше
                # только вид ошибки: в тексте мог бы оказаться адрес с токеном
                log.warning("Telegram: %s — повторю", type(e).__name__)
                self._halt.wait(self.RETRY)
                continue
            for upd in updates or []:
                offset = max(offset, upd["update_id"] + 1)
                if "message" in upd:
                    try:
                        self.handle(upd["message"])
                    except Exception as e:  # noqa: BLE001 — одно сообщение не должно ронять бота
                        log.warning("сообщение из Telegram не обработано: %s", type(e).__name__)

    def stop(self) -> None:
        self._halt.set()
