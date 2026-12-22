"""Другие «мозги» Джарвиса: Gemini (Google), Grok (xAI) и своя модель в Ollama.

Все работают с теми же инструментами, что и Claude: модель просит инструмент, Джарвис его
выполняет и отдаёт результат обратно, пока не будет готов ответ. Искать в интернете они
могут инструментом internet_search (websearch.py), если подключён ключ Brave или Tavily.

Ollama — нейросеть на своём компьютере (или на своём сервере): без ключа, без денег и без
интернета. Её ответ идёт потоком, по кусочкам, чтобы медленная модель не молчала до конца.

Запросы — обычный HTTP(S) без сторонних библиотек. Функции запроса подменяются в тестах.
"""
from __future__ import annotations

import json
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from typing import Any, Callable, Iterator

from . import monitor
from .tools import BY_NAME, TOOLS, ToolContext, run_tool

NAMES = {"claude": "Claude", "gemini": "Gemini", "grok": "Grok", "ollama": "Ollama"}
KEY_PAGES = {
    "claude": "https://console.anthropic.com/settings/keys",
    "gemini": "https://aistudio.google.com/apikey",
    "grok": "https://console.x.ai",
    "ollama": "https://ollama.com/download",
}
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
XAI_URL = "https://api.x.ai/v1"
MAX_STEPS = 16
TIMEOUT = 120
OLLAMA_URL = "http://127.0.0.1:11434"
OLLAMA_TIMEOUT = 600  # своя модель на слабом компьютере может долго загружаться и думать

NO_WEB_NOTE = """

Сейчас ты работаешь без поиска в интернете (web_search и web_fetch недоступны). Если для ответа \
нужны свежие данные — честно скажи, что не можешь их проверить, или открой хозяину поиск \
в браузере через open_url."""

WEB_NOTE = """

Встроенных web_search и web_fetch у тебя нет, но есть инструмент internet_search: для свежих \
фактов, новостей, курсов и расписаний ищи им и называй источник со ссылкой. Если поиск не \
сработал — честно скажи об этом."""


def web_note(cfg: Any) -> str:
    """Подсказка о поиске для Gemini, Grok и Ollama: есть ли у них internet_search с ключом."""
    from . import websearch  # noqa: PLC0415
    return WEB_NOTE if websearch.configured(cfg) else NO_WEB_NOTE


class ProviderError(Exception):
    """Мозг не смог ответить. message — понятное хозяину объяснение.

    kind — что случилось (для своей модели): memory — не хватило памяти, missing — модели нет,
    version — нужна новая Ollama, offline — Ollama не отвечает, timeout — слишком долго, other — прочее."""

    def __init__(self, message: str, kind: str = "other"):
        super().__init__(message)
        self.message = message
        self.kind = kind


class HttpError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body


Request = Callable[[str, str, dict, Any], Any]  # (method, url, headers, body) -> JSON
Stream = Callable[[str, dict, Any], Iterator[dict]]  # (url, headers, body) -> куски ответа (NDJSON)


def request_json(method: str, url: str, headers: dict, body: Any = None, timeout: float = TIMEOUT) -> Any:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Content-Type": "application/json", "User-Agent": "Jarvis/2.0", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 — адреса только из этого файла
            return json.loads(resp.read().decode("utf-8") or "null")
    except urllib.error.HTTPError as e:
        raise HttpError(e.code, e.read().decode("utf-8", errors="replace")[:2000]) from None


def stream_ndjson(url: str, headers: dict, body: Any) -> Iterator[dict]:
    """POST и ответ построчно: каждая строка — JSON (так Ollama отдаёт ответ по мере готовности)."""
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": "Jarvis/2.0", **headers})
    try:
        resp = urllib.request.urlopen(req, timeout=OLLAMA_TIMEOUT)  # noqa: S310 — адрес задаёт хозяин
    except urllib.error.HTTPError as e:
        raise HttpError(e.code, e.read().decode("utf-8", errors="replace")[:2000]) from None
    with resp:
        for line in resp:
            line = line.strip()
            if line:
                yield json.loads(line.decode("utf-8"))


def _api_message(body: str) -> str:
    try:
        data = json.loads(body)
    except ValueError:
        return body.strip()[:300]
    err = data.get("error", data) if isinstance(data, dict) else data
    if isinstance(err, dict):
        return str(err.get("message") or err)[:300]
    return str(err)[:300]


