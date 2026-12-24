"""Веб-сервер Джарвиса: окно чата с голосом на http://127.0.0.1:7777 и API для него."""
from __future__ import annotations

import collections
import datetime as dt
import hmac
import json
import queue
import sys
import threading
from pathlib import Path
from typing import Iterator
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, apps, autostart, features_api, hardware, minibrain_api, monitor, providers, websearch
from . import tray as tray_mod
from . import voice as voice_mod
from . import widget as widget_mod
from .brain import SPEEDS, Brain
from .config import Config, delete_provider_key, save_provider_key
from .events import EventBus
from .providers import KEY_PAGES, NAMES, ProviderError, ollama_base, ollama_models
from .storage import Store

WEB = Path(__file__).resolve().parent / "web"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}
TOKEN_COOKIE = "altron_token"


TOOL_GROUPS = [
    ("Память", ("remember", "recall", "forget", "propose_memories", "search_conversations", "update_profile")),
    ("Напоминания и дела", ("add_reminder", "list_reminders", "cancel_reminder", "task")),
    ("Документы", ("documents", "read_document", "create_document", "edit_document")),
    ("Зрение", ("look_at_screen", "analyze_image")),
    ("Файлы в рабочей папке", ("list_files", "read_file", "write_file", "open_file")),
    ("Компьютер и сайты", ("system_info", "open_url", "list_apps", "open_app", "get_weather", "calculate")),
    ("Интернет", ("internet_search",)),
    ("Окна Windows", ("list_windows", "active_window", "window_action", "open_windows_settings",
                      "window_controls", "click_control")),
]


class StopIn(BaseModel):
    chat_id: str = Field(min_length=1, max_length=64)


class ChatIn(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)
    chat_id: str | None = Field(default=None, max_length=64)
    voice: bool = False
    # документы, которые хозяин сам отдал этому сообщению (кнопка «Спросить» в «Документах»)
    allow_docs: list[str] | None = Field(default=None, max_length=20)


class AppSettingsIn(BaseModel):
    close_to_tray: bool | None = None
    hotkey: str | None = Field(default=None, max_length=40)
    autostart: bool | None = None
    widget: bool | None = None
    widget_size: str | None = Field(default=None, max_length=10)


class CoreIn(BaseModel):
    """Чем сейчас занят Джарвис: окно сообщает это виджету. None — не менялось."""
    state: str | None = Field(default=None, max_length=20)
    label: str | None = Field(default=None, max_length=200)
    mic: bool | None = None
    kick: float | None = Field(default=None, ge=0, le=1)  # всплеск ядра: слово, громкость голоса


class ClaimIn(BaseModel):
    id: str = Field(min_length=1, max_length=40)


class MicIn(BaseModel):
    on: bool


class FactIn(BaseModel):
    text: str | None = Field(default=None, max_length=2000)
    important: bool | None = None
    category: str | None = Field(default=None, max_length=20)
    topic: str | None = Field(default=None, max_length=120)
    source: str | None = Field(default=None, max_length=120)
    priority: int | None = Field(default=None, ge=0, le=2)
    expires: str | None = Field(default=None, max_length=10)
    stale: bool | None = None


class ConfirmIn(BaseModel):
    id: str = Field(min_length=1, max_length=40)
    ok: bool
    extra: dict | None = None    # что ещё выбрал хозяин: область снимка, «разрешать всегда» и т. п.


class SpeakIn(BaseModel):
    text: str = Field(min_length=1, max_length=3000)


class ModelIn(BaseModel):
    model: str = Field(min_length=1, max_length=40)


class PiperVoiceIn(BaseModel):
    voice: str = Field(min_length=1, max_length=80)


class SherpaModelIn(BaseModel):
    model: str = Field(min_length=1, max_length=120)


class KeyIn(BaseModel):
    key: str = Field(min_length=1, max_length=500)
    provider: str = "claude"


class SettingsIn(BaseModel):
    brain: str | None = None
    speed: str | None = None  # скорость Claude: auto | fast | normal | smart


