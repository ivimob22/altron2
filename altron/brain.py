"""Мозг Альтрона: разговор с моделью, вызов инструментов, потоковый ответ.

Один ход разговора: сообщение хозяина (с блоком <context>) → модель отвечает текстом или
просит инструменты → Альтрон их выполняет → снова модель → … пока не будет готов ответ.

Моделей («мозгов») может быть несколько: Claude, Gemini, Grok — у каждой свой ключ — и своя
модель в Ollama на компьютере хозяина (без ключа). Отвечает
выбранная в настройках, а если она не смогла ответить (нет денег, лимит, нет связи) и ещё
ничего не успела сделать, ход сразу передаётся следующей.

История разговора только дописывается (append-only) и хранится целиком, вместе с блоками
размышлений модели: так ответы связны, а кэш подсказок работает. Когда разговор становится
слишком длинным, он сжимается в краткое содержание и продолжается с чистого листа.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import threading
import traceback
from collections import defaultdict
from typing import Any, Iterator

import anthropic

from . import providers
from .config import Config, anthropic_login_exists
from .events import EventBus
from .prompts import SUMMARY_PROMPT, SYSTEM_PROMPT, context_block
from .providers import NAMES, ProviderError
from .storage import Store, now_local
from .tools import BY_NAME, ToolContext, api_tools, run_tool

FALLBACK_BETA = "server-side-fallback-2026-07-01"
BINDING_BETA = "thinking-binding-controls-2026-08-01"
log = logging.getLogger("altron")
MAX_STEPS = 16            # сколько раз за один ход можно обратиться к Claude
MAX_PAUSE_RESUMES = 4     # продолжений после pause_turn (долгий поиск в интернете)
MAX_JSON_RETRIES = 2      # повторов, если ввод инструмента пришёл нечитаемым
COMPACT_AT_CHARS = 350_000  # примерно 100 тыс. токенов истории — пора сжимать
MEMORIES_IN_CONTEXT = 5
TRANSCRIPT_MESSAGES = 40   # сколько последних сообщений видят Gemini и Grok
SPEEDS = ("fast", "normal", "smart")  # скорость ответа Claude (см. Brain.claude_setup)
_UNSET = "\x00"


def _block_dict(block: Any) -> dict:
    """Блок ответа → словарь для истории. Тот же вид, в каком SDK сам отправил бы его обратно."""
    if isinstance(block, dict):
        return block
    return block.to_dict(mode="json")


def _now_iso() -> str:
    return now_local().isoformat(timespec="seconds")


class Brain:
    def __init__(self, cfg: Config, store: Store, bus: EventBus | None = None, client: Any = None,
                 http: providers.Request | None = None, stream: providers.Stream | None = None):
        self.cfg = cfg
        self.store = store
        self.bus = bus
        self._client = client
        self._http = http or providers.request_json  # запросы к Gemini, Grok и Ollama (в тестах — подмена)
        self._stream = stream or providers.stream_ndjson  # потоковые ответы Ollama (в тестах — подмена)
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        self._fast_unavailable: set[str] = set()  # быстрые модели, которые Anthropic не дала этому ключу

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
        if self._client is not None or self.cfg.anthropic_key or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
            return True
        return anthropic_login_exists()

    # ---------- скорость Claude ----------
    def speed(self) -> str:
        chosen = self.store.get_setting("speed", "") or str(self.cfg.get("speed", "normal"))
        return chosen if chosen in SPEEDS else "normal"

    def claude_setup(self) -> tuple[str, str]:
        """Модель и глубина размышлений Claude для текущей скорости."""
        speed = self.speed()
        if speed == "fast":
            fast = str(self.cfg.get("fast_model") or "").strip()
            return (fast if fast and fast not in self._fast_unavailable else self.cfg.model), "low"
        if speed == "smart":
            return self.cfg.model, "high"
        return self.cfg.model, str(self.cfg.get("effort", "medium"))

    # ---------- своя модель в Ollama ----------
    def _setting(self, key: str) -> str:
        """Значение из окна настроек (база), а если его там не меняли — из config.yaml."""
        value = self.store.get_setting(key, _UNSET)
        return str(self.cfg.get(key) or "").strip() if value == _UNSET else value

    def ollama_url(self) -> str:
        return self._setting("ollama_url") or providers.OLLAMA_URL

    def ollama_model(self) -> str:
        return self._setting("ollama_model")

    def set_ollama(self, url: str, model: str) -> None:
        self.store.set_setting("ollama_url", providers.ollama_base(url))
        self.store.set_setting("ollama_model", model.strip())

    # ---------- выбор мозга ----------
    def available(self, provider: str) -> bool:
        if provider == "claude":
            return self.has_credentials()
        if provider == "ollama":
            return bool(self.ollama_model())  # ключ не нужен: достаточно выбрать модель
        return bool(self.cfg.provider_key(provider))

    def choice(self) -> str:
        chosen = self.store.get_setting("brain", "") or str(self.cfg.get("brain", "auto"))
        return chosen if chosen in NAMES else "auto"

    def candidates(self) -> tuple[list[str], str]:
        """Кто отвечает по порядку, и пояснение, если выбранный мозг недоступен."""
        order = [p for p in self.cfg.get("brain_order", list(NAMES)) if p in NAMES]
        order += [p for p in NAMES if p not in order]
        ready = [p for p in order if self.available(p)]
        chosen, note = self.choice(), ""
        if chosen != "auto":
            if chosen in ready:
                ready.remove(chosen)
                ready.insert(0, chosen)
            elif ready:
                missing = "Ollama не подключена" if chosen == "ollama" else f"У {NAMES[chosen]} нет ключа"
                note = f"{missing} — отвечает {NAMES[ready[0]]}"
        return ready, note

    def _chat_lock(self, chat_id: str) -> threading.Lock:
        with self._guard:
            return self._locks[chat_id]

    def _request(self, messages: list[dict], container: str | None,
                 model: str | None = None, effort: str | None = None) -> dict:
        betas = [BINDING_BETA]
        kwargs: dict[str, Any] = {
            "model": model or self.cfg.model,
            "max_tokens": int(self.cfg.get("max_tokens", 64000)),
            "system": SYSTEM_PROMPT,
            "messages": messages,
            "tools": api_tools(self.cfg),
            # Размышления всегда адаптивные. Если история когда-то изменилась (сжатие, новая версия
            # подсказки), устаревшие блоки размышлений просто отбрасываются, а не ломают запрос.
            "thinking": {"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}},
            "output_config": {"effort": effort or str(self.cfg.get("effort", "medium"))},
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
            log.exception("сбой ответа")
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
        brains, note = self.candidates()

        if "claude" in brains and len(json.dumps(history, ensure_ascii=False)) > COMPACT_AT_CHARS:
            yield {"type": "tool", "name": "compact", "label": "Сжимаю длинный разговор"}
            try:
                summary = self._summarize(display, summary)
                history = []
                self.store.save_chat(cid, api_messages=history, summary=summary)
            except Exception:  # noqa: BLE001 — не вышло — продолжаем с полной историей
                pass

        memories = self.store.search_facts(text, limit=MEMORIES_IN_CONTEXT)
        self.store.mark_used([m["id"] for m in memories])
        profile = self.store.profile()
        ctx_text = context_block(now=now_local(), channel=channel, profile=profile,
                                 memories=memories, summary=summary if not history else "")
        # История Claude дописывается всегда, кто бы ни ответил: так разговор продолжится с любым мозгом.
        history.append({"role": "user", "content": [{"type": "text", "text": ctx_text},
                                                    {"type": "text", "text": text}]})
        earlier = list(display)
        display.append({"role": "user", "text": text, "ts": _now_iso(), "channel": channel.split(":")[0]})
        self.store.save_chat(cid, api_messages=history, display=display, title=title)

        tctx = ToolContext(cfg=self.cfg, store=self.store, bus=self.bus,
                           source="web" if channel in ("web", "voice") else channel)
        answer_parts: list[str] = []
        used: list[str] = []
        failures: list[str] = []
        answered_by: str | None = None

        if note:
            yield {"type": "tool", "name": "brain", "label": note}
        if not brains:
            failures.append("Нет ни одного мозга. Нажми ⚙️ «Мозг и ключи» и вставь ключ Claude, Gemini или Grok "
                            "или подключи свою модель в Ollama.")

        for i, brain in enumerate(brains):
            acted = False
            if brain == "claude":
                steps = self._claude_turn(cid, history, tctx)
            else:
                ctx_full = context_block(now=now_local(), channel=channel, profile=profile,
                                         memories=memories, summary=summary)
                steps = self._other_turn(brain, earlier, f"{ctx_full}\n\n{text}", tctx)
            try:
                for ev in steps:
                    if ev["type"] == "text":
                        answer_parts.append(ev["text"])
                        acted = True
                    elif ev["type"] == "tool":
                        used.append(ev["label"])
                        acted = acted or ev.get("name") != "notice"  # пометка — ещё не действие
                    yield ev
                answered_by, failures = brain, []
                break
            except ProviderError as e:
                answered_by = brain
                failures.append(e.message if len(brains) == 1 else f"{NAMES[brain]}: {e.message}")
                nxt = brains[i + 1] if i + 1 < len(brains) else None
                if acted or nxt is None:
                    break  # уже что-то сделал — второй раз то же самое делать нельзя
                yield {"type": "tool", "name": "switch", "label": f"{NAMES[brain]} не ответил — спрашиваю {NAMES[nxt]}"}

        answer = "".join(answer_parts).strip()
        if answered_by and answered_by != "claude" and answer:
            history.append({"role": "assistant", "content": [{"type": "text", "text": answer}]})
            self.store.save_chat(cid, api_messages=history)
        error = "\n".join(failures) or None
        if error:
            yield {"type": "error", "message": error}
        display.append({"role": "assistant", "text": answer, "ts": _now_iso(), "tools": used,
                        **({"brain": answered_by} if answered_by else {}), **({"error": error} if error else {})})
        self.store.save_chat(cid, display=display)
        yield {"type": "done", "text": answer, **({"brain": answered_by} if answered_by else {})}

    # ---------- Gemini, Grok и Ollama ----------
    def _other_turn(self, brain: str, earlier: list[dict], message: str, tctx: ToolContext) -> Iterator[dict]:
        transcript: list[dict] = []
        recent = earlier[-TRANSCRIPT_MESSAGES:]
        if brain == "ollama":
            # У своей модели «память» короче: берём столько последних сообщений, сколько влезет
            # (примерно половина num_ctx, остальное — подсказка, инструменты и ответ).
            budget = int(self.cfg.get("ollama_num_ctx", 8192)) * 1.2
            while recent and sum(len(m.get("text") or "") for m in recent) > budget:
                recent = recent[1:]
        for m in recent:
            role = "user" if m.get("role") == "user" else "assistant"
            text = (m.get("text") or "").strip()
            if not text:
                continue
            if transcript and transcript[-1]["role"] == role:
                transcript[-1]["text"] += "\n\n" + text
            else:
                transcript.append({"role": role, "text": text})
        while transcript and transcript[0]["role"] != "user":
            transcript.pop(0)
        if transcript and transcript[-1]["role"] == "user":
            transcript[-1]["text"] += "\n\n" + message
        else:
            transcript.append({"role": "user", "text": message})
        if brain == "ollama":
            yield from providers.ollama_turn(
                url=self.ollama_url(), model=self.ollama_model(), key=self.cfg.provider_key("ollama"),
                system=SYSTEM_PROMPT, transcript=transcript, tctx=tctx,
                num_ctx=int(self.cfg.get("ollama_num_ctx", 8192)), stream=self._stream)
            return
        turn = providers.gemini_turn if brain == "gemini" else providers.grok_turn
        yield from turn(key=self.cfg.provider_key(brain), model=str(self.cfg.get(f"{brain}_model")),
                        system=SYSTEM_PROMPT, transcript=transcript, tctx=tctx, request=self._http)

    # ---------- Claude ----------
    def _claude_turn(self, cid: str, history: list[dict], tctx: ToolContext) -> Iterator[dict]:
        container: str | None = None
        pauses = json_retries = 0
        model, effort = self.claude_setup()
        try:
            for _ in range(MAX_STEPS):
                try:
                    with self.client.beta.messages.stream(**self._request(history, container, model, effort)) as stream:
                        for event in stream:
                            if event.type == "text":
                                yield {"type": "text", "text": event.text}
                            elif event.type == "content_block_start" and \
                                    getattr(event.content_block, "type", "") == "server_tool_use":
                                name = event.content_block.name
                                label = {"web_search": "Ищу в интернете", "web_fetch": "Читаю страницу"}.get(name, name)
                                yield {"type": "tool", "name": name, "label": label}
                        msg = stream.get_final_message()
                    json_retries = 0
                except ValueError:
                    # Ввод инструмента пришёл таким, что его не разобрать: повторяем шаг.
                    json_retries += 1
                    if json_retries > MAX_JSON_RETRIES:
                        raise ProviderError("Модель несколько раз прислала нечитаемый вызов инструмента. "
                                            "Повтори просьбу.") from None
                    continue
                except (anthropic.BadRequestError, anthropic.NotFoundError, anthropic.PermissionDeniedError) as e:
                    # Быструю модель этот ключ не получил (нет доступа, она не умеет что-то из запроса):
                    # Anthropic отказала сразу, ещё до ответа, — тот же шаг отвечает основная модель.
                    if model == self.cfg.model or "credit balance" in str(e.message).lower():
                        raise
                    log.warning("быстрая модель %s недоступна (%s), отвечает %s", model, e.message, self.cfg.model)
                    self._fast_unavailable.add(model)
                    yield {"type": "tool", "name": "notice",
                           "label": f"Быстрая модель {model} недоступна — отвечает {self.cfg.model}"}
                    model = self.cfg.model
                    continue

                if getattr(msg, "container", None):
                    container = msg.container.id
                stop = msg.stop_reason

                if stop == "refusal":
                    # Отказ не попадает в историю: следующий ход начнётся с чистого места.
                    yield {"type": "text", "text": "\n\nИзвини, с этим я помочь не могу."}
                    return

                history.append({"role": "assistant", "content": [_block_dict(b) for b in msg.content]})

                if stop == "pause_turn":
                    pauses += 1
                    self.store.save_chat(cid, api_messages=history)
                    if pauses > MAX_PAUSE_RESUMES:
                        return
                    continue

                tool_uses = [b for b in msg.content if b.type == "tool_use"]
                if not tool_uses:
                    self.store.save_chat(cid, api_messages=history)
                    return

                results = []
                truncated = stop == "max_tokens"
                for block in tool_uses:
                    tool = BY_NAME.get(block.name)
                    if truncated:
                        out, is_err = "Ввод обрезан по лимиту длины ответа — инструмент не запускался.", True
                    else:
                        yield {"type": "tool", "name": block.name, "label": tool.label if tool else block.name}
                        out, is_err = run_tool(tctx, block.name, block.input)
                    res = {"type": "tool_result", "tool_use_id": block.id, "content": out}
                    if is_err:
                        res["is_error"] = True
                    results.append(res)
                history.append({"role": "user", "content": results})
                self.store.save_chat(cid, api_messages=history)
                if truncated:
                    raise ProviderError("Ответ получился слишком длинным и оборвался. Попробуй попросить короче.")
            raise ProviderError("Слишком много шагов подряд — остановился. Уточни, что сделать дальше.")
        except anthropic.AuthenticationError:
            raise ProviderError("Ключ Anthropic не подходит. Вставь рабочий ключ в ⚙️ «Мозг и ключи».") from None
        except anthropic.PermissionDeniedError as e:
            raise ProviderError(f"Нет доступа к модели {model}: {e.message}") from None
        except anthropic.NotFoundError:
            raise ProviderError(f"Модель {model} не найдена — проверь model в config/config.yaml.") from None
        except anthropic.RateLimitError:
            raise ProviderError("Слишком много запросов к Claude. Подожди минуту и повтори.") from None
        except anthropic.APIStatusError as e:
            if e.status_code == 400 and "credit balance" in str(e.message).lower():
                raise ProviderError("На счёте Anthropic закончились деньги. Пополни баланс "
                                    "на console.anthropic.com.") from None
            raise ProviderError(f"Claude вернул ошибку ({e.status_code}): {e.message}") from None
        except anthropic.APIConnectionError:
            raise ProviderError("Нет связи с Claude. Проверь интернет.") from None
        except anthropic.AnthropicError as e:  # например, не найден ключ при создании клиента
            raise ProviderError(f"Нет ключа Anthropic. Вставь его в ⚙️ «Мозг и ключи». ({e})") from None
        except TypeError as e:
            if "authentication" not in str(e):
                raise
            raise ProviderError("Нет ключа Anthropic. Вставь его в ⚙️ «Мозг и ключи».") from None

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