def explain(name: str, model: str, e: Exception) -> ProviderError:
    """Сбой запроса → понятное сообщение."""
    if isinstance(e, HttpError):
        msg = _api_message(e.body)
        key_problem = e.status in (401, 403) or "API_KEY_INVALID" in e.body or "API key not valid" in e.body \
            or "Incorrect API key" in e.body
        if key_problem:
            return ProviderError(f"Ключ {name} не подходит или у него нет доступа. Проверь ключ в настройках. ({msg})")
        if e.status == 404:
            return ProviderError(f"Модель {model} у {name} не найдена — поменяй её в config/config.yaml. ({msg})")
        if e.status == 429:
            return ProviderError(f"{name}: исчерпан лимит запросов или деньги на счёте. Подожди или пополни. ({msg})")
        if e.status >= 500:
            return ProviderError(f"{name} сейчас сбоит ({e.status}). Попробуй чуть позже.")
        return ProviderError(f"{name} не принял запрос ({e.status}): {msg}")
    if isinstance(e, (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError)):
        return ProviderError(f"Нет связи с {name}. Проверь интернет.")
    if isinstance(e, ProviderError):
        return e
    return ProviderError(f"{name}: непонятный ответ ({type(e).__name__}: {e})")


def _tool_event(name: str) -> dict:
    tool = BY_NAME.get(name)
    return {"type": "tool", "name": name, "label": tool.label if tool else name}


# ---------- Gemini ----------
def gemini_schema(schema: dict) -> dict:
    """JSON Schema инструмента → схема Gemini (типы заглавными, без additionalProperties)."""
    out: dict[str, Any] = {}
    typ = schema.get("type")
    if typ:
        out["type"] = str(typ).upper()
    if schema.get("description"):
        out["description"] = schema["description"]
    if "enum" in schema:
        values = [v for v in schema["enum"] if v != ""]
        if values:
            out["enum"] = values
    if typ == "object":
        out["properties"] = {k: gemini_schema(v) for k, v in schema.get("properties", {}).items()}
        if schema.get("required"):
            out["required"] = list(schema["required"])
    if typ == "array" and "items" in schema:
        out["items"] = gemini_schema(schema["items"])
    return out


def gemini_tools() -> list[dict]:
    decls = []
    for t in TOOLS:
        d: dict[str, Any] = {"name": t.name, "description": t.description}
        if t.schema.get("properties"):
            d["parameters"] = gemini_schema(t.schema)
        decls.append(d)
    return [{"functionDeclarations": decls}]


def gemini_turn(*, key: str, model: str, system: str, transcript: list[dict], tctx: ToolContext,
                request: Request = request_json) -> Iterator[dict]:
    """transcript: [{"role": "user"|"assistant", "text": ...}], последний — текущее сообщение хозяина."""
    contents = [{"role": "user" if m["role"] == "user" else "model", "parts": [{"text": m["text"]}]}
                for m in transcript]
    url = GEMINI_URL.format(model=urllib.parse.quote(model, safe=""))
    for _ in range(MAX_STEPS):
        if tctx.stopped():
            return
        body = {
            "systemInstruction": {"parts": [{"text": system + web_note(tctx.cfg)}]},
            "contents": contents,
            "tools": gemini_tools(),
            "toolConfig": {"functionCallingConfig": {"mode": "AUTO"}},
        }
        try:
            data = request("POST", url, {"x-goog-api-key": key}, body)
        except Exception as e:  # noqa: BLE001
            raise explain("Gemini", model, e) from None
        candidates = (data or {}).get("candidates") or []
        if not candidates:
            reason = ((data or {}).get("promptFeedback") or {}).get("blockReason")
            if reason:
                yield {"type": "text", "text": "Извини, с этим я помочь не могу."}
                return
            raise ProviderError("Gemini прислал пустой ответ.")
        content = candidates[0].get("content") or {}
        parts = content.get("parts") or []
        if not parts:
            if candidates[0].get("finishReason") in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "RECITATION"):
                yield {"type": "text", "text": "Извини, с этим я помочь не могу."}
                return
            raise ProviderError("Gemini прислал пустой ответ.")
        # Ответ модели уходит обратно как есть: в нём могут быть подписи размышлений.
        contents.append({"role": "model", "parts": parts})
        for p in parts:
            if p.get("text") and not p.get("thought"):
                yield {"type": "text", "text": p["text"]}
        calls = [p["functionCall"] for p in parts if "functionCall" in p]
        if not calls:
            return
        responses = []
        for call in calls:
            name = call.get("name", "")
            yield _tool_event(name)
            out, is_err = run_tool(tctx, name, call.get("args") or {})
            fr: dict[str, Any] = {"name": name, "response": {"error" if is_err else "result": out}}
            if call.get("id"):
                fr["id"] = call["id"]
            responses.append({"functionResponse": fr})
        contents.append({"role": "user", "parts": responses})
    raise ProviderError("Слишком много шагов подряд — остановился. Уточни, что сделать дальше.")


