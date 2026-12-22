"""Умная память 2.0: категории, источник и срок хранения фактов, повторы и устаревшее, граф и резервные копии.

Факты лежат в той же таблице facts (база прежних версий открывается как есть: новые столбцы
добавила миграция 3). Здесь — всё, что над ней:
  * категория (личное, предпочтения, интересы, проекты, рабочие задачи, события, техника) и тема
    («ALTRON/Разработка») — от модели или угаданные по словам;
  * секреты (пароли, ключи API, номера карт и документов) не сохраняются ни моделью, ни из окна;
  * повтор того же факта другими словами не создаёт второй записи, а похожие показываются;
  * поиск — по словам и по смыслу (semantic.py), устаревшие и истёкшие не попадают в разговор;
  * граф: Хозяин → категория → тема → факты, плюс связи между похожими фактами;
  * экспорт в JSON и восстановление из него или из копии базы в data/backups.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Callable

from . import semantic
from .storage import PROFILE_KEYS, Store, now_local

CATEGORIES: dict[str, str] = {
    "personal": "Личная информация",
    "preferences": "Предпочтения",
    "interests": "Интересы",
    "projects": "Проекты",
    "tasks": "Рабочие задачи",
    "events": "Важные события",
    "tech": "Техническая информация",
}
PRIORITIES = {0: "низкий", 1: "обычный", 2: "высокий"}
SETTING_AUTO = "memory_auto"     # "1" — Джарвис сам запоминает полезное; "0" — только по явной просьбе
DUPLICATE = 0.9                  # сходство, начиная с которого факт считается повтором
SIMILAR = 0.5                    # с этого — «похожие» (показываются, но сохраняются оба)
RELATED = 0.32                   # связи в графе и «связанные воспоминания»
UNUSED_DAYS = 180

_RULES: dict[str, tuple[str, ...]] = {
    "preferences": ("любит", "люблю", "нравит", "предпоч", "не ест", "не пьёт", "не пьет", "обожа", "терпеть не",
                    "ненавид", "избега", "удобн", "обращ", "на ты", "на вы", "любим", "prefer", "like"),
    "interests": ("увлека", "интерес", "хобби", "занимается", "играет", "смотрит", "читает", "слушает", "фанат",
                  "болеет за", "коллекц", "спорт", "музык", "фильм", "сериал", "книг", "путешеств", "hobby"),
    "projects": ("проект", "разрабат", "разработк", "репозитор", "приложен", "стартап", "версия", "релиз",
                 "фича", "функци", "altron", "альтрон", "джарвис", "jarvis", "github", "project"),
    "tasks": ("задач", "нужно сделать", "надо сделать", "дедлайн", "срок сдачи", "до пятницы", "до понедельника",
              "к понедельнику", "отчёт", "отчет", "созвон", "совещани", "клиент", "заказчик", "на работе нужно",
              "todo", "task"),
    "events": ("день рождения", "родил", "свадьб", "годовщин", "юбилей", "отпуск", "поездк", "переезд",
               "встреча ", "праздн", "экзамен", "собеседован", "назначен", "event", "birthday"),
    "tech": ("компьютер", "ноутбук", "видеокарт", "rtx", "gpu", "процессор", "оперативн", "windows", "linux",
             "python", "питон", "ollama", "модель", "сервер", "роутер", "wi-fi", "wifi", "диск", "ssd",
             "программ", "версия python", "установлен", "ошибк", "драйвер", "решение", "решили"),
    "personal": ("зовут", "имя", "живёт", "живет", "родом", "возраст", "лет", "жена", "муж", "сын", "доч",
                 "мама", "папа", "брат", "сестр", "семь", "работает", "аллерг", "здоров", "родной язык"),
}

# Предикаты, у которых обычно одно значение: «живёт в Москве» и «живёт в Казани» — одно из них устарело.
_SINGLE = ("жив", "зовут", "работает", "работ", "должност", "возраст", "лет", "адрес", "город", "телефон",
           "почт", "машин", "учит", "версия", "номер")

_SECRET_WORDS = re.compile(
    r"парол|password|passwd|пин-?код|\bpin\b|\bcvv\b|\bcvc\b|код\w* доступ|код\w* подтвержд|seed|сид-?фраз|"
    r"секретн\w* фраз|recovery phrase|private key|закрыт\w* ключ|api[- _]?key|ключ\w* (?:api|от)|токен|\btoken\b|"
    r"\bsecret\b|\bпаспорт\w*\s*(?:№|n|номер|серия)?\s*\d|\bснилс\b|\bинн\b\s*\d|логин и парол", re.IGNORECASE)
_SECRET_PATTERNS = [
    (re.compile(r"\bsk-ant-[A-Za-z0-9_-]{10,}"), "ключ Anthropic"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"), "ключ API"),
    (re.compile(r"\bxai-[A-Za-z0-9_-]{16,}"), "ключ xAI"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"), "ключ Google"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{20,}"), "токен GitHub"),
    (re.compile(r"\btvly-[A-Za-z0-9_-]{16,}"), "ключ Tavily"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "ключ AWS"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "закрытый ключ"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), "токен"),
    (re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b"), "номер счёта (IBAN)"),
]
_DIGITS = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_TOKENISH = re.compile(r"(?<![\w-])(?=[A-Za-z0-9_\-]*\d)(?=[A-Za-z0-9_\-]*[A-Za-z])[A-Za-z0-9_\-]{32,}(?![\w-])")


class MemoryRefused(ValueError):
    """Факт нельзя сохранить: в нём секрет. Текст — понятное объяснение."""


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0


def find_secret(text: str) -> str | None:
    """Что в тексте похоже на секрет (пароль, ключ API, номер карты или документа). None — секретов нет."""
    for pattern, what in _SECRET_PATTERNS:
        if pattern.search(text):
            return what
    for m in _DIGITS.finditer(text):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and _luhn(digits):
            return "номер банковской карты"
        if len(digits) >= 12:
            return "длинный номер (карта, счёт или документ)"
    if _TOKENISH.search(text):
        return "ключ или токен"
    m = _SECRET_WORDS.search(text)
    if m:
        return f"секретные данные («{m.group().strip()}»)"
    return None


def classify(text: str) -> str:
    """Категория факта по словам. Если ничего не подошло — личная информация (факты ведь о хозяине)."""
    low = text.lower().replace("ё", "е")
    best, score = "personal", 0
    for cat, words in _RULES.items():
        hits = sum(1 for w in words if w.replace("ё", "е") in low)
        if hits > score:
            best, score = cat, hits
    return best


_TOPIC_QUOTED = re.compile(r"[«\"“]([^»\"”]{2,40})[»\"”]")
_TOPIC_LATIN = re.compile(r"\b([A-Z][A-Za-z0-9.+#-]{1,30}|[A-Z0-9]{2,20})\b")
_TOPIC_PROJECT = re.compile(r"проект\w*\s+([A-ZА-ЯЁ][\w.-]{1,30})")


def guess_topic(text: str) -> str:
    """Тема факта: название проекта, программы или имя в кавычках («ALTRON», «Python»). Пусто — не нашлась."""
    for rx in (_TOPIC_PROJECT, _TOPIC_QUOTED, _TOPIC_LATIN):
        m = rx.search(text)
        if m:
            return m.group(1).strip(" .,")[:40]
    return ""


def clean_topic(topic: str) -> str:
    parts = [" ".join(p.split())[:40] for p in re.split(r"[/>→]+", topic or "")]
    return "/".join(p for p in parts if p)[:120]


def _stems(text: str) -> list[str]:
    out = []
    for w in re.findall(r"\w+", text.lower().replace("ё", "е")):
        if w in semantic.STOP or len(w) < 3:
            continue
        out.append(w if len(w) <= 4 else w[: max(4, len(w) - 2)])
    return out


_NEGATION = re.compile(r"\b(?:не|нет|ни|без|никогда|not|no|never|without|\w+n't)\b", re.IGNORECASE)


def _differs(a: str, b: str) -> bool:
    """Почти одинаковые слова, но другой смысл: «ест» и «не ест», «5 мая» и «15 мая»."""
    return bool(_NEGATION.search(a)) != bool(_NEGATION.search(b)) or \
        sorted(re.findall(r"\d+", a)) != sorted(re.findall(r"\d+", b))


def same_fact(a: str, b: str, threshold: float = DUPLICATE) -> bool:
    """Повтор ли это: те же слова (с учётом форм) и тот же смысл — отрицание и числа совпадают."""
    return semantic.similarity(a, b) >= threshold and not _differs(a, b)


def conflicts(old: str, new: str) -> bool:
    """Похоже ли, что new заменяет old: то же однозначное свойство («живёт», «зовут», «работает»),
    но другое значение. Это только подсказка хозяину — сами факты не меняются."""
    a, b = _stems(old), _stems(new)
    if not a or not b:
        return False
    if {s for s in a if not s.isdigit()} == {s for s in b if not s.isdigit()}:
        return _differs(old, new)       # «ест» — «не ест», «5 мая» — «15 мая»
    shared = [s for s in a if s in b]
    single = any(s.startswith(p) or p.startswith(s) for s in shared for p in _SINGLE)
    return single and bool(set(a) - set(b)) and bool(set(b) - set(a))


def expires_in(days: int | float | None) -> str:
    if not days:
        return ""
    days = max(1, min(int(days), 3650))
    return (now_local().date() + dt.timedelta(days=days)).isoformat()


def _int(value: Any, default: int) -> int:
    """Неотрицательное целое из чужого файла; непонятное — default."""
    return int(value) if str(value).isdecimal() else default


def _alive(f: dict, today: str) -> bool:
    return not (f.get("expires") and f["expires"][:10] < today)


class Memory:
    """Умная память поверх Store. request — HTTP для векторов Ollama (в тестах — подмена)."""

    def __init__(self, cfg: Any, store: Store, request: Callable[..., Any] | None = None):
        self.cfg, self.store = cfg, store
        self.sem = semantic.for_store(cfg, store, request)

    # ---------- настройки ----------
    def auto_enabled(self) -> bool:
        return self.store.get_setting(SETTING_AUTO, "1") != "0"

    def set_auto(self, on: bool) -> None:
        self.store.set_setting(SETTING_AUTO, "1" if on else "0")

    # ---------- запись ----------
    def add(self, text: str, *, category: str = "", topic: str = "", source: str = "", priority: int = 1,
            expires: str = "", important: bool = False) -> dict:
        """Сохранить факт. Возвращает {id, new, duplicate_of, similar, conflicts, fact}.
        MemoryRefused — в тексте секрет; ValueError — пустой текст или неверная категория."""
        text = " ".join(str(text).split()).strip()
        if not text:
            raise ValueError("пустой факт")
        if len(text) > 2000:
            raise ValueError("факт длиннее 2000 символов — запомни главное короче")
        secret = find_secret(text)
        if secret:
            raise MemoryRefused(f"не сохраняю: похоже на {secret}. Пароли, ключи, номера карт и документов "
                                "в память не записываются — их лучше хранить в менеджере паролей")
        category = category or classify(text)
        if category not in CATEGORIES:
            raise ValueError(f"категория: одна из {', '.join(CATEGORIES)}")
        topic = clean_topic(topic) or guess_topic(text)
        priority = max(0, min(int(priority), 2))
        today = now_local().date().isoformat()
        for f in self.store.all_facts():        # тот же факт, но устаревший или истёкший: он снова верен
            if f["text"] == text and (f["stale"] or not _alive(f, today)):
                self.store.update_fact(f["id"], stale=False, expires=expires)
        others = [f for f in self.store.all_facts() if _alive(f, today) and f["text"] != text]
        scored = sorted(((semantic.similarity(text, f["text"]), f) for f in others), key=lambda x: -x[0])
        dup = next((f for s, f in scored if s >= DUPLICATE and not _differs(text, f["text"])), None)
        if dup:
            self.store.mark_used([dup["id"]])
            if dup["stale"]:
                self.store.update_fact(dup["id"], stale=False)
            if important and not dup["important"]:
                self.store.update_fact(dup["id"], important=True)
            return {"id": dup["id"], "new": False, "duplicate_of": dup["id"], "similar": [], "conflicts": [],
                    "fact": self.store.get_fact(dup["id"])}
        fid, new = self.store.add_fact(text, category=category, topic=topic, source=source[:120],
                                       priority=priority, expires=expires)
        if important:
            self.store.update_fact(fid, important=True)
        similar = [{"id": f["id"], "text": f["text"], "score": round(s, 2)} for s, f in scored[:5] if s >= SIMILAR]
        clash = [{"id": f["id"], "text": f["text"]} for s, f in scored[:12]
                 if s >= 0.3 and (s >= DUPLICATE or f["category"] in ("", category)) and conflicts(f["text"], text)]
        return {"id": fid, "new": new, "duplicate_of": None if new else fid, "similar": similar,
                "conflicts": clash, "fact": self.store.get_fact(fid)}

    # ---------- поиск ----------
    def search(self, query: str, limit: int = 8, *, include_stale: bool = False,
               category: str = "") -> list[dict]:
        """Факты по словам и по смыслу, лучшие сверху. Истёкшие не находятся, устаревшие — только с include_stale."""
        today = now_local().date().isoformat()
        facts = [f for f in self.store.all_facts() if _alive(f, today) and (include_stale or not f["stale"])
                 and (not category or f["category"] == category)]
        if not facts or not query.strip():
            return []
        by_id = {f["id"]: f for f in facts}
        boost = {}
        for n, hit in enumerate(self.store.search_facts(query, limit=30)):
            if hit["id"] in by_id:
                boost[hit["id"]] = max(0.08, 0.3 - n * 0.02)
        ranked = self.sem.rank(query, [(f["id"], f["text"]) for f in facts], "fact", boost)
        out = []
        for fid, score in ranked:
            f = dict(by_id[fid])
            f["score"] = round(score + 0.04 * (f["priority"] - 1) + (0.03 if f["important"] else 0), 4)
            out.append(f)
        out.sort(key=lambda f: -f["score"])
        return out[:limit]

    def context(self, query: str, limit: int = 5, important_limit: int = 5) -> list[dict]:
        """Что положить в <context> сообщения: закреплённые (всегда) и найденные по смыслу (до limit)."""
        important = self.store.important_facts(limit=important_limit)
        seen = {m["id"] for m in important}
        found = [{"id": f["id"], "text": f["text"], "created": f["created"]}
                 for f in self.search(query, limit=limit + len(seen)) if f["id"] not in seen]
        return important + found[:limit]

    def related(self, fact_id: int, limit: int = 6) -> list[dict]:
        base = self.store.get_fact(fact_id)
        if not base:
            return []
        out = []
        for f in self.store.all_facts():
            if f["id"] == fact_id:
                continue
            s = semantic.similarity(base["text"], f["text"])
            same_topic = bool(base["topic"]) and f["topic"].split("/")[0] == base["topic"].split("/")[0]
            if s >= RELATED or same_topic:
                out.append({**f, "score": round(s + (0.2 if same_topic else 0), 3)})
        out.sort(key=lambda f: -f["score"])
        return out[:limit]

    # ---------- проверка памяти ----------
    def duplicates(self, threshold: float = 0.75) -> list[list[dict]]:
        """Группы почти одинаковых фактов (кандидаты на объединение)."""
        facts = self.store.all_facts()
        groups: list[list[dict]] = []
        used: set[int] = set()
        for i, a in enumerate(facts):
            if a["id"] in used:
                continue
            group = [a]
            for b in facts[i + 1:]:
                if b["id"] not in used and same_fact(a["text"], b["text"], threshold):
                    group.append(b)
                    used.add(b["id"])
            if len(group) > 1:
                used.add(a["id"])
                groups.append(group)
        return groups

    def merge(self, ids: list[int], text: str | None = None) -> dict:
        """Объединить повторы: остаётся первый (с исправленным текстом, если дан), счётчики и отметки
        складываются, остальные удаляются."""
        facts = [f for f in (self.store.get_fact(i) for i in dict.fromkeys(int(i) for i in ids)) if f]
        if len(facts) < 2:
            raise ValueError("для объединения нужно хотя бы два факта")
        keep, rest = facts[0], facts[1:]
        if text is not None:
            text = " ".join(text.split())
            secret = find_secret(text)
            if secret:
                raise MemoryRefused(f"не сохраняю: похоже на {secret}")
            mine = {f["id"] for f in facts}
            if any(f["text"] == text and f["id"] not in mine for f in self.store.all_facts()):
                raise ValueError("такой факт уже есть отдельно — добавьте его к объединяемым или измените текст")
        with self.store.tx() as con:
            for f in rest:
                con.execute("DELETE FROM vectors WHERE kind = 'fact' AND ref = ?", (f["id"],))
                con.execute("DELETE FROM facts WHERE id = ?", (f["id"],))
            con.execute("UPDATE facts SET uses = ?, important = ?, priority = ?, updated = ? WHERE id = ?",
                        (sum(f["uses"] for f in facts), int(any(f["important"] for f in facts)),
                         max(f["priority"] for f in facts), now_local().isoformat(timespec="seconds"), keep["id"]))
        if text and text != keep["text"]:
            self.store.update_fact(keep["id"], text=text)
        return self.store.get_fact(keep["id"])

    def review(self) -> dict:
        """Что стоит проверить хозяину: повторы, возможные противоречия (новый факт заменяет старый),
        истёкшие по сроку, помеченные устаревшими и давно не нужные. Ничего не удаляет само."""
        facts = self.store.all_facts()
        today = now_local().date()
        expired = [f for f in facts if f["expires"] and f["expires"][:10] < today.isoformat()]
        stale = [f for f in facts if f["stale"]]
        old_cut = (today - dt.timedelta(days=UNUSED_DAYS)).isoformat()
        unused = [f for f in facts if not f["uses"] and not f["important"] and f["created"][:10] < old_cut]
        clashes = []
        by_cat: dict[str, list[dict]] = {}
        for f in facts:
            if not f["stale"]:
                by_cat.setdefault(f["category"], []).append(f)
        for group in by_cat.values():
            for i, old in enumerate(group):
                for new in group[i + 1:]:
                    if semantic.similarity(old["text"], new["text"]) >= 0.3 and conflicts(old["text"], new["text"]):
                        older, newer = (old, new) if old["created"] <= new["created"] else (new, old)
                        clashes.append({"old": older, "new": newer})
        return {"duplicates": self.duplicates(), "conflicts": clashes[:50], "expired": expired, "stale": stale,
                "unused": unused[:50]}

    # ---------- граф ----------
    def graph(self, max_facts: int = 400) -> dict:
        """Узлы и связи для окна «Граф памяти»: хозяин → категории → темы → факты; пунктир — похожие факты."""
        profile = self.store.profile()
        facts = self.store.all_facts()[-max_facts:]
        today = now_local().date().isoformat()
        nodes = [{"id": "root", "kind": "root", "label": profile.get("name") or "Хозяин", "count": len(facts)}]
        edges: list[dict] = []
        cats: dict[str, int] = {}
        topics: set[str] = set()
        for f in facts:
            cat = f["category"] if f["category"] in CATEGORIES else "personal"
            cats[cat] = cats.get(cat, 0) + 1
            parent = f"cat:{cat}"
            if f["topic"]:
                path = ""
                for part in f["topic"].split("/"):
                    node = f"topic:{cat}:{path + part}"
                    if node not in topics:
                        topics.add(node)
                        nodes.append({"id": node, "kind": "topic", "label": part, "category": cat,
                                      "path": path + part})
                        edges.append({"a": parent, "b": node, "kind": "tree"})
                    parent = node
                    path += part + "/"
            nodes.append({"id": f"fact:{f['id']}", "kind": "fact", "fact": f["id"], "label": f["text"],
                          "category": cat, "important": bool(f["important"]), "stale": bool(f["stale"]),
                          "expired": not _alive(f, today), "priority": f["priority"]})
            edges.append({"a": parent, "b": f"fact:{f['id']}", "kind": "tree"})
        for cat, n in cats.items():
            nodes.insert(1, {"id": f"cat:{cat}", "kind": "category", "label": CATEGORIES[cat], "category": cat,
                             "count": n})
            edges.insert(0, {"a": "root", "b": f"cat:{cat}", "kind": "tree"})
        # связи «похожие»: у каждого факта не больше трёх, только между разными ветками
        vecs = [(f, semantic.CACHE.get(f["text"])) for f in facts]
        degree: dict[int, int] = {}
        for i, (a, va) in enumerate(vecs):
            for b, vb in vecs[i + 1:]:
                if degree.get(a["id"], 0) >= 3 or degree.get(b["id"], 0) >= 3:
                    continue
                if a["topic"] and a["topic"] == b["topic"]:
                    continue
                s = semantic.cosine_sparse(va, vb)
                if s >= 0.45:
                    edges.append({"a": f"fact:{a['id']}", "b": f"fact:{b['id']}", "kind": "related",
                                  "score": round(s, 2)})
                    degree[a["id"]] = degree.get(a["id"], 0) + 1
                    degree[b["id"]] = degree.get(b["id"], 0) + 1
        return {"nodes": nodes, "edges": edges, "categories": CATEGORIES}

    # ---------- экспорт и восстановление ----------
    def export(self) -> dict:
        return {"format": "jarvis-memory", "version": 1, "exported": now_local().isoformat(timespec="seconds"),
                "profile": self.store.profile(), "facts": self.store.all_facts()}

    def import_data(self, data: dict, mode: str = "merge") -> dict:
        """Загрузить память из экспорта. merge — добавить недостающее; replace — заменить все факты
        (перед этим делается копия базы). Секреты пропускаются."""
        if not isinstance(data, dict) or not isinstance(data.get("facts"), list):
            raise ValueError("это не файл памяти Джарвиса (нет списка facts)")
        if mode not in ("merge", "replace"):
            raise ValueError("mode: merge или replace")
        if data["facts"] and not any(isinstance(f, dict) and str(f.get("text") or "").strip() for f in data["facts"]):
            raise ValueError("в файле нет ни одного факта — память не тронута")
        backup = None
        if mode == "replace":
            backup = str(self.store.backup(reason="before-restore"))
            with self.store.tx() as con:
                con.execute("DELETE FROM vectors WHERE kind = 'fact'")
                con.execute("DELETE FROM facts")
        added = skipped = secrets = 0
        for raw in data["facts"]:
            if not isinstance(raw, dict) or not str(raw.get("text") or "").strip():
                skipped += 1
                continue
            text = " ".join(str(raw["text"]).split())
            if find_secret(text):
                secrets += 1
                continue
            cat = raw.get("category") if raw.get("category") in CATEGORIES else ""
            fid, new = self.store.add_fact(text, category=cat or classify(text), topic=clean_topic(str(raw.get("topic") or "")),
                                           source=str(raw.get("source") or "восстановлено")[:120],
                                           priority=min(_int(raw.get("priority"), 1), 2),
                                           expires=str(raw.get("expires") or "")[:10])
            if not new:
                skipped += 1
                continue
            with self.store.tx() as con:
                con.execute("UPDATE facts SET created = ?, uses = ?, important = ?, stale = ? WHERE id = ?",
                            (str(raw.get("created") or now_local().isoformat(timespec="seconds"))[:19],
                             _int(raw.get("uses"), 0), int(bool(raw.get("important"))), int(bool(raw.get("stale"))),
                             fid))
            added += 1
        prof = data.get("profile")
        if isinstance(prof, dict):
            current = self.store.profile()
            values = {k: str(v) for k, v in prof.items() if k in PROFILE_KEYS and v and (mode == "replace" or k not in current)}
            if values:
                self.store.update_profile(**values)
        return {"added": added, "skipped": skipped, "secrets": secrets, "backup": backup}

    def backups(self) -> list[dict]:
        folder = Path(self.store.path).parent / "backups"
        if not folder.is_dir():
            return []
        out = []
        for p in sorted(folder.glob("altron-*.db"), key=lambda p: p.stat().st_mtime, reverse=True):
            st = p.stat()
            out.append({"name": p.name, "size": st.st_size,
                        "modified": dt.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")})
        return out

    def read_backup(self, name: str) -> dict:
        """Память (факты и профиль) из копии базы в data/backups — только чтение копии."""
        folder = (Path(self.store.path).parent / "backups").resolve()
        path = (folder / name).resolve()
        if path.parent != folder or not path.name.startswith("altron-") or path.suffix != ".db" or not path.is_file():
            raise ValueError("нет такой копии")
        con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)  # as_uri: пробелы, # и % в имени папки
        con.row_factory = sqlite3.Row
        try:
            cols = {r[1] for r in con.execute("PRAGMA table_info(facts)")}
            want = [c for c in ("text", "created", "uses", "important", "category", "topic", "source", "priority",
                                "expires", "stale") if c in cols]
            facts = [dict(r) for r in con.execute(f"SELECT {', '.join(want)} FROM facts ORDER BY id")]
            try:
                profile = {r["key"]: r["value"] for r in con.execute("SELECT key, value FROM profile")}
            except sqlite3.DatabaseError:
                profile = {}
        except sqlite3.DatabaseError as e:
            raise ValueError(f"копия повреждена: {e}") from None
        finally:
            con.close()
        return {"format": "jarvis-memory", "version": 1, "facts": facts, "profile": profile}

    # ---------- для окна ----------
    def stats(self) -> dict:
        facts = self.store.all_facts()
        today = now_local().date().isoformat()
        by_cat = {c: 0 for c in CATEGORIES}
        for f in facts:
            by_cat[f["category"] if f["category"] in CATEGORIES else "personal"] += 1
        return {"total": len(facts), "important": sum(1 for f in facts if f["important"]),
                "stale": sum(1 for f in facts if f["stale"]),
                "expired": sum(1 for f in facts if not _alive(f, today)),
                "by_category": by_cat, "auto": self.auto_enabled(), "search": self.sem.mode()}


def describe(f: dict) -> str:
    """Факт одной строкой для модели: номер, дата, категория, источник."""
    bits = [f["created"][:10]]
    if f.get("category") in CATEGORIES:
        bits.append(CATEGORIES[f["category"]].lower())
    if f.get("topic"):
        bits.append(f["topic"])
    if f.get("source"):
        bits.append(f"источник: {f['source']}")
    if f.get("stale"):
        bits.append("устарело")
    if f.get("expires"):
        bits.append(f"хранить до {f['expires'][:10]}")
    return f"#{f['id']} ({', '.join(bits)}): {f['text']}"


def to_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)
