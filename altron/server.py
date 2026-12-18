"""Веб-сервер Альтрона: окно чата с голосом на http://127.0.0.1:7777 и API для него."""
from __future__ import annotations

import hmac
import json
import queue
from pathlib import Path
from typing import Iterator
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .brain import SPEEDS, Brain
from .config import Config, delete_provider_key, save_provider_key
from .events import EventBus
from .providers import KEY_PAGES, NAMES, ProviderError, ollama_base, ollama_models
from .storage import Store

WEB = Path(__file__).resolve().parent / "web"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}
TOKEN_COOKIE = "altron_token"


class ChatIn(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)
    chat_id: str | None = Field(default=None, max_length=64)
    voice: bool = False


class KeyIn(BaseModel):
    key: str = Field(min_length=1, max_length=500)
    provider: str = "claude"


class SettingsIn(BaseModel):
    brain: str | None = None
    speed: str | None = None  # скорость Claude: fast | normal | smart


class OllamaIn(BaseModel):
    url: str = Field(default="", max_length=300)
    model: str = Field(default="", max_length=200)  # пусто — отключить Ollama
    key: str = Field(default="", max_length=500)    # нужен, только если сервер Ollama просит ключ
    use: bool = True                                 # сразу сделать Ollama главным мозгом


class ProfileIn(BaseModel):
    name: str | None = None
    city: str | None = None
    language: str | None = None
    address: str | None = None
    about: str | None = None


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


def _hostname(host_header: str) -> str:
    if host_header.startswith("["):
        return host_header.split("]")[0] + "]"
    return host_header.rsplit(":", 1)[0] if ":" in host_header else host_header


