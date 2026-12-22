"""Другие «мозги» Джарвиса: Gemini (Google), Grok (xAI) и своя модель в Ollama.

Все работают с теми же инструментами, что и Claude: модель просит инструмент, Джарвис его
выполняет и отдаёт результат обратно, пока не будет готов ответ. Искать в интернете они
могут инструментом internet_search (websearch.py), если подключён ключ Brave или Tavily.

Ollama — нейросеть на своём компьютере (или на своём сервере): без ключа, без денег и без
интернета. Её ответ идёт потоком, по кусочкам, чтобы медленная модель не молчала до конца.

Ответы Gemini и Grok тоже идут потоком (SSE). Временный сбой — перегрузка, обрыв связи — повторяется
сам, пока модель ещё ничего не ответила. Чтение ответа идёт в отдельной нитке: «Стоп» действует сразу,
даже если модель молчит.

Запросы — обычный HTTP(S) без сторонних библиотек. Функции запроса подменяются в тестах.
"""
from __future__ import annotations

import html
import http.client
import json
import logging
import queue
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, replace
from typing import Any, Callable, Iterator

from . import monitor
from .tools import BY_NAME, TOOLS, ToolContext, offered, resolve_tool, run_calls, written_names

log = logging.getLogger("altron")

NAMES = {"claude": "Claude", "gemini": "Gemini", "grok": "Grok", "ollama": "Ollama"}
KEY_PAGES = {
    "claude": "https://console.anthropic.com/settings/keys",
    "gemini": "https://aistudio.google.com/apikey",
    "grok": "https://console.x.ai",
    "ollama": "https://ollama.com/download",
}
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GEMINI_STREAM_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent?alt=sse"
XAI_URL = "https://api.x.ai/v1"
MAX_STEPS = 16
TIMEOUT = 120
OLLAMA_URL = "http://127.0.0.1:11434"
OLLAMA_TIMEOUT = 600  # своя модель на слабом компьютере может долго загружаться и думать
RETRY_DELAYS = (0.7, 2.0)   # паузы перед повторами после временного сбоя, секунды
MAX_RETRY_WAIT = 8.0        # сервис просит ждать дольше — не ждём, отвечает другой мозг
LOST = "поток ответа оборвался"
MAX_EMPTY_RETRIES = 1       # повторов, если модель прислала пустой ответ
FINAL_NOTE = ("Шагов сделано много, инструменты больше не вызывай. Ответь хозяину по тому, что уже узнал и сделал, "
              "и честно скажи, что осталось.")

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

    kind — что случилось: memory — не хватило памяти, missing — модели нет, version — нужна новая Ollama,
    offline — нет связи, timeout — слишком долго, busy — сервис перегружен, limit — лимит или деньги,
    auth — не подошёл ключ, empty — модель промолчала, other — прочее.
    rest — сколько секунд нет смысла спрашивать этот мозг первым снова (0 — можно сразу)."""

    REST = {"offline": 45.0, "busy": 60.0, "timeout": 60.0, "limit": 60.0, "auth": 600.0}

    def __init__(self, message: str, kind: str = "other", rest: float | None = None):
        super().__init__(message)
        self.message = message
        self.kind = kind
        self.rest = self.REST.get(kind, 0.0) if rest is None else rest
        self.cut = False  # связь пропала, когда часть ответа уже пришла: его можно продолжить

    def after(self, partial: Any) -> "ProviderError":
        """Отметить, что сбой случился посреди ответа (partial — уже полученное)."""
        self.cut = bool(partial) and self.kind in ("offline", "busy")
        return self

    @property
    def passing(self) -> bool:
        """Сбой временный: тот же вопрос через минуту может получиться."""
        return self.kind in ("offline", "busy", "timeout")


class HttpError(Exception):
    def __init__(self, status: int, body: str, retry_after: float | None = None):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body
        self.retry_after = _retry_after(body) if retry_after is None else retry_after


def _retry_after(body: str, header: str | None = None) -> float | None:
    """Через сколько секунд сервис просит повторить: заголовок Retry-After или retryDelay у Google."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*", header or "") or \
        re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', body or "")
    return float(m.group(1)) if m else None


Request = Callable[[str, str, dict, Any], Any]  # (method, url, headers, body) -> JSON
Stream = Callable[[str, dict, Any], Iterator[dict]]  # (url, headers, body) -> куски ответа (NDJSON или SSE)


def _open(method: str, url: str, headers: dict, body: Any, timeout: float) -> Any:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Content-Type": "application/json", "User-Agent": "Jarvis/2.0", **headers})
    try:
        return urllib.request.urlopen(req, timeout=timeout)  # noqa: S310 — адреса из этого файла или заданы хозяином
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", errors="replace")[:4000]
        raise HttpError(e.code, text, _retry_after(text, e.headers.get("Retry-After") if e.headers else None)) from None


