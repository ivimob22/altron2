"""Другие «мозги» Альтрона: Gemini (Google), Grok (xAI) и своя модель в Ollama.

Все работают с теми же инструментами, что и Claude: модель просит инструмент, Альтрон его
выполняет и отдаёт результат обратно, пока не будет готов ответ. Поиска в интернете у них
нет (это инструмент Anthropic), но открыть сайт в браузере они могут.

Ollama — нейросеть на своём компьютере (или на своём сервере): без ключа, без денег и без
интернета. Её ответ идёт потоком, по кусочкам, чтобы медленная модель не молчала до конца.

Запросы — обычный HTTP(S) без сторонних библиотек. Функции запроса подменяются в тестах.
"""
from __future__ import annotations

import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Iterator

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


class ProviderError(Exception):
    """Мозг не смог ответить. message — понятное хозяину объяснение."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class HttpError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body


Request = Callable[[str, str, dict, Any], Any]  # (method, url, headers, body) -> JSON
Stream = Callable[[str, dict, Any], Iterator[dict]]  # (url, headers, body) -> куски ответа (NDJSON)


def request_json(method: str, url: str, headers: dict, body: Any = None) -> Any:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Content-Type": "application/json", "User-Agent": "Altron/0.3", **headers})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310 — адреса только из этого файла
            return json.loads(resp.read().decode("utf-8") or "null")
    except urllib.error.HTTPError as e:
        raise HttpError(e.code, e.read().decode("utf-8", errors="replace")[:2000]) from None


def stream_ndjson(url: str, headers: dict, body: Any) -> Iterator[dict]:
    """POST и ответ построчно: каждая строка — JSON (так Ollama отдаёт ответ по мере готовности)."""
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": "Altron/0.3", **headers})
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
        body = {
            "systemInstruction": {"parts": [{"text": system + NO_WEB_NOTE}]},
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
def openai_tools() -> list[dict]:
    return [{"type": "function", "function": {"name": t.name, "description": t.description,
                                              "parameters": t.schema}} for t in TOOLS]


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
    messages: list[dict] = [{"role": "system", "content": system + NO_WEB_NOTE}]
    messages += [{"role": m["role"], "content": m["text"]} for m in transcript]
    headers = {"Authorization": f"Bearer {key}"}
    model_retry = True
    steps = 0
    while steps < MAX_STEPS:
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
что для этого нужна модель с поддержкой инструментов (например qwen3 или llama3.1)."""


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


def _ollama_headers(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"} if key else {}


def explain_ollama(base: str, model: str, e: Exception) -> ProviderError:
    """Сбой Ollama → что сделать хозяину."""
    if isinstance(e, ProviderError):
        return e
    if isinstance(e, HttpError):
        msg = _api_message(e.body)
        low = msg.lower()
        if e.status == 404 and "not found" in low:
            return ProviderError(f"Модели «{model}» нет в Ollama. Скачай её командой: ollama pull {model}")
        if e.status in (401, 403):
            return ProviderError(f"Ollama по адресу {base} просит ключ. Вставь его в ⚙️ «Мозг и ключи». ({msg})")
        if "memory" in low or "out of memory" in low:
            return ProviderError(f"Модели «{model}» не хватает памяти компьютера — выбери модель поменьше. ({msg})")
        return ProviderError(f"Ollama не смогла ответить ({e.status}): {msg}")
    if isinstance(e, (socket.timeout, TimeoutError)):
        return ProviderError(f"Модель «{model}» слишком долго не отвечает. Возьми модель поменьше "
                             "или подожди, пока она загрузится, и повтори.")
    if isinstance(e, (urllib.error.URLError, ConnectionError)):
        return ProviderError(f"Ollama не отвечает по адресу {base}. Запусти Ollama (на Windows и Mac — "
                             "программа Ollama, в Linux — команда «ollama serve») и проверь адрес в ⚙️.")
    if isinstance(e, ValueError):
        return ProviderError(f"По адресу {base} отвечает что-то, но не Ollama. Проверь адрес в ⚙️.")
    return ProviderError(f"Ollama: непонятный ответ ({type(e).__name__}: {e})")


def ollama_models(*, url: str, key: str = "", request: Request = request_json) -> list[str]:
    """Модели, скачанные в Ollama (ollama list)."""
    base = ollama_base(url)
    try:
        data = request("GET", f"{base}/api/tags", _ollama_headers(key), None)
    except Exception as e:  # noqa: BLE001
        raise explain_ollama(base, "", e) from None
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        raise ProviderError(f"По адресу {base} отвечает что-то, но не Ollama. Проверь адрес.")
    names = [str(m.get("name") or m.get("model") or "") for m in data["models"] if isinstance(m, dict)]
    return sorted(n for n in names if n)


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
                num_ctx: int = 8192, stream: Stream = stream_ndjson) -> Iterator[dict]:
    """Ход разговора своей моделью в Ollama (/api/chat, ответ потоком)."""
    base = ollama_base(url)
    if not model:
        raise ProviderError("Не выбрана модель Ollama. Открой ⚙️ «Мозг и ключи» и подключи её.")
    messages: list[dict] = [{"role": "system", "content": system + NO_WEB_NOTE}]
    messages += [{"role": m["role"], "content": m["text"]} for m in transcript]
    headers = _ollama_headers(key)
    use_tools = True
    steps = 0
    while steps < MAX_STEPS:
        steps += 1
        body: dict[str, Any] = {"model": model, "messages": messages, "stream": True,
                                "options": {"num_ctx": int(num_ctx)}}
        if use_tools:
            body["tools"] = openai_tools()
        think = ThinkFilter()
        text_parts: list[str] = []
        calls: list[dict] = []
        try:
            for chunk in stream(f"{base}/api/chat", headers, body):
                if not isinstance(chunk, dict):
                    continue
                if chunk.get("error"):
                    raise HttpError(500, json.dumps({"error": chunk["error"]}, ensure_ascii=False))
                msg = chunk.get("message") or {}
                piece = think.feed(msg.get("content") or "")
                if piece and (text_parts or piece.strip()):
                    text_parts.append(piece)
                    yield {"type": "text", "text": piece}
                calls += [c for c in (msg.get("tool_calls") or []) if isinstance(c, dict)]
        except HttpError as e:
            if use_tools and e.status == 400 and "does not support tools" in e.body and not text_parts:
                # Модель без инструментов: отвечает как может, просто разговором.
                use_tools = False
                steps -= 1
                messages[0]["content"] += NO_TOOLS_NOTE
                yield {"type": "tool", "name": "notice", "label": f"«{model}» не умеет инструменты — отвечаю без них"}
                continue
            raise explain_ollama(base, model, e) from None
        except Exception as e:  # noqa: BLE001
            raise explain_ollama(base, model, e) from None
        tail = think.flush()
        if tail and (text_parts or tail.strip()):
            text_parts.append(tail)
            yield {"type": "text", "text": tail}
        text = "".join(text_parts)
        if not calls:
            if not text.strip():
                raise ProviderError(f"Модель «{model}» ничего не ответила. Повтори или выбери другую модель.")
            return
        messages.append({"role": "assistant", "content": text, "tool_calls": calls})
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
