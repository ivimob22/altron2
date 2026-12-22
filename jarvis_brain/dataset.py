"""Датасет JARVIS Training System: фразы и их намерения.

Базовые примеры — training/dataset.json (приходят вместе с Джарвисом и обновляются с ним). Свои команды и правки
хозяина — отдельным файлом data/minibrain/dataset.json: он остаётся только на этом компьютере и не пропадает
при обновлении. Правки базовых примеров — это «убрать» и «добавить» в своём файле, базовый файл не меняется.

Выборки: train — на них сеть учится, validation — по ним выбираются лучшие веса и порог уверенности,
test — только для итоговой оценки. Базовые примеры делятся по хешу текста: пример навсегда остаётся в своей
выборке, поэтому версии модели можно честно сравнивать.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import threading
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .textproc import key as text_key

ROOT = Path(__file__).resolve().parent.parent
BASE_DATASET = ROOT / "training" / "dataset.json"
CONTROL_SET = ROOT / "training" / "control.json"
SPLITS = ("train", "validation", "test")
SHARES = (0.70, 0.85)            # до 0.70 — train, до 0.85 — validation, остальное — test
AUTO_SPLIT_FROM = 7              # меньше примеров за раз — все идут в обучение, иначе сеть их не выучит
MAX_TEXT, MAX_USER_EXAMPLES = 200, 20_000
NAME = re.compile(r"^[A-Z][A-Z0-9_]{1,39}$")


class DatasetError(ValueError):
    """Понятная человеку причина, почему датасет не изменён."""


@dataclass(frozen=True)
class Example:
    text: str
    intent: str
    split: str
    source: str       # base — базовый, user — добавил хозяин, correction — исправление ошибки

    @property
    def key(self) -> str:
        return text_key(self.text)


def split_of(key: str) -> str:
    """Выборка по хешу: не зависит от порядка и количества примеров."""
    x = int.from_bytes(hashlib.sha1(key.encode("utf-8")).digest()[:4], "big") / 2**32
    return SPLITS[0] if x < SHARES[0] else SPLITS[1] if x < SHARES[1] else SPLITS[2]


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))   # Блокнот Windows любит добавлять BOM
    except json.JSONDecodeError as e:
        raise DatasetError(f"{path.name}: ошибка в JSON, строка {e.lineno}: {e.msg}") from None
    if not isinstance(data, dict) or not isinstance(data.get("intents", {}), dict):
        raise DatasetError(f"{path.name}: ожидался объект с полем intents")
    return data


def write_json(path: Path, data: Any) -> None:
    """Запись целиком: сначала во временный файл, потом замена. Сбой посередине не портит старый файл."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