def request_json(method: str, url: str, headers: dict, body: Any = None, timeout: float = TIMEOUT) -> Any:
    with _open(method, url, headers, body, timeout) as resp:
        return json.loads(resp.read().decode("utf-8") or "null")


def stream_ndjson(url: str, headers: dict, body: Any) -> Iterator[dict]:
    """POST и ответ построчно: каждая строка — JSON (так Ollama отдаёт ответ по мере готовности)."""
    with _open("POST", url, headers, body, OLLAMA_TIMEOUT) as resp:
        started = False
        for line in resp:
            line = line.strip()
            if line:
                try:
                    chunk = json.loads(line.decode("utf-8"))
                except ValueError:
                    if started:  # строка оборвалась на полуслове: это обрыв связи, а не чужой сервер
                        raise ConnectionResetError(LOST) from None
                    raise
                started = True
                yield chunk


def stream_sse(url: str, headers: dict, body: Any) -> Iterator[dict]:
    """POST и ответ потоком SSE («data: {…}»): так отвечают Gemini и Grok.
    «[DONE]» (его присылает Grok) отдаётся как {"done": True}: ответ дошёл до конца."""
    with _open("POST", url, {"Accept": "text/event-stream", **headers}, body, TIMEOUT) as resp:
        data: list[str] = []
        for raw in resp:
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if line.startswith("data:"):
                data.append(line[5:].lstrip())
                continue
            if line or not data:  # другие поля события (event, id) и комментарии не нужны
                continue
            text, data = "\n".join(data), []
            if text == "[DONE]":
                yield {"done": True}
                return
            yield json.loads(text)
        if data:
            try:
                yield {"done": True} if data == ["[DONE]"] else json.loads("\n".join(data))
            except ValueError:
                raise ConnectionResetError(LOST) from None


# ---------- повторы и «Стоп» ----------
_NO_MONEY = re.compile(r"quota|billing|credit|spending|balance|insufficient|payment", re.IGNORECASE)


def retry_wait(e: Exception, attempt: int) -> float | None:
    """Сколько секунд подождать перед повтором запроса; None — повторять незачем (ошибка не пройдёт сама,
    ждать слишком долго или повторов уже достаточно)."""
    if attempt >= len(RETRY_DELAYS):
        return None
    delay = RETRY_DELAYS[attempt]
    if isinstance(e, HttpError):
        if e.status == 429:
            if e.retry_after is not None:
                return max(delay, e.retry_after) if e.retry_after <= MAX_RETRY_WAIT else None
            return None if _NO_MONEY.search(e.body) else delay
        return delay if e.status in (408, 500, 502, 503, 504, 529) else None
    if isinstance(e, urllib.error.URLError):
        e = e.reason if isinstance(e.reason, Exception) else e
    if isinstance(e, (ConnectionRefusedError, socket.gaierror, TimeoutError)):
        return None  # программа не запущена, нет интернета или уже ждали очень долго
    return delay if isinstance(e, (ConnectionError, http.client.HTTPException)) else None


def pause(seconds: float, stopped: Callable[[], bool]) -> bool:
    """Подождать, прислушиваясь к «Стоп». False — хозяин остановил ответ."""
    end = time.monotonic() + seconds
    while not stopped():
        left = end - time.monotonic()
        if left <= 0:
            return True
        time.sleep(min(0.1, left))
    return False


def interruptible(source: Callable[[], Iterator[Any]], stopped: Callable[[], bool], poll: float = 0.1) -> Iterator[Any]:
    """Читать поток ответа так, чтобы «Стоп» действовал сразу, даже пока модель молчит (грузится, думает):
    само чтение идёт в отдельной нитке. После «Стоп» нитка закроет соединение на ближайшем куске ответа,
    и генерация на стороне модели прекратится."""
    items: queue.SimpleQueue = queue.SimpleQueue()
    closed = threading.Event()

    def read() -> None:
        it = None
        try:
            it = iter(source())
            for item in it:
                if closed.is_set():
                    break
                items.put(("item", item))
            items.put(("end", None))
        except BaseException as e:  # noqa: BLE001 — ошибку поднимет тот, кто читает
            items.put(("error", e))
        finally:
            if hasattr(it, "close"):
                it.close()

    threading.Thread(target=read, name="altron-model-stream", daemon=True).start()
    try:
        while not stopped():
            try:
                kind, value = items.get(timeout=poll)
            except queue.Empty:
                continue
            if kind == "error":
                raise value
            if kind == "end":
                return
            yield value
    finally:
        closed.set()


def with_retries(source: Callable[[], Iterator[Any]], stopped: Callable[[], bool], name: str,
                 wait: Callable[[Exception, int], float | None] | None = None) -> Iterator[Any]:
    """Поток ответа с повторами: временный сбой до первого куска повторяется после паузы, сбой посреди
    ответа поднимается сразу — часть текста хозяин уже видит. wait — когда и что повторять (retry_wait)."""
    attempt = 0
    while True:
        started = False
        try:
            for item in interruptible(source, stopped):
                started = True
                yield item
            return
        except Exception as e:  # noqa: BLE001
            delay = None if started else (wait or retry_wait)(e, attempt)
            if delay is None:
                raise
            attempt += 1
            log.warning("%s: %s — повторяю через %.1f с", name, type(e).__name__, delay)
        if not pause(delay, stopped):
            return