# ---------- Grok (xAI, формат как у OpenAI) ----------
def openai_tools(tools: list | None = None) -> list[dict]:
    return [{"type": "function", "function": {"name": t.name, "description": t.description,
                                              "parameters": t.schema}} for t in (TOOLS if tools is None else tools)]


_grok_model_cache: dict[str, str] = {}


def _pick_grok_model(key: str, request: Request) -> str | None:
    """Если заданной модели нет, взять самую новую текстовую модель Grok из списка, доступного ключу."""
    if key in _grok_model_cache:
        return _grok_model_cache[key]
    try:
        data = request("GET", f"{XAI_URL}/models", {"Authorization": f"Bearer {key}"}, None)
    except Exception:  # noqa: BLE001
        return None
    models = [m for m in (data or {}).get("data", []) if isinstance(m, dict)]
    skip = ("image", "imagine", "vision", "voice", "video", "embed", "tts", "audio", "build")
    usable = [m for m in models if str(m.get("id", "")).startswith("grok")
              and not any(s in str(m.get("id", "")) for s in skip)]
    if not usable:
        return None
    best = max(usable, key=lambda m: m.get("created", 0))["id"]
    _grok_model_cache[key] = best
    return best


def grok_turn(*, key: str, model: str, system: str, transcript: list[dict], tctx: ToolContext,
              request: Request = request_json) -> Iterator[dict]:
    messages: list[dict] = [{"role": "system", "content": system + web_note(tctx.cfg)}]
    messages += [{"role": m["role"], "content": m["text"]} for m in transcript]
    headers = {"Authorization": f"Bearer {key}"}
    model_retry = True
    steps = 0
    while steps < MAX_STEPS:
        if tctx.stopped():
            return
        steps += 1
        body = {"model": model, "messages": messages, "tools": openai_tools(), "tool_choice": "auto"}
        try:
            data = request("POST", f"{XAI_URL}/chat/completions", headers, body)
        except HttpError as e:
            if e.status == 404 and model_retry:
                model_retry = False
                newer = _pick_grok_model(key, request)
                if newer and newer != model:
                    model = newer
                    steps -= 1
                    continue
            raise explain("Grok", model, e) from None
        except Exception as e:  # noqa: BLE001
            raise explain("Grok", model, e) from None
        choices = (data or {}).get("choices") or []
        if not choices:
            raise ProviderError("Grok прислал пустой ответ.")
        msg = choices[0].get("message") or {}
        text = msg.get("content") or ""
        calls = msg.get("tool_calls") or []
        if text:
            yield {"type": "text", "text": text}
        if not calls:
            if not text and msg.get("refusal"):
                yield {"type": "text", "text": "Извини, с этим я помочь не могу."}
            return
        messages.append({"role": "assistant", "content": text, "tool_calls": calls})
        for call in calls:
            fn = call.get("function") or {}
            name = fn.get("name", "")
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                out, is_err = "INVALID_INPUT: аргументы не читаются как JSON. Повтори вызов.", True
            else:
                yield _tool_event(name)
                out, is_err = run_tool(tctx, name, args)
            messages.append({"role": "tool", "tool_call_id": call.get("id", ""),
                             "content": ("Ошибка: " + out) if is_err else out})
    raise ProviderError("Слишком много шагов подряд — остановился. Уточни, что сделать дальше.")


# ---------- Ollama (своя модель на компьютере) ----------
NO_TOOLS_NOTE = """

Сейчас инструменты недоступны: модель их не поддерживает. Ты не можешь ничего запомнить, \
поставить напоминание, открыть сайт или программу — если хозяин об этом просит, честно скажи, \
что для этого нужна модель с поддержкой инструментов (например qwen3.5 или llama3.1)."""

