"""Мозг Альтрона: разговор с Claude, вызов инструментов, потоковый ответ.

Один ход разговора: сообщение хозяина (с блоком <context>) → Claude отвечает текстом или
просит инструменты → Альтрон их выполняет → снова Claude → … пока не будет готов ответ.

История разговора только дописывается (append-only) и хранится целиком, вместе с блоками
размышлений модели: так ответы связны, а кэш подсказок работает. Когда разговор становится
слишком длинным, он сжимается в краткое содержание и продолжается с чистого листа.
"""
from __future__ import annotations

import datetime as dt
import json
import threading
import traceback
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterator

import anthropic

from .config import Config
from .events import EventBus
from .prompts import SUMMARY_PROMPT, SYSTEM_PROMPT, context_block
from .storage import Store, now_local
from .tools import BY_NAME, ToolContext, api_tools, run_tool

FALLBACK_BETA = "server-side-fallback-2026-07-01"
BINDING_BETA = "thinking-binding-controls-2026-08-01"
MAX_STEPS = 16            # сколько раз за один ход можно обратиться к Claude
MAX_PAUSE_RESUMES = 4     # продолжений после pause_turn (долгий поиск в интернете)
MAX_JSON_RETRIES = 2      # повторов, если ввод инструмента пришёл нечитаемым
COMPACT_AT_CHARS = 350_000  # примерно 100 тыс. токенов истории — пора сжимать
MEMORIES_IN_CONTEXT = 5


def _block_dict(block: Any) -> dict:
    """Блок ответа → словарь для истории. Тот же вид, в каком SDK сам отправил бы его обратно."""
    if isinstance(block, dict):
        return block
    return block.to_dict(mode="json")


def _now_iso() -> str:
    return now_local().isoformat(timespec="seconds")