def record(brain: str, model: str, started: float, first: float | None, prompt: Any = None, tokens: Any = None,
            cached: Any = None) -> None:
    """Скорость ответа внешнего мозга — в журнал мониторинга (у Ollama счётчики свои, точные)."""
    now = time.monotonic()
    writing = now - first if first else 0
    monitor.METRICS.add_generation(monitor.Generation(
        model=model, brain=brain, at=time.time(), ttft_ms=round((first - started) * 1000, 1) if first else None,
        prompt_tokens=prompt if isinstance(prompt, int) else None, tokens=tokens if isinstance(tokens, int) else None,
        tokens_per_s=round(tokens / writing, 1) if isinstance(tokens, int) and tokens > 1 and writing > 0.05 else None,
        total_ms=round((now - started) * 1000, 1), cached_tokens=cached if isinstance(cached, int) else None))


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
            return ProviderError(f"Ключ {name} не подходит или у него нет доступа. Проверь ключ в настройках. ({msg})",
                                 "auth")
        if e.status == 404:
            return ProviderError(f"Модель {model} у {name} не найдена — поменяй её в config/config.yaml. ({msg})",
                                 rest=600)
        if e.status in (402, 429):
            rest = min(e.retry_after, 3600) if e.retry_after is not None else 600 if _NO_MONEY.search(e.body) else 60
            return ProviderError(f"{name}: исчерпан лимит запросов или деньги на счёте. Подожди или пополни. ({msg})",
                                 "limit", rest)
        if e.status >= 500 or e.status == 408:
            return ProviderError(f"{name} сейчас сбоит ({e.status}). Попробуй чуть позже.", "busy")
        return ProviderError(f"{name} не принял запрос ({e.status}): {msg}")
    if isinstance(e, TimeoutError):
        return ProviderError(f"{name} слишком долго не отвечает. Попробуй чуть позже.", "timeout")
    if isinstance(e, (urllib.error.URLError, ConnectionError, http.client.HTTPException)):
        return ProviderError(f"Нет связи с {name}. Проверь интернет.", "offline")
    if isinstance(e, ProviderError):
        return e
    return ProviderError(f"{name}: непонятный ответ ({type(e).__name__}: {e})")


def _notice(label: str) -> dict:
    return {"type": "tool", "name": "notice", "label": label}


MANY_STEPS = "Шагов много — подвожу итог"
CUT = "Ответ оборвался по лимиту длины — скажи «продолжи»"
REFUSED = "Извини, с этим я помочь не могу."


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


def gemini_tools(tools: list | None = None) -> list[dict]:
    decls = []
    for t in TOOLS if tools is None else tools:
        d: dict[str, Any] = {"name": t.name, "description": t.description}
        if t.schema.get("properties"):
            d["parameters"] = gemini_schema(t.schema)
        decls.append(d)
    return [{"functionDeclarations": decls}]


_GEMINI_REFUSALS = ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "RECITATION", "SPII")
_NO_STREAM = (400, 404, 405, 501)  # так отвечает сервис или прокси, который не умеет отдавать ответ потоком