# Рекомендации для RTX 4060 (8 ГБ видеопамяти) и 16 ГБ оперативной: 4B целиком помещается
# в видеокарту и отвечает быстро; 9B — необязательная, для сложных вопросов, целиком в 8 ГБ
# не помещается (часть слоёв уходит на процессор). Обеим нужна Ollama 0.30 или новее.
OLLAMA_RECOMMENDED = "qwen3.5:4b-q4_K_M"
OLLAMA_SMART_RECOMMENDED = "qwen3.5:9b-q4_K_M"
OLLAMA_RECOMMENDED_NEEDS = (0, 30, 0)
# Сколько они весят (модель и визуальная часть) — чтобы оценить память ещё до скачивания.
RECOMMENDED_SIZES = {OLLAMA_RECOMMENDED: int(3.10 * 2**30), OLLAMA_SMART_RECOMMENDED: int(6.10 * 2**30)}
FIXED_PROMPT_TOKENS = 2800  # прежняя грубая оценка подсказки и инструментов (если точнее не посчитать)
TEMPLATE_TOKENS = 300       # разметка шаблона чата: роли, обёртка описаний инструментов
TIGHT_ROOM_TOKENS = 1500    # меньше этого под разговор — модель помнит лишь пару последних реплик
THINK_SINCE = (0, 9, 0)    # с этой версии Ollama понимает параметр think
PROBE_TIMEOUT = 5          # проверка версии и модели не должна задерживать ответ
MODES = ("fast", "smart")  # FAST — без размышлений; SMART — с размышлениями и моделью побольше
_MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-/:]{0,199}$")
_DURATION = re.compile(r"^(\d+(\.\d+)?(ns|us|µs|ms|s|m|h))+$")

# Числовые параметры модели: (тип, минимум, максимум). Значения по умолчанию — в OllamaSettings.
OLLAMA_PARAMS: dict[str, tuple[type, float, float]] = {
    "num_ctx": (int, 512, 262_144),
    "num_predict": (int, -1, 32_768),        # -1 — без ограничения
    "num_predict_smart": (int, -1, 32_768),  # в SMART размышления тоже считаются в лимит
    "temperature": (float, 0.0, 2.0),
    "top_p": (float, 0.0, 1.0),              # пусто — значение модели
}


def keep_alive_value(value: Any) -> int | str:
    """Сколько держать модель в памяти после ответа: «10m», «1h», «30s», число секунд, -1 — всегда, 0 — сразу выгрузить."""
    s = str(value).strip().lower().replace(" ", "")
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if _DURATION.fullmatch(s):
        return s
    raise ValueError("keep_alive: длительность вроде 10m, 1h, 30s или число секунд (-1 — держать всегда, 0 — выгружать сразу)")


def parse_ollama_param(name: str, value: Any) -> Any:
    """Проверить параметр своей модели (из окна, config.yaml или базы). Ошибка — ValueError с понятным текстом."""
    if name == "keep_alive":
        return keep_alive_value(value)
    if name == "mode":
        v = str(value or "").strip().lower()
        if v not in MODES:
            raise ValueError("mode: fast или smart")
        return v
    if name == "smart_model":
        v = str(value or "").strip()
        if v and not _MODEL_NAME.match(v):
            raise ValueError("smart_model: это не похоже на название модели")
        return v
    if name not in OLLAMA_PARAMS:
        raise ValueError(f"неизвестный параметр {name}")
    typ, lo, hi = OLLAMA_PARAMS[name]
    if value is None or (isinstance(value, str) and not value.strip()):
        if name == "top_p":
            return None
        raise ValueError(f"{name}: нужно число")
    if isinstance(value, bool):
        raise ValueError(f"{name}: нужно число")
    try:
        num = float(str(value).strip().replace(",", "."))
    except ValueError:
        raise ValueError(f"{name}: нужно число") from None
    if typ is int and not num.is_integer():
        raise ValueError(f"{name}: нужно целое число")
    if not lo <= num <= hi:
        raise ValueError(f"{name}: от {lo:g} до {hi:g}")
    if name.startswith("num_predict") and num == 0:
        raise ValueError(f"{name}: 0 — модель ничего не скажет; -1 — без ограничения")
    return int(num) if typ is int else round(num, 3)


def estimate_tokens(text: str) -> int:
    """Оценка токенов без словаря модели, с запасом вверх: кириллица — около 2,7 символа на токен,
    латиница, цифры и разметка JSON — около 3,5. Точное число Ollama сообщает после ответа (prompt_eval_count)."""
    cyr = sum(1 for ch in text if "\u0400" <= ch <= "\u04ff")
    return int(cyr / 2.7 + (len(text) - cyr) / 3.5) + 1


def fixed_prompt_tokens(system: str, message: str = "", tools: bool | list = True) -> int:
    """Сколько займёт в num_ctx всё, кроме прошлого разговора: подсказка, описания инструментов
    (tools — True: все, список — эти) и новое сообщение хозяина вместе с блоком <context>."""
    chosen = None if tools is True else (tools or [])
    text = system + message + (json.dumps(openai_tools(chosen), ensure_ascii=False) if tools else "")
    return estimate_tokens(text) + TEMPLATE_TOKENS


