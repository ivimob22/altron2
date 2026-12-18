"""Поиск в интернете для Gemini, Grok и Ollama: только с ключом, честно без него, сеть подменена."""
from __future__ import annotations

import io
import urllib.error

import pytest

from altron import providers, websearch
from altron.config import save_provider_key
from altron.tools import BY_NAME, ToolContext, api_tools, run_tool

BRAVE_KEY = "BSA" + "x" * 27
TAVILY_KEY = "tvly-" + "y" * 30


def test_no_key_means_honest_no_search(cfg, store):
    out, err = run_tool(ToolContext(cfg=cfg, store=store), "internet_search", {"query": "курс доллара"})
    assert err and "не подключён" in out and "честно" in out
    assert providers.web_note(cfg) == providers.NO_WEB_NOTE


def test_brave_results_are_formatted(cfg, monkeypatch):
    save_provider_key(cfg, "brave", BRAVE_KEY)
    calls = []

    def http(method, url, headers, body=None):
        calls.append((method, url, headers))
        return {"web": {"results": [
            {"title": "Курс доллара", "url": "https://example.ru/usd", "description": "Сегодня 90 рублей"},
            {"title": "Плохая ссылка", "url": "javascript:alert(1)", "description": "-"}]}}
    service, results = websearch.search(cfg, "курс доллара", count=3, http=http)
    assert service == "brave" and [r.url for r in results] == ["https://example.ru/usd"]
    method, url, headers = calls[0]
    assert method == "GET" and "q=%D0%BA%D1%83%D1%80%D1%81" in url and headers == {"X-Subscription-Token": BRAVE_KEY}
    text = websearch.format_results(service, results)
    assert "Brave Search" in text and "https://example.ru/usd" in text
    assert providers.web_note(cfg) == providers.WEB_NOTE


def test_tavily_and_errors(cfg):
    save_provider_key(cfg, "tavily", TAVILY_KEY)
    sent = []

    def http(method, url, headers, body=None):
        sent.append((url, headers, body))
        return {"results": [{"title": "T", "url": "https://t.example", "content": "текст"}]}
    service, results = websearch.search(cfg, "погода", http=http)
    assert service == "tavily" and results[0].snippet == "текст"
    assert sent[0][1] == {"Authorization": f"Bearer {TAVILY_KEY}"} and sent[0][2]["query"] == "погода"

    def limited(*a, **k):
        raise urllib.error.HTTPError("u", 429, "Too Many", {}, io.BytesIO(b""))
    with pytest.raises(websearch.SearchError, match="лимит"):
        websearch.search(cfg, "x", http=limited)
    with pytest.raises(ValueError):
        save_provider_key(cfg, "tavily", "не ключ")


def test_tool_is_constant_and_claude_uses_its_own_search(cfg):
    assert "internet_search" in BY_NAME
    names = [t.get("name") for t in api_tools(cfg)]
    assert "internet_search" not in names and "web_search" in names
    assert providers.gemini_schema(BY_NAME["internet_search"].schema)["required"] == ["query"]