def gemini_turn(*, key: str, model: str, system: str, transcript: list[dict], tctx: ToolContext,
                request: Request = request_json, sse: Stream | None = None) -> Iterator[dict]:
    """transcript: [{"role": "user"|"assistant", "text": ...}], последний — текущее сообщение хозяина.
    sse — ответ потоком; None или отказ сервиса от потока — ответ целиком (request)."""
    contents = [{"role": "user" if m["role"] == "user" else "model", "parts": [{"text": m["text"]}]}
                for m in transcript]
    quoted = urllib.parse.quote(model, safe="")
    headers = {"x-goog-api-key": key}
    tools = gemini_tools(offered(tctx.cfg))
    steps = empty = 0
    while True:
        if tctx.stopped():
            return
        steps += 1
        final = steps > MAX_STEPS
        if final:
            yield _notice(MANY_STEPS)
        body = {
            "systemInstruction": {"parts": [{"text": system + web_note(tctx.cfg) + ("\n\n" + FINAL_NOTE if final else "")}]},
            "contents": contents,
            "tools": tools,
            "toolConfig": {"functionCallingConfig": {"mode": "NONE" if final else "AUTO"}},
        }

        def answer() -> Iterator[dict]:
            if sse is not None:
                return sse(GEMINI_STREAM_URL.format(model=quoted), headers, body)
            return iter([request("POST", GEMINI_URL.format(model=quoted), headers, body)])

        parts: list[dict] = []
        finish = blocked = ""
        usage: dict = {}
        started, first = time.monotonic(), None
        try:
            for chunk in with_retries(answer, tctx.stopped, "Gemini"):
                chunk = chunk if isinstance(chunk, dict) else {}
                if chunk.get("error"):
                    err = chunk["error"] if isinstance(chunk["error"], dict) else {}
                    raise HttpError(int(err.get("code") or 500), json.dumps(chunk, ensure_ascii=False))
                usage = chunk.get("usageMetadata") or usage
                blocked = str((chunk.get("promptFeedback") or {}).get("blockReason") or blocked)
                candidate = (chunk.get("candidates") or [{}])[0]
                finish = str(candidate.get("finishReason") or finish)
                for p in (candidate.get("content") or {}).get("parts") or []:
                    first = first or time.monotonic()
                    parts.append(p)
                    if p.get("text") and not p.get("thought"):
                        yield {"type": "text", "text": p["text"]}
            if sse is not None and parts and not finish and not tctx.stopped():
                raise ConnectionResetError(LOST)  # соединение закрылось раньше конца ответа
        except Exception as e:  # noqa: BLE001
            if sse is not None and not parts and isinstance(e, HttpError) and e.status in _NO_STREAM \
                    and "API_KEY" not in e.body:
                sse, steps = None, steps - 1  # потоком не вышло — спрашиваем обычным запросом
                continue
            raise explain("Gemini", model, e).after(parts) from None
        if tctx.stopped():
            return
        record("gemini", model, started, first, usage.get("promptTokenCount"), usage.get("candidatesTokenCount"),
                usage.get("cachedContentTokenCount"))
        calls = [p["functionCall"] for p in parts if isinstance(p.get("functionCall"), dict)]
        said = any(p.get("text") and not p.get("thought") for p in parts)
        if not calls and not said:
            if blocked or finish in _GEMINI_REFUSALS:
                yield {"type": "text", "text": REFUSED}
                return
            if empty < MAX_EMPTY_RETRIES and not final:  # Gemini иногда молчит или портит вызов — повтор помогает
                empty, steps = empty + 1, steps - 1
                continue
            raise ProviderError("Gemini прислал пустой ответ.", "empty")
        if finish == "MAX_TOKENS":
            yield _notice(CUT)
        if not calls or final:
            return
        # Ответ модели уходит обратно как есть: в нём могут быть подписи размышлений.
        contents.append({"role": "model", "parts": parts})
        results = yield from run_calls(tctx, [(c.get("name", ""), c.get("args") or {}) for c in calls])
        responses = []
        for call, (out, is_err) in zip(calls, results):
            fr: dict[str, Any] = {"name": call.get("name", ""), "response": {"error" if is_err else "result": out}}
            if call.get("id"):
                fr["id"] = call["id"]
            responses.append({"functionResponse": fr})
        contents.append({"role": "user", "parts": responses})


# ---------- Grok (xAI, формат как у OpenAI) ----------
def openai_tools(tools: list | None = None) -> list[dict]:
    return [{"type": "function", "function": {"name": t.name, "description": t.description,
                                              "parameters": t.schema}} for t in (TOOLS if tools is None else tools)]


_grok_model_cache: dict[tuple[str, str], str] = {}  # (ключ, модель из настроек) → какая есть на самом деле


def _pick_grok_model(key: str, wanted: str, request: Request) -> str | None:
    """Если заданной модели нет, взять самую новую текстовую модель Grok из списка, доступного ключу."""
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
    _grok_model_cache[(key, wanted)] = best
    return best