def create_app(cfg: Config, store: Store, brain: Brain, bus: EventBus) -> FastAPI:
    app = FastAPI(title="Altron", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = request.headers.get("host", "")
        # Чужие сайты не должны говорить с Альтроном: проверяем Host (защита от DNS-rebinding)…
        if cfg.is_local_only and _hostname(host).lower() not in LOCAL_HOSTS:
            return JSONResponse({"error": "forbidden host"}, status_code=403)
        # …и Origin у изменяющих запросов (защита от CSRF).
        origin = request.headers.get("origin")
        if origin and request.method not in ("GET", "HEAD", "OPTIONS") and urlparse(origin).netloc != host:
            return JSONResponse({"error": "forbidden origin"}, status_code=403)
        set_cookie = False
        if cfg.token:
            given = (request.headers.get("x-altron-token") or request.cookies.get(TOKEN_COOKIE)
                     or request.query_params.get("token") or "")
            if not hmac.compare_digest(given.encode(), cfg.token.encode()):
                return JSONResponse({"error": "нужен токен доступа"}, status_code=401)
            set_cookie = request.query_params.get("token") is not None
        response = await call_next(request)
        if set_cookie:
            response.set_cookie(TOKEN_COOKIE, cfg.token, httponly=True, samesite="strict", max_age=3600 * 24 * 365)
        return response

    app.mount("/static", StaticFiles(directory=WEB), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/manifest.webmanifest")
    def manifest() -> FileResponse:
        return FileResponse(WEB / "manifest.webmanifest", media_type="application/manifest+json")

    def providers_info() -> list[dict]:
        models = {"claude": brain.claude_setup()[0], "gemini": cfg.get("gemini_model"), "grok": cfg.get("grok_model"),
                  "ollama": brain.ollama_model()}
        out = [{"id": p, "name": name, "key": brain.available(p), "saved_key": bool(cfg.provider_key(p)),
                "model": models[p], "key_page": KEY_PAGES[p]} for p, name in NAMES.items()]
        for p in out:
            if p["id"] == "ollama":
                p["url"] = brain.ollama_url()
                p["local"] = True
        return out

    @app.get("/api/status")
    def status() -> dict:
        return {
            "name": cfg.get("assistant_name", "Альтрон"),
            "version": __version__,
            "model": brain.claude_setup()[0],
            "speed": brain.speed(),
            "credentials": any(brain.available(p) for p in NAMES),
            "brain": brain.choice(),
            "providers": providers_info(),
            "profile": store.profile(),
            "voice": cfg.get("voice", {}),
            "web_search": bool(cfg.get("web_search", True)),
            "workspace": str(cfg.workspace),
        }

    @app.post("/api/chat")
    def chat(body: ChatIn) -> StreamingResponse:
        channel = "voice" if body.voice else "web"

        def stream() -> Iterator[str]:
            for ev in brain.run(body.chat_id, body.text, channel):
                yield _sse(ev)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.get("/api/chats")
    def chats() -> list[dict]:
        return [c for c in store.list_chats() if not c["id"].startswith("tg-")]

    @app.get("/api/chats/{chat_id}")
    def chat_get(chat_id: str) -> dict:
        c = store.get_chat(chat_id)
        if not c:
            raise HTTPException(404, "нет такого разговора")
        return {"id": c["id"], "title": c["title"], "messages": c["display"], "summary": c["summary"]}

    @app.delete("/api/chats/{chat_id}")
    def chat_delete(chat_id: str) -> dict:
        return {"ok": store.delete_chat(chat_id)}

    @app.get("/api/memory")
    def memory() -> list[dict]:
        return store.list_facts()

    @app.delete("/api/memory/{fact_id}")
    def memory_delete(fact_id: int) -> dict:
        return {"ok": store.delete_fact(fact_id)}

    @app.post("/api/key")
    def set_key(body: KeyIn) -> dict:
        # Ключ из окна сохраняется в config/<мозг>.key; обратно он никогда не отдаётся.
        try:
            save_provider_key(cfg, body.provider, body.key)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        if body.provider == "claude":
            brain.reset_client()
        return {"ok": True, "providers": providers_info()}

    @app.delete("/api/key/{provider}")
    def delete_key(provider: str) -> dict:
        try:
            removed = delete_provider_key(cfg, provider)
        except ValueError as e:
            raise HTTPException(404, str(e)) from None
        if provider == "claude":
            brain.reset_client()
        return {"ok": removed, "providers": providers_info()}

    @app.post("/api/settings")
    def settings(body: SettingsIn) -> dict:
        if body.brain is not None and body.brain not in ("auto", *NAMES):
            raise HTTPException(400, "brain: auto, claude, gemini, grok или ollama")
        if body.speed is not None and body.speed not in SPEEDS:
            raise HTTPException(400, "speed: fast, normal или smart")
        if body.brain is not None:
            store.set_setting("brain", body.brain)
        if body.speed is not None:
            store.set_setting("speed", body.speed)
        return {"ok": True, "brain": brain.choice(), "speed": brain.speed(), "providers": providers_info()}

    # Своя модель в Ollama. Только POST: запрос уходит по адресу, который ввёл хозяин,
    # а изменяющие запросы с чужих сайтов отсекает проверка Origin выше.
    def _ollama_key(body: OllamaIn) -> str:
        return body.key.strip() or cfg.provider_key("ollama")

    @app.post("/api/ollama/models")
    def ollama_list(body: OllamaIn) -> dict:
        try:
            base = ollama_base(body.url or brain.ollama_url())
            models = ollama_models(url=base, key=_ollama_key(body), request=brain._http)
        except ProviderError as e:
            raise HTTPException(400, e.message) from None
        return {"ok": True, "url": base, "models": models}

    @app.post("/api/ollama")
    def ollama_set(body: OllamaIn) -> dict:
        try:
            base = ollama_base(body.url or brain.ollama_url())
        except ProviderError as e:
            raise HTTPException(400, e.message) from None
        if body.key.strip():
            try:
                save_provider_key(cfg, "ollama", body.key)
            except ValueError as e:
                raise HTTPException(400, str(e)) from None
        model = body.model.strip()
        brain.set_ollama(base, model)
        if model and body.use:
            store.set_setting("brain", "ollama")
        elif not model and brain.choice() == "ollama":
            store.set_setting("brain", "auto")
        return {"ok": True, "brain": brain.choice(), "providers": providers_info()}

    @app.get("/api/profile")
    def profile_get() -> dict:
        return store.profile()

    @app.post("/api/profile")
    def profile_set(body: ProfileIn) -> dict:
        return store.update_profile(**body.model_dump(exclude_none=True))

    @app.get("/api/reminders")
    def reminders() -> list[dict]:
        return store.list_reminders()

    @app.delete("/api/reminders/{reminder_id}")
    def reminder_cancel(reminder_id: int) -> dict:
        return {"ok": store.cancel_reminder(reminder_id)}

    @app.get("/api/events")
    def events() -> StreamingResponse:
        q = bus.subscribe()

        def stream() -> Iterator[str]:
            try:
                yield "retry: 3000\n\n"
                while True:
                    try:
                        yield _sse(q.get(timeout=15))
                    except queue.Empty:
                        yield ": ping\n\n"
            finally:
                bus.unsubscribe(q)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    @app.get("/favicon.ico")
    def favicon() -> Response:
        return FileResponse(WEB / "icon.svg", media_type="image/svg+xml")

    return app