class Brain:
    def __init__(self, cfg: Config, store: Store, bus: EventBus | None = None, client: Any = None):
        self.cfg = cfg
        self.store = store
        self.bus = bus
        self._client = client
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = defaultdict(threading.Lock)

    # ---------- подключение ----------
    @property
    def client(self) -> anthropic.Anthropic:
        if self._client is None:
            key = self.cfg.anthropic_key
            # Без ключа SDK сам найдёт ANTHROPIC_AUTH_TOKEN или профиль после `ant auth login`.
            self._client = anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()
        return self._client

    def reset_client(self) -> None:
        """Забыть клиента, чтобы новый ключ подхватился со следующего ответа."""
        self._client = None

    def has_credentials(self) -> bool:
        if self._client is not None or self.cfg.anthropic_key:
            return True
        return (Path.home() / ".config" / "anthropic").exists()

    def _chat_lock(self, chat_id: str) -> threading.Lock:
        with self._guard:
            return self._locks[chat_id]

    def _request(self, messages: list[dict], container: str | None) -> dict:
        betas = [BINDING_BETA]
        kwargs: dict[str, Any] = {
            "model": self.cfg.model,
            "max_tokens": int(self.cfg.get("max_tokens", 64000)),
            "system": SYSTEM_PROMPT,
            "messages": messages,
            "tools": api_tools(self.cfg),
            # Размышления всегда адаптивные. Если история когда-то изменилась (сжатие, новая версия
            # подсказки), устаревшие блоки размышлений просто отбрасываются, а не ломают запрос.
            "thinking": {"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}},
            "output_config": {"effort": str(self.cfg.get("effort", "medium"))},
            "cache_control": {"type": "ephemeral"},
        }
        if self.cfg.get("fallbacks", True):
            betas.append(FALLBACK_BETA)
            kwargs["fallbacks"] = "default"
        if container:
            kwargs["container"] = container
        kwargs["betas"] = betas
        return kwargs

    # ---------- один ход разговора ----------
    def run(self, chat_id: str | None, text: str, channel: str = "web") -> Iterator[dict]:
        """Ответить на сообщение. Отдаёт события: chat, text, tool, done, error."""
        text = text.strip()
        cid = chat_id or self.store.create_chat()
        if self.store.get_chat(cid) is None:
            self.store.create_chat(cid)
        yield {"type": "chat", "id": cid}
        if not text:
            yield {"type": "error", "message": "Пустое сообщение."}
            return
        lock = self._chat_lock(cid)
        if not lock.acquire(timeout=180):
            yield {"type": "error", "message": "Я ещё отвечаю на предыдущее сообщение в этом разговоре."}
            return
        try:
            yield from self._turn(cid, text, channel)
        except Exception as e:  # noqa: BLE001 — сбой одного ответа не должен ронять окно чата или бота
            traceback.print_exc()
            yield {"type": "error", "message": f"Внутренняя ошибка Альтрона: {type(e).__name__}: {e}"}
            yield {"type": "done", "text": ""}
        finally:
            lock.release()

    def _turn(self, cid: str, text: str, channel: str) -> Iterator[dict]:
        chat = self.store.get_chat(cid) or {}
        history: list[dict] = chat.get("api_messages", [])
        display: list[dict] = chat.get("display", [])
        summary: str = chat.get("summary", "")
        title = chat.get("title") or text[:48]

        if len(json.dumps(history, ensure_ascii=False)) > COMPACT_AT_CHARS:
            yield {"type": "tool", "name": "compact", "label": "Сжимаю длинный разговор"}
            try:
                summary = self._summarize(display, summary)
                history = []
                self.store.save_chat(cid, api_messages=history, summary=summary)
            except anthropic.APIError:
                pass  # не вышло — продолжаем с полной историей

        memories = self.store.search_facts(text, limit=MEMORIES_IN_CONTEXT)
        self.store.mark_used([m["id"] for m in memories])
        ctx_text = context_block(now=now_local(), channel=channel, profile=self.store.profile(),
                                 memories=memories, summary=summary if not history else "")
        history.append({"role": "user", "content": [{"type": "text", "text": ctx_text},
                                                    {"type": "text", "text": text}]})
        display.append({"role": "user", "text": text, "ts": _now_iso(), "channel": channel.split(":")[0]})
        self.store.save_chat(cid, api_messages=history, display=display, title=title)

        tctx = ToolContext(cfg=self.cfg, store=self.store, bus=self.bus,
                           source="web" if channel in ("web", "voice") else channel)
        answer_parts: list[str] = []
        used: list[str] = []
        container: str | None = None
        pauses = json_retries = 0
        error: str | None = None

        try:
            for _ in range(MAX_STEPS):
                try:
                    with self.client.beta.messages.stream(**self._request(history, container)) as stream:
                        for event in stream:
                            if event.type == "text":
                                answer_parts.append(event.text)
                                yield {"type": "text", "text": event.text}
                            elif event.type == "content_block_start" and \
                                    getattr(event.content_block, "type", "") == "server_tool_use":
                                name = event.content_block.name
                                label = {"web_search": "Ищу в интернете", "web_fetch": "Читаю страницу"}.get(name, name)
                                used.append(label)
                                yield {"type": "tool", "name": name, "label": label}
                        msg = stream.get_final_message()
                    json_retries = 0
                except ValueError:
                    # Ввод инструмента пришёл таким, что его не разобрать: повторяем шаг.
                    json_retries += 1
                    if json_retries > MAX_JSON_RETRIES:
                        raise
                    continue

                if getattr(msg, "container", None):
                    container = msg.container.id
                stop = msg.stop_reason

                if stop == "refusal":
                    # Отказ не попадает в историю: следующий ход начнётся с чистого места.
                    note = ("\n\n" if answer_parts else "") + "Извини, с этим я помочь не могу."
                    answer_parts.append(note)
                    yield {"type": "text", "text": note}
                    break

                history.append({"role": "assistant", "content": [_block_dict(b) for b in msg.content]})

                if stop == "pause_turn":
                    pauses += 1
                    self.store.save_chat(cid, api_messages=history)
                    if pauses > MAX_PAUSE_RESUMES:
                        break
                    continue

                tool_uses = [b for b in msg.content if b.type == "tool_use"]
                if not tool_uses:
                    self.store.save_chat(cid, api_messages=history)
                    break

                results = []
                truncated = stop == "max_tokens"
                for block in tool_uses:
                    tool = BY_NAME.get(block.name)
                    if truncated:
                        out, is_err = "Ввод обрезан по лимиту длины ответа — инструмент не запускался.", True
                    else:
                        label = tool.label if tool else block.name
                        used.append(label)
                        yield {"type": "tool", "name": block.name, "label": label}
                        out, is_err = run_tool(tctx, block.name, block.input)
                    res = {"type": "tool_result", "tool_use_id": block.id, "content": out}
                    if is_err:
                        res["is_error"] = True
                    results.append(res)
                history.append({"role": "user", "content": results})
                self.store.save_chat(cid, api_messages=history)
                if truncated:
                    error = "Ответ получился слишком длинным и оборвался. Попробуй попросить короче."
                    break
            else:
                error = "Слишком много шагов подряд — остановился. Уточни, что сделать дальше."
        except anthropic.AuthenticationError:
            error = ("Ключ Anthropic не подходит. Положи рабочий ключ в config/anthropic.key "
                     "или выполни `ant auth login`.")
        except anthropic.PermissionDeniedError as e:
            error = f"Нет доступа к модели {self.cfg.model}: {e.message}"
        except anthropic.NotFoundError:
            error = f"Модель {self.cfg.model} не найдена — проверь model в config/config.yaml."
        except anthropic.RateLimitError:
            error = "Слишком много запросов к Claude. Подожди минуту и повтори."
        except anthropic.APIStatusError as e:
            error = f"Claude вернул ошибку ({e.status_code}): {e.message}"
        except anthropic.APIConnectionError:
            error = "Нет связи с Claude. Проверь интернет."
        except anthropic.AnthropicError as e:  # например, не найден ключ при создании клиента
            error = ("Нет ключа Anthropic. Выполни `ant auth login` или положи ключ в config/anthropic.key. "
                     f"({e})")
        except ValueError:
            error = "Модель несколько раз прислала нечитаемый вызов инструмента. Повтори просьбу."
        except TypeError as e:
            if "authentication" not in str(e):
                raise
            error = "Нет ключа Anthropic. Выполни `ant auth login` или положи ключ в config/anthropic.key."

        answer = "".join(answer_parts).strip()
        if error:
            yield {"type": "error", "message": error}
        display.append({"role": "assistant", "text": answer, "ts": _now_iso(),
                        "tools": used, **({"error": error} if error else {})})
        self.store.save_chat(cid, display=display)
        yield {"type": "done", "text": answer}

    def ask(self, chat_id: str | None, text: str, channel: str = "cli") -> tuple[str, str, str | None]:
        """Ответ целиком (для Telegram и терминала): (id разговора, текст, ошибка)."""
        cid, answer, error = chat_id or "", "", None
        for ev in self.run(chat_id, text, channel):
            if ev["type"] == "chat":
                cid = ev["id"]
            elif ev["type"] == "done":
                answer = ev["text"]
            elif ev["type"] == "error":
                error = ev["message"]
        return cid, answer, error

    # ---------- сжатие длинных разговоров ----------
    def _summarize(self, display: list[dict], previous: str) -> str:
        lines = []
        if previous:
            lines.append(f"[Ранее]\n{previous}")
        for m in display[-200:]:
            who = "Хозяин" if m.get("role") == "user" else "Альтрон"
            lines.append(f"{who}: {m.get('text', '')}")
        transcript = "\n\n".join(lines)[-200_000:]
        resp = self.client.messages.create(
            model=self.cfg.model,
            max_tokens=4000,
            output_config={"effort": "low"},
            system=SUMMARY_PROMPT,
            messages=[{"role": "user", "content": transcript}],
        )
        return "".join(b.text for b in resp.content if b.type == "text").strip()


def describe_due(rem: dict) -> str:
    try:
        when = dt.datetime.fromisoformat(rem["due"]).strftime("%H:%M")
    except (KeyError, ValueError):
        when = ""
    return f"⏰ Напоминание{(' (' + when + ')') if when else ''}: {rem['text']}"