def _merge_calls(calls: list[dict], delta: list) -> None:
    """Собрать вызовы инструментов из кусков потока: имя приходит первым, аргументы могут идти по частям."""
    for piece in delta[:64]:
        if not isinstance(piece, dict):
            continue
        i = piece.get("index")
        if not isinstance(i, int):  # без номера: новый id — новый вызов, иначе продолжение последнего
            i = len(calls) if piece.get("id") or not calls else len(calls) - 1
        while len(calls) <= min(i, 63):
            calls.append({"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
        i, fn = min(i, 63), piece.get("function") or {}
        calls[i]["id"] = piece.get("id") or calls[i]["id"]
        calls[i]["function"]["name"] = fn.get("name") or calls[i]["function"]["name"]
        calls[i]["function"]["arguments"] += fn.get("arguments") or ""


def grok_turn(*, key: str, model: str, system: str, transcript: list[dict], tctx: ToolContext,
              request: Request = request_json, sse: Stream | None = None) -> Iterator[dict]:
    """Ход разговора с Grok. sse — ответ потоком; None или отказ сервиса — ответ целиком (request)."""
    messages: list[dict] = [{"role": "system", "content": system + web_note(tctx.cfg)}]
    messages += [{"role": m["role"], "content": m["text"]} for m in transcript]
    headers = {"Authorization": f"Bearer {key}"}
    tools = openai_tools(offered(tctx.cfg))
    wanted, model = model, _grok_model_cache.get((key, model), model)
    model_retry = True
    steps = empty = 0
    while True:
        if tctx.stopped():
            return
        steps += 1
        final = steps > MAX_STEPS
        if final:
            yield _notice(MANY_STEPS)
            messages.append({"role": "user", "content": FINAL_NOTE})
        body = {"model": model, "messages": messages, "tools": tools, "tool_choice": "none" if final else "auto"}

        def answer() -> Iterator[dict]:
            if sse is not None:
                return sse(f"{XAI_URL}/chat/completions", headers, {**body, "stream": True})
            return iter([request("POST", f"{XAI_URL}/chat/completions", headers, body)])

        text_parts: list[str] = []
        calls: list[dict] = []
        finish, refused = "", False
        usage: dict = {}
        started, first = time.monotonic(), None
        try:
            for chunk in with_retries(answer, tctx.stopped, "Grok"):
                chunk = chunk if isinstance(chunk, dict) else {}
                if chunk.get("error"):
                    raise HttpError(500, json.dumps(chunk, ensure_ascii=False))
                usage = chunk.get("usage") or usage
                finish = finish or ("stop" if chunk.get("done") else "")
                choice = (chunk.get("choices") or [{}])[0]
                finish = str(choice.get("finish_reason") or finish)
                whole = choice.get("message")
                msg = whole or choice.get("delta") or {}
                refused = refused or bool(msg.get("refusal"))
                if msg.get("content") or msg.get("tool_calls"):
                    first = first or time.monotonic()
                if msg.get("content"):
                    text_parts.append(msg["content"])
                    yield {"type": "text", "text": msg["content"]}
                if whole:  # ответ целиком: вызовы возвращаются модели ровно такими, какими пришли
                    calls = [c for c in msg.get("tool_calls") or [] if isinstance(c, dict)]
                else:
                    _merge_calls(calls, msg.get("tool_calls") or [])
            if sse is not None and (text_parts or calls) and not finish and not tctx.stopped():
                raise ConnectionResetError(LOST)  # соединение закрылось раньше конца ответа
        except Exception as e:  # noqa: BLE001
            nothing_yet = not text_parts and not calls
            if isinstance(e, HttpError) and e.status == 404 and model_retry and nothing_yet:
                model_retry = False
                newer = _pick_grok_model(key, wanted, request)
                if newer and newer != model:
                    model, steps = newer, steps - 1
                    continue
            if sse is not None and nothing_yet and isinstance(e, HttpError) and e.status in _NO_STREAM \
                    and "API key" not in e.body:
                sse, steps = None, steps - 1  # потоком не вышло — спрашиваем обычным запросом
                continue
            raise explain("Grok", model, e).after(text_parts or calls) from None
        if tctx.stopped():
            return
        record("grok", model, started, first, usage.get("prompt_tokens"), usage.get("completion_tokens"),
                (usage.get("prompt_tokens_details") or {}).get("cached_tokens"))
        text = "".join(text_parts)
        if not text and not calls:
            if refused:
                yield {"type": "text", "text": REFUSED}
                return
            if empty < MAX_EMPTY_RETRIES and not final:
                empty, steps = empty + 1, steps - 1
                continue
            raise ProviderError("Grok прислал пустой ответ.", "empty")
        if finish == "length":
            yield _notice(CUT)
        if not calls or final:
            return
        messages.append({"role": "assistant", "content": text, "tool_calls": calls})
        fns = [c.get("function") or {} for c in calls]
        results = yield from run_calls(tctx, [(f.get("name", ""), f.get("arguments") or "{}") for f in fns])
        for call, (out, is_err) in zip(calls, results):
            messages.append({"role": "tool", "tool_call_id": call.get("id", ""),
                             "content": ("Ошибка: " + out) if is_err else out})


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
# AUTO — по просьбе (router.py); FAST — без размышлений; SMART — с размышлениями и моделью побольше
MODES = ("auto", "fast", "smart")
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
            raise ValueError("mode: auto, fast или smart")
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

    def resolve(self, level: str, long: bool = False) -> "OllamaSettings":
        """Настройки для этой просьбы. В AUTO трудная получает размышления (как SMART), а просьба написать текст —
        больший предел длины; в FAST и SMART всё остаётся, как выбрал хозяин."""
        if self.mode != "auto":
            return self
        if level == "hard":
            return replace(self, mode="smart")
        roomy = self.num_predict > 0 and (self.num_predict_smart < 0 or self.num_predict_smart > self.num_predict)
        return replace(self, mode="fast", num_predict=self.num_predict_smart if long and roomy else self.num_predict)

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
        return ProviderError(f"Ollama не смогла ответить ({e.status}): {msg}", "busy" if e.status == 503 else "other")
    if isinstance(e, (socket.timeout, TimeoutError)):
        return ProviderError(f"Модель «{model}» слишком долго не отвечает. Возьми модель поменьше "
                             "или подожди, пока она загрузится, и повтори.", "timeout")
    if isinstance(e, (urllib.error.URLError, ConnectionError, http.client.HTTPException)):
        return ProviderError(f"Ollama не отвечает по адресу {base}. Запусти Ollama (на Windows и Mac — "
                             "программа Ollama, в Linux — команда «ollama serve») и проверь адрес в ⚙️.", "offline", 15)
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


class CallFilter:
    """Ловит вызов инструмента, который модель написала обычным текстом: <tool_call>{…}</tool_call>,
    <tool_call><function=…> или голый JSON {"name": …, "arguments": …}. Такое бывает у маленьких моделей
    и с неподходящим шаблоном: без этого хозяин видел бы разметку, а просьба осталась бы невыполненной.

    Вызовом считается только ответ, который с него начинается и целиком из вызовов состоит: разметка внутри
    обычного текста (модель пересказывает файл или страницу) — это текст, выполнять её нельзя."""

    TAGS = ("<tool_call>", "<function_call>", "<function=")
    _JSON = re.compile(r'\{\s*"(?:name|function|tool)"\s*:')
    _XML = re.compile(r"<function=([\w.-]+)>(.*?)(?:</function>|\Z)", re.DOTALL)
    _PARAM = re.compile(r"<parameter=([\w.-]+)>\n?(.*?)\n?</parameter>", re.DOTALL)

    def __init__(self) -> None:
        self.buf = ""
        self.state = "start"  # start — ещё неясно, held — похоже на вызов, text — обычный текст

    def feed(self, chunk: str) -> str:
        if self.state == "text":
            return chunk
        self.buf += chunk
        head = self.buf.lstrip()
        if self.state == "start" and head:
            if head.startswith(self.TAGS) or self._JSON.match(head):
                self.state = "held"
            elif not (any(t.startswith(head) for t in self.TAGS) or (head[0] == "{" and len(head) < 24)):
                self.state = "text"
                out, self.buf = self.buf, ""
                return out
        return ""

    def finish(self, known: set[str], quoted: str = "", own: str = "") -> tuple[str, list[dict]]:
        """Конец ответа: (остаток обычного текста, вызовы). known — имена предложенных инструментов,
        quoted — всё, что модель прочитала: вызов того же инструмента, записанный там, — цитата, а не просьба;
        own — её прежние ответы: тот же вызов с теми же данными, записанный там, — тоже цитата."""
        raw, self.buf = self.buf, ""
        body = raw.strip()
        if self.state != "held" or not body or "".join(body.split()) in "".join((quoted + "\n" + own).split()):
            return raw, []
        calls = self._parse(body)
        for fn in (c["function"] for c in calls):
            tool = resolve_tool(fn["name"])
            if self._calls_in(quoted, tool) or (self._calls_in(own, tool) and self._same_data(own, fn["arguments"])):
                return raw, []
        if calls and all(resolve_tool(c["function"]["name"]) in known for c in calls):
            return "", calls
        return raw, []

    @classmethod
    def _calls_in(cls, quoted: str, tool: str) -> bool:
        """Есть ли в прочитанном вызов этого инструмента: «"name": "open_url"», «name=open url», «<function=open_url>».
        Модель могла переписать его по-своему (пробелы, порядок, экранирование), поэтому сравнивается имя, а не текст."""
        # У имени из одного слова («task», «weather») дальше не должно быть другого: «tool: weather station» — не вызов.
        names = "|".join(re.escape(n) + ("(?![a-z0-9])" if "_" in n else r"(?!_?\w)") for n in written_names(tool))
        return re.search(rf"(?<![a-z0-9])(?:name|function|tool)[\"'`_]*[:=][\"'`_]*(?:[a-z_]+[.:/])?(?:{names})(?!\.\w)",
                         cls._plain(quoted)) is not None

    @staticmethod
    def _plain(text: str) -> str:
        """Текст без экранирования и разницы в пробелах: «\\"name\\": &quot;Open URL&quot;» → «"name":_"open_url"»."""
        text = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), html.unescape(text)).replace("\\", "")
        return re.sub(r"[\s_-]+", "_", text.lower())

    @classmethod
    def _same_data(cls, own: str, args: Any) -> bool:
        """Все ли данные вызова уже стоят в прежнем ответе."""
        plain = cls._plain(own)
        values = args.values() if isinstance(args, dict) else [args]
        return all(cls._plain(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)) in plain for v in values)

    def _parse(self, body: str) -> list[dict]:
        found: list[dict] = []
        if "<function=" in body:
            rest = re.sub(r"</?tool_call>", "", self._XML.sub("", body)).strip()
            if rest:
                return []
            return [{"function": {"name": n, "arguments": dict(self._PARAM.findall(args))}}
                    for n, args in self._XML.findall(body)]
        pieces = [p for p in re.split(r"</?(?:tool_call|function_call)>", body) if p.strip()]
        for piece in pieces:
            try:
                data = json.loads(piece)
            except ValueError:
                return []
            for item in data if isinstance(data, list) else [data]:
                fn = item.get("function") if isinstance(item, dict) and isinstance(item.get("function"), dict) else item
                name = (fn.get("name") or fn.get("tool") or fn.get("function")) if isinstance(fn, dict) else None
                if not isinstance(name, str):
                    return []
                args = next((fn[k] for k in ("arguments", "parameters", "args") if k in fn), {})
                if isinstance(args, str):
                    try:
                        args = json.loads(args or "{}")
                    except ValueError:
                        return []
                found.append({"function": {"name": name, "arguments": args}})
        return found