class OllamaIn(BaseModel):
    url: str = Field(default="", max_length=300)
    model: str = Field(default="", max_length=200)  # пусто — отключить Ollama
    key: str = Field(default="", max_length=500)    # нужен, только если сервер Ollama просит ключ
    use: bool = True                                 # сразу сделать Ollama главным мозгом


Num = int | float | str | None


class OllamaParamsIn(BaseModel):
    """Параметры своей модели из окна. None — не менять; пустой top_p — значение модели."""
    mode: str | None = Field(default=None, max_length=10)
    smart_model: str | None = Field(default=None, max_length=200)
    num_ctx: Num = None
    num_predict: Num = None
    num_predict_smart: Num = None
    temperature: Num = None
    top_p: Num = None
    keep_alive: Num = None


class PullIn(BaseModel):
    model: str = Field(min_length=1, max_length=200)
    url: str = Field(default="", max_length=300)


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
    app = FastAPI(title="Jarvis", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    # Whisper подсказывается названиями уже найденных программ (новый поиск ради этого не запускается).
    voice = voice_mod.Voice(cfg, store, app_names=lambda: [a.name for a in apps.cached_apps()])
    app.state.voice = voice

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = request.headers.get("host", "")
        # Чужие сайты не должны говорить с Джарвисом: проверяем Host (защита от DNS-rebinding)…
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
        # Чужая страница не должна вложить Джарвиса в себя и подставить щелчок по «Разрешить».
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        if set_cookie:
            response.set_cookie(TOKEN_COOKIE, cfg.token, httponly=True, samesite="strict", max_age=3600 * 24 * 365)
        return response

    app.mount("/static", StaticFiles(directory=WEB), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/lab")
    def plasma_lab() -> FileResponse:
        """Plasma Core Lab: отдельная страница для настройки и проверки ядра."""
        return FileResponse(WEB / "plasma-lab.html", headers={"Cache-Control": "no-store"})

    @app.get("/widget")
    def widget_page() -> FileResponse:
        """Виджет: одно ядро на прозрачном фоне, для окна altron/widget.py."""
        return FileResponse(WEB / "widget.html", headers={"Cache-Control": "no-store"})

    @app.get("/manifest.webmanifest")
    def manifest() -> FileResponse:
        return FileResponse(WEB / "manifest.webmanifest", media_type="application/manifest+json")

    def providers_info() -> list[dict]:
        models = {"claude": brain.claude_setup()[0], "gemini": cfg.get("gemini_model"), "grok": cfg.get("grok_model"),
                  "ollama": brain.ollama_model()}
        out = [{"id": p, "name": name, "key": brain.available(p), "saved_key": bool(cfg.provider_key(p)),
                "model": models[p], "key_page": KEY_PAGES[p]} for p, name in NAMES.items()]
        resting = brain.resting()
        for p in out:
            p["resting"] = resting.get(p["id"], {}).get("reason", "")  # недавно не ответил — пока спрашивается последним
            if p["id"] == "ollama":
                s = brain.ollama_settings()
                p["url"] = s.url
                p["local"] = True
                p["mode"] = s.mode
                p["smart_model"] = s.smart_model
                p["settings"] = s.public()
                p["recommended"] = providers.OLLAMA_RECOMMENDED
                p["smart_recommended"] = providers.OLLAMA_SMART_RECOMMENDED
                p["first"] = brain.candidates()[0][:1] == ["ollama"]  # отвечает именно она
        return out

    def app_info() -> dict:
        desk = getattr(app.state, "desktop", None) or {}
        return {"window": bool(getattr(app.state, "on_show", None)), "can_quit": bool(getattr(app.state, "on_quit", None)),
                "tray": bool(desk.get("tray")), "widget": widget_info()["on"]}

    # Виджет: последнее состояние ядра хранится здесь, чтобы только что открытый виджет сразу показал правду.
    core = {"state": "idle", "label": "", "mic": False}

    def widget_info() -> dict:
        w = getattr(app.state, "widget", None)
        return {"available": w is not None, "on": bool(w and w.enabled),
                "size": w.size if w else widget_mod.DEFAULT_SIZE}

    @app.get("/api/widget")
    def widget_state() -> dict:
        return {**widget_info(), "core": core}

    @app.post("/api/app/core")
    def app_core(body: CoreIn) -> dict:
        """Окно сообщает, что изменилось: состояние, подпись, микрофон или всплеск. Это повторяет виджет."""
        change = body.model_dump(exclude_none=True)
        if body.state is not None and body.state not in widget_mod.STATES:
            raise HTTPException(400, "state: " + ", ".join(widget_mod.STATES))
        core.update({k: v for k, v in change.items() if k in core})
        on = widget_info()["on"]
        if on and change:
            bus.publish({"type": "core", **change})
        return {"on": on}

    claims: collections.deque[str] = collections.deque(maxlen=50)
    claims_lock = threading.Lock()

    @app.post("/api/app/claim")
    def app_claim(body: ClaimIn) -> dict:
        """Нажатие на виджет видят все открытые страницы Джарвиса, а выполнить его должна одна — первая."""
        with claims_lock:
            if body.id in claims:
                return {"ok": False}
            claims.append(body.id)
            return {"ok": True}

    @app.get("/api/status")
    def status() -> dict:
        return {
            "name": cfg.get("assistant_name", "Джарвис"),
            "version": __version__,
            "model": brain.claude_setup()[0],
            "speed": brain.speed(),
            "credentials": any(brain.available(p) for p in NAMES),
            "brain": brain.choice(),
            "providers": providers_info(),
            "active": brain.active_brain(),   # кто ответит на следующее сообщение
            "minibrain": {"mode": brain.minibrain.mode(), "version": brain.minibrain.registry.active()},
            "profile": store.profile(),
            "voice": cfg.get("voice", {}),
            "web_search": bool(cfg.get("web_search", True)),
            "workspace": str(cfg.workspace),
            "ollama": brain.ollama_state,
            "app": app_info(),
            "voice_engines": voice.settings().public(),
            "voice_local": voice_mod.local_stt(cfg.data_dir),   # можно ли слушать без распознавания браузера
        }

    @app.post("/api/chat")
    def chat(body: ChatIn) -> StreamingResponse:
        channel = "voice" if body.voice else "web"
        # Сказанное голосом: «клод код» → «Claude Code» по словарю из ⚙️ «Голос».
        text = voice_mod.apply_fixes(body.text, voice.settings().fixes) if body.voice else body.text

        def stream() -> Iterator[str]:
            extra = {"allow_docs": body.allow_docs} if body.allow_docs else {}
            for ev in brain.run(body.chat_id, text, channel, **extra):
                yield _sse(ev)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.post("/api/chat/stop")
    def chat_stop(body: StopIn) -> dict:
        """Кнопка «Стоп»: прервать ответ в разговоре (ответ, который уже пришёл, остаётся в истории)."""
        return {"ok": brain.stop(body.chat_id)}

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
    def memory(q: str = "", category: str = "") -> list[dict]:
        """Факты из долгой памяти (важные сверху); q — поиск по словам и по смыслу; category — раздел."""
        q = q.strip()[:200]
        if q:
            return brain.memory.search(q, limit=100, include_stale=True, category=category)
        facts = store.list_facts(limit=2000)
        return [f for f in facts if f["category"] == category] if category else facts

    @app.post("/api/memory")
    def memory_add(body: FactIn) -> dict:
        """Добавить факт из окна (или принятый из предложений Джарвиса). Секреты не сохраняются."""
        from .memory import MemoryRefused  # noqa: PLC0415

        try:
            r = brain.memory.add(body.text or "", category=body.category or "", topic=body.topic or "",
                                 source=body.source or f"добавлено вручную, {dt.date.today():%d.%m.%Y}",
                                 priority=body.priority if body.priority is not None else 1,
                                 expires=body.expires or "", important=bool(body.important))
        except (MemoryRefused, ValueError) as e:
            raise HTTPException(400, str(e)) from None
        return {"id": r["id"], "new": r["new"], "similar": r["similar"], "conflicts": r["conflicts"], "fact": r["fact"]}

    @app.patch("/api/memory/{fact_id}")
    def memory_edit(fact_id: int, body: FactIn) -> dict:
        from .memory import CATEGORIES, clean_topic, find_secret  # noqa: PLC0415

        if body.text is not None:
            secret = find_secret(body.text)
            if secret:
                raise HTTPException(400, f"не сохраняю: похоже на {secret}")
        if body.category is not None and body.category not in CATEGORIES:
            raise HTTPException(400, "неизвестная категория")
        if body.expires:
            try:
                dt.date.fromisoformat(body.expires)
            except ValueError:
                raise HTTPException(400, "срок хранения — ГГГГ-ММ-ДД") from None
        try:
            fact = store.update_fact(fact_id, text=body.text, important=body.important, category=body.category,
                                     topic=clean_topic(body.topic) if body.topic is not None else None,
                                     priority=body.priority, expires=body.expires,
                                     stale=int(body.stale) if body.stale is not None else None)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        if fact is None:
            raise HTTPException(404, "нет такого факта")
        return fact

    @app.delete("/api/memory/{fact_id}")
    def memory_delete(fact_id: int) -> dict:
        return {"ok": store.delete_fact(fact_id)}

    @app.post("/api/memory/backup")
    def memory_backup() -> dict:
        """Копия всей базы (память, разговоры, напоминания, настройки) в data/backups."""
        path = store.backup()
        return {"ok": True, "path": str(path)}

    @app.get("/api/search")
    def search(q: str) -> dict:
        """Поиск сразу по памяти и по разговорам."""
        q = q.strip()[:200]
        if not q:
            return {"facts": [], "chats": []}
        chats_found = [c for c in store.search_chats(q) if not c["id"].startswith("tg-")]
        return {"facts": brain.memory.search(q, limit=30, include_stale=True), "chats": chats_found}

    @app.post("/api/key")
    def set_key(body: KeyIn) -> dict:
        # Ключ из окна сохраняется в config/<мозг>.key; обратно он никогда не отдаётся.
        try:
            save_provider_key(cfg, body.provider, body.key)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        if body.provider == "claude":
            brain.reset_client()
        brain.wake(body.provider)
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

    @app.get("/api/websearch")
    def websearch_info() -> dict:
        """Поиск в интернете для Gemini, Grok и Ollama: подключён ли и каким сервисом (ключи не отдаются)."""
        return {"service": websearch.configured(cfg),
                "services": [{"id": n, "name": websearch.NAMES[n], "key": bool(cfg.provider_key(n)),
                              "page": websearch.KEY_PAGES[n]} for n in websearch.SERVICES]}

    @app.post("/api/settings")
    def settings(body: SettingsIn) -> dict:
        if body.brain is not None and body.brain not in ("auto", *NAMES):
            raise HTTPException(400, "brain: auto, claude, gemini, grok или ollama")
        if body.speed is not None and body.speed not in SPEEDS:
            raise HTTPException(400, "speed: auto, fast, normal или smart")
        if body.brain is not None:
            store.set_setting("brain", body.brain)
            brain.wake(None if body.brain == "auto" else body.brain)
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
        brain.wake("ollama")
        if model and body.use:
            store.set_setting("brain", "ollama")
        elif not model and brain.choice() == "ollama":
            store.set_setting("brain", "auto")
        return {"ok": True, "brain": brain.choice(), "providers": providers_info()}

    @app.post("/api/ollama/settings")
    def ollama_params(body: OllamaParamsIn) -> dict:
        try:
            s = brain.set_ollama_params(**body.model_dump(exclude_none=True))
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return {"ok": True, "settings": s.public(), "providers": providers_info()}

    @app.post("/api/ollama/state")
    def ollama_state(body: OllamaIn) -> dict:
        """Всё о своей модели для окна настроек: версия Ollama, скачанные и загруженные модели,
        видеокарта и память, поместятся ли основная, SMART и рекомендуемые модели."""
        s = brain.ollama_settings()
        try:
            base = ollama_base(body.url or s.url)
        except ProviderError as e:
            raise HTTPException(400, e.message) from None
        key = _ollama_key(body)
        out: dict = {"url": base, "settings": s.public(), "state": brain.ollama_state, "hardware": hardware.summary(),
                     "local": providers.is_local_url(base)}
        try:
            out["version"] = providers.ollama_version(url=base, key=key, request=brain._http)
            out["models"] = providers.ollama_list(url=base, key=key, request=brain._http)
            out["loaded"] = providers.ollama_ps(url=base, key=key, request=brain._http)
        except ProviderError as e:
            return {**out, "ok": False, "error": e.message}
        out["version_ok"] = providers.version_tuple(out["version"]) >= providers.OLLAMA_RECOMMENDED_NEEDS
        names = [m["name"] for m in out["models"]]
        sizes = {m["name"]: m["size"] for m in out["models"]}
        gpus, mem = hardware.gpus(), hardware.memory()

        def fit(model: str) -> dict:
            size = next((v for n, v in sizes.items() if providers.same_model(n, model)), None)
            size = size or providers.RECOMMENDED_SIZES.get(model)
            mine = next((m for m in out["loaded"] if providers.same_model(m["name"], model)), None)
            if mine and mine["size"]:  # уже в памяти — как Ollama её разместила на самом деле
                if mine["gpu_percent"] >= 98:
                    return {"verdict": "gpu", "message": "уже загружена целиком в видеокарту"}
                return {"verdict": "partial", "message": f"уже загружена, в видеокарте {mine['gpu_percent']}% — "
                                                         "часть работает на процессоре, ответы медленнее"}
            if not out["local"]:
                return {"verdict": "unknown", "message": "Ollama на другом компьютере — его память отсюда не видно"}
            reclaim = sum(m["size_vram"] for m in out["loaded"])  # другие модели Ollama уступит место
            f = hardware.check_fit(size, s.num_ctx, gpu_list=gpus, mem=mem, reclaimable_vram=reclaim)
            return {"verdict": f.verdict, "message": f.message}

        out["recommended"] = [{"model": m, "role": role, "installed": providers.has_model(names, m), "fit": fit(m),
                               "size": providers.RECOMMENDED_SIZES.get(m)}
                              for m, role in ((providers.OLLAMA_RECOMMENDED, "main"),
                                              (providers.OLLAMA_SMART_RECOMMENDED, "smart"))]
        out["fits"] = {m: fit(m) for m in {s.model, s.smart_model} if m}
        return {**out, "ok": True}

    def _loaded_models() -> list[dict]:
        s = brain.ollama_settings()
        if not s.model and not s.smart_model:
            return []
        return providers.ollama_ps(url=s.url, key=brain._ollama_key(), request=brain._http)

    @app.get("/api/monitor")
    def monitor_state() -> dict:
        """Мониторинг ПК: процессор, память, видеокарта, своя модель, скорость ответов, время инструментов.
        Снимок кэшируется на 2 секунды — открытое окно мониторинга почти не нагружает компьютер."""
        snap = monitor.snapshot(ollama=_loaded_models)
        s = brain.ollama_settings()
        warns = monitor.warnings(snap)
        if s.model and providers.is_local_url(s.url) and not snap.get("ollama"):
            fit = brain.ollama_fit(s, s.model)
            if fit.verdict in ("partial", "no"):
                warns.append(f"{s.model}: {fit.message}. Можно выбрать модель полегче в «Мониторинг ПК» → советы.")
        return {**snap, "metrics": monitor.METRICS.summary(), "warnings": warns,
                "model": s.model, "smart_model": s.smart_model, "mode": s.mode, "num_ctx": s.num_ctx,
                "ollama_state": brain.ollama_state}

    @app.get("/api/monitor/advice")
    def monitor_advice() -> dict:
        """Советы по настройкам своей модели для этого компьютера. Ничего не меняет:
        применить их можно только кнопкой (через /api/ollama/settings)."""
        s = brain.ollama_settings()
        rec = monitor.recommend(hardware.gpus(), hardware.memory())
        current = {"model": s.model, "smart_model": s.smart_model, "num_ctx": s.num_ctx, "keep_alive": s.keep_alive,
                   "num_predict": s.num_predict, "temperature": s.temperature}
        diff = {k: v for k, v in rec.items() if k in current and v != current[k] and v != ""}
        return {"recommended": rec, "current": current, "differs": diff, "hardware": hardware.summary()}

    pull_lock = threading.Lock()

    @app.post("/api/ollama/pull")
    def ollama_pull(body: PullIn) -> StreamingResponse:
        """Скачать модель — только по нажатию кнопки хозяином. Ход загрузки идёт потоком событий."""
        try:
            base = ollama_base(body.url or brain.ollama_url())
        except ProviderError as e:
            raise HTTPException(400, e.message) from None
        if not pull_lock.acquire(blocking=False):
            raise HTTPException(409, "Уже скачиваю другую модель — дождись конца.")

        def stream() -> Iterator[str]:
            try:
                last = None
                for chunk in providers.ollama_pull(url=base, model=body.model, key=cfg.provider_key("ollama"),
                                                   stream=brain._stream):
                    ev = {"type": "progress", "status": str(chunk.get("status") or ""),
                          "total": int(chunk.get("total") or 0), "completed": int(chunk.get("completed") or 0)}
                    if ev != last:
                        last = ev
                        yield _sse(ev)
                brain.set_ollama(brain.ollama_url(), brain.ollama_model())  # сбросить запомненное о моделях
                yield _sse({"type": "done", "model": body.model})
            except ProviderError as e:
                yield _sse({"type": "error", "message": e.message})
            finally:
                pull_lock.release()

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.post("/api/ollama/load")
    def ollama_load() -> dict:
        if not brain.ollama_model():
            raise HTTPException(400, "Сначала подключи модель Ollama.")
        threading.Thread(target=brain.ollama_prepare, kwargs={"force": True}, name="altron-ollama-load",
                         daemon=True).start()
        return {"ok": True}

    @app.post("/api/ollama/unload")
    def ollama_unload() -> dict:
        brain.ollama_release(force=True)
        return {"ok": True}

    # ---------- своё окно ----------
    @app.post("/api/app/show")
    def app_show() -> dict:
        """Второй запуск Jarvis.exe просит показать уже открытое окно, а не открывать второе."""
        show = getattr(app.state, "on_show", None)
        if not show:
            return {"ok": False}
        show()
        return {"ok": True}

    @app.post("/api/app/quit")
    def app_quit() -> dict:
        quit_ = getattr(app.state, "on_quit", None)
        if not quit_:
            raise HTTPException(409, "Этот Джарвис выключается из окна, где он запущен.")
        threading.Timer(0.3, quit_).start()  # сначала ответ, потом выключение
        return {"ok": True}

    def _app_settings(hotkey_error: str = "") -> dict:
        desk = getattr(app.state, "desktop", None) or {}
        return {"tray": bool(desk.get("tray")), "hotkey_supported": bool(desk.get("hotkey")),
                "close_to_tray": store.get_setting("close_to_tray", "1") == "1",
                "hotkey": store.get_setting("hotkey", tray_mod.DEFAULT_HOTKEY), "hotkey_error": hotkey_error,
                "autostart": autostart.status(), "widget": widget_info()}

    @app.get("/api/app/settings")
    def app_settings_get() -> dict:
        """Окно и трей: прятать ли окно в трей крестиком, глобальная клавиша, автозапуск."""
        return _app_settings()

    @app.post("/api/app/settings")
    def app_settings_set(body: AppSettingsIn) -> dict:
        error = ""
        if body.hotkey is not None:
            combo = body.hotkey.strip()
            if combo:
                try:
                    combo = tray_mod.normalize_hotkey(combo)
                except ValueError as e:
                    raise HTTPException(400, str(e)) from None
            store.set_setting("hotkey", combo)
            apply = getattr(app.state, "on_hotkey", None)
            if apply:
                ok, why = apply(combo)
                error = "" if ok else why
        if body.close_to_tray is not None:
            store.set_setting("close_to_tray", "1" if body.close_to_tray else "0")
        if body.autostart is not None:
            if not autostart.supported():
                raise HTTPException(400, "Автозапуск из окна настраивается только в Windows. "
                                         "На macOS и Linux: ./install.sh --autostart")
            try:
                autostart.enable(cfg.home) if body.autostart else autostart.disable()
            except OSError as e:
                raise HTTPException(500, f"Не удалось изменить автозапуск: {e}") from None
        if body.widget is not None or body.widget_size is not None:
            w = getattr(app.state, "widget", None)
            if w is None:
                raise HTTPException(400, "Виджет есть только в своём окне Джарвиса в Windows.")
            try:
                if body.widget_size is not None:
                    w.set_size(body.widget_size)
            except ValueError as e:
                raise HTTPException(400, str(e)) from None
            if body.widget is not None and w.set_enabled(body.widget) != body.widget:
                raise HTTPException(500, "Виджет не открылся — подробности в журнале altron.log.")
            bus.publish({"type": "widget", **widget_info()})
        return _app_settings(error)

    @app.post("/api/app/mic")
    def app_mic(body: MicIn) -> dict:
        """Окно сообщает, что микрофон включён или выключен: значок в трее это показывает."""
        on_mic = getattr(app.state, "on_mic", None)
        if on_mic:
            on_mic(body.on)
        return {"ok": True}

    @app.post("/api/confirm")
    def confirm_answer(body: ConfirmIn) -> dict:
        """Ответ хозяина на «Разрешить?» (закрыть окно, нажать кнопку в программе)."""
        extra = body.extra or {}
        if len(json.dumps(extra)) > 2000:
            raise HTTPException(400, "слишком большой ответ")
        if not brain.confirmations.answer(body.id, body.ok, extra):
            raise HTTPException(404, "Этот вопрос уже не актуален.")
        return {"ok": True}

    @app.get("/api/confirm")
    def confirm_pending() -> list[dict]:
        return brain.confirmations.pending()

    @app.get("/api/window-control")
    def window_control_get() -> dict:
        return {"enabled": store.get_setting("window_control", "1") == "1",
                "allowed_by_config": bool(cfg.get("allow_window_control", True)),
                "supported": sys.platform == "win32"}

    @app.post("/api/window-control")
    def window_control_set(body: dict) -> dict:
        store.set_setting("window_control", "1" if body.get("enabled") else "0")
        return window_control_get()

    @app.get("/api/about")
    def about() -> dict:
        """Раздел «О Джарвисе»: версия и где лежат настройки, память и рабочая папка."""
        import platform  # noqa: PLC0415
        return {"name": cfg.get("assistant_name", "Джарвис"), "version": __version__,
                "python": platform.python_version(), "os": f"{platform.system()} {platform.release()}",
                "frozen": bool(getattr(sys, "frozen", False)), "home": str(cfg.home),
                "config_dir": str(cfg.config_dir), "data_dir": str(cfg.data_dir), "database": store.path,
                "schema_version": store.version, "workspace": str(cfg.workspace),
                "window": app_info()["window"], "tray": app_info()["tray"]}

    @app.get("/api/tools")
    def tools_list() -> dict:
        """Раздел «Инструменты»: что Джарвис умеет делать сам, что сейчас выключено и почему,
        и сколько времени заняли последние запуски. Только для показа: запускать отсюда ничего нельзя."""
        from .tools import TOOLS
        win = window_control_get()
        win_off = ("только в Windows" if not win["supported"] else
                   "выключено в config.yaml (allow_window_control)" if not win["allowed_by_config"] else
                   "выключено в разделе «Инструменты»" if not win["enabled"] else "")
        search_off = "" if websearch.configured(cfg) else "нужен ключ Brave Search или Tavily (у Claude поиск свой)"
        out = []
        for t in TOOLS:
            group = next((g for g, names in TOOL_GROUPS if t.name in names), "Другое")
            off = win_off if group == "Окна Windows" else search_off if t.name == "internet_search" else ""
            out.append({"name": t.name, "label": t.label or t.name, "description": t.description, "group": group,
                        "enabled": not off, "off_reason": off,
                        # закрыть окно (window_action close) и нажать кнопку — только после «Разрешить»
                        "confirm": t.name in ("click_control", "window_action", "look_at_screen")})
        summary = monitor.METRICS.summary()
        return {"tools": out, "groups": [g for g, _ in TOOL_GROUPS], "window_control": win,
                "stats": summary["tools"], "recent": summary["recent_tools"]}

    # ---------- голос на этом компьютере ----------
    @app.get("/api/voice")
    def voice_info() -> dict:
        """Настройки голоса, установленные движки и модели, совет, где запускать Whisper."""
        s = voice.settings()
        loaded = 0
        try:
            loaded = sum(m["size_vram"] for m in _loaded_models())
        except ProviderError:
            pass
        return {"settings": s.public(), "available": voice_mod.availability(cfg.data_dir),
                "whisper_advice": voice_mod.resource_advice(s, hardware.gpus(), loaded),
                "privacy": "Локальные движки (Whisper, sherpa-onnx, Piper) работают на этом компьютере: звук никуда "
                           "не отправляется. Распознавание браузера в Chrome и Edge отправляет звук в облако."}

    @app.post("/api/voice/settings")
    def voice_settings(body: dict) -> dict:
        try:
            s = voice_mod.save_settings(store, body, cfg)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        voice.release()  # другая модель — загрузится при следующей фразе
        return {"settings": s.public()}

    @app.post("/api/voice/transcribe")
    async def voice_transcribe(request: Request) -> dict:
        """Фраза с микрофона (WAV) → текст локальным движком. Звук не сохраняется и никуда не уходит."""
        data = await request.body()
        if not data or len(data) > 8 * 2**20:
            raise HTTPException(400, "Нужна запись WAV до 8 МБ.")
        try:
            heard = await run_in_threadpool(voice.recognize, data)
        except ValueError as e:
            raise HTTPException(400, f"Не разобрал запись: {e}") from None
        except voice_mod.VoiceError as e:
            raise HTTPException(409, str(e)) from None
        return heard

    @app.post("/api/voice/prepare")
    def voice_prepare() -> dict:
        """Микрофон включили — загрузить модель распознавания, пока человек ещё не заговорил."""
        try:
            return {"ok": voice.prepare()}
        except voice_mod.VoiceError as e:
            raise HTTPException(409, str(e)) from None

    @app.post("/api/voice/speak")
    def voice_speak(body: SpeakIn) -> Response:
        try:
            wav = voice.speak(body.text)
        except voice_mod.VoiceError as e:
            raise HTTPException(409, str(e)) from None
        return Response(wav, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    @app.post("/api/voice/whisper/download")
    def voice_whisper_download(body: ModelIn) -> dict:
        """Скачать модель Whisper — только по нажатию кнопки (модели весят от 75 МБ до 3 ГБ)."""
        try:
            voice.download_whisper(body.model)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except voice_mod.VoiceError as e:
            raise HTTPException(409, str(e)) from None
        return {"ok": True, "available": voice_mod.availability(cfg.data_dir)}

    @app.post("/api/voice/sherpa/setup")
    def voice_sherpa_setup(body: SherpaModelIn) -> dict:
        """Кнопка «Включить голос»: скачать русскую модель из списка (если её нет), проверить и включить."""
        try:
            voice.setup_sherpa(body.model)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except voice_mod.VoiceError as e:
            raise HTTPException(409, str(e)) from None
        return {"ok": True, "settings": voice.settings().public(), "local": voice_mod.local_stt(cfg.data_dir)}

    @app.get("/api/voice/sherpa/progress")
    def voice_sherpa_progress() -> dict:
        return voice.progress

    @app.post("/api/voice/piper/download")
    def voice_piper_download(body: PiperVoiceIn) -> dict:
        """Скачать русский голос Piper из списка — только по нажатию кнопки (≈63 МБ)."""
        try:
            voice.download_piper(body.voice)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except voice_mod.VoiceError as e:
            raise HTTPException(409, str(e)) from None
        return {"ok": True, "available": voice_mod.availability(cfg.data_dir)}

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
    def events(widget: bool = False) -> StreamingResponse:
        q = bus.subscribe(watcher=widget)

        def stream() -> Iterator[str]:
            try:
                yield "retry: 3000\n\n"
                while not bus.closed:
                    try:
                        ev = q.get(timeout=15)
                    except queue.Empty:
                        yield ": ping\n\n"
                        continue
                    if ev is None:  # Джарвис выключается
                        return
                    yield _sse(ev)
            finally:
                bus.unsubscribe(q)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    features_api.register(app, cfg, store, brain, bus, loaded_models=_loaded_models)
    minibrain_api.register(app, cfg, store, brain, bus)

    @app.get("/favicon.ico")
    def favicon() -> Response:
        return FileResponse(WEB / "icon.svg", media_type="image/svg+xml")

    return app