class Dataset:
    def __init__(self, base: Path | None = BASE_DATASET, user: Path | None = None):
        self.base_path, self.user_path = base, user
        self._lock = threading.RLock()
        self.reload()

    def reload(self) -> None:
        with self._lock:
            self._base = _read(self.base_path) if self.base_path else {"intents": {}}
            user = _read(self.user_path) if self.user_path and self.user_path.exists() else {}
            self._user = {"version": 1, "intents": dict(user.get("intents") or {}),
                          "examples": [e for e in user.get("examples") or []
                                       if isinstance(e, dict) and e.get("text") and e.get("intent")],
                          "removed": [str(k) for k in user.get("removed") or []]}

    def _save(self) -> None:
        if self.user_path is None:
            raise DatasetError("этот датасет открыт только для чтения")
        write_json(self.user_path, self._user)

    # ---------- что внутри ----------
    @property
    def intents(self) -> dict[str, dict]:
        """Все намерения: {имя: {title, description, builtin, action?, entities?}}."""
        with self._lock:
            out = {n: {**{k: v for k, v in i.items() if k != "examples"}, "builtin": True}
                   for n, i in self._base["intents"].items()}
            for n, i in self._user["intents"].items():
                out.setdefault(n, {**i, "builtin": False})
            return out

    @property
    def entities(self) -> dict[str, list[str]]:
        """Списки названий (программы, города, песни…): при обучении они подставляются друг вместо друга."""
        return self._base.get("entities") or {}

    def examples(self, split: str | None = None) -> list[Example]:
        with self._lock:
            known = set(self.intents)
            mine: dict[str, Example] = {}
            for e in self._user["examples"]:
                k = text_key(e["text"])
                if k and e["intent"] in known:
                    s = e.get("split")
                    mine[k] = Example(e["text"], e["intent"], s if s in SPLITS else "train", e.get("source") or "user")
            skip = set(self._user["removed"])
            seen: set[str] = set()
            out: list[Example] = []
            for name, info in self._base["intents"].items():
                for text in info.get("examples") or []:
                    k = text_key(text)
                    if k and k not in seen and k not in skip and k not in mine:
                        seen.add(k)
                        out.append(Example(text, name, split_of(k), "base"))
            out += mine.values()
        return [e for e in out if split is None or e.split == split]

    def stats(self) -> list[dict]:
        """Сколько примеров у каждого намерения и как они разделены."""
        counts: dict[str, Counter] = {n: Counter() for n in self.intents}
        for e in self.examples():
            counts[e.intent][e.split] += 1
            counts[e.intent]["user"] += e.source != "base"
        return [{"intent": n, "title": info.get("title") or n, "description": info.get("description", ""),
                 "builtin": info["builtin"], "action": info.get("action"),
                 "total": sum(counts[n][s] for s in SPLITS), "user": counts[n]["user"],
                 **{s: counts[n][s] for s in SPLITS}} for n, info in self.intents.items()]

    def digest(self) -> str:
        """Отпечаток датасета: по нему видно, что после обучения примеры изменились."""
        h = hashlib.sha256()
        for row in sorted(f"{e.intent}\t{e.split}\t{e.key}" for e in self.examples()):
            h.update(row.encode("utf-8") + b"\n")
        return h.hexdigest()[:16]

    # ---------- изменения ----------
    def add(self, intent: str, texts: Iterable[str], split: str = "auto", source: str = "user") -> dict:
        """Добавить варианты фразы. Такая же фраза у другого намерения переезжает к этому."""
        if intent not in self.intents:
            raise DatasetError(f"нет намерения {intent}")
        if split not in ("auto", *SPLITS):
            raise DatasetError("split: auto, train, validation или test")
        fresh: dict[str, str] = {}
        skipped: list[str] = []
        for raw in texts:
            text = " ".join(str(raw).split())
            k = text_key(text)
            if not text:
                continue
            if not k or len(text) > MAX_TEXT:
                skipped.append(text[:60])
                continue
            fresh.setdefault(k, text)
        with self._lock:
            now = {e.key: e for e in self.examples()}
            same = [k for k in fresh if k in now and now[k].intent == intent]
            skipped += [fresh.pop(k) for k in same]
            if len(self._user["examples"]) + len(fresh) > MAX_USER_EXAMPLES:
                raise DatasetError(f"слишком много своих примеров (предел {MAX_USER_EXAMPLES})")
            moved = [fresh[k] for k in fresh if k in now]
            stamp = dt.datetime.now().isoformat(timespec="seconds")
            keep = [e for e in self._user["examples"] if text_key(e["text"]) not in fresh]
            auto = split == "auto" and len(fresh) >= AUTO_SPLIT_FROM
            for k, text in fresh.items():
                keep.append({"text": text, "intent": intent, "source": source, "added": stamp,
                             "split": split_of(k) if auto else "train" if split == "auto" else split})
            if fresh:
                self._user["examples"] = keep
                self._save()
        return {"added": list(fresh.values()), "moved": moved, "skipped": skipped}

    def remove(self, texts: Iterable[str]) -> int:
        with self._lock:
            keys = {text_key(t) for t in texts} & {e.key for e in self.examples()}
            if not keys:
                return 0
            base = {text_key(t) for i in self._base["intents"].values() for t in i.get("examples") or []}
            self._user["examples"] = [e for e in self._user["examples"] if text_key(e["text"]) not in keys]
            self._user["removed"] = sorted(set(self._user["removed"]) | (keys & base))
            self._save()
            return len(keys)

    def edit(self, old: str, text: str, intent: str | None = None, split: str | None = None) -> Example:
        """Исправить текст, намерение или выборку примера."""
        with self._lock:
            cur = next((e for e in self.examples() if e.key == text_key(old)), None)
            if cur is None:
                raise DatasetError("такого примера нет")
            text = " ".join(text.split())
            if not text_key(text) or len(text) > MAX_TEXT:
                raise DatasetError(f"нужна фраза до {MAX_TEXT} символов")
            intent, split = intent or cur.intent, split or cur.split
            if intent not in self.intents:
                raise DatasetError(f"нет намерения {intent}")
            if split not in SPLITS:
                raise DatasetError("split: train, validation или test")
            before = json.dumps(self._user, ensure_ascii=False)
            try:
                self.remove([old])
                self._user["examples"] = [e for e in self._user["examples"] if text_key(e["text"]) != text_key(text)]
                self._user["examples"].append({"text": text, "intent": intent, "source": "user", "split": split,
                                               "added": dt.datetime.now().isoformat(timespec="seconds")})
                self._save()
            except OSError:
                self._user = json.loads(before)
                raise
            return Example(text, intent, split, "user")

    def add_intent(self, name: str, title: str, action: dict, description: str = "") -> dict:
        """Новая команда: своё намерение и действие из разрешённых инструментов (проверяет intents.check_action)."""
        from .intents import check_action  # noqa: PLC0415 — intents не нужен для обучения

        name = name.strip().upper()
        if not NAME.match(name):
            raise DatasetError("имя намерения — латинские буквы, цифры и _, например OPEN_WORK_CHAT")
        if name in self.intents:
            raise DatasetError(f"намерение {name} уже есть")
        info = {"title": " ".join(title.split())[:80] or name, "description": " ".join(description.split())[:300],
                "action": check_action(action)}
        with self._lock:
            self._user["intents"][name] = info
            self._save()
        return {**info, "builtin": False}

    def remove_intent(self, name: str) -> int:
        """Удалить свою команду вместе с её примерами. Встроенные намерения не удаляются."""
        with self._lock:
            if name not in self._user["intents"]:
                raise DatasetError("удалить можно только свою команду")
            del self._user["intents"][name]
            before = len(self._user["examples"])
            self._user["examples"] = [e for e in self._user["examples"] if e["intent"] != name]
            self._save()
            return before - len(self._user["examples"])


def load_control(path: Path = CONTROL_SET) -> list[Example]:
    """Контрольный набор: фразы, которых нет в датасете."""
    data = _read(path)
    return [Example(t, n, "control", "control") for n, texts in data["intents"].items() for t in texts]
