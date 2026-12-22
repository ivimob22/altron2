"""Мозг Джарвиса: разговор с моделью, вызов инструментов, потоковый ответ.

Один ход разговора: сообщение хозяина (с блоком <context>) → модель отвечает текстом или
просит инструменты → Джарвис их выполняет → снова модель → … пока не будет готов ответ.

Моделей («мозгов») может быть несколько: Claude, Gemini, Grok — у каждой свой ключ — и своя
модель в Ollama на компьютере хозяина (без ключа). Отвечает выбранная в настройках, а если она
не смогла (нет денег, лимит, нет связи), ход принимает следующая. Всё, что уже сделано и сказано,
передаётся вместе с ходом: второй раз напоминание не поставится (ToolContext.journal). Мозг, который
только что сбоил, какое-то время не спрашивается первым (Brain._order).

История разговора для Claude только дописывается (append-only) и хранится целиком, вместе с блоками
размышлений модели: так ответы связны, а кэш подсказок работает. Когда разговор становится слишком
длинным, начало пересказывается, а последние реплики остаются дословно (dialog.py). Пересказ для
остальных мозгов готовится в фоне после ответа — тем же мозгом, который отвечал.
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
from typing import Any, Callable, Iterator

import anthropic

from jarvis_brain.brain_manager import ManagerError
from jarvis_brain.intents import Handoff

from . import dialog, hardware, monitor, providers, router, websearch
from .config import Config, anthropic_login_exists
from .confirm import Confirmations
from .dialog import trim_history
from .events import EventBus
from .prompts import SUMMARY_PROMPT, SYSTEM_PROMPT, context_block, system_prompt
from .providers import NAMES, ProviderError
from .storage import Store, now_local
from .tools import BY_NAME, ToolContext, api_tools, brain_external, is_read_only, run_calls, tools_for

FALLBACK_BETA = "server-side-fallback-2026-07-01"
BINDING_BETA = "thinking-binding-controls-2026-08-01"
log = logging.getLogger("altron")
MAX_STEPS = 16            # сколько раз за один ход можно обратиться к Claude
MAX_PAUSE_RESUMES = 4     # продолжений после pause_turn (долгий поиск в интернете)
MAX_JSON_RETRIES = 2      # повторов, если ввод инструмента пришёл нечитаемым
MAX_CUT_CALLS = 2         # сколько раз вызов инструмента может не поместиться в ответ
COMPACT_AT_CHARS = 260_000  # примерно 100 тыс. токенов истории — пора сжимать
MEMORIES_IN_CONTEXT = 5
SPEEDS = ("auto", "fast", "normal", "smart")  # скорость ответа Claude (см. Brain.claude_setup)
EFFORTS = ("low", "medium", "high", "xhigh", "max")
# Пометки в ходе ответа: это ещё не действие, после них текст не начинается с нового абзаца.
_MARKS = {"notice", "brain", "switch", "compact"}
DIGEST_CHARS = 200_000    # сколько символов разговора пересказывается за один запрос к внешнему мозгу
DIGEST_TOKENS = 700       # предел длины пересказа, который делает своя модель
RESUME_NOTE = ("(Служебное: связь оборвалась, и ответ прервался на этом месте. Продолжи ровно с него: "
               "без повторов, извинений и вступлений.)")
STOPPED_NOTE = "(Хозяин остановил ответ.)"
BROKEN_NOTE = "(Ответ оборвался из-за сбоя.)"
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
                 http: providers.Request | None = None, stream: providers.Stream | None = None,
                 sse: providers.Stream | None = None):
        self.cfg = cfg
        self.store = store
        self.bus = bus
        self._client = client
        self._http = http or providers.request_json  # запросы к Gemini, Grok и Ollama (в тестах — подмена)
        self._stream = stream or providers.stream_ndjson  # потоковые ответы Ollama (в тестах — подмена)
        self._sse = sse  # потоковые ответы Gemini и Grok (см. _live_stream)
        self._resting: dict[str, tuple[float, str]] = {}  # мозг → (до какого времени не спрашивать первым, почему)
        self._local_room = 6000  # сколько символов разговора влезло в окно своей модели в прошлый раз
        self._digests: dict[str, tuple[threading.Event, str]] = {}  # фоновые пересказы: разговор → (отмена, мозг)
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
        self.wake("claude")

    def has_credentials(self) -> bool:
        if self._client is not None or self.cfg.anthropic_key or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
            return True
        return anthropic_login_exists()

    # ---------- скорость Claude ----------
    def speed(self) -> str:
        chosen = self.store.get_setting("speed", "") or str(self.cfg.get("speed", "normal"))
        return chosen if chosen in SPEEDS else "normal"

    def claude_setup(self, level: str = "normal", voice: bool = False) -> tuple[str, str]:
        """Модель и глубина размышлений Claude для текущей скорости. В «Авто» решает трудность просьбы (router.py):
        простое — быстрая модель, трудное — глубокие размышления; вслух думаем на ступень меньше: ждать голос дольше."""
        speed, spoken = self.speed(), False
        if speed == "auto":
            speed = {"simple": "fast", "hard": "smart"}.get(level, "normal")
            spoken = voice
        effort = str(self.cfg.get("effort", "medium"))
        rank = EFFORTS.index(effort) if effort in EFFORTS else 1
        if speed == "fast":
            fast = str(self.cfg.get("fast_model") or "").strip()
            return (fast if fast and fast not in self._fast_unavailable else self.cfg.model), "low"
        if speed == "smart":  # не меньше, чем настроено для обычных ответов
            rank = max(rank, EFFORTS.index("high"))
        return self.cfg.model, EFFORTS[max(0, rank - 1) if spoken else rank]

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
        self.wake("ollama")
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
        self.wake("ollama")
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

    def wake(self, provider: str | None = None) -> None:
        """Снова спрашивать мозг в обычном порядке: хозяин вставил ключ, пополнил счёт или выбрал его сам."""
        if provider is None:
            self._resting.clear()
        else:
            self._resting.pop(provider, None)

    def resting(self) -> dict[str, dict]:
        """Мозги, которые недавно сбоили и пока спрашиваются последними (для окна): {мозг: {seconds, reason}}."""
        now = time.monotonic()
        return {p: {"seconds": round(until - now), "reason": why} for p, (until, why) in list(self._resting.items())
                if until > now}

    def _order(self) -> tuple[list[str], str]:
        """candidates(), но недавно сбоившие — в конце: иначе каждое сообщение сначала ждало бы упавший сервис."""
        ready, note = self.candidates()
        tired = [p for p in ready if p in self.resting()]
        if not tired or len(tired) == len(ready):
            return ready, note
        order = [p for p in ready if p not in tired] + tired
        if order[0] != ready[0]:
            note = f"{NAMES[ready[0]]} недавно не ответил — пока отвечает {NAMES[order[0]]}"
        return order, note

    def _chat_lock(self, chat_id: str) -> threading.Lock:
        with self._guard:
            return self._locks[chat_id]

    def _request(self, messages: list[dict], container: str | None,
                 model: str | None = None, effort: str | None = None, final: bool = False) -> dict:
        betas = [BINDING_BETA]
        model = model or self.cfg.model
        kwargs: dict[str, Any] = {
            "model": model,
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
        if final:  # шаги кончились: ответ по тому, что уже известно
            kwargs["tool_choice"] = {"type": "none"}
        if self.cfg.get("fallbacks", True) and "haiku" not in model:  # у Haiku запасной модели на сервере нет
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
    def _close_history(history: list[dict], tail: str, why: str = STOPPED_NOTE,
                       done: list[tuple[str, bool]] | None = None) -> None:
        """Оборванный ответ не должен ломать историю Claude: на каждый вызов инструмента — результат, а сказанное
        (tail — то, чего в истории ещё нет) — сообщением ассистента, чтобы следующий ход начался с чистого места.
        done — результаты вызовов этого шага, которые успели выполниться: их нельзя назвать несделанными."""
        ids = dialog.closing(history)
        if ids:
            out = "Хозяин остановил ответ — не выполнено." if why == STOPPED_NOTE else "Не выполнено: ответ оборвался."
            results = [*(done or []), *[(out, True)] * len(ids)]
            history.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": i, "content": text, **({"is_error": True} if is_err else {})}
                for i, (text, is_err) in zip(ids, results)]})
        text = "\n\n".join(t for t in (tail, why) if t)
        if text and (tail or (history and history[-1].get("role") == "user")):
            history.append({"role": "assistant", "content": [{"type": "text", "text": text}]})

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
        self._cancel_digests(cid)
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
                           grants=self._doc_grants[cid], journal=[])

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
        brains, _ = self._order()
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
        # В историю пишется тот же вид сообщений, что и у больших моделей: они потом видят, что уже сделано.
        # Запись — до ответа в окно: сделанное не потеряется, даже если окно сейчас закроют.
        history: list[dict] = chat.get("api_messages", [])
        summary = chat.get("summary", "")
        if not history and display:
            history = dialog.claude_history(display[min(int(chat.get("summary_upto") or 0), len(display)):], summary)
        ctx_text = context_block(now=now_local(), channel=channel, profile=self.store.profile(), memories=[],
                                 summary=summary if not history else "", auto_memory=self.memory.auto_enabled())
        history.append({"role": "user", "content": [{"type": "text", "text": ctx_text}, {"type": "text", "text": text}]})
        if answer:
            history.append({"role": "assistant", "content": [{"type": "text", "text": answer}]})
        else:
            self._close_history(history, "", STOPPED_NOTE if stopped else BROKEN_NOTE)
        intent = {"intent": decision.intent, "confidence": round(decision.confidence, 4)} if decision else {}
        display.append({"role": "user", "text": text, "ts": _now_iso(), "channel": channel.split(":")[0]})
        display.append({"role": "assistant", "text": answer, "ts": _now_iso(), "tools": used, "brain": "minibrain",
                        **intent, **({"error": error} if error else {})})
        self.store.save_chat(cid, api_messages=history, display=display, title=chat.get("title") or text[:48])
        if stopped:
            yield {"type": "tool", "name": "stopped", "label": "Остановлено"}
        if answer:
            yield {"type": "text", "text": answer}
        if error:
            yield {"type": "error", "message": error}
        yield {"type": "done", "text": answer, "brain": "minibrain", **intent}
        return True

    def _turn(self, cid: str, text: str, channel: str) -> Iterator[dict]:
        chat = self.store.get_chat(cid) or {}
        history: list[dict] = chat.get("api_messages", [])
        display: list[dict] = chat.get("display", [])
        summary: str = chat.get("summary", "")
        upto = min(int(chat.get("summary_upto") or 0), len(display))
        title = chat.get("title") or text[:48]
        voice = channel == "voice"
        previous = next((str(m.get("text") or "") for m in reversed(display) if m.get("role") == "user"), "")
        level = router.difficulty(text, previous=previous, voice=voice)
        brains, note = self._order()

        # Сжимает Claude и только когда отвечает сама: разговор со своей моделью ради пересказа никуда не уходит.
        if brains[:1] == ["claude"] and len(json.dumps(history, ensure_ascii=False)) > COMPACT_AT_CHARS:
            yield {"type": "tool", "name": "compact", "label": "Сжимаю длинный разговор"}
            try:
                history, summary, upto = self._compact(display, summary, upto)
                self.store.save_chat(cid, api_messages=history, summary=summary, summary_upto=upto)
            except Exception as e:  # noqa: BLE001 — не вышло — продолжаем с полной историей
                log.warning("разговор не сжался: %s: %s", type(e).__name__, e)
        if not history and display:
            history = dialog.claude_history(display[upto:], summary)

        # «Запомни …» — в долгую память сразу, кто бы ни отвечал: не зависит от того, вызовет ли модель remember.
        mem = self.memory
        saved: dict | None = None
        fact = remember_request(text)
        if fact:
            try:
                r = mem.add(fact, source=f"{'голос' if voice else 'разговор'}, {now_local():%d.%m.%Y}")
                saved = {"id": r["id"], "text": r["fact"]["text"]}
            except ValueError:  # секрет или пустое — решать и объяснять будет модель
                saved = None
        memories = [m for m in self._recall(text, previous) if not saved or m["id"] != saved["id"]]
        self.store.mark_used([m["id"] for m in memories])
        context = partial(context_block, now=now_local(), channel=channel, profile=self.store.profile(),
                          memories=memories, saved=saved, auto_memory=mem.auto_enabled())
        # История Claude дописывается всегда, кто бы ни ответил: так разговор продолжится с любым мозгом.
        opening = {"role": "user", "content": [
            {"type": "text", "text": context(summary=summary if not history else "")}, {"type": "text", "text": text}]}
        history.append(opening)
        earlier = list(display)
        asked = {"role": "user", "text": text, "ts": _now_iso(), "channel": channel.split(":")[0]}
        display.append(asked)
        self.store.save_chat(cid, api_messages=history, display=display, title=title)

        tctx = self._tool_context(cid, text, channel)
        said: list[str] = []      # всё, что хозяин увидел
        loose: list[str] = []     # из этого — чего ещё нет в истории Claude
        used: list[str] = []
        failures: list[str] = []
        answered_by: str | None = None
        model = ""
        gap = ""                  # как присоединить следующий текст: "block" — новым абзацем, "resume" — продолжением
        refused = stopped = finished = False
        steps: Any = None

        def close(why: str, error: str | None) -> str:
            """Записать ответ, каким он получился: целиком, оборванный или только с ошибкой."""
            answer = "".join(said).strip()
            tail = "".join(loose).strip()
            if refused:
                # Ход, на который модель отказалась отвечать, из истории убирается: иначе отказом
                # заканчивалось бы и каждое следующее сообщение этого разговора.
                del history[next(i for i, m in enumerate(history) if m is opening):]
                asked["refused"] = True
            elif why or tail:
                self._close_history(history, tail, why, tctx.step)
            reply = {"role": "assistant", "text": answer, "ts": _now_iso(), "tools": used}
            reply.update({k: v for k, v in (("brain", answered_by), ("model", model), ("error", error)) if v})
            if refused:
                reply["refused"] = True
            display.append(reply)
            self.store.save_chat(cid, api_messages=history, display=display)
            return answer

        try:
            if saved:
                used.append(BY_NAME["remember"].label)
                yield {"type": "tool", "name": "remember", "label": BY_NAME["remember"].label}
            if note:
                yield {"type": "tool", "name": "brain", "label": note}
            if not brains:
                failures.append("Нет ни одного мозга. Нажми ⚙️ «Мозг и ключи» и вставь ключ Claude, Gemini или Grok "
                                "или подключи свою модель в Ollama.")

            queue = list(brains)
            resumed: set[str] = set()     # кто уже продолжал собственный оборванный ответ
            private = False               # своя модель читала документы или экран: до конца ответа внешним — ни слова
            while queue:
                if self._stopped(cid):
                    stopped = True
                    break
                brain = queue.pop(0)
                if tctx.brain == "ollama" and not brain_external(tctx) and dialog.carries_private(tctx.journal):
                    private = True
                tctx.brain = brain   # кто отвечает: от этого зависит, спрашивать ли согласие на отправку документов
                baton = ""
                if tctx.journal or "".join(said).strip():
                    # Прошлый мозг оборвался на середине: этот продолжает, зная, что уже сделано и сказано.
                    # Прочитанное своей моделью (документы, экран) внешнему мозгу без согласия не передаётся.
                    hide = private and brain_external(tctx)
                    baton = dialog.handover_note(tctx.journal, "".join(said).strip(), hide_private=hide)
                    if hide:
                        tctx.journal = dialog.without_private(tctx.journal)
                    gap = gap or "resume"
                if brain == "claude":
                    if baton:
                        history[-1]["content"].append({"type": "text", "text": baton})
                    steps = self._claude_turn(cid, history, tctx, level, voice,
                                              rebuild=partial(dialog.claude_history, earlier[upto:], summary))
                else:
                    message = "\n\n".join(p for p in (context(summary=summary), text, baton) if p)
                    steps = self._other_turn(brain, earlier[upto:], message, tctx, level,
                                             router.wants_long(text, previous))
                try:
                    for ev in steps:
                        kind = ev["type"]
                        if kind == "kept":        # сказанное записано в историю Claude (и до проверки «Стоп» тоже)
                            loose.clear()
                            continue
                        if self._stopped(cid):
                            stopped = True
                            break
                        if kind == "model":
                            model = ev["name"]
                            continue
                        if kind == "refused":
                            refused = True
                            continue
                        if kind == "resume":
                            gap = "resume"
                            continue
                        if kind == "text":
                            if gap and ev["text"].strip():
                                join = dialog.glue if gap == "block" else dialog.resume
                                ev, gap = {**ev, "text": join("".join(said), ev["text"])}, ""
                            said.append(ev["text"])
                            loose.append(ev["text"])
                        elif kind == "tool":
                            used.append(ev["label"])
                            if ev.get("name") not in _MARKS:
                                gap = "block"
                        yield ev
                    stopped = stopped or self._stopped(cid)
                    if stopped:
                        steps.close()  # закрывает поток к модели: генерация на её стороне тоже прекращается
                    else:
                        self.wake(brain)
                    answered_by, failures = brain, []
                    break
                except ProviderError as e:
                    answered_by = brain
                    if e.rest:
                        self._resting[brain] = (time.monotonic() + e.rest, e.message)
                    if e.kind == "empty" and self._changed(tctx):
                        failures = []      # всё сделано, просто модель ничего не сказала
                        break
                    if e.cut and brain not in resumed:  # тот же мозг продолжит с места, где пропала связь
                        resumed.add(brain)
                        queue.insert(0, brain)
                        yield {"type": "tool", "name": "notice", "label": "Связь оборвалась — продолжаю"}
                        continue
                    failures.append(e.message if len(brains) == 1 else f"{NAMES[brain]}: {e.message}")
                    if queue:
                        yield {"type": "tool", "name": "switch",
                               "label": f"{NAMES[brain]} не ответил — спрашиваю {NAMES[queue[0]]}"}

            if not stopped and not failures and not "".join(said).strip():
                if self._changed(tctx) or saved:
                    said.append("Готово.")
                    loose.append("Готово.")
                    yield {"type": "text", "text": "Готово."}
                else:
                    failures.append("Ответ пришёл пустым. Повтори вопрос.")
            error = "\n".join(failures) or None
            if stopped:
                used.append("Остановлено")
            # Ответа совсем нет, а вопрос последний в истории — он там и останется: «повтори» сработает само.
            broken = bool(error) and (bool("".join(loose).strip()) or history[-1] is not opening)
            answer = close(STOPPED_NOTE if stopped else BROKEN_NOTE if broken else "", error)
            finished = True
            if stopped:
                yield {"type": "tool", "name": "stopped", "label": "Остановлено"}
            if error:
                yield {"type": "error", "message": error}
            elif answered_by and not stopped and not refused:
                self._digest_later(cid, answered_by)
            yield {"type": "done", "text": answer, **({"brain": answered_by} if answered_by else {}),
                   **({"model": model} if model else {})}
        finally:
            if not finished:  # окно закрыли посреди ответа или случилась поломка: сказанное не теряем
                if steps is not None:
                    steps.close()
                answered_by = answered_by or tctx.brain or None
                used.append("Прервано")
                close(BROKEN_NOTE, None)

    @staticmethod
    def _changed(tctx: ToolContext) -> bool:
        """Сделано ли в этом ответе что-нибудь, кроме чтения."""
        return any(not e["error"] and not is_read_only(e["name"], e["args"]) for e in tctx.journal or [])

    def _recall(self, text: str, previous: str) -> list[dict]:
        """Что из долгой памяти показать модели: важные факты — всегда, остальные — найденные по смыслу просьбы.
        Реплику вроде «а как его зовут?» без предыдущей не понять, поэтому тогда ищем и по ней."""
        try:
            found = self.memory.context(text, limit=MEMORIES_IN_CONTEXT)
            if previous and router.is_follow_up(text):
                seen = {m["id"] for m in found}
                found += [m for m in self.memory.context(previous, limit=3) if m["id"] not in seen]
            return found
        except Exception:  # noqa: BLE001 — поиск по смыслу сломался — как раньше, по словам
            log.exception("поиск в памяти")
            important = self.store.important_facts(limit=5)
            seen = {m["id"] for m in important}
            return important + [m for m in self.store.search_facts(text, limit=MEMORIES_IN_CONTEXT)
                                if m["id"] not in seen][:MEMORIES_IN_CONTEXT]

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

    def _live_stream(self) -> providers.Stream | None:
        """Поток ответов Gemini и Grok. Если запросы подменены (http), а поток нет, — ответ целиком, через http."""
        return self._sse or (providers.stream_sse if self._http is providers.request_json else None)

    def _other_turn(self, brain: str, recent: list[dict], message: str, tctx: ToolContext,
                    level: str = "normal", long: bool = False) -> Iterator[dict]:
        """recent — реплики, которых нет в пересказе (сам пересказ уже в message, в блоке <context>)."""
        if brain != "ollama":
            fit = trim_history(recent, dialog.CLOUD_HISTORY_CHARS, keep_whole=10, old_chars=dialog.CLOUD_OLD_CHARS)
            name = str(self.cfg.get(f"{brain}_model"))
            turn = providers.gemini_turn if brain == "gemini" else providers.grok_turn
            yield {"type": "model", "name": name}
            yield from turn(key=self.cfg.provider_key(brain), model=name, system=SYSTEM_PROMPT,
                            transcript=dialog.transcript(fit, message), tctx=tctx, request=self._http, sse=self._live_stream())
            return
        # У своей модели «память» короче: берём столько последних сообщений, сколько влезет
        # в num_ctx вместе с подсказкой, инструментами, новым сообщением и местом под ответ.
        s = self.ollama_settings().resolve(level, long)
        # тематические инструменты — по сообщению и двум последним репликам
        topic = " ".join([tctx.user_text or message] + [str(m.get("text") or "")[:400] for m in recent[-2:]])
        chosen = tools_for(topic, self.cfg)
        system = system_prompt({t.name for t in chosen})
        fixed = providers.fixed_prompt_tokens(system + providers.web_note(tctx.cfg), message, chosen)
        warn = (s.model, s.num_ctx)
        if s.room_tokens(fixed_tokens=fixed) < providers.TIGHT_ROOM_TOKENS and warn not in self._ctx_warned:
            self._ctx_warned.add(warn)
            yield {"type": "tool", "name": "notice",
                   "label": f"Окно модели мало (num_ctx {s.num_ctx}): подсказка и инструменты занимают его "
                            "почти целиком, и я буду забывать начало разговора. Поставь num_ctx 8192 "
                            "в ⚙️ → Ollama → «Параметры модели»"}
        budget = self._ollama_budget(s, fixed)
        self._local_room = budget
        yield from self._ollama_turn(s, dialog.transcript(trim_history(recent, budget), message), tctx, chosen, system)

    def _ollama_turn(self, s: providers.OllamaSettings, transcript: list[dict], tctx: ToolContext,
                     tools: list | None = None, system: str = SYSTEM_PROMPT) -> Iterator[dict]:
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
            yield {"type": "model", "name": model}
            try:
                for ev in providers.ollama_turn(
                        url=s.url, model=model, key=self._ollama_key(), system=system, transcript=transcript,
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
    def _claude_stream(self, kwargs: dict, opened: list) -> Iterator[Any]:
        """События ответа, последним — собранное сообщение. opened — отметка, что Anthropic начала отвечать:
        сбои до этого SDK уже повторил сам."""
        with self.client.beta.messages.stream(**kwargs) as stream:
            opened.append(True)
            ended = False
            for event in stream:
                ended = ended or event.type == "message_stop"
                yield event
            message = stream.get_final_message() if ended else None
            if message is None or message.stop_reason is None:  # поток закрылся без признака конца: это обрыв, а не полный ответ
                raise ProviderError("Нет связи с Claude. Проверь интернет.", "offline")
            yield message

    def _claude_turn(self, cid: str, history: list[dict], tctx: ToolContext, level: str = "normal",
                     voice: bool = False, rebuild: Callable[[], list[dict]] | None = None) -> Iterator[dict]:
        """rebuild — собрать прежнюю историю заново из текста, если Anthropic не приняла её как есть."""
        container: str | None = None
        steps = pauses = json_retries = retries = cuts = 0
        resumed = False
        suspect = ""                           # быстрая модель, которой Anthropic только что отказала
        original: list[dict] | None = None     # история до пересборки: вернётся, если пересборка не помогла
        model, effort = self.claude_setup(level, voice)
        yield {"type": "model", "name": model}
        while True:
            if tctx.stopped():
                return
            steps += 1
            final = steps > MAX_STEPS
            if final:
                yield {"type": "tool", "name": "notice", "label": providers.MANY_STEPS}
                if history[-1]["role"] == "user":
                    history[-1]["content"].append({"type": "text", "text": providers.FINAL_NOTE})
            step_text = ""
            msg = None
            opened: list = []
            started, first = time.monotonic(), None
            kwargs = self._request(history, container, model, effort, final)
            try:
                for event in providers.interruptible(lambda: self._claude_stream(kwargs, opened), tctx.stopped):
                    if event.type == "message":
                        msg = event
                    elif event.type == "text":
                        first = first or time.monotonic()
                        step_text += event.text
                        yield {"type": "text", "text": event.text}
                    elif event.type == "content_block_start" and \
                            getattr(event.content_block, "type", "") == "server_tool_use":
                        name = event.content_block.name
                        label = {"web_search": "Ищу в интернете", "web_fetch": "Читаю страницу"}.get(name, name)
                        yield {"type": "tool", "name": name, "label": label}
            except Exception as e:  # noqa: BLE001
                if isinstance(e, TypeError) and "authentication" not in str(e):
                    raise
                refused_request = isinstance(e, (anthropic.BadRequestError, anthropic.NotFoundError,
                                                 anthropic.PermissionDeniedError))
                garbled = isinstance(e, ValueError)  # ввод инструмента пришёл таким, что его не разобрать
                if refused_request and model != self.cfg.model and not _no_money(e):
                    # Быструю модель этот ключ не получил (нет доступа, она не умеет что-то из запроса):
                    # Anthropic отказала сразу, ещё до ответа, — тот же шаг отвечает основная модель.
                    log.warning("быстрая модель %s недоступна (%s), отвечает %s", model, e.message, self.cfg.model)
                    yield {"type": "tool", "name": "notice",
                           "label": f"Быстрая модель {model} недоступна — отвечает {self.cfg.model}"}
                    # Запомнить отказ можно, только если дело в самой модели, а не в этом разговоре.
                    about_model = not isinstance(e, anthropic.BadRequestError) or (
                        _ABOUT_MODEL.search(str(e.message)) and not _ABOUT_TALK.search(str(e.message)))
                    suspect, model, steps = model if about_model else "", self.cfg.model, steps - 1
                    yield {"type": "model", "name": model}
                    continue
                if isinstance(e, anthropic.BadRequestError) and steps == 1 and rebuild and len(history) > 1 \
                        and original is None and not _no_money(e):
                    # Не принята прежняя история (слишком длинная, осталась незакрытой) — продолжаем с её пересказа.
                    log.warning("история разговора не принята (%s), собираю заново", e.message)
                    original, suspect = list(history), ""  # дело было в истории, а не в быстрой модели
                    history[:] = [*rebuild(), history[-1]]
                    steps -= 1
                    continue
                if original is not None and steps == 1:
                    history[:] = original
                if garbled or (opened and _claude_error(e, model).passing):
                    if step_text.strip() and not resumed:
                        # Часть ответа хозяин уже видит: модель продолжает с этого места.
                        resumed = True
                        history.append({"role": "assistant", "content": [{"type": "text", "text": step_text.rstrip()}]})
                        history.append({"role": "user", "content": [{"type": "text", "text": RESUME_NOTE}]})
                        yield {"type": "kept"}
                        yield {"type": "resume"}
                        continue
                    if garbled and not step_text.strip():
                        json_retries += 1
                        if json_retries <= MAX_JSON_RETRIES:
                            continue
                    elif not step_text.strip() and retries < len(providers.RETRY_DELAYS):
                        retries += 1
                        steps -= 1
                        log.warning("Claude: ответ оборвался (%s) — повторяю", type(e).__name__)
                        if not providers.pause(providers.RETRY_DELAYS[retries - 1], tctx.stopped):
                            return
                        continue
                raise _claude_error(e, model) from None

            if msg is None:  # «Стоп»
                return
            json_retries = 0
            if suspect:
                self._fast_unavailable.add(suspect)
                suspect = ""
            usage = getattr(msg, "usage", None)
            cached = getattr(usage, "cache_read_input_tokens", None) or 0
            providers.record("claude", model, started, first, (getattr(usage, "input_tokens", None) or 0) + cached
                             + (getattr(usage, "cache_creation_input_tokens", None) or 0),
                             getattr(usage, "output_tokens", None), cached)
            if getattr(msg, "container", None):
                container = msg.container.id
            stop = msg.stop_reason

            if stop == "refusal":
                if model != self.cfg.model and not step_text.strip():  # отказала быстрая — спросим основную
                    model, steps = self.cfg.model, steps - 1
                    yield {"type": "model", "name": model}
                    continue
                yield {"type": "text", "text": ("\n\n" if step_text.strip() else "") + providers.REFUSED}
                yield {"type": "refused"}
                return
            if stop == "schema_enforcement_failed" and not step_text.strip():
                json_retries += 1
                if json_retries > MAX_JSON_RETRIES:
                    raise ProviderError(GARBLED)
                continue

            content = [_block_dict(b) for b in msg.content]
            if stop == "pause_turn":
                pauses += 1
                if pauses <= MAX_PAUSE_RESUMES:
                    history.append({"role": "assistant", "content": content})
                    self.store.save_chat(cid, api_messages=history)
                    yield {"type": "kept"}
                    continue
                content = dialog.without_open_searches(content)
                yield {"type": "tool", "name": "notice", "label": "Поиск затянулся — отвечаю тем, что нашлось"}
            if content:
                tctx.step = []
                history.append({"role": "assistant", "content": content})
                yield {"type": "kept"}

            tool_uses = [b for b in msg.content if b.type == "tool_use"]
            truncated = stop in ("max_tokens", "model_context_window_exceeded")
            if not tool_uses:
                self.store.save_chat(cid, api_messages=history)
                if truncated:
                    yield {"type": "tool", "name": "notice", "label": providers.CUT}
                return
            if truncated:
                cuts += 1
                results = [("Вызов не поместился в ответ, инструмент не запускался. Раздели: запиши начало, "
                            "остальное добавь следующими вызовами.", True)] * len(tool_uses)
            else:
                results = yield from run_calls(tctx, [(b.name, b.input) for b in tool_uses])
            history.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": b.id, "content": out, **({"is_error": True} if is_err else {})}
                for b, (out, is_err) in zip(tool_uses, results)]})
            self.store.save_chat(cid, api_messages=history)
            if cuts > MAX_CUT_CALLS:
                raise ProviderError("Ответ получился слишком длинным и оборвался. Попробуй попросить короче.")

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
    def _compact(self, display: list[dict], summary: str, upto: int) -> tuple[list[dict], str, int]:
        """Новая короткая история Claude: (история, пересказ, сколько сообщений он покрывает). Если пересказ
        уже готов (сделан в фоне) или последние реплики и так короткие, модель не спрашивается."""
        if dialog.size(display[upto:]) > dialog.CLAUDE_TAIL_CHARS:
            end = dialog.tail_start(display, upto, dialog.CLAUDE_TAIL_CHARS)
            while upto < end:  # очень длинное — по частям
                part = dialog.fits_until(display, upto, end, DIGEST_CHARS - len(summary) - 20)
                short = self._summarize(display[upto:part], summary)
                if not short:
                    raise ValueError("пустая сводка")  # отказ модели: без сводки разговор забылся бы
                summary, upto = short, part
        history = dialog.claude_history(display[upto:], summary)
        if not history:
            raise ValueError("нечего сохранять")
        return history, summary, upto

    def _summarize(self, messages: list[dict], previous: str) -> str:
        resp = self.client.messages.create(
            model=self.cfg.model,
            max_tokens=4000,
            output_config={"effort": "low"},
            system=SUMMARY_PROMPT,
            messages=[{"role": "user", "content": dialog.digest_text(messages, previous, DIGEST_CHARS)}],
        )
        return "".join(b.text for b in resp.content if b.type == "text").strip()

    def _digest_later(self, cid: str, brain: str) -> None:
        """После ответа, если разговор перестаёт помещаться, пересказать его начало в фоне: следующий ответ
        не ждёт, а модель не забывает, с чего начали. Пересказывает тот же мозг, который отвечал."""
        if not self.cfg.get("auto_summary", True):
            return
        cancel = threading.Event()
        with self._guard:
            self._digests[cid] = (cancel, brain)
        threading.Thread(target=self._digest, args=(cid, brain, cancel), name="altron-digest", daemon=True).start()

    def _cancel_digests(self, cid: str) -> None:
        """Хозяин задал вопрос: пересказ этого разговора и любой пересказ своей моделью уступают место ответу."""
        with self._guard:
            for other, (cancel, brain) in list(self._digests.items()):
                if other == cid or brain == "ollama":
                    cancel.set()
                    del self._digests[other]

    def _digest(self, cid: str, brain: str, cancel: threading.Event) -> bool:
        """Пересказать начало разговора, если пора. True — пересказ сохранён."""
        try:
            chat = self.store.get_chat(cid) or {}
            display, summary = chat.get("display", []), chat.get("summary", "")
            upto = min(int(chat.get("summary_upto") or 0), len(display))
            fresh = display[upto:]
            if brain == "claude":
                room, limit = dialog.CLAUDE_TAIL_CHARS, DIGEST_CHARS
                due = len(json.dumps(chat.get("api_messages", []), ensure_ascii=False)) > 0.8 * COMPACT_AT_CHARS \
                    and dialog.size(fresh) > room
            elif brain == "ollama":
                s = self.ollama_settings()
                room = self._local_room
                limit = max(3000, int((s.num_ctx - DIGEST_TOKENS - 600) * 2.5))
                due = len(trim_history(fresh, room)) < len(dialog.useful(fresh))
            else:
                room, limit = dialog.CLOUD_HISTORY_CHARS, DIGEST_CHARS
                # сказанное своей модели внешнему мозгу ради пересказа не отправляется
                due = dialog.size(fresh) > 0.8 * room and not any(m.get("brain") == "ollama" for m in fresh)
            if not due:
                return False
            end = dialog.tail_start(display, upto, room // 2)
            if end <= upto:
                return False
            end = dialog.fits_until(display, upto, end, limit - len(summary) - 20)  # остальное — в следующий раз
            short = self._digest_by(brain, dialog.digest_text(display[upto:end], summary, limit),
                                    display[upto:end], summary, cancel)
            if not short or (brain == "ollama" and cancel.is_set()):
                return False
            with self._guard:  # пока пересказывали, разговор могли сжать или удалить
                now = self.store.get_chat(cid)
                if now is None or (now.get("summary_upto") or 0) != (chat.get("summary_upto") or 0) \
                        or now.get("summary", "") != summary:
                    return False
                self.store.save_chat(cid, summary=short, summary_upto=end)
            return True
        except Exception as e:  # noqa: BLE001 — пересказ — подспорье: его сбой хозяина не касается
            log.warning("пересказ разговора не готов: %s: %s", type(e).__name__, e)
            return False
        finally:
            with self._guard:
                if self._digests.get(cid, (None, ""))[0] is cancel:
                    del self._digests[cid]

    def _digest_by(self, brain: str, text: str, messages: list[dict], previous: str,
                   cancel: threading.Event) -> str | None:
        if brain == "claude":
            return self._summarize(messages, previous)
        if brain == "ollama":
            s = self.ollama_settings()
            info = self.ollama_probe(s.url, s.model)
            return providers.ollama_complete(
                url=s.url, model=s.model, key=self._ollama_key(), system=SUMMARY_PROMPT, text=text,
                options={**s.options(False), "num_predict": DIGEST_TOKENS}, keep_alive=s.keep_alive,
                think=providers.think_param(info["version"], info["capabilities"], want=False),
                stopped=cancel.is_set, stream=self._stream)
        return providers.complete(brain, key=self.cfg.provider_key(brain), model=str(self.cfg.get(f"{brain}_model")),
                                  system=SUMMARY_PROMPT, text=text, request=self._http)


GARBLED = "Модель несколько раз прислала нечитаемый вызов инструмента. Повтори просьбу."


# Отказ из-за самого разговора (история не сходится, слишком длинный): другой разговор та же модель примет.
_ABOUT_MODEL = re.compile(r"\bmodel\b|claude-|support|not available", re.IGNORECASE)
_ABOUT_TALK = re.compile(r"\bmessages[.:\[]|tool_use|tool_result|too long|context limit|signature", re.IGNORECASE)


def _no_money(e: Exception) -> bool:
    return "credit balance" in str(getattr(e, "message", e)).lower()


def _claude_error(e: Exception, model: str) -> ProviderError:
    """Сбой Claude → понятное объяснение. Ошибка посреди потока приходит со статусом 200: её вид — в теле."""
    if isinstance(e, ProviderError):
        return e
    if isinstance(e, anthropic.APITimeoutError):
        return ProviderError("Claude слишком долго не отвечает. Попробуй чуть позже.", "timeout")
    if isinstance(e, anthropic.APIConnectionError):
        return ProviderError("Нет связи с Claude. Проверь интернет.", "offline")
    if isinstance(e, anthropic.APIStatusError):
        body = e.body if isinstance(e.body, dict) else {}
        inner = body.get("error") if isinstance(body.get("error"), dict) else body
        kind, status = str(inner.get("type") or ""), e.status_code
        if _no_money(e):
            return ProviderError("На счёте Anthropic закончились деньги. Пополни баланс на console.anthropic.com.",
                                 "limit", 600)
        if status == 401 or kind == "authentication_error":
            return ProviderError("Ключ Anthropic не подходит. Вставь рабочий ключ в ⚙️ «Мозг и ключи».", "auth")
        if status == 403 or kind == "permission_error":
            return ProviderError(f"Нет доступа к модели {model}: {e.message}", rest=600)
        if status == 404 or kind == "not_found_error":
            return ProviderError(f"Модель {model} не найдена — проверь model в config/config.yaml.", rest=600)
        if status == 429 or kind == "rate_limit_error":
            after = re.fullmatch(r"\d+(\.\d+)?", (e.response.headers.get("retry-after") or "").strip())
            return ProviderError("Слишком много запросов к Claude. Подожди минуту и повтори.", "limit",
                                 min(float(after.group()), 3600) if after else 60)
        if status >= 500 or kind in ("overloaded_error", "api_error", "timeout_error"):
            return ProviderError("Claude сейчас перегружен или сбоит. Попробуй чуть позже.", "busy")
        return ProviderError(f"Claude вернул ошибку ({status}): {e.message}")
    if isinstance(e, ValueError):
        return ProviderError(GARBLED)
    if isinstance(e, anthropic.AnthropicError):  # например, не найден ключ при создании клиента
        return ProviderError(f"Нет ключа Anthropic. Вставь его в ⚙️ «Мозг и ключи». ({e})", "auth")
    if isinstance(e, TypeError) and "authentication" in str(e):
        return ProviderError("Нет ключа Anthropic. Вставь его в ⚙️ «Мозг и ключи».", "auth")
    raise e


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