def fit_messages(messages: list[dict], limit_tokens: int) -> list[dict]:
    """Уместить разговор хода в окно своей модели. Результаты инструментов (документ, список программ) бывают
    длиннее всего окна, и тогда Ollama молча выбросила бы начало — вместе с просьбой хозяина. Сокращаются
    результаты: сначала прежних шагов, потом последнего. Исходный список не меняется."""
    def size(ms: list[dict]) -> int:
        return sum(estimate_tokens(str(m.get("content") or "")) + estimate_tokens(str(m.get("tool_calls") or "")) + 8
                   for m in ms)

    if size(messages) <= limit_tokens:
        return messages
    out = [dict(m) for m in messages]
    tools = [i for i, m in enumerate(out) if m["role"] == "tool"]
    last_step = max((i for i, m in enumerate(out) if m["role"] == "assistant" and m.get("tool_calls")), default=-1)
    for i in [i for i in tools if i < last_step]:
        if len(out[i]["content"]) > 340:
            out[i]["content"] = out[i]["content"][:300].rstrip() + " […сокращено]"
            if size(out) <= limit_tokens:
                return out
    fresh = [i for i in tools if i > last_step]
    if fresh:
        rest = size([m for i, m in enumerate(out) if i not in fresh])
        share = max(700, int((limit_tokens - rest) * 2.5 / len(fresh)))
        for i in fresh:
            if len(out[i]["content"]) > share:
                out[i]["content"] = (out[i]["content"][:share].rstrip()
                                     + "\n[…дальше не поместилось в окно модели — запроси нужную часть отдельно]")
    return out


