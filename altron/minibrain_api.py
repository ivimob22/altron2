"""API раздела «JARVIS MiniBrain»: режим, проверка фраз, датасет, обучение, версии модели.

Подключается из server.create_app, поэтому защита общая: только этот компьютер, проверка Origin, токен.
Всё здесь — нажатия хозяина: сама нейросеть ничего не меняет ни в датасете, ни в версиях.
"""
from __future__ import annotations

from typing import Any, Callable

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from . import apps
from .events import EventBus


class ModeIn(BaseModel):
    mode: str = Field(max_length=20)


class SettingsIn(BaseModel):
    threshold: float | None = None          # None вместе с auto_threshold — порог модели
    auto_threshold: bool = False
    home_page: str | None = Field(default=None, max_length=300)
    music: str | None = Field(default=None, max_length=300)


class PhraseIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)


class ExamplesIn(BaseModel):
    intent: str = Field(max_length=40)
    texts: list[str] = Field(min_length=1, max_length=2000)
    split: str = Field(default="auto", max_length=12)
    correction: bool = False                # исправление ошибки из журнала


class EditIn(BaseModel):
    old: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=200)
    intent: str | None = Field(default=None, max_length=40)
    split: str | None = Field(default=None, max_length=12)


class RemoveIn(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=2000)


class IntentIn(BaseModel):
    name: str = Field(max_length=40)
    title: str = Field(max_length=80)
    description: str = Field(default="", max_length=300)
    action: dict
    texts: list[str] = Field(min_length=1, max_length=500)


class TrainIn(BaseModel):
    epochs: int | None = Field(default=None, ge=1, le=300)
    device: str = Field(default="auto", max_length=8)


class VersionIn(BaseModel):
    version: str = Field(max_length=20)


def register(app: FastAPI, cfg: Any, store: Any, brain: Any, bus: EventBus) -> None:
    from jarvis_brain import intents  # noqa: PLC0415
    from jarvis_brain.brain_manager import ManagerError  # noqa: PLC0415
    from jarvis_brain.dataset import DatasetError  # noqa: PLC0415
    from jarvis_brain.registry import ModelError  # noqa: PLC0415
    from jarvis_brain.textproc import key  # noqa: PLC0415

    mini = brain.minibrain

    def guard(fn: Callable[[], Any]) -> Any:
        try:
            return fn()
        except (ManagerError, DatasetError, ModelError) as e:
            raise HTTPException(400, str(e)) from None

    def info() -> dict:
        return {**guard(mini.status), "fallback": (brain.candidates()[0] or [None])[0],
                "ollama": brain.available("ollama"),
                "options": {"home_page": str(mini.option("home_page")), "music": str(mini.option("music") or "")}}

    # ---------- режим и проверка ----------
    @app.get("/api/minibrain")
    def mini_status() -> dict:
        return info()

    @app.post("/api/minibrain/mode")
    def mini_mode(body: ModeIn) -> dict:
        guard(lambda: mini.set_mode(body.mode))
        return info()

    @app.post("/api/minibrain/settings")
    def mini_settings(body: SettingsIn) -> dict:
        if body.auto_threshold:
            guard(lambda: mini.set_threshold(None))
        elif body.threshold is not None:
            guard(lambda: mini.set_threshold(body.threshold))
        if body.home_page is not None:
            url = body.home_page.strip()
            if url and not url.startswith(("http://", "https://")):
                raise HTTPException(400, "адрес домашней страницы начинается с https://")
            store.set_setting("minibrain_home_page", url)
        if body.music is not None:
            store.set_setting("minibrain_music", body.music.strip())
        return info()

    @app.post("/api/minibrain/check")
    def mini_check(body: PhraseIn) -> dict:
        """Как MiniBrain поймёт фразу. Ничего не выполняется."""
        installed = apps.cached_apps if cfg.get("allow_open_apps", True) else list
        return guard(lambda: mini.preview(body.text, installed))

    @app.get("/api/minibrain/journal")
    def mini_journal() -> list[dict]:
        return list(mini.journal)

    # ---------- датасет ----------
    @app.get("/api/minibrain/dataset")
    def ds_info() -> dict:
        ds = guard(lambda: mini.dataset)
        return {"intents": ds.stats(), "digest": ds.digest(), "file": str(ds.user_path),
                "actions": [{"tool": t, **_action(t)} for t in intents.CUSTOM]}

    @app.get("/api/minibrain/examples")
    def ds_examples(intent: str = "", q: str = "", split: str = "", source: str = "", offset: int = 0) -> dict:
        ds, want = guard(lambda: mini.dataset), key(q)
        found = [e for e in ds.examples() if (not intent or e.intent == intent) and (not split or e.split == split)
                 and (not source or (e.source == "base") == (source == "base")) and (not want or want in e.key)]
        found.sort(key=lambda e: e.source == "base")          # свои примеры — сверху
        offset = max(0, offset)
        return {"total": len(found), "items": [{"text": e.text, "intent": e.intent, "split": e.split, "source": e.source}
                                               for e in found[offset:offset + 100]]}

    @app.post("/api/minibrain/examples")
    def ds_add(body: ExamplesIn) -> dict:
        r = guard(lambda: mini.dataset.add(body.intent, body.texts, body.split, "correction" if body.correction else "user"))
        mini.publish("dataset")
        return r

    @app.patch("/api/minibrain/examples")
    def ds_edit(body: EditIn) -> dict:
        e = guard(lambda: mini.dataset.edit(body.old, body.text, body.intent, body.split))
        mini.publish("dataset")
        return {"text": e.text, "intent": e.intent, "split": e.split, "source": e.source}

    @app.post("/api/minibrain/examples/remove")
    def ds_remove(body: RemoveIn) -> dict:
        n = guard(lambda: mini.dataset.remove(body.texts))
        mini.publish("dataset")
        return {"removed": n}

    @app.post("/api/minibrain/intents")
    def intent_add(body: IntentIn) -> dict:
        """Новая команда: намерение, действие из разрешённых инструментов и варианты фразы."""
        def add() -> dict:
            if len({key(t) for t in body.texts} - {""}) < 3:
                raise DatasetError("нужно хотя бы 3 разных варианта фразы (лучше 10 и больше)")
            created = mini.dataset.add_intent(body.name, body.title, body.action, body.description)
            r = mini.dataset.add(body.name.strip().upper(), body.texts)
            return {"intent": body.name.strip().upper(), **created, **r}
        out = guard(add)
        mini.publish("dataset")
        return out

    @app.delete("/api/minibrain/intents/{name}")
    def intent_remove(name: str) -> dict:
        n = guard(lambda: mini.dataset.remove_intent(name))
        mini.publish("dataset")
        return {"removed": n}

    # ---------- обучение, версии, качество ----------
    @app.post("/api/minibrain/train")
    def train(body: TrainIn) -> dict:
        return guard(lambda: mini.train(body.epochs, body.device))

    @app.get("/api/minibrain/train")
    def train_job() -> dict:
        return mini.job

    @app.post("/api/minibrain/train/cancel")
    def train_cancel() -> dict:
        return {"ok": mini.cancel()}

    @app.get("/api/minibrain/versions")
    def versions() -> list[dict]:
        return mini.registry.versions()

    @app.post("/api/minibrain/versions/activate")
    def version_activate(body: VersionIn) -> dict:
        guard(lambda: mini.activate(body.version))
        return info()

    @app.post("/api/minibrain/versions/rollback")
    def version_rollback() -> dict:
        guard(mini.rollback)
        return info()

    @app.delete("/api/minibrain/versions/{vid}")
    def version_delete(vid: str) -> dict:
        guard(lambda: mini.registry.delete(vid))
        mini.publish("version", version=mini.registry.active())
        return {"ok": True}

    @app.get("/api/minibrain/evaluation")
    def evaluation(version: str = "") -> dict:
        return guard(lambda: mini.evaluation(version or None))


