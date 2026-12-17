from __future__ import annotations

import json
from pathlib import Path

import anthropic
import httpx2
import pytest
from anthropic import DefaultHttpxClient

from altron import config as config_mod
from altron.brain import Brain
from altron.events import EventBus
from altron.storage import Store


@pytest.fixture
def cfg(tmp_path: Path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text(
        f"workspace: {tmp_path / 'files'}\nallow_open_url: true\n", encoding="utf-8")
    return config_mod.load(tmp_path)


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
