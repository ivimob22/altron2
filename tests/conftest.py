from __future__ import annotations

import json
from pathlib import Path

import anthropic
import httpx2
import pytest
from anthropic import DefaultHttpxClient

from altron import config as config_mod
from altron import monitor, providers
from altron.brain import Brain
from altron.events import EventBus
from altron.storage import Store


@pytest.fixture(autouse=True)
def no_real_keys(tmp_path: Path, monkeypatch):
    """Ключи и вход в Anthropic с машины разработчика не должны попадать в тесты."""
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_CONFIG_DIR", "ANTHROPIC_PROFILE",
                 "GEMINI_API_KEY", "GOOGLE_API_KEY", "XAI_API_KEY", "OLLAMA_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))  # вход `ant auth login` в Windows


@pytest.fixture(autouse=True)
def fresh_metrics(monkeypatch):
    """Журнал скорости и снимок компьютера общие на процесс — каждому тесту свои."""
    monkeypatch.setattr(monitor, "METRICS", monitor.Metrics())
    monkeypatch.setattr(monitor, "_snap", (0.0, {}))


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    """Повторы после сбоев — без настоящих пауз."""
    monkeypatch.setattr(providers, "RETRY_DELAYS", (0.0, 0.0))


class FakeHttp:
    """Подмена запросов к Gemini, Grok и Ollama: заранее записанные ответы и журнал запросов.

    routes — постоянные ответы по концу адреса (например «/api/version»): они не расходуют очередь."""

    def __init__(self, responses: list, routes: dict | None = None):
        self.responses = list(responses)
        self.routes = dict(routes or {})
        self.calls: list[dict] = []

    def __call__(self, method: str, url: str, headers: dict, body, **kw):
        self.calls.append({"method": method, "url": url, "headers": headers,
                           "body": json.loads(json.dumps(body)) if body is not None else None})
        for suffix, resp in self.routes.items():
            if url.endswith(suffix):
                if isinstance(resp, Exception):
                    raise resp
                return resp(body) if callable(resp) else resp
        if not self.responses:
            raise AssertionError(f"неожиданный лишний запрос: {url}")
        resp = self.responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp


class FakeStream:
    """Подмена потоковых ответов Ollama: каждый ответ — список кусков (или ошибка) и журнал запросов."""

    def __init__(self, responses: list):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def __call__(self, url: str, headers: dict, body):
        self.calls.append({"url": url, "headers": headers, "body": json.loads(json.dumps(body))})
        if not self.responses:
            raise AssertionError(f"неожиданный лишний запрос: {url}")
        resp = self.responses.pop(0)

        def chunks():
            if isinstance(resp, Exception):
                raise resp
            yield from resp
        return chunks()


@pytest.fixture
def cfg(tmp_path: Path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text(
        f"workspace: {tmp_path / 'files'}\nallow_open_url: true\n"
        # выбор модели по просьбе и фоновый пересказ проверяются отдельно (tests/test_brain2.py)
        "speed: normal\nollama_mode: fast\nauto_summary: false\n", encoding="utf-8")
    return config_mod.load(tmp_path)


@pytest.fixture
def without_minibrain(cfg):
    """Проверяем саму большую модель: известные команды не должен перехватывать JARVIS MiniBrain."""
    cfg.data["minibrain"] = {**cfg.data["minibrain"], "mode": "off"}


@pytest.fixture
def opened_urls(monkeypatch):
    """Сайты, которые Джарвис «открыл» в этом тесте: настоящий браузер не запускается."""
    urls: list[str] = []
    real = Brain._tool_context

    def patched(self, *a):
        ctx = real(self, *a)
        ctx.open_browser = urls.append
        return ctx
    monkeypatch.setattr(Brain, "_tool_context", patched)
    return urls


@pytest.fixture
def store(cfg):
    s = Store(cfg.db_path)
    yield s
    s.close()


def sse(events: list[tuple[str, dict]]) -> bytes:
    return "".join(f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n" for name, data in events).encode()


def message_stream(content: list[dict], stop_reason: str, msg_id: str = "msg_1") -> bytes:
    """Ответ Claude в виде потока SSE, как его отдаёт API."""
    ev: list[tuple[str, dict]] = [("message_start", {"type": "message_start", "message": {
        "id": msg_id, "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": [],
        "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 1}}})]
    for i, block in enumerate(content):
        if block["type"] == "text":
            ev.append(("content_block_start", {"type": "content_block_start", "index": i,
                                               "content_block": {"type": "text", "text": ""}}))
            for piece in (block["text"][: len(block["text"]) // 2], block["text"][len(block["text"]) // 2:]):
                ev.append(("content_block_delta", {"type": "content_block_delta", "index": i,
                                                   "delta": {"type": "text_delta", "text": piece}}))
        elif block["type"] == "thinking":
            ev.append(("content_block_start", {"type": "content_block_start", "index": i,
                                               "content_block": {"type": "thinking", "thinking": "", "signature": ""}}))
            ev.append(("content_block_delta", {"type": "content_block_delta", "index": i,
                                               "delta": {"type": "signature_delta", "signature": block["signature"]}}))
        elif block["type"] == "tool_use":
            ev.append(("content_block_start", {"type": "content_block_start", "index": i, "content_block": {
                "type": "tool_use", "id": block["id"], "name": block["name"], "input": {}}}))
            ev.append(("content_block_delta", {"type": "content_block_delta", "index": i, "delta": {
                "type": "input_json_delta", "partial_json": json.dumps(block["input"], ensure_ascii=False)}}))
        ev.append(("content_block_stop", {"type": "content_block_stop", "index": i}))
    ev.append(("message_delta", {"type": "message_delta", "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                                 "usage": {"output_tokens": 20}}))
    ev.append(("message_stop", {"type": "message_stop"}))
    return sse(ev)


class FakeClaude:
    """Настоящий SDK Anthropic, но вместо сети — заранее записанные ответы."""

    def __init__(self, responses: list[bytes | tuple[int, dict]]):
        self.responses = list(responses)
        self.requests: list[dict] = []
        self.headers: list[dict] = []
        transport = httpx2.MockTransport(self._handle)
        self.client = anthropic.Anthropic(api_key="test-key", max_retries=0,
                                          http_client=DefaultHttpxClient(transport=transport))

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(request.content))
        self.headers.append(dict(request.headers))
        if not self.responses:
            raise AssertionError("неожиданный лишний запрос к Claude")
        resp = self.responses.pop(0)
        if isinstance(resp, tuple):
            return httpx2.Response(resp[0], json=resp[1])
        return httpx2.Response(200, content=resp, headers={"content-type": "text/event-stream"})


@pytest.fixture
def make_brain(cfg, store):
    def make(responses):
        fake = FakeClaude(responses)
        return Brain(cfg, store, EventBus(), client=fake.client), fake
    return make
