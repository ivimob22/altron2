"""Другие «мозги» Альтрона: Gemini (Google) и Grok (xAI).

Оба работают с теми же инструментами, что и Claude: модель просит инструмент, Альтрон его
выполняет и отдаёт результат обратно, пока не будет готов ответ. Поиска в интернете у них
нет (это инструмент Anthropic), но открыть сайт в браузере они могут.

Запросы — обычный HTTPS без сторонних библиотек. Функция запроса подменяется в тестах.
"""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Iterator

from .tools import BY_NAME, TOOLS, ToolContext, run_tool

NAMES = {"claude": "Claude", "gemini": "Gemini", "grok": "Grok"}
KEY_PAGES = {
    "claude": "https://console.anthropic.com/settings/keys",
    "gemini": "https://aistudio.google.com/apikey",
    "grok": "https://console.x.ai",
}
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
XAI_URL = "https://api.x.ai/v1"
MAX_STEPS = 16
TIMEOUT = 120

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


def request_json(method: str, url: str, headers: dict, body: Any = None) -> Any:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Content-Type": "application/json", "User-Agent": "Altron/0.2", **headers})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310 — адреса только из этого файла
            return json.loads(resp.read().decode("utf-8") or "null")
    except urllib.error.HTTPError as e:
        raise HttpError(e.code, e.read().decode("utf-8", errors="replace")[:2000]) from None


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