def _action(tool: str) -> dict:
    """Как показать инструмент в окне новой команды: название и поля из его схемы."""
    from .tools import BY_NAME  # noqa: PLC0415
    from .winctl import SETTINGS_PAGES  # noqa: PLC0415

    from jarvis_brain.intents import TASK_ACTIONS  # noqa: PLC0415

    titles = {"open_url": "Открыть сайт", "open_app": "Открыть программу", "open_file": "Открыть файл или папку из рабочей папки",
              "open_windows_settings": "Открыть страницу «Параметров Windows»", "window_action": "Окно программы",
              "documents": "Найти документы", "get_weather": "Сказать погоду", "system_info": "Состояние компьютера",
              "list_reminders": "Прочитать напоминания", "add_reminder": "Поставить напоминание", "task": "Список дел"}
    fields = {"open_url": ("url",), "open_app": ("name",), "open_file": ("path",), "open_windows_settings": ("page",),
              "window_action": ("window", "action"), "documents": ("query",), "get_weather": ("city",),
              "add_reminder": ("text", "in_minutes"), "task": ("action", "text")}.get(tool, ())
    labels = {"url": "Адрес (https://…)", "name": "Название программы", "path": "Путь внутри рабочей папки (пусто — сама папка)",
              "page": "Страница", "window": "Часть заголовка окна", "action": "Что сделать", "query": "Часть названия",
              "city": "Город (пусто — из профиля)", "text": "Текст", "in_minutes": "Через сколько минут"}
    options = {"focus": "переключиться", "minimize": "свернуть", "maximize": "развернуть", "restore": "восстановить",
               "close": "закрыть (с вопросом «Разрешить?»)", "add": "добавить дело", "list": "прочитать дела",
               **{k: v[0] for k, v in SETTINGS_PAGES.items()}}
    schema = BY_NAME[tool].schema
    out = []
    for f in fields:
        spec = schema["properties"][f]
        values = [v for v in spec.get("enum", []) if tool != "task" or v in TASK_ACTIONS]
        out.append({"name": f, "label": labels[f], "type": spec["type"], "required": f in schema["required"],
                    **({"options": [{"value": v, "title": options.get(v, v)} for v in values]} if values else {})})
    return {"title": titles[tool], "fields": out}