@dataclass
class OllamaSettings:
    """Настройки своей модели. Начальные значения подобраны под RTX 4060 8 ГБ и 16 ГБ памяти."""
    url: str = OLLAMA_URL
    model: str = ""
    smart_model: str = ""          # необязательная модель побольше для режима SMART
    mode: str = "fast"
    num_ctx: int = 8192
    num_predict: int = 400
    num_predict_smart: int = 2048
    temperature: float = 0.3
    top_p: float | None = None
    keep_alive: int | str = "10m"
    warmup: bool = True            # загрузить модель в память при запуске Джарвиса
    unload_on_exit: bool = True    # освободить видеопамять при выходе

    @property
    def smart(self) -> bool:
        return self.mode == "smart"

    def options(self, smart: bool | None = None) -> dict:
        smart = self.smart if smart is None else smart
        opts: dict[str, Any] = {"num_ctx": self.num_ctx,
                                "num_predict": self.num_predict_smart if smart else self.num_predict,
                                "temperature": self.temperature}
        if self.top_p is not None:
            opts["top_p"] = self.top_p
        return opts

    def room_tokens(self, smart: bool | None = None, fixed_tokens: int | None = None) -> int:
        """Сколько токенов num_ctx остаётся прошлому разговору. fixed_tokens — подсказка, описания
        инструментов и новое сообщение (оценка fixed_prompt_tokens); не задано — около 2800."""
        predict = self.options(smart)["num_predict"]
        predict = self.num_ctx // 4 if predict < 0 else predict
        return self.num_ctx - predict - (FIXED_PROMPT_TOKENS if fixed_tokens is None else fixed_tokens)

    def history_chars(self, smart: bool | None = None, fixed_tokens: int | None = None) -> int:
        """Сколько символов прошлого разговора отдать модели (кириллица — примерно 2,5 символа на токен).
        Не меньше 1200: последнюю реплику модель должна видеть, даже если окно слишком мало."""
        return max(1200, int(self.room_tokens(smart, fixed_tokens) * 2.5))

    def public(self) -> dict:
        return asdict(self)


def version_tuple(version: str | None) -> tuple[int, int, int]:
    m = re.match(r"\s*v?(\d+)\.(\d+)(?:\.(\d+))?", version or "")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)) if m else (0, 0, 0)


def think_param(version: str | None, capabilities: set[str] | None, want: bool) -> bool | None:
    """think отправляем, только если и Ollama, и модель его понимают; иначе None — не отправлять."""
    if not version or capabilities is None or "thinking" not in capabilities:
        return None
    if version_tuple(version) < THINK_SINCE:
        return None
    return want


def same_model(a: str, b: str) -> bool:
    """«qwen3» и «qwen3:latest» — одна и та же модель."""
    def norm(n: str) -> str:
        n = n.strip()
        return n if ":" in n.split("/")[-1] else n + ":latest"
    return bool(a and b) and norm(a) == norm(b)


def has_model(names: list[str], model: str) -> bool:
    return any(same_model(n, model) for n in names)


