"""Версии модели. «base» приходит вместе с Джарвисом (models/base), свои — в data/minibrain/models/v0001, v0002…

Каждое обучение создаёт новую папку, старые не меняются, поэтому откат — это просто выбор другой папки.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
from pathlib import Path
from typing import Any

from .dataset import ROOT, write_json

BASE = "base"
META, WEIGHTS = "model.json", "weights.npz"
MODELS = ROOT / "models"
_ID = re.compile(r"^v\d{4,}$")


class ModelError(RuntimeError):
    """Файлы модели отсутствуют или повреждены."""


class Registry:
    def __init__(self, home: Path, builtin: Path = MODELS):
        """home — data/minibrain."""
        self.home, self.builtin = Path(home), Path(builtin)
        self.folder = self.home / "models"
        self.state_file = self.home / "active.json"
        self._lock = threading.RLock()

    def path(self, vid: str) -> Path:
        if vid == BASE:
            return self.builtin / BASE
        if not _ID.match(vid):
            raise ModelError(f"нет версии {vid}")
        return self.folder / vid

    def exists(self, vid: str) -> bool:
        try:
            p = self.path(vid)
        except ModelError:
            return False
        return (p / META).is_file() and (p / WEIGHTS).is_file()

    def ids(self) -> list[str]:
        mine = [d.name for d in self.folder.iterdir() if _ID.match(d.name)] if self.folder.is_dir() else []
        return [v for v in [BASE, *sorted(mine, key=lambda x: int(x[1:]))] if self.exists(v)]

    # ---------- какая версия работает ----------
    def _state(self) -> dict[str, Any]:
        try:
            s = json.loads(self.state_file.read_text(encoding="utf-8"))
            return {"active": str(s.get("active") or BASE), "history": [str(v) for v in s.get("history") or []]}
        except (OSError, ValueError, AttributeError):
            return {"active": BASE, "history": []}

    def active(self) -> str:
        vid = self._state()["active"]
        return vid if self.exists(vid) else BASE

    def activate(self, vid: str) -> str:
        with self._lock:
            if not self.exists(vid):
                raise ModelError(f"нет версии {vid}")
            cur = self.active()
            if vid != cur:
                history = [v for v in self._state()["history"] if v != vid] + [cur]
                write_json(self.state_file, {"active": vid, "history": history[-20:]})
            return vid

    def previous(self) -> str | None:
        """К какой версии вернёт откат."""
        cur = self.active()
        for vid in reversed(self._state()["history"]):
            if vid != cur and self.exists(vid):
                return vid
        return BASE if cur != BASE and self.exists(BASE) else None

    def rollback(self) -> str:
        with self._lock:
            vid = self.previous()
            if vid is None:
                raise ModelError("откатываться некуда: это единственная версия")
            history = [v for v in self._state()["history"] if v != vid]
            write_json(self.state_file, {"active": vid, "history": history})
            return vid

    # ---------- создание и удаление ----------
    def new_id(self) -> str:
        taken = [int(d.name[1:]) for d in self.folder.iterdir() if _ID.match(d.name)] if self.folder.is_dir() else []
        return f"v{max(taken, default=0) + 1:04d}"

    def commit(self, tmp: Path) -> str:
        """Готовая модель из временной папки становится новой версией (переименованием — без половинчатых версий)."""
        with self._lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            vid = self.new_id()
            os.replace(tmp, self.folder / vid)
            return vid

    def delete(self, vid: str) -> None:
        with self._lock:
            if vid == BASE:
                raise ModelError("заводскую модель удалить нельзя: к ней всегда можно вернуться")
            if vid == self.active():
                raise ModelError("эта версия сейчас работает — сначала включите другую")
            if not self.exists(vid):
                raise ModelError(f"нет версии {vid}")
            shutil.rmtree(self.path(vid))

    def meta(self, vid: str) -> dict[str, Any]:
        try:
            return json.loads((self.path(vid) / META).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise ModelError(f"версия {vid} не читается: {e}") from None

    def versions(self) -> list[dict[str, Any]]:
        active, prev, out = self.active(), self.previous(), []
        for vid in reversed(self.ids()):              # новые — первыми
            try:
                m = self.meta(vid)
            except ModelError:
                continue
            out.append({"id": vid, "builtin": vid == BASE, "active": vid == active, "previous": vid == prev,
                        "created": m.get("created"), "examples": m.get("examples"), "labels": len(m.get("labels") or []),
                        "metrics": m.get("metrics"), "threshold": m.get("threshold"), "trained_on": m.get("trained_on"),
                        "dataset": m.get("dataset")})
        return out