def _ollama_wait(e: Exception, attempt: int) -> float | None:
    """Повторы для своей модели: очередь занята или обрыв связи — да; 500 — это память или поломка модели — нет."""
    return None if isinstance(e, HttpError) and e.status == 500 else retry_wait(e, attempt)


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
    tools = offered(tctx.cfg) if tools is None else tools
    known = {t.name for t in tools}
    schemas = openai_tools(tools)
    predict = int((options or {}).get("num_predict") or -1)
    window = int(num_ctx) - (predict if predict > 0 else int(num_ctx) // 4) - TEMPLATE_TOKENS
    schema_tokens = estimate_tokens(json.dumps(schemas, ensure_ascii=False))
    use_tools = True
    use_think = think
    steps = empty = 0
    while True:
        if tctx.stopped():
            return
        steps += 1
        final = steps > MAX_STEPS
        if final:
            yield _notice(MANY_STEPS)
            messages.append({"role": "user", "content": FINAL_NOTE})
        with_tools = use_tools and not final
        body: dict[str, Any] = {"model": model, "stream": True,
                                "messages": fit_messages(messages, window - (schema_tokens if with_tools else 0)),
                                "options": {"num_ctx": int(num_ctx), **(options or {})}}
        if keep_alive is not None:
            body["keep_alive"] = keep_alive
        if use_think is not None:
            body["think"] = use_think
        if with_tools:
            body["tools"] = schemas
        think_filter = ThinkFilter()
        call_filter = CallFilter()
        text_parts: list[str] = []
        thinking: list[str] = []
        calls: list[dict] = []
        done_reason, complete_answer = "", False
        started, first_token = time.monotonic(), None

        def visible(piece: str) -> Iterator[dict]:
            if piece and (text_parts or piece.strip()):
                text_parts.append(piece)
                yield {"type": "text", "text": piece}

        try:
            for chunk in with_retries(lambda: stream(f"{base}/api/chat", headers, body), tctx.stopped, "Ollama",
                                      _ollama_wait):
                if not isinstance(chunk, dict):
                    continue
                if chunk.get("error"):
                    raise HttpError(500, json.dumps({"error": chunk["error"]}, ensure_ascii=False))
                msg = chunk.get("message") or {}
                if first_token is None and (msg.get("thinking") or msg.get("content") or msg.get("tool_calls")):
                    first_token = time.monotonic()
                if msg.get("thinking"):
                    if use_think and not thinking and not text_parts:
                        yield _notice("Размышляю")
                    thinking.append(str(msg["thinking"]))
                piece = think_filter.feed(msg.get("content") or "")
                yield from visible(call_filter.feed(piece) if with_tools else piece)
                calls += [c for c in (msg.get("tool_calls") or []) if isinstance(c, dict)]
                if chunk.get("done"):
                    complete_answer = True
                    done_reason = str(chunk.get("done_reason") or "")
                    monitor.METRICS.add_generation(monitor.generation_from_chunk(
                        model, chunk, started=started, first_token=first_token, num_ctx=int(num_ctx)))
            if not complete_answer and first_token is not None and not tctx.stopped():
                raise ConnectionResetError(LOST)  # Ollama закрылась или упала посреди ответа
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
                yield _notice(f"«{model}» не умеет инструменты — отвечаю без них")
                continue
            raise explain_ollama(base, model, e) from None
        except Exception as e:  # noqa: BLE001
            raise explain_ollama(base, model, e).after(first_token) from None
        tail = think_filter.flush()
        if with_tools:
            tail = call_filter.feed(tail)
            if not tctx.stopped():
                own, read = ("\n".join(str(m.get("content") or "") for m in messages[1:]
                                       if (m["role"] == "assistant") == mine) for mine in (True, False))
                rest, leaked = call_filter.finish(known, read, own)
                tail += rest
                calls = calls or leaked
        yield from visible(tail)
        if tctx.stopped():
            return
        text = "".join(text_parts)
        if done_reason == "length" and text.strip():
            yield _notice("Ответ упёрся в лимит длины (num_predict) — скажи «продолжи» или увеличь его в ⚙️")
        if not calls or final:
            if text.strip():
                return
            if empty < MAX_EMPTY_RETRIES and not final:
                empty, steps = empty + 1, steps - 1
                if done_reason == "length" and thinking and use_think:
                    use_think = False  # весь предел ушёл на размышления — тот же вопрос без них
                    yield _notice("Размышлял слишком долго — отвечаю сразу")
                continue
            if done_reason == "length" and thinking:
                raise ProviderError(f"Модель «{model}» так долго размышляла, что не успела ответить: увеличь "
                                    "num_predict для SMART в ⚙️ или спроси в режиме FAST.")
            raise ProviderError(f"Модель «{model}» ничего не ответила. Повтори или выбери другую модель.",
                                "empty")
        assistant: dict[str, Any] = {"role": "assistant", "content": text, "tool_calls": calls}
        if thinking:
            assistant["thinking"] = "".join(thinking)
        messages.append(assistant)
        fns = [c.get("function") or {} for c in calls]
        results = yield from run_calls(tctx, [(str(f.get("name", "")),
                                               {} if f.get("arguments") is None else f["arguments"]) for f in fns])
        for call, fn, (out, is_err) in zip(calls, fns, results):
            reply = {"role": "tool", "tool_name": str(fn.get("name", "")), "content": ("Ошибка: " + out) if is_err else out}
            if call.get("id"):
                reply["tool_call_id"] = call["id"]
            messages.append(reply)


# ---------- один ответ без инструментов (пересказ разговора) ----------
def complete(brain: str, *, key: str, model: str, system: str, text: str, max_tokens: int = 800,
             request: Request = request_json) -> str:
    """Ответ Gemini или Grok одним текстом: без истории, инструментов и потока. Сбой — ProviderError."""
    try:
        if brain == "gemini":
            data = request("POST", GEMINI_URL.format(model=urllib.parse.quote(model, safe="")), {"x-goog-api-key": key}, {
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": text}]}]})
            parts = (((data or {}).get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
            return "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
        data = request("POST", f"{XAI_URL}/chat/completions", {"Authorization": f"Bearer {key}"}, {
            "model": _grok_model_cache.get((key, model), model), "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}]})
        return str((((data or {}).get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
    except Exception as e:  # noqa: BLE001
        raise explain(NAMES.get(brain, brain), model, e) from None


def ollama_complete(*, url: str, model: str, key: str, system: str, text: str, options: dict,
                    keep_alive: int | str | None, think: bool | None, stopped: Callable[[], bool],
                    stream: Stream = stream_ndjson) -> str | None:
    """То же своей моделью. None — прервано (stopped): хозяин задал новый вопрос, и он важнее."""
    base = ollama_base(url)
    body: dict[str, Any] = {"model": model, "stream": True, "options": options,
                            "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}]}
    if keep_alive is not None:
        body["keep_alive"] = keep_alive
    if think is not None:
        body["think"] = think
    out, visible = [], ThinkFilter()
    try:
        for chunk in interruptible(lambda: stream(f"{base}/api/chat", _ollama_headers(key), body), stopped):
            if chunk.get("error"):
                raise HttpError(500, json.dumps({"error": chunk["error"]}, ensure_ascii=False))
            out.append(visible.feed((chunk.get("message") or {}).get("content") or ""))
    except Exception as e:  # noqa: BLE001
        raise explain_ollama(base, model, e) from None
    return None if stopped() else ("".join(out) + visible.flush()).strip()
