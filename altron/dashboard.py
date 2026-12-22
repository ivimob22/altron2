"""Главная панель Джарвиса: виджеты (погода, напоминания, дела, разговоры, документы, компьютер, модель).

Раскладка — порядок, размер (s, m, l) и скрытые виджеты плюс режим compact/extended —
хранится в базе (настройка «dashboard») и переживает перезапуск. Данные виджетов собираются
по запросу окна; ничего не опрашивается в фоне. Погода кэшируется на 15 минут.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

from . import monitor
from .storage import Store, now_local

SETTING = "dashboard"
SIZES = ("s", "m", "l")
MODES = ("compact", "extended")
THEMES = ("jarvis", "altron")   # Джарвис — голубой с золотом; «Альтрон» — тёмный графит с красным
# id: (название, размер по умолчанию, показан по умолчанию)
WIDGETS: dict[str, tuple[str, str, bool]] = {
    # Порядок и размеры по умолчанию (сетка в 4 колонки): погода широкая, рядом короткие карточки,
    # ниже — пары средних. Сохранённую раскладку хозяина это не меняет.
    "weather": ("Погода", "m", True),
    "reminders": ("Напоминания", "s", True),
    "model": ("Модель ИИ", "s", True),
    "tasks": ("Задачи", "m", True),
    "pc": ("Состояние ПК", "m", True),
    "chats": ("Последние разговоры", "m", True),
    "documents": ("Последние документы", "m", True),
    "cpu": ("Процессор", "s", False),
    "ram": ("Оперативная память", "s", False),
    "vram": ("Видеопамять", "s", False),
}
WEATHER_TTL = 15 * 60


def default_layout() -> dict:
    return {"mode": "extended", "theme": "jarvis",
            "widgets": [{"id": k, "size": v[1], "hidden": not v[2]} for k, v in WIDGETS.items()]}


def clean_layout(raw: Any) -> dict:
    """Проверить раскладку из окна: неизвестное отбрасывается, пропущенные виджеты добавляются в конец
    (новые виджеты после обновления появляются сами), повторы убираются."""
    out = default_layout()
    if not isinstance(raw, dict):
        return out
    if raw.get("mode") in MODES:
        out["mode"] = raw["mode"]
    if raw.get("theme") in THEMES:
        out["theme"] = raw["theme"]
    items = raw.get("widgets")
    if isinstance(items, list):
        seen: set[str] = set()
        widgets = []
        for w in items:
            if not isinstance(w, dict) or w.get("id") not in WIDGETS or w["id"] in seen:
                continue
            seen.add(w["id"])
            size = w.get("size") if w.get("size") in SIZES else WIDGETS[w["id"]][1]
            widgets.append({"id": w["id"], "size": size, "hidden": bool(w.get("hidden", False))})
        for k, v in WIDGETS.items():
            if k not in seen:
                widgets.append({"id": k, "size": v[1], "hidden": not v[2]})
        out["widgets"] = widgets
    return out


def load_layout(store: Store) -> dict:
    return clean_layout(store.get_json(SETTING, None))


def save_layout(store: Store, raw: Any) -> dict:
    if not isinstance(raw, dict) or not isinstance(raw.get("widgets", []), list):
        raise ValueError("раскладка: {mode, widgets: [{id, size, hidden}]}")
    layout = clean_layout(raw)
    store.set_json(SETTING, layout)
    return layout


def greeting(now: Any = None) -> str:
    h = (now or now_local()).hour
    if 5 <= h < 12:
        return "Доброе утро"
    if 12 <= h < 18:
        return "Добрый день"
    if 18 <= h < 23:
        return "Добрый вечер"
    return "Доброй ночи"


class Dashboard:
    """Данные виджетов. weather — функция (город) → данные погоды (tools.weather_data)."""

    def __init__(self, cfg: Any, store: Store, brain: Any, weather: Callable[[str], dict] | None = None,
                 loaded_models: Callable[[], list] | None = None):
        self.cfg, self.store, self.brain = cfg, store, brain
        self._weather_fn = weather
        self._loaded = loaded_models
        self._wcache: dict[str, tuple[float, dict]] = {}
        self._lock = threading.Lock()

    def header(self) -> dict:
        from .providers import NAMES  # noqa: PLC0415

        prof = self.store.profile()
        _, note = self.brain.candidates()
        active = self.brain.active_brain()
        model = ""
        if active == "ollama":
            model = self.brain.ollama_model()
        elif active == "claude":
            model = self.brain.claude_setup()[0]
        elif active and active != "minibrain":
            model = str(self.cfg.get(f"{active}_model") or "")
        now = now_local()
        return {"greeting": greeting(now), "name": prof.get("name", ""), "time": now.isoformat(timespec="seconds"),
                "brain": active, "brain_name": "JARVIS MiniBrain" if active == "minibrain" else NAMES.get(active, "") if active else "", "model": model,
                "note": note, "ready": bool(active)}

    def data(self, ids: list[str] | None = None) -> dict:
        ids = [i for i in (ids or list(WIDGETS)) if i in WIDGETS]
        out: dict[str, Any] = {}
        snap = None
        for wid in ids:
            try:
                if wid in ("pc", "cpu", "ram", "vram"):
                    snap = snap or monitor.snapshot(ollama=self._loaded)
                    out[wid] = self._pc(wid, snap)
                else:
                    out[wid] = getattr(self, "w_" + wid)()
            except Exception as e:  # noqa: BLE001 — один виджет с ошибкой не ломает панель
                out[wid] = {"error": str(e) or type(e).__name__}
        return out

    # ---------- виджеты ----------
    def w_weather(self) -> dict:
        city = self.store.profile().get("city", "")
        if not city:
            return {"error": "Город не указан — назовите его Джарвису или в профиле", "need_city": True}
        if self._weather_fn is None:
            return {"error": "Погода недоступна"}
        with self._lock:
            hit = self._wcache.get(city.lower())
            if hit and time.time() - hit[0] < WEATHER_TTL:
                return hit[1]
        try:
            data = self._weather_fn(city)
        except Exception as e:  # noqa: BLE001
            return {"error": f"Погода не загрузилась: {e}"}
        with self._lock:
            self._wcache[city.lower()] = (time.time(), data)
        return data

    def w_reminders(self) -> dict:
        items = self.store.list_reminders()[:8]
        return {"items": [{"id": r["id"], "text": r["text"], "due": r["due"], "repeat": r["repeat"]} for r in items],
                "total": len(self.store.list_reminders())}

    def w_tasks(self) -> dict:
        items = self.store.list_tasks(include_done=False)
        return {"items": items[:12], "total": len(items)}

    def w_chats(self) -> dict:
        chats = [c for c in self.store.list_chats(limit=12) if not c["id"].startswith("tg-")][:6]
        return {"items": [{"id": c["id"], "title": c["title"] or "Без названия", "updated": c["updated"]}
                          for c in chats]}

    def w_documents(self) -> dict:
        from .documents import library  # noqa: PLC0415

        lib = library(self.cfg, self.store)
        lib.scan()
        return {"items": lib.recent(6), "workspace": str(self.cfg.workspace)}

    def w_model(self) -> dict:
        h = self.header()
        st = getattr(self.brain, "ollama_state", {}) or {}
        return {"brain": h["brain"], "brain_name": h["brain_name"], "model": h["model"], "note": h["note"],
                "ready": h["ready"], "ollama": st if h["brain"] == "ollama" else None}

    @staticmethod
    def _pc(wid: str, snap: dict) -> dict:
        cpu, ram, gpus = snap.get("cpu"), snap.get("ram"), snap.get("gpus") or []
        vram = None
        if gpus:
            total = sum(g["total"] for g in gpus)
            used = sum(g["used"] for g in gpus)
            vram = {"total": total, "used": used, "percent": round(100 * used / total, 1) if total else None,
                    "name": gpus[0].get("name", ""), "load": gpus[0].get("util")}
        if wid == "cpu":
            return {"cpu": cpu} if cpu else {"error": "нет данных (пакет psutil не установлен)"}
        if wid == "ram":
            return {"ram": ram} if ram else {"error": "нет данных (пакет psutil не установлен)"}
        if wid == "vram":
            return {"vram": vram} if vram else {"error": "видеокарта NVIDIA не найдена (nvidia-smi)"}
        return {"cpu": cpu, "ram": ram, "vram": vram, "warnings": monitor.warnings(snap),
                "models": [{"name": m.get("name"), "gpu_percent": m.get("gpu_percent")} for m in snap.get("ollama") or []]}
