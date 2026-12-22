"""Поиск в интернете для Gemini, Grok и своей модели в Ollama — по желанию, через свой ключ.

У Claude поиск встроенный (web_search). Остальным мозгам Джарвис может искать сам через сервис
Brave Search или Tavily: ключ кладётся в config/brave.key или config/tavily.key (или вставляется
в окне ⚙️). Без ключа поиска нет, и Джарвис честно об этом говорит; всё остальное, в том числе
своя модель без интернета, работает как раньше.

В поисковый сервис уходит только текст запроса, который составила модель, — не история разговора
и не память.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

SERVICES = ("brave", "tavily")
NAMES = {"brave": "Brave Search", "tavily": "Tavily"}
KEY_PAGES = {"brave": "https://api-dashboard.search.brave.com/app/keys", "tavily": "https://app.tavily.com/home"}
MAX_RESULTS = 6
TIMEOUT = 12.0


@dataclass
class Result:
    title: str
    url: str
    snippet: str


class SearchError(Exception):
    pass


def configured(cfg: Any) -> str:
    """Какой поисковый сервис подключён (по наличию ключа): brave, tavily или пусто."""
    for name in SERVICES:
        if cfg.provider_key(name):
            return name
    return ""


def _http(method: str, url: str, headers: dict, body: Any = None) -> Any:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Accept": "application/json", "User-Agent": "Jarvis",
                                          **({"Content-Type": "application/json"} if data else {}), **headers})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310 — только адреса сервисов ниже
        return json.loads(resp.read().decode("utf-8"))


# Язык из профиля («русский», English) → код для Brave. Незнакомый или без поддержки — код не отправляется.
_LANGS = {"ru": ("рус", "ru", "орыс"), "en": ("англ", "en"), "uk": ("укра", "uk"), "de": ("нем", "de", "ger"),
          "fr": ("фран", "fr"), "es": ("испан", "es", "spa"), "it": ("итал", "it"), "pl": ("поль", "pl", "pol"),
          "tr": ("турец", "tr", "tur")}


def lang_code(language: str) -> str:
    low = (language or "").strip().lower()
    if not low:
        return "ru"
    return next((code for code, starts in _LANGS.items() if low.startswith(starts)), "")


def search(cfg: Any, query: str, *, count: int = MAX_RESULTS, lang: str = "ru",
           http: Callable[..., Any] = _http) -> tuple[str, list[Result]]:
    """(сервис, результаты). SearchError — поиск не подключён или сервис не ответил (с понятной причиной)."""
    service = configured(cfg)
    if not service:
        raise SearchError("поиск в интернете не подключён: нужен ключ Brave Search или Tavily "
                          "(⚙️ «Мозг и ключи» → «Поиск в интернете»). Скажи хозяину об этом честно "
                          "или открой поиск в браузере через open_url")
    key = cfg.provider_key(service)
    count = max(1, min(int(count), 10))
    try:
        if service == "brave":
            url = "https://api.search.brave.com/res/v1/web/search?" + urllib.parse.urlencode(
                {"q": query, "count": count, **({"search_lang": lang} if lang else {}), "safesearch": "moderate"})
            data = http("GET", url, {"X-Subscription-Token": key})
            items = ((data or {}).get("web") or {}).get("results") or []
            out = [Result(str(i.get("title", "")), str(i.get("url", "")), str(i.get("description", "")))
                   for i in items]
        else:
            data = http("POST", "https://api.tavily.com/search", {"Authorization": f"Bearer {key}"},
                        {"query": query, "max_results": count, "search_depth": "basic"})
            out = [Result(str(i.get("title", "")), str(i.get("url", "")), str(i.get("content", "")))
                   for i in (data or {}).get("results") or []]
    except urllib.error.HTTPError as e:
        why = {401: "ключ не подошёл", 403: "ключ не подошёл", 429: "закончился лимит запросов"}.get(e.code,
                                                                                               f"ошибка {e.code}")
        raise SearchError(f"{NAMES[service]}: {why}") from None
    except Exception as e:  # noqa: BLE001 — нет сети, тайм-аут
        raise SearchError(f"{NAMES[service]} не ответил: {type(e).__name__}") from None
    return service, [r for r in out if r.url.startswith(("http://", "https://"))][:count]


def format_results(service: str, results: list[Result]) -> str:
    if not results:
        return f"{NAMES[service]}: ничего не нашлось."
    lines = [f"Результаты {NAMES[service]} (проверяй даты; ссылки давай хозяину):"]
    for n, r in enumerate(results, 1):
        snippet = " ".join(r.snippet.split())[:400]
        lines.append(f"{n}. {r.title}\n   {r.url}\n   {snippet}")
    return "\n".join(lines)
