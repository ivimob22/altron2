"""Поддельный сервер Ollama для проверки окна Джарвиса без настоящей модели (только stdlib).

    python tests/web/fake_ollama.py --port 11999

Отвечает на /api/version, /api/tags, /api/show, /api/ps, /api/generate и /api/chat (потоком NDJSON).
Что ответить, решает последнее сообщение хозяина:
  «запомни …»  — вызов инструмента remember, после результата — короткий ответ;
  «ошибк…»     — ошибка посреди потока;
  «долго…»     — длинный медленный ответ (для кнопки «Стоп»);
  иначе        — обычный ответ из двух предложений, по слову.
Модели не скачивает и никуда не ходит.
"""
from __future__ import annotations

import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL = "fake:1b"
WORD_DELAY = 0.09
AFTER_TOOL = 0.0   # сколько ещё думать над результатом инструмента (настоящая модель думает секунды)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # тихо
        pass

    def _json(self, data, status=200):
        raw = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def do_GET(self):
        if self.path == "/api/version":
            return self._json({"version": "0.30.0"})
        if self.path == "/api/tags":
            return self._json({"models": [{"name": MODEL, "model": MODEL, "size": 800_000_000,
                                           "details": {"parameter_size": "1B", "quantization_level": "Q4_K_M"}}]})
        if self.path == "/api/ps":
            return self._json({"models": []})
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        body = self._body()
        if self.path == "/api/show":
            return self._json({"capabilities": ["completion", "tools"], "model_info": {}})
        if self.path == "/api/generate":
            return self._json({"model": MODEL, "done": True, "load_duration": 1_000_000})
        if self.path == "/api/chat":
            return self._chat(body)
        return self._json({"error": "not found"}, 404)

    def _chunk(self, data):
        raw = (json.dumps(data, ensure_ascii=False) + "\n").encode()
        self.wfile.write(f"{len(raw):x}\r\n".encode() + raw + b"\r\n")
        self.wfile.flush()

    def _chat(self, body):
        msgs = body.get("messages") or []
        last = msgs[-1] if msgs else {}
        user = next((m.get("content", "") for m in reversed(msgs) if m.get("role") == "user"), "")
        # Сообщение хозяина начинается с блока <context>; сама просьба — после него.
        ask = user.rsplit("</context>", 1)[-1].lower()
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            if last.get("role") == "tool":
                time.sleep(AFTER_TOOL)
                self._words("Запомнил. Буду иметь в виду.")
            elif "запомни" in ask and body.get("tools"):
                time.sleep(0.5)
                self._chunk({"model": MODEL, "message": {"role": "assistant", "content": "", "tool_calls": [
                    {"function": {"name": "remember", "arguments": {"fact": "Хозяин любит чай."}}}]}, "done": False})
                self._chunk({"model": MODEL, "message": {"role": "assistant", "content": ""}, "done": True,
                             "done_reason": "stop"})
            elif "ошибк" in ask:
                time.sleep(0.4)
                self._chunk({"error": "проверочная ошибка модели"})
            elif "долго" in ask:
                self._words(" ".join(["Это длинный ответ, чтобы успеть нажать стоп."] * 12), delay=0.25)
            else:
                self._words("Привет! Я слышу тебя хорошо. Чем помочь дальше?")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass  # «Стоп»: Джарвис закрыл поток

    def _words(self, text, delay=WORD_DELAY):
        time.sleep(0.3)
        words = text.split(" ")
        for i, w in enumerate(words):
            self._chunk({"model": MODEL, "message": {"role": "assistant", "content": (" " if i else "") + w},
                         "done": False})
            time.sleep(delay)
        self._chunk({"model": MODEL, "message": {"role": "assistant", "content": ""}, "done": True,
                     "done_reason": "stop", "eval_count": len(words), "eval_duration": 1_000_000_000})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=11999)
    args = ap.parse_args()
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
