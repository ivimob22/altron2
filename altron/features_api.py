"""API разделов Джарвиса 2.3: главная панель, задачи, документы, умная память и зрение.

Подключается из server.create_app (register): та же защита (только этот компьютер, проверка Origin,
токен), те же база и мозг. Модель здесь ничего не запускает сама: каждый запрос — нажатие хозяина.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from . import apps, dashboard, documents, memory, semantic, vision
from .events import EventBus
from .storage import Store
from .tools import DOCS_EXTERNAL, weather_data


class TaskIn(BaseModel):
    text: str | None = Field(default=None, max_length=500)
    due: str | None = Field(default=None, max_length=10)
    priority: int | None = Field(default=None, ge=0, le=2)
    done: bool | None = None


class DocCreateIn(BaseModel):
    path: str = Field(min_length=1, max_length=300)
    content: str = Field(default="", max_length=2_000_000)
    format: str = Field(default="", max_length=8)
    title: str = Field(default="", max_length=300)
    overwrite: bool = False


class DocPathIn(BaseModel):
    path: str = Field(default="", max_length=600)


class DocSettingsIn(BaseModel):
    external: str


class MergeIn(BaseModel):
    ids: list[int] = Field(min_length=2, max_length=50)
    text: str | None = Field(default=None, max_length=2000)


class ImportIn(BaseModel):
    data: dict
    mode: str = "merge"


class RestoreIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    mode: str = "merge"


class MemorySettingsIn(BaseModel):
    auto: bool | None = None
    embed_model: str | None = Field(default=None, max_length=200)


class AnalyzeIn(BaseModel):
    shot_id: str = Field(min_length=1, max_length=40)
    question: str = Field(default="", max_length=2000)
    mode: str = "general"
    crop: list[int] | None = None
    brain: str = ""


class SaveShotIn(BaseModel):
    shot_id: str = Field(min_length=1, max_length=40)
    name: str = Field(default="", max_length=120)


def _date(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    try:
        return dt.date.fromisoformat(value[:10]).isoformat()
    except ValueError:
        raise HTTPException(400, "дата — ГГГГ-ММ-ДД") from None


def register(app: FastAPI, cfg: Any, store: Store, brain: Any, bus: EventBus, loaded_models: Any = None) -> None:
    lib = documents.library(cfg, store)
    mem = brain.memory
    board = dashboard.Dashboard(cfg, store, brain,
                                weather=lambda city: weather_data(_http_get, city), loaded_models=loaded_models)

    def _http_get(url: str) -> Any:
        from .tools import http_get_json  # noqa: PLC0415

        return http_get_json(url)

    def changed(what: str) -> None:
        bus.publish({"type": "dashboard", "what": what})

    # ---------- главная ----------
    @app.get("/api/dashboard")
    def dash() -> dict:
        return {"layout": dashboard.load_layout(store), "header": board.header(),
                "widgets": {k: {"title": v[0], "size": v[1]} for k, v in dashboard.WIDGETS.items()}}

    @app.post("/api/dashboard/layout")
    def dash_layout(body: dict) -> dict:
        try:
            return {"layout": dashboard.save_layout(store, body)}
        except ValueError as e:
            raise HTTPException(400, str(e)) from None

    @app.post("/api/dashboard/reset")
    def dash_reset() -> dict:
        return {"layout": dashboard.save_layout(store, dashboard.default_layout())}

    @app.get("/api/dashboard/data")
    def dash_data(ids: str = "") -> dict:
        want = [i for i in ids.split(",") if i] or None
        return {"header": board.header(), "data": board.data(want)}

    # ---------- задачи ----------
    @app.get("/api/tasks")
    def tasks(done: bool = False) -> list[dict]:
        return store.list_tasks(include_done=done)

    @app.post("/api/tasks")
    def task_add(body: TaskIn) -> dict:
        text = (body.text or "").strip()
        if not text:
            raise HTTPException(400, "пустая задача")
        tid = store.add_task(text, due=_date(body.due or ""), priority=body.priority if body.priority is not None else 1,
                             source="web")
        changed("tasks")
        return {"id": tid}

    @app.patch("/api/tasks/{task_id}")
    def task_edit(task_id: int, body: TaskIn) -> dict:
        ok = True
        if body.text is not None or body.due is not None or body.priority is not None:
            if body.text is not None and not body.text.strip():
                raise HTTPException(400, "пустая задача")
            ok = store.update_task(task_id, text=body.text.strip() if body.text is not None else None,
                                   due=_date(body.due) if body.due is not None else None, priority=body.priority)
        if ok and body.done is not None:
            ok = store.set_task_done(task_id, body.done)
        if not ok:
            raise HTTPException(404, "нет такой задачи")
        changed("tasks")
        return {"ok": True}

    @app.delete("/api/tasks/{task_id}")
    def task_delete(task_id: int) -> dict:
        ok = store.delete_task(task_id)
        changed("tasks")
        return {"ok": ok}

    # ---------- документы ----------
    def doc_err(fn: Any) -> Any:
        try:
            return fn()
        except documents.DocError as e:
            raise HTTPException(400, str(e)) from None

    @app.get("/api/documents")
    def docs_list(q: str = "", ext: str = "") -> dict:
        doc_err(lib.scan)
        items = lib.list_docs(query=q[:200], ext=ext[:8])
        return {"items": items, "workspace": str(cfg.workspace), "formats": documents.available(),
                "external": store.get_setting(DOCS_EXTERNAL, "ask"), "active": _active_brain()}

    def _active_brain() -> dict:
        from .tools import ToolContext, brain_external  # noqa: PLC0415

        b = brain.active_brain() or ""
        ctx = ToolContext(cfg=cfg, store=store, brain=b, brain_obj=brain)
        from .providers import NAMES  # noqa: PLC0415

        return {"id": b, "name": "JARVIS MiniBrain" if b == "minibrain" else NAMES.get(b, ""), "external": brain_external(ctx)}

    @app.get("/api/documents/preview")
    def docs_preview(path: str) -> dict:
        out = doc_err(lambda: lib.preview(path))
        lib.log(out["doc"]["path"], "open", "", "web")
        return out

    @app.get("/api/documents/search")
    def docs_search(q: str, path: str = "") -> dict:
        q = q.strip()[:300]
        if not q:
            return {"items": []}
        items = doc_err(lambda: lib.search(q, [path] if path else None, limit=20))
        lib.log(path or "все документы", "search", q, "web")
        return {"items": items}

    @app.post("/api/documents/index")
    def docs_index(body: DocPathIn) -> dict:
        if body.path:
            return {"doc": doc_err(lambda: lib.index(lib.find(body.path), force=True))}
        return doc_err(lambda: lib.index_all())

    @app.get("/api/documents/history")
    def docs_history(path: str = "") -> list[dict]:
        return lib.history(limit=200, path=path)

    @app.post("/api/documents/create")
    def docs_create(body: DocCreateIn) -> dict:
        doc = doc_err(lambda: lib.create(body.path, body.content, fmt=body.format, title=body.title,
                                         overwrite=body.overwrite, source="web"))
        changed("documents")
        return {"doc": doc}

    @app.post("/api/documents/export")
    def docs_export(body: DocCreateIn) -> dict:
        """Сохранить ответ Джарвиса в PDF, DOCX, MD или TXT: имя не занято — сохраняется, иначе добавляется номер."""
        def run() -> dict:
            target = lib.target_for(body.path, body.format)
            base, n = target, 1
            while target.exists():
                n += 1
                target = base.with_name(f"{base.stem} ({n}){base.suffix}")
            return lib.create(lib.rel(target), body.content, title=body.title, source="web")
        doc = doc_err(run)
        changed("documents")
        return {"doc": doc}

    @app.delete("/api/documents")
    def docs_delete(path: str) -> dict:
        where = doc_err(lambda: lib.delete(path, source="web"))
        changed("documents")
        return {"ok": True, "trash": where}

    @app.post("/api/documents/open")
    def docs_open(body: DocPathIn) -> dict:
        target = doc_err(lambda: lib.find(body.path))
        if not cfg.get("allow_open_apps", True):
            raise HTTPException(403, "открытие файлов выключено (allow_open_apps)")
        try:
            apps.open_path(target)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(500, f"не удалось открыть: {e}") from None
        lib.log(lib.rel(target), "open", "в программе по умолчанию", "web")
        return {"ok": True}

    @app.get("/api/documents/file")
    def docs_file(path: str) -> FileResponse:
        target = doc_err(lambda: lib.find(path))
        return FileResponse(target, filename=target.name, headers={"Cache-Control": "no-store"})

    @app.post("/api/documents/upload")
    async def docs_upload(request: Request, name: str) -> dict:
        """Положить файл в рабочую папку (кнопка «Добавить документ»). Тело — сам файл."""
        data = await request.body()
        if not data:
            raise HTTPException(400, "пустой файл")
        if len(data) > documents.MAX_FILE_MB * 2**20:
            raise HTTPException(400, f"файл больше {documents.MAX_FILE_MB} МБ")
        clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")[:150]
        if not clean or not any(clean.lower().endswith(e) for e in documents.FORMATS):
            raise HTTPException(400, "можно добавить PDF, DOCX, XLSX, TXT, MD или CSV")

        def save() -> dict:
            target = lib.resolve(clean)
            base, n = target, 1
            while target.exists():
                n += 1
                target = base.with_name(f"{base.stem} ({n}){base.suffix}")
            target.write_bytes(data)
            lib.log(lib.rel(target), "upload", f"{len(data)} байт", "web")
            try:
                return lib.index(target)
            except documents.DocError as e:
                return {"path": lib.rel(target), "status": "error", "error": str(e)}
        doc = await run_in_threadpool(lambda: doc_err(save))
        changed("documents")
        return {"doc": doc}

    @app.post("/api/documents/settings")
    def docs_settings(body: DocSettingsIn) -> dict:
        if body.external not in ("ask", "always", "never"):
            raise HTTPException(400, "external: ask, always или never")
        store.set_setting(DOCS_EXTERNAL, body.external)
        return {"external": body.external}

    # ---------- умная память ----------
    def mem_err(fn: Any) -> Any:
        try:
            return fn()
        except memory.MemoryRefused as e:
            raise HTTPException(400, str(e)) from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None

    @app.get("/api/memory/stats")
    def mem_stats() -> dict:
        return {**mem.stats(), "categories": memory.CATEGORIES}

    @app.get("/api/memory/graph")
    def mem_graph() -> dict:
        return mem.graph()

    @app.get("/api/memory/review")
    def mem_review() -> dict:
        return mem.review()

    @app.get("/api/memory/{fact_id}/related")
    def mem_related(fact_id: int) -> dict:
        fact = store.get_fact(fact_id)
        if not fact:
            raise HTTPException(404, "нет такого факта")
        return {"fact": fact, "related": mem.related(fact_id)}

    @app.post("/api/memory/merge")
    def mem_merge(body: MergeIn) -> dict:
        return {"fact": mem_err(lambda: mem.merge(body.ids, body.text))}

    @app.post("/api/memory/purge-expired")
    def mem_purge() -> dict:
        return {"removed": store.purge_expired_facts()}

    @app.get("/api/memory/export")
    def mem_export() -> Response:
        data = memory.to_json(mem.export())
        name = f"jarvis-memory-{dt.date.today():%Y%m%d}.json"
        return Response(data, media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})

    @app.post("/api/memory/import")
    def mem_import(body: ImportIn) -> dict:
        return mem_err(lambda: mem.import_data(body.data, body.mode))

    @app.get("/api/memory/backups")
    def mem_backups() -> list[dict]:
        return mem.backups()

    @app.post("/api/memory/restore")
    def mem_restore(body: RestoreIn) -> dict:
        return mem_err(lambda: mem.import_data(mem.read_backup(body.name), body.mode))

    @app.get("/api/memory/settings")
    def mem_settings() -> dict:
        return {"auto": mem.auto_enabled(), "embed_model": store.get_setting(semantic.SETTING, ""),
                "search": mem.sem.mode()}

    @app.post("/api/memory/settings")
    def mem_settings_set(body: MemorySettingsIn) -> dict:
        if body.auto is not None:
            mem.set_auto(body.auto)
        if body.embed_model is not None:
            model = body.embed_model.strip()
            if model and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._\-/:]{0,199}", model):
                raise HTTPException(400, "неверное имя модели")
            store.set_setting(semantic.SETTING, model)
            mem.sem.last_error = ""
        return mem_settings()

    @app.post("/api/memory/embed-check")
    def mem_embed_check() -> dict:
        """Проверить модель векторов Ollama одним запросом (кнопка «Проверить»)."""
        if not mem.sem.ollama():
            return {"ok": False, "error": "модель векторов не выбрана — работает встроенный поиск"}
        try:
            vec = mem.sem._embed(["проверка"])
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": getattr(e, "message", str(e))}
        return {"ok": bool(vec), "dims": len(vec[0]) if vec else 0}

    # ---------- зрение ----------
    def vis_err(fn: Any) -> Any:
        try:
            return fn()
        except vision.VisionError as e:
            raise HTTPException(400, str(e)) from None

    @app.get("/api/vision")
    def vis_info() -> dict:
        s = vision.settings(store)
        try:
            provider, model = vision.pick(brain)
            target = {"brain": provider, "model": model, "where": vision.where(brain, provider, model),
                      "external": vision.is_external(brain, provider)}
        except vision.VisionError as e:
            target = {"error": str(e)}
        return {"settings": s, "modes": vision.MODE_NAMES, "target": target,
                "suggest_ollama": list(vision.OLLAMA_VISION_SUGGEST), "history": vision.history(store, 30)}

    @app.post("/api/vision/settings")
    def vis_settings(body: dict) -> dict:
        return {"settings": vis_err(lambda: vision.save_settings(store, body))}

    @app.post("/api/vision/capture")
    async def vis_capture() -> dict:
        """Снимок экрана — только по нажатию кнопки хозяином. Окно Джарвиса на миг прячется."""
        s = vision.settings(store)

        def grab() -> dict:
            png = vision.grab_screen(hide_window=s["hide_window"])
            shot = vision.SHOTS.add(png, "screen")
            return {"id": shot.id, "width": shot.width, "height": shot.height}
        out = await run_in_threadpool(lambda: vis_err(grab))
        bus.publish({"type": "vision_shot", "id": out["id"]})   # видно в окне: снимок сделан
        return out

    @app.post("/api/vision/upload")
    async def vis_upload(request: Request, source: str = "upload", name: str = "") -> dict:
        data = await request.body()
        if not data:
            raise HTTPException(400, "пустой файл")
        src = source if source in ("upload", "browser") else "upload"
        shot = await run_in_threadpool(lambda: vis_err(lambda: vision.SHOTS.add(data, src, name=name[:120])))
        return {"id": shot.id, "width": shot.width, "height": shot.height}

    @app.get("/api/vision/shot/{shot_id}")
    def vis_shot(shot_id: str) -> Response:
        shot = vis_err(lambda: vision.SHOTS.get(shot_id))
        jpg = vis_err(lambda: vision.thumbnail(shot.data, 1600))
        return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.delete("/api/vision/shot/{shot_id}")
    def vis_drop(shot_id: str) -> dict:
        return {"ok": vision.SHOTS.drop(shot_id)}

    @app.post("/api/vision/analyze")
    async def vis_analyze(body: AnalyzeIn) -> dict:
        """Отправить снимок модели — по кнопке «Анализировать» (на ней написано, куда уйдёт снимок)."""
        mode = body.mode if body.mode in vision.MODES else "general"

        def run() -> dict:
            shot = vision.SHOTS.get(body.shot_id)
            s = vision.settings(store)
            jpeg, w, h = vision.prepare(shot.data, body.crop, s["max_side"], s["quality"])
            if body.brain:
                if body.brain not in ("claude", "gemini", "grok", "ollama"):
                    raise vision.VisionError("brain: claude, gemini, grok или ollama")
                provider, model = body.brain, vision.model_for(brain, body.brain)
            else:
                provider, model = vision.pick(brain)
            try:
                answer, provider, model = vision.analyze(brain, jpeg, body.question, mode, provider, model)
            except vision.VisionError as e:
                vision.record(store, question=body.question, mode=mode, brain=provider, model=model, width=w,
                              height=h, source=shot.source, error=str(e))
                raise
            hid = vision.record(store, question=body.question, mode=mode, answer=answer, brain=provider, model=model,
                                width=w, height=h, source=shot.source)
            return {"id": hid, "answer": answer, "brain": provider, "model": model, "width": w, "height": h}
        return await run_in_threadpool(lambda: vis_err(run))

    @app.post("/api/vision/save")
    def vis_save(body: SaveShotIn) -> dict:
        shot = vis_err(lambda: vision.SHOTS.get(body.shot_id))
        path = vis_err(lambda: vision.save_shot(cfg, shot, body.name))
        return {"path": path}

    @app.get("/api/vision/history")
    def vis_history() -> list[dict]:
        return vision.history(store, 100)

    @app.delete("/api/vision/history")
    def vis_history_clear() -> dict:
        with store.tx() as con:
            con.execute("DELETE FROM vision_history")
        return {"ok": True}

    @app.delete("/api/vision/history/{item_id}")
    def vis_history_drop(item_id: int) -> dict:
        with store.tx() as con:
            n = con.execute("DELETE FROM vision_history WHERE id = ?", (item_id,)).rowcount
        return {"ok": bool(n)}