def ollama_base(url: str | None) -> str:
    """Адрес сервера Ollama без лишнего: «localhost:11434/api/» → «http://localhost:11434»."""
    url = (url or "").strip() or OLLAMA_URL
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url):
        url = "http://" + url
    url = url.rstrip("/")
    for suffix in ("/api", "/v1"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ProviderError(f"Адрес Ollama «{url}» не похож на адрес сервера. Обычно это {OLLAMA_URL}.")
    return url


def is_local_url(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1")


def _ollama_headers(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"} if key else {}


_MEMORY_HINTS = ("out of memory", "memory", "cudamalloc", "cuda error", "unable to allocate", "failed to allocate",
                 "insufficient")


def explain_ollama(base: str, model: str, e: Exception) -> ProviderError:
    """Сбой Ollama → что сделать хозяину."""
    if isinstance(e, ProviderError):
        return e
    if isinstance(e, HttpError):
        msg = _api_message(e.body)
        low = msg.lower()
        if "newer version" in low or e.status == 412:
            return ProviderError(f"Модели «{model}» нужна более новая Ollama. Обнови Ollama с ollama.com/download "
                                 "и повтори.", "version")
        if e.status == 404 and "not found" in low:
            return ProviderError(f"Модели «{model}» нет в Ollama. Скачай её командой: ollama pull {model}", "missing")
        if e.status in (401, 403):
            return ProviderError(f"Ollama по адресу {base} просит ключ. Вставь его в ⚙️ «Мозг и ключи». ({msg})")
        if "runner process has terminated" in low or "runner process no longer running" in low:
            return ProviderError(f"Модель «{model}» аварийно остановилась — чаще всего от нехватки видеопамяти. "
                                 "Закрой игры и тяжёлые программы, уменьши num_ctx в ⚙️ или выбери модель поменьше. "
                                 f"({msg})", "memory")
        if any(h in low for h in _MEMORY_HINTS):
            return ProviderError(f"Модели «{model}» не хватило памяти (видеокарты или оперативной). Закрой игры "
                                 "и тяжёлые программы, уменьши num_ctx в ⚙️ или выбери модель поменьше, "
                                 f"например {OLLAMA_RECOMMENDED}. ({msg})", "memory")
        return ProviderError(f"Ollama не смогла ответить ({e.status}): {msg}")
    if isinstance(e, (socket.timeout, TimeoutError)):
        return ProviderError(f"Модель «{model}» слишком долго не отвечает. Возьми модель поменьше "
                             "или подожди, пока она загрузится, и повтори.", "timeout")
    if isinstance(e, (urllib.error.URLError, ConnectionError)):
        return ProviderError(f"Ollama не отвечает по адресу {base}. Запусти Ollama (на Windows и Mac — "
                             "программа Ollama, в Linux — команда «ollama serve») и проверь адрес в ⚙️.", "offline")
    if isinstance(e, ValueError):
        return ProviderError(f"По адресу {base} отвечает что-то, но не Ollama. Проверь адрес в ⚙️.")
    return ProviderError(f"Ollama: непонятный ответ ({type(e).__name__}: {e})")


def _ollama_get(base: str, path: str, key: str, request: Request, body: Any = None, method: str = "GET",
                model: str = "", timeout: float | None = None) -> Any:
    kw = {"timeout": timeout} if timeout else {}
    try:
        return request(method, f"{base}{path}", _ollama_headers(key), body, **kw)
    except Exception as e:  # noqa: BLE001
        raise explain_ollama(base, model, e) from None


def ollama_list(*, url: str, key: str = "", request: Request = request_json) -> list[dict]:
    """Скачанные модели с размерами (ollama list): [{"name", "size", "details"}]."""
    base = ollama_base(url)
    data = _ollama_get(base, "/api/tags", key, request)
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        raise ProviderError(f"По адресу {base} отвечает что-то, но не Ollama. Проверь адрес.")
    out = []
    for m in data["models"]:
        if isinstance(m, dict) and (m.get("name") or m.get("model")):
            out.append({"name": str(m.get("name") or m.get("model")), "size": int(m.get("size") or 0),
                        "details": m.get("details") if isinstance(m.get("details"), dict) else {}})
    return sorted(out, key=lambda m: m["name"])


def ollama_models(*, url: str, key: str = "", request: Request = request_json) -> list[str]:
    """Названия скачанных в Ollama моделей."""
    return [m["name"] for m in ollama_list(url=url, key=key, request=request)]


def ollama_version(*, url: str, key: str = "", request: Request = request_json) -> str:
    base = ollama_base(url)
    data = _ollama_get(base, "/api/version", key, request, timeout=PROBE_TIMEOUT)
    if not isinstance(data, dict) or not data.get("version"):
        raise ProviderError(f"По адресу {base} отвечает что-то, но не Ollama. Проверь адрес.")
    return str(data["version"])


def ollama_capabilities(*, url: str, model: str, key: str = "", request: Request = request_json) -> set[str] | None:
    """Что умеет модель (tools, thinking, vision…). None — Ollama старая и не говорит."""
    base = ollama_base(url)
    data = _ollama_get(base, "/api/show", key, request, {"model": model}, "POST", model, timeout=PROBE_TIMEOUT)
    caps = data.get("capabilities") if isinstance(data, dict) else None
    return {str(c) for c in caps} if isinstance(caps, list) else None


def ollama_ps(*, url: str, key: str = "", request: Request = request_json) -> list[dict]:
    """Модели, которые сейчас в памяти: размер, сколько из него в видеокарте, до какого времени держать."""
    base = ollama_base(url)
    data = _ollama_get(base, "/api/ps", key, request, timeout=PROBE_TIMEOUT)
    models = data.get("models") if isinstance(data, dict) else None
    out = []
    for m in models if isinstance(models, list) else []:
        if isinstance(m, dict):
            size, vram = int(m.get("size") or 0), int(m.get("size_vram") or 0)
            out.append({"name": str(m.get("name") or m.get("model") or ""), "size": size, "size_vram": vram,
                        "gpu_percent": round(100 * vram / size) if size else 0,
                        "expires_at": m.get("expires_at"), "context_length": m.get("context_length")})
    return out


def ollama_load(*, url: str, model: str, key: str = "", keep_alive: int | str = "10m",
                options: dict | None = None, request: Request = request_json) -> float | None:
    """Загрузить модель в память заранее, чтобы первый ответ не ждал загрузки. Возвращает время загрузки (мс).

    options должны совпадать с теми, что пойдут в разговор (прежде всего num_ctx): иначе Ollama
    перезагрузит модель на первом же вопросе с другим размером контекста."""
    base = ollama_base(url)
    body: dict[str, Any] = {"model": model, "keep_alive": keep_alive, "stream": False}
    if options:
        body["options"] = options
    started = time.monotonic()
    data = _ollama_get(base, "/api/generate", key, request, body, "POST", model)
    load_ms = monitor.ns_to_ms(data.get("load_duration")) if isinstance(data, dict) else None
    if load_ms is None:
        load_ms = round((time.monotonic() - started) * 1000, 1)
    monitor.METRICS.add_generation(monitor.Generation(model=model, at=time.time(), load_ms=load_ms,
                                                      num_ctx=(options or {}).get("num_ctx")))
    return load_ms


def ollama_unload(*, url: str, model: str, key: str = "", request: Request = request_json) -> None:
    """Выгрузить модель из памяти (освободить видеокарту)."""
    base = ollama_base(url)
    _ollama_get(base, "/api/generate", key, request, {"model": model, "keep_alive": 0, "stream": False},
                "POST", model, timeout=PROBE_TIMEOUT)


def ollama_pull(*, url: str, model: str, key: str = "", stream: Stream = stream_ndjson) -> Iterator[dict]:
    """Скачать модель (только по явной просьбе хозяина). Отдаёт ход загрузки: status, total, completed."""
    base = ollama_base(url)
    model = model.strip()
    if not _MODEL_NAME.match(model):
        raise ProviderError("Это не похоже на название модели, например qwen3.5:4b-q4_K_M.")
    try:
        for chunk in stream(f"{base}/api/pull", _ollama_headers(key), {"model": model, "stream": True}):
            if not isinstance(chunk, dict):
                continue
            if chunk.get("error"):
                raise HttpError(500, json.dumps({"error": chunk["error"]}, ensure_ascii=False))
            yield chunk
    except Exception as e:  # noqa: BLE001
        err = explain_ollama(base, model, e)
        if isinstance(e, HttpError) and "file does not exist" in e.body:
            err = ProviderError(f"Модели «{model}» нет в библиотеке Ollama. Проверь название на ollama.com/search.",
                                "missing")
        raise err from None


class ThinkFilter:
    """Вырезает размышления <think>…</think> из потока текста (их пишут qwen3, deepseek-r1 и другие)."""

    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self) -> None:
        self.buf = ""
        self.inside = False

    @staticmethod
    def _partial(buf: str, tag: str) -> int:
        for k in range(min(len(tag) - 1, len(buf)), 0, -1):
            if buf.endswith(tag[:k]):
                return k
        return 0

    def feed(self, chunk: str) -> str:
        self.buf += chunk
        out: list[str] = []
        while True:
            if self.inside:
                i = self.buf.find(self.CLOSE)
                if i < 0:
                    self.buf = self.buf[len(self.buf) - self._partial(self.buf, self.CLOSE):]
                    break
                self.buf = self.buf[i + len(self.CLOSE):].lstrip()
                self.inside = False
            else:
                i = self.buf.find(self.OPEN)
                if i < 0:
                    keep = self._partial(self.buf, self.OPEN)
                    out.append(self.buf[: len(self.buf) - keep])
                    self.buf = self.buf[len(self.buf) - keep:]
                    break
                out.append(self.buf[:i])
                self.buf = self.buf[i + len(self.OPEN):]
                self.inside = True
        return "".join(out)

    def flush(self) -> str:
        rest = "" if self.inside else self.buf
        self.buf = ""
        return rest


def _tool_args(raw: Any) -> Any:
    if isinstance(raw, str):
        return json.loads(raw or "{}")
    return raw if raw is not None else {}


def ollama_turn(*, url: str, model: str, key: str, system: str, transcript: list[dict], tctx: ToolContext,
                num_ctx: int = 8192, options: dict | None = None, keep_alive: int | str | None = None,
                think: bool | None = None, stream: Stream = stream_ndjson,
                tools: list | None = None) -> Iterator[dict]:
    """Ход разговора своей моделью в Ollama (/api/chat, ответ потоком). tools — какие инструменты дать
    (None — все; см. tools.tools_for).

    options — параметры модели (num_predict, temperature…), keep_alive — сколько держать модель
    в памяти, think — включить или выключить размышления (None — не отправлять: модель или Ollama не умеют)."""
    base = ollama_base(url)
    if not model:
        raise ProviderError("Не выбрана модель Ollama. Открой ⚙️ «Мозг и ключи» и подключи её.", "missing")
    messages: list[dict] = [{"role": "system", "content": system + web_note(tctx.cfg)}]
    messages += [{"role": m["role"], "content": m["text"]} for m in transcript]
    headers = _ollama_headers(key)
    use_tools = True
    use_think = think
    steps = 0
    while steps < MAX_STEPS:
        if tctx.stopped():
            return
        steps += 1
        body: dict[str, Any] = {"model": model, "messages": messages, "stream": True,
                                "options": {"num_ctx": int(num_ctx), **(options or {})}}
        if keep_alive is not None:
            body["keep_alive"] = keep_alive
        if use_think is not None:
            body["think"] = use_think
        if use_tools:
            body["tools"] = openai_tools(tools)
        think_filter = ThinkFilter()
        text_parts: list[str] = []
        thinking: list[str] = []
        calls: list[dict] = []
        done_reason = ""
        started, first_token = time.monotonic(), None
        try:
            for chunk in stream(f"{base}/api/chat", headers, body):
                if not isinstance(chunk, dict):
                    continue
                if chunk.get("error"):
                    raise HttpError(500, json.dumps({"error": chunk["error"]}, ensure_ascii=False))
                msg = chunk.get("message") or {}
                if first_token is None and (msg.get("thinking") or msg.get("content") or msg.get("tool_calls")):
                    first_token = time.monotonic()
                if msg.get("thinking"):
                    if use_think and not thinking and not text_parts:
                        yield {"type": "tool", "name": "notice", "label": "Размышляю"}
                    thinking.append(str(msg["thinking"]))
                piece = think_filter.feed(msg.get("content") or "")
                if piece and (text_parts or piece.strip()):
                    text_parts.append(piece)
                    yield {"type": "text", "text": piece}
                calls += [c for c in (msg.get("tool_calls") or []) if isinstance(c, dict)]
                if chunk.get("done"):
                    done_reason = str(chunk.get("done_reason") or "")
                    monitor.METRICS.add_generation(monitor.generation_from_chunk(
                        model, chunk, started=started, first_token=first_token, num_ctx=int(num_ctx)))
        except HttpError as e:
            nothing_yet = not text_parts
            if use_think is not None and e.status == 400 and "does not support thinking" in e.body and nothing_yet:
                use_think = None  # модель не умеет размышлять — спрашиваем без think
                steps -= 1
                continue
            if use_tools and e.status == 400 and "does not support tools" in e.body and nothing_yet:
                # Модель без инструментов: отвечает как может, просто разговором.
                use_tools = False
                steps -= 1
                messages[0]["content"] += NO_TOOLS_NOTE
                yield {"type": "tool", "name": "notice", "label": f"«{model}» не умеет инструменты — отвечаю без них"}
                continue
            raise explain_ollama(base, model, e) from None
        except Exception as e:  # noqa: BLE001
            raise explain_ollama(base, model, e) from None
        tail = think_filter.flush()
        if tail and (text_parts or tail.strip()):
            text_parts.append(tail)
            yield {"type": "text", "text": tail}
        text = "".join(text_parts)
        if done_reason == "length":
            yield {"type": "tool", "name": "notice",
                   "label": "Ответ упёрся в лимит длины (num_predict) — его можно увеличить в ⚙️"}
        if not calls:
            if not text.strip():
                if done_reason == "length" and thinking:
                    raise ProviderError(f"Модель «{model}» так долго размышляла, что не успела ответить: увеличь "
                                        "num_predict для SMART в ⚙️ или спроси в режиме FAST.")
                raise ProviderError(f"Модель «{model}» ничего не ответила. Повтори или выбери другую модель.")
            return
        assistant: dict[str, Any] = {"role": "assistant", "content": text, "tool_calls": calls}
        if thinking:
            assistant["thinking"] = "".join(thinking)
        messages.append(assistant)
        for call in calls:
            fn = call.get("function") or {}
            name = str(fn.get("name", ""))
            try:
                args = _tool_args(fn.get("arguments"))
            except ValueError:
                out, is_err = "INVALID_INPUT: аргументы не читаются как JSON. Повтори вызов.", True
            else:
                yield _tool_event(name)
                out, is_err = run_tool(tctx, name, args)
            reply = {"role": "tool", "tool_name": name, "content": ("Ошибка: " + out) if is_err else out}
            if call.get("id"):
                reply["tool_call_id"] = call["id"]
            messages.append(reply)
    raise ProviderError("Слишком много шагов подряд — остановился. Уточни, что сделать дальше.")
