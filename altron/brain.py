"""Мозг Джарвиса: разговор с моделью, вызов инструментов, потоковый ответ.

Один ход разговора: сообщение хозяина (с блоком <context>) → модель отвечает текстом или
просит инструменты → Джарвис их выполняет → снова модель → … пока не будет готов ответ.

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
import re
import threading
import time
import traceback
from collections import defaultdict
from functools import partial
from typing import Any, Iterator

import anthropic

from jarvis_brain.brain_manager import ManagerError
from jarvis_brain.intents import Handoff

from . import hardware, monitor, providers, websearch
from .config import Config, anthropic_login_exists
from .confirm import Confirmations
from .events import EventBus
from .prompts import SUMMARY_PROMPT, SYSTEM_PROMPT, context_block
from .providers import NAMES, ProviderError
from .storage import Store, now_local
from .tools import BY_NAME, ToolContext, api_tools, run_tool, tools_for

FALLBACK_BETA = "server-side-fallback-2026-07-01"
BINDING_BETA = "thinking-binding-controls-2026-08-01"
log = logging.getLogger("altron")
MAX_STEPS = 16            # сколько раз за один ход можно обратиться к Claude
MAX_PAUSE_RESUMES = 4     # продолжений после pause_turn (долгий поиск в интернете)
MAX_JSON_RETRIES = 2      # повторов, если ввод инструмента пришёл нечитаемым
COMPACT_AT_CHARS = 350_000  # примерно 100 тыс. токенов истории — пора сжимать
MEMORIES_IN_CONTEXT = 5
TRANSCRIPT_MESSAGES = 40   # сколько последних сообщений видят Gemini и Grok
KEEP_WHOLE = 4             # последние сообщения своей модели передаются целиком
OLD_MESSAGE_CHARS = 600    # более ранние длинные ответы сокращаются до этого размера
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
        self._stops: set[str] = set()  # разговоры, в которых хозяин нажал «Стоп»
        # Документы, которые хозяин разрешил отправлять внешней модели, по разговорам ("*" — все).
        self._doc_grants: dict[str, set[str]] = defaultdict(set)
        self._probe_cache: dict[tuple[str, str], tuple[float, dict]] = {}
        self._fit_cache: dict[tuple[str, str, int], tuple[float, hardware.Fit]] = {}
        self._ctx_warned: set[tuple[str, int]] = set()  # о малом num_ctx говорим один раз на модель и окно
        # Что сейчас со своей моделью: idle, checking, loading, ready, missing, offline, error (для окна).
        self.ollama_state: dict[str, str] = {"state": "idle", "message": ""}
        self.confirmations = Confirmations(bus)  # «Разрешить?» в окне Джарвиса для опасных действий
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
        self._probe_cache.clear()
        self._fit_cache.clear()

    def _raw_setting(self, key: str) -> Any:
        """Как _setting, но без превращения в строку: 0 и 0.3 из config.yaml остаются числами."""
        value = self.store.get_setting(key, _UNSET)
        return self.cfg.get(key) if value == _UNSET else value

    def ollama_settings(self) -> providers.OllamaSettings:
        """Все настройки своей модели: окно настроек (база) важнее config.yaml, а он — значений по умолчанию."""
        s = providers.OllamaSettings(url=self.ollama_url(), model=self.ollama_model())
        for name in ("mode", "smart_model", *providers.OLLAMA_PARAMS, "keep_alive"):
            raw = self._raw_setting(f"ollama_{name}")
            if raw is None or (raw == "" and name not in ("smart_model", "top_p")):
                continue
            try:
                setattr(s, name, providers.parse_ollama_param(name, raw))
            except ValueError as e:
                log.warning("настройка ollama_%s пропущена: %s", name, e)
        s.warmup = bool(self.cfg.get("ollama_warmup", True))
        s.unload_on_exit = bool(self.cfg.get("ollama_unload_on_exit", True))
        return s

    def set_ollama_params(self, **values: Any) -> providers.OllamaSettings:
        """Сохранить параметры своей модели из окна. Сначала проверяются все, потом сохраняются: ошибка — ValueError."""
        checked = {name: providers.parse_ollama_param(name, v) for name, v in values.items() if v is not None}
        for name, v in checked.items():
            self.store.set_setting(f"ollama_{name}", "" if v is None else str(v))
        self._fit_cache.clear()
        return self.ollama_settings()

    def _ollama_key(self) -> str:
        return self.cfg.provider_key("ollama")

    def ollama_probe(self, url: str, model: str) -> dict:
        """Версия Ollama и возможности модели (tools, thinking…). Запоминается на 5 минут; сбой — None."""
        now = time.monotonic()
        hit = self._probe_cache.get((url, model))
        if hit and now < hit[0]:
            return hit[1]
        info: dict[str, Any] = {"version": None, "capabilities": None}
        try:
            info["version"] = providers.ollama_version(url=url, key=self._ollama_key(), request=self._http)
            info["capabilities"] = providers.ollama_capabilities(url=url, model=model, key=self._ollama_key(),
                                                                 request=self._http)
        except providers.ProviderError:
            pass
        self._probe_cache[(url, model)] = (now + (300 if info["version"] else 20), info)
        return info

    def ollama_fit(self, s: providers.OllamaSettings, model: str) -> hardware.Fit:
        """Поместится ли модель в видеокарту и память прямо сейчас (с учётом других моделей Ollama)."""
        key = (s.url, model, s.num_ctx)
        now = time.monotonic()
        hit = self._fit_cache.get(key)
        if hit and now < hit[0]:
            return hit[1]
        fit = self._measure_fit(s, model)
        self._fit_cache[key] = (now + 30, fit)
        return fit

    def _measure_fit(self, s: providers.OllamaSettings, model: str) -> hardware.Fit:
        okey = self._ollama_key()
        try:
            listing = providers.ollama_list(url=s.url, key=okey, request=self._http)
        except providers.ProviderError as e:
            return hardware.Fit("unknown", 0, None, None, e.message)
        size = next((m["size"] for m in listing if providers.same_model(m["name"], model)), None)
        if size is None:
            return hardware.Fit("missing", 0, None, None, f"модель {model} не скачана")
        try:
            loaded = providers.ollama_ps(url=s.url, key=okey, request=self._http)
        except providers.ProviderError:
            loaded = []
        mine = next((m for m in loaded if providers.same_model(m["name"], model)), None)
        if mine and mine["size"]:  # уже в памяти — смотрим, как Ollama её на самом деле разместила
            if mine["gpu_percent"] >= 98:
                return hardware.Fit("gpu", mine["size"], None, None, "уже загружена целиком в видеокарту")
            return hardware.Fit("partial", mine["size"], None, None,
                                f"уже загружена, в видеокарте {mine['gpu_percent']}% — часть работает на процессоре, "
                                "ответы медленнее")
        reclaim = sum(m["size_vram"] for m in loaded if not providers.same_model(m["name"], model))
        if not providers.is_local_url(s.url):  # Ollama на другом компьютере: его железо отсюда не видно
            return hardware.Fit("unknown", 0, None, None, "Ollama на другом компьютере — память не проверить")
        return hardware.check_fit(size, s.num_ctx, gpu_list=hardware.gpus(), mem=hardware.memory(),
                                  reclaimable_vram=reclaim)

    def _set_ollama_state(self, state: str, message: str = "") -> None:
        self.ollama_state = {"state": state, "message": message}
        if self.bus:
            self.bus.publish({"type": "ollama", "state": state, "message": message})

    def ollama_prepare(self, force: bool = False) -> None:
        """При запуске: проверить, что Ollama работает и модель скачана, и заранее загрузить её в память.
        Ничего не скачивает. Если отвечает другой мозг, видеопамять зря не занимает (force — всё равно загрузить)."""
        s = self.ollama_settings()
        ready, _ = self.candidates()
        if not s.model or (not force and (not ready or ready[0] != "ollama")):
            return
        self._set_ollama_state("checking", "Проверяю Ollama…")
        try:
            names = providers.ollama_models(url=s.url, key=self._ollama_key(), request=self._http)
        except providers.ProviderError as e:
            self._set_ollama_state("offline", e.message)
            return
        if not providers.has_model(names, s.model):
            self._set_ollama_state("missing", f"Модели {s.model} нет в Ollama. Скачай её в ⚙️ «Мозг и ключи» "
                                              f"или командой: ollama pull {s.model}")
            return
        if not s.warmup and not force:
            self._set_ollama_state("ready", f"{s.model} готова")
            return
        self._set_ollama_state("loading", f"Загружаю {s.model} в память…")
        try:
            providers.ollama_load(url=s.url, model=s.model, key=self._ollama_key(), keep_alive=s.keep_alive,
                                  options={"num_ctx": s.num_ctx}, request=self._http)
        except providers.ProviderError as e:
            self._set_ollama_state("error", e.message)
            return
        note = ""
        try:
            mine = [m for m in providers.ollama_ps(url=s.url, key=self._ollama_key(), request=self._http)
                    if providers.same_model(m["name"], s.model)]
            if mine:
                note = f" ({mine[0]['gpu_percent']}% в видеокарте)"
        except providers.ProviderError:
            pass
        self._set_ollama_state("ready", f"{s.model} загружена в память{note}")

    def ollama_release(self, timeout: float = 4.0, force: bool = False) -> None:
        """При выходе выгрузить свои модели из памяти (только у своей, локальной Ollama; force — по кнопке)."""
        s = self.ollama_settings()
        if not (s.model and (s.unload_on_exit or force) and (providers.is_local_url(s.url) or force)):
            return

        def work() -> None:
            try:
                loaded = providers.ollama_ps(url=s.url, key=self._ollama_key(), request=self._http)
            except providers.ProviderError:
                return
            for m in loaded:
                if providers.same_model(m["name"], s.model) or providers.same_model(m["name"], s.smart_model):
                    try:
                        providers.ollama_unload(url=s.url, model=m["name"], key=self._ollama_key(), request=self._http)
                    except providers.ProviderError:
                        pass

        t = threading.Thread(target=work, name="altron-ollama-unload", daemon=True)
        t.start()
        t.join(timeout)
        self._fit_cache.clear()
        if force:
            self._set_ollama_state("idle", "Модель выгружена из памяти")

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
        """Кто отвечает по порядку, и пояснение, если выбранный мозг недоступен.
        Режим MiniBrain Only — большие модели не вызываются; Ollama Mode — первой отвечает Ollama;
        Hybrid — Ollama первая, если она подключена и другой мозг не выбран явно."""
        mode = self.minibrain.mode()
        if mode == "minibrain":
            return [], ""
        order = [p for p in self.cfg.get("brain_order", list(NAMES)) if p in NAMES]
        order += [p for p in NAMES if p not in order]
        ready = [p for p in order if self.available(p)]
        chosen, note = self.choice(), ""
        if mode == "ollama" or (mode == "hybrid" and chosen == "auto" and "ollama" in ready):
            chosen = "ollama"
        if chosen != "auto":
            if chosen in ready:
                ready.remove(chosen)
                ready.insert(0, chosen)
            elif ready:
                missing = "Ollama не подключена" if chosen == "ollama" else f"У {NAMES[chosen]} нет ключа"
                note = f"{missing} — отвечает {NAMES[ready[0]]}"
        return ready, note

    def active_brain(self) -> str | None:
        """Кто отвечает сейчас — для окна: большая модель, «minibrain» в режиме MiniBrain Only или никто."""
        if self.minibrain.mode() == "minibrain":
            return "minibrain"
        return (self.candidates()[0] or [None])[0]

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

    @property
    def minibrain(self) -> Any:
        """JARVIS MiniBrain — своя маленькая нейросеть для известных команд (jarvis_brain.brain_manager)."""
        from jarvis_brain.brain_manager import BrainManager  # noqa: PLC0415

        with self._guard:
            mini = getattr(self, "_minibrain", None)
            if mini is None:
                mini = self._minibrain = BrainManager(self.cfg, self.store, self.bus)
            return mini

    @property
    def memory(self) -> Any:
        """Умная память (memory.Memory): поиск по смыслу, повторы, секреты не сохраняются."""
        from .memory import Memory  # noqa: PLC0415

        mem = getattr(self, "_memory", None)
        if mem is None or mem.store is not self.store:
            mem = self._memory = Memory(self.cfg, self.store, self._http)
        return mem

    # ---------- «Стоп» ----------
    def stop(self, chat_id: str) -> bool:
        """Остановить ответ в разговоре. Действует со следующего события ответа: начатый инструмент
        доработает, но следующий шаг уже не начнётся. False — в этом разговоре сейчас никто не отвечает."""
        lock = self._locks.get(chat_id)
        if lock is None or not lock.locked():
            return False
        self._stops.add(chat_id)
        return True

    def _stopped(self, cid: str) -> bool:
        return cid in self._stops

    @staticmethod
    def _close_history(history: list[dict], answer: str) -> None:
        """После «Стоп» история Claude должна остаться правильной: на каждый вызов инструмента — результат,
        а оборванный ответ — сообщением ассистента, чтобы следующий ход начался с чистого места."""
        last = history[-1] if history else None
        if last and last.get("role") == "assistant":
            ids = [b.get("id") for b in last.get("content", []) if isinstance(b, dict) and b.get("type") == "tool_use"]
            if ids:
                history.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": i, "content": "Хозяин остановил ответ — не выполнено.",
                     "is_error": True} for i in ids]})
                last = history[-1]
        if last and last.get("role") == "user":
            history.append({"role": "assistant", "content": [
                {"type": "text", "text": (answer + "\n\n" if answer else "") + "(Хозяин остановил ответ.)"}]})

    # ---------- один ход разговора ----------
    def run(self, chat_id: str | None, text: str, channel: str = "web",
            allow_docs: list[str] | None = None) -> Iterator[dict]:
        """Ответить на сообщение. Отдаёт события: chat, text, tool, done, error.
        allow_docs — документы, которые хозяин сам отдал этому сообщению (кнопка «Анализировать»
        в разделе «Документы»): их содержимое можно отправить модели без повторного вопроса."""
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
        self._stops.discard(cid)
        if allow_docs and channel in ("web", "voice"):
            self._doc_grants[cid].update(str(p) for p in allow_docs[:20])
        try:
            # Известные команды выполняет JARVIS MiniBrain; не справился — обычный ход с большой моделью.
            if allow_docs or not (yield from self._mini_turn(cid, text, channel)):
                yield from self._turn(cid, text, channel)
        except Exception as e:  # noqa: BLE001 — сбой одного ответа не должен ронять окно чата или бота
            traceback.print_exc()
            log.exception("сбой ответа")
            yield {"type": "error", "message": f"Внутренняя ошибка Джарвиса: {type(e).__name__}: {e}"}
            yield {"type": "done", "text": ""}
        finally:
            self._stops.discard(cid)
            lock.release()

    def _tool_context(self, cid: str, text: str, channel: str) -> ToolContext:
        """Окружение инструментов одного ответа — одно и то же, кто бы ни отвечал."""
        local = channel in ("web", "voice")
        halted = partial(self._stopped, cid)
        return ToolContext(cfg=self.cfg, store=self.store, bus=self.bus, source="web" if local else channel,
                           # опасные действия подтверждаются в окне Джарвиса; из Telegram и терминала — нет
                           confirm=partial(self.confirmations.ask, stopped=halted) if local else None,
                           request=partial(self.confirmations.request, stopped=halted) if local else None,
                           stopped=halted, brain_obj=self, chat_id=cid, user_text=text,
                           grants=self._doc_grants[cid])

    # ---------- JARVIS MiniBrain ----------
    def _web_answers(self, brains: list[str]) -> bool:
        """Умеет ли модель, которая ответит, сама искать в интернете (тогда «найди в интернете» — ей)."""
        if not brains:
            return False
        return bool(self.cfg.get("web_search", True)) if brains[0] == "claude" else bool(websearch.configured(self.cfg))

    def _mini_turn(self, cid: str, text: str, channel: str) -> Iterator[dict]:
        """Ход без большой модели: MiniBrain узнаёт команду, действие выполняют обычные инструменты.
        Возвращает False, если фразу нужно передать большой модели; тогда здесь ещё ничего не сделано и не записано."""
        mini = self.minibrain
        if not mini.active():
            return False
        only = mini.mode() == "minibrain"
        brains, _ = self.candidates()
        chat = self.store.get_chat(cid) or {}
        display: list[dict] = chat.get("display", [])
        used: list[str] = []
        tctx = self._tool_context(cid, text, channel)
        tctx.brain = "minibrain"
        error = None
        decision = None
        try:
            decision = mini.decide(text, answering=not only and _just_asked(display))
            if decision.plan is None:
                if not only:
                    mini.note(decision, "handoff" if brains else "unknown")
                    return False
                mini.note(decision, "unknown")
                answer = mini.fallback(decision)
            else:
                env = mini.env(text, voice=channel == "voice", local=not channel.startswith("telegram"),
                               strict=bool(brains), web_answers=self._web_answers(brains), apps=tctx.list_apps)
                steps = mini.execute(decision, env, tctx)
                while True:
                    try:
                        ev = next(steps)
                    except StopIteration as e:
                        answer = e.value
                        break
                    used.append(ev["label"])
                    yield ev
                mini.note(decision, "done")
        except Handoff as h:
            mini.note(decision, "handoff" if brains else "unknown", h.reason)
            if brains:
                return False
            answer = h.say
        except ManagerError as e:            # модели нет или она не читается
            log.warning("MiniBrain: %s", e)
            if not only:
                return False
            answer, error = "", f"JARVIS MiniBrain не работает: {e}. Выбери другой режим в разделе «JARVIS MiniBrain»."
        except Exception as e:  # noqa: BLE001 — ошибка одной команды: разговор продолжит большая модель, если она есть
            log.exception("MiniBrain")
            if brains and not used:
                return False
            answer, error = "", f"JARVIS MiniBrain не справился с командой: {type(e).__name__}: {e}"

        stopped = self._stopped(cid)
        if stopped:
            answer = ""
            used.append("Остановлено")
            yield {"type": "tool", "name": "stopped", "label": "Остановлено"}
        if answer:
            yield {"type": "text", "text": answer}
        if error:
            yield {"type": "error", "message": error}

        # В историю пишется тот же вид сообщений, что и у больших моделей: они потом видят, что уже сделано.
        history: list[dict] = chat.get("api_messages", [])
        summary = chat.get("summary", "")
        ctx_text = context_block(now=now_local(), channel=channel, profile=self.store.profile(), memories=[],
                                 summary=summary if not history else "", auto_memory=self.memory.auto_enabled())
        history.append({"role": "user", "content": [{"type": "text", "text": ctx_text}, {"type": "text", "text": text}]})
        if answer:
            history.append({"role": "assistant", "content": [{"type": "text", "text": answer}]})
        else:
            self._close_history(history, "")
        intent = {"intent": decision.intent, "confidence": round(decision.confidence, 4)} if decision else {}
        display.append({"role": "user", "text": text, "ts": _now_iso(), "channel": channel.split(":")[0]})
        display.append({"role": "assistant", "text": answer, "ts": _now_iso(), "tools": used, "brain": "minibrain",
                        **intent, **({"error": error} if error else {})})
        self.store.save_chat(cid, api_messages=history, display=display, title=chat.get("title") or text[:48])
        yield {"type": "done", "text": answer, "brain": "minibrain", **intent}
        return True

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
                short = self._summarize(display, summary)
                if not short:
                    raise ValueError("пустая сводка")  # отказ модели: без сводки разговор забылся бы
                summary, history = short, []
                self.store.save_chat(cid, api_messages=history, summary=summary)
            except Exception as e:  # noqa: BLE001 — не вышло — продолжаем с полной историей
                log.warning("разговор не сжался: %s: %s", type(e).__name__, e)

        # «Запомни …» — в долгую память сразу, кто бы ни отвечал: не зависит от того, вызовет ли модель remember.
        mem = self.memory
        saved: dict | None = None
        fact = remember_request(text)
        if fact:
            try:
                r = mem.add(fact, source=f"{'голос' if channel == 'voice' else 'разговор'}, {now_local():%d.%m.%Y}")
                saved = {"id": r["id"], "text": r["fact"]["text"]}
            except ValueError:  # секрет или пустое — решать и объяснять будет модель
                saved = None

        # Важные факты — всегда; остальные — найденные по смыслу просьбы.
        try:
            memories = [m for m in mem.context(text, limit=MEMORIES_IN_CONTEXT) if not saved or m["id"] != saved["id"]]
        except Exception:  # noqa: BLE001 — поиск по смыслу сломался — как раньше, по словам
            log.exception("поиск в памяти")
            important = self.store.important_facts(limit=5)
            seen = {m["id"] for m in important}
            memories = important + [m for m in self.store.search_facts(text, limit=MEMORIES_IN_CONTEXT)
                                    if m["id"] not in seen][:MEMORIES_IN_CONTEXT]
        self.store.mark_used([m["id"] for m in memories])
        profile = self.store.profile()
        auto_memory = mem.auto_enabled()
        ctx_text = context_block(now=now_local(), channel=channel, profile=profile,
                                 memories=memories, summary=summary if not history else "", saved=saved,
                                 auto_memory=auto_memory)
        # История Claude дописывается всегда, кто бы ни ответил: так разговор продолжится с любым мозгом.
        history.append({"role": "user", "content": [{"type": "text", "text": ctx_text},
                                                    {"type": "text", "text": text}]})
        earlier = list(display)
        display.append({"role": "user", "text": text, "ts": _now_iso(), "channel": channel.split(":")[0]})
        self.store.save_chat(cid, api_messages=history, display=display, title=title)

        tctx = self._tool_context(cid, text, channel)
        answer_parts: list[str] = []
        used: list[str] = []
        failures: list[str] = []
        answered_by: str | None = None
        stopped = False

        if saved:
            used.append(BY_NAME["remember"].label)
            yield {"type": "tool", "name": "remember", "label": BY_NAME["remember"].label}
        if note:
            yield {"type": "tool", "name": "brain", "label": note}
        if not brains:
            failures.append("Нет ни одного мозга. Нажми ⚙️ «Мозг и ключи» и вставь ключ Claude, Gemini или Grok "
                            "или подключи свою модель в Ollama.")

        for i, brain in enumerate(brains):
            if self._stopped(cid):
                stopped = True
                break
            acted = False
            tctx.brain = brain   # кто отвечает: от этого зависит, спрашивать ли согласие на отправку документов
            if brain == "claude":
                steps = self._claude_turn(cid, history, tctx)
            else:
                ctx_full = context_block(now=now_local(), channel=channel, profile=profile,
                                         memories=memories, summary=summary, saved=saved, auto_memory=auto_memory)
                steps = self._other_turn(brain, earlier, f"{ctx_full}\n\n{text}", tctx)
            try:
                for ev in steps:
                    if self._stopped(cid):
                        stopped = True
                        break
                    if ev["type"] == "text":
                        answer_parts.append(ev["text"])
                        acted = True
                    elif ev["type"] == "tool":
                        used.append(ev["label"])
                        acted = acted or ev.get("name") != "notice"  # пометка — ещё не действие
                    yield ev
                stopped = stopped or self._stopped(cid)
                if stopped:
                    steps.close()  # закрывает поток к модели: генерация на её стороне тоже прекращается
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
        if stopped:
            self._close_history(history, answer)
            self.store.save_chat(cid, api_messages=history)
            used.append("Остановлено")
            yield {"type": "tool", "name": "stopped", "label": "Остановлено"}
        elif answered_by and answered_by != "claude" and answer:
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
    def _ollama_budget(self, s: providers.OllamaSettings, fixed_tokens: int | None = None) -> int:
        """Сколько символов истории передать своей модели. fixed_tokens — оценка подсказки, инструментов
        и нового сообщения (providers.fixed_prompt_tokens). Если прошлый ответ показал, что подсказка
        почти заняла весь num_ctx (Ollama тогда молча обрезает начало), история урезается сильнее."""
        budget = s.history_chars(fixed_tokens=fixed_tokens)
        last = monitor.METRICS.last_generation(s.model)
        if last and last.prompt_tokens and last.num_ctx == s.num_ctx:
            predict = s.options()["num_predict"]
            limit = s.num_ctx - (s.num_ctx // 4 if predict < 0 else predict)
            if last.prompt_tokens > 0.85 * limit:
                budget = max(1200, int(budget * 0.85 * limit / last.prompt_tokens))
        return budget

    def _other_turn(self, brain: str, earlier: list[dict], message: str, tctx: ToolContext) -> Iterator[dict]:
        transcript: list[dict] = []
        recent = earlier[-TRANSCRIPT_MESSAGES:]
        settings = self.ollama_settings() if brain == "ollama" else None
        if settings:
            # У своей модели «память» короче: берём столько последних сообщений, сколько влезет
            # в num_ctx вместе с подсказкой, инструментами, новым сообщением и местом под ответ.
            # тематические инструменты — по сообщению и двум последним репликам
            topic = " ".join([tctx.user_text or message] + [str(m.get("text") or "")[:400] for m in recent[-2:]])
            chosen = tools_for(topic)
            fixed = providers.fixed_prompt_tokens(SYSTEM_PROMPT + providers.web_note(tctx.cfg), message, chosen)
            room = settings.room_tokens(fixed_tokens=fixed)
            warn = (settings.model, settings.num_ctx)
            if room < providers.TIGHT_ROOM_TOKENS and warn not in self._ctx_warned:
                self._ctx_warned.add(warn)
                yield {"type": "tool", "name": "notice",
                       "label": f"Окно модели мало (num_ctx {settings.num_ctx}): подсказка и инструменты занимают его "
                                "почти целиком, и я буду забывать начало разговора. Поставь num_ctx 8192 "
                                "в ⚙️ → Ollama → «Параметры модели»"}
            recent = trim_history(recent, self._ollama_budget(settings, fixed))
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
        if settings:
            yield from self._ollama_turn(settings, transcript, tctx, chosen)
            return
        turn = providers.gemini_turn if brain == "gemini" else providers.grok_turn
        yield from turn(key=self.cfg.provider_key(brain), model=str(self.cfg.get(f"{brain}_model")),
                        system=SYSTEM_PROMPT, transcript=transcript, tctx=tctx, request=self._http)

    def _ollama_turn(self, s: providers.OllamaSettings, transcript: list[dict], tctx: ToolContext,
                     tools: list | None = None) -> Iterator[dict]:
        """FAST — основная модель без размышлений. SMART — с размышлениями (если модель и Ollama умеют)
        и моделью побольше, если она задана и помещается в память; иначе отвечает основная."""
        models = [s.model]
        if s.smart and s.smart_model and not providers.same_model(s.smart_model, s.model):
            fit = self.ollama_fit(s, s.smart_model)
            if fit.ok:
                models.insert(0, s.smart_model)
                if fit.verdict == "partial":
                    yield {"type": "tool", "name": "notice", "label": f"{s.smart_model}: часть модели на процессоре — "
                                                                       "ответ будет медленнее"}
            else:
                yield {"type": "tool", "name": "notice", "label": f"{s.smart_model}: {fit.message} — отвечает {s.model}"}
        for i, model in enumerate(models):
            info = self.ollama_probe(s.url, model)
            think = providers.think_param(info["version"], info["capabilities"], want=s.smart)
            produced = False
            try:
                for ev in providers.ollama_turn(
                        url=s.url, model=model, key=self._ollama_key(), system=SYSTEM_PROMPT, transcript=transcript,
                        tctx=tctx, num_ctx=s.num_ctx, options=s.options(), keep_alive=s.keep_alive, think=think,
                        stream=self._stream, tools=tools):
                    produced = produced or ev["type"] == "text" or (ev["type"] == "tool" and ev.get("name") != "notice")
                    yield ev
                return
            except ProviderError as e:
                nxt = models[i + 1] if i + 1 < len(models) else None
                if nxt is None or produced or e.kind not in ("memory", "missing", "version", "timeout"):
                    raise
                self._fit_cache.clear()
                reason = {"memory": "не хватило памяти", "missing": "не скачана",
                          "version": "нужна новая Ollama", "timeout": "слишком долго"}[e.kind]
                yield {"type": "tool", "name": "notice", "label": f"{model}: {reason} — отвечает {nxt}"}

    # ---------- Claude ----------
    def _claude_turn(self, cid: str, history: list[dict], tctx: ToolContext) -> Iterator[dict]:
        container: str | None = None
        pauses = json_retries = 0
        model, effort = self.claude_setup()
        try:
            for _ in range(MAX_STEPS):
                if tctx.stopped():
                    return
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
            who = "Хозяин" if m.get("role") == "user" else "Джарвис"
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


def _just_asked(display: list[dict]) -> bool:
    """Большая модель только что задала вопрос: короткая фраза хозяина скорее ответ ей, чем команда."""
    last = display[-1] if display else {}
    if last.get("role") != "assistant" or last.get("brain") == "minibrain" or not str(last.get("text") or "").rstrip().endswith("?"):
        return False
    try:
        return now_local() - dt.datetime.fromisoformat(last["ts"]) < dt.timedelta(minutes=5)
    except (KeyError, TypeError, ValueError):
        return False


def describe_due(rem: dict) -> str:
    try:
        when = dt.datetime.fromisoformat(rem["due"]).strftime("%H:%M")
    except (KeyError, ValueError):
        when = ""
    return f"⏰ Напоминание{(' (' + when + ')') if when else ''}: {rem['text']}"


_REMEMBER = re.compile(
    r"^\W*(?:джарвис\W+)?(?:пожалуйста\W+)?запомни(?:те)?(?:\W+пожалуйста)?[\s,:—–-]+"
    r"(?:(?:то|вот)?,?\s*что\s+)?(?P<fact>.+)$", re.IGNORECASE | re.DOTALL)
# Пароли, карты, документы и коды не сохраняются (так же велит SYSTEM_PROMPT): решать и объяснять — модели.
_SECRET = re.compile(r"парол|пин-?код|\bpin\b|cvv|cvc|карт[аыуе]\b|паспорт|снилс|\bинн\b|код\w* доступ|"
                     r"токен|api[- ]?key|ключ\w* (?:api|от)|сид-?фраз|seed", re.IGNORECASE)
_PRONOUN_ONLY = {"это", "это всё", "это все", "его", "её", "ее", "их", "так", "вот это", "всё это", "все это"}


def remember_request(text: str) -> str | None:
    """«Запомни, что …» → факт для долгой памяти, который сохраняется сразу, не дожидаясь модели:
    маленькие модели часто отвечают «запомнил», так и не вызвав remember. None — не просьба запомнить,
    просьба без самого факта («запомни это» — что именно, решает модель по разговору) или в ней секрет."""
    m = _REMEMBER.match(text.strip())
    if not m:
        return None
    fact = " ".join(m.group("fact").split()).strip(" .!")
    if (len(fact) < 6 or fact.endswith("?") or fact.lower() in _PRONOUN_ONLY or _SECRET.search(fact)
            or re.search(r"\d(?:[\s-]?\d){11,}", fact)):  # 12+ цифр подряд — похоже на номер карты или документа
        return None
    return f"Хозяин просил запомнить: {fact}"


def trim_history(messages: list[dict], budget: int, *, keep_whole: int = KEEP_WHOLE,
                 old_chars: int = OLD_MESSAGE_CHARS) -> list[dict]:
    """История для своей модели: без сообщений-ошибок и пустых, старые длинные ответы сокращены,
    последние keep_whole — целиком (но не больше половины budget). Набирается с конца, пока влезает в budget; сообщение, которое
    уже не влезает целиком, сокращается (так недавний длинный ответ не пропадает совсем).
    Долговременная память (факты, профиль) сюда не входит: она приходит блоком <context> в новом сообщении."""
    useful = [m for m in messages if (m.get("text") or "").strip() and not (m.get("error") and m.get("role") != "user")]
    out: list[dict] = []
    used = 0
    one = max(old_chars, budget // 2)  # одно сообщение не больше половины: рядом должен остаться и вопрос к нему
    for i in range(len(useful) - 1, -1, -1):
        text = useful[i]["text"].strip()
        limit = old_chars if i < len(useful) - keep_whole else one
        if len(text) > limit:
            text = text[:limit].rstrip() + " […]"
        room = budget - used
        if len(text) > room:
            if room >= 300:
                out.insert(0, {**useful[i], "text": text[:room - 4].rstrip() + " […]"})
            break
        out.insert(0, {**useful[i], "text": text})
        used += len(text)
    return out
