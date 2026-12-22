"""Поиск по смыслу для памяти и документов.

Два уровня, оба работают на этом компьютере:
  builtin — встроенный, без моделей и без сети: сравнение «отпечатков» текста (основы слов,
            буквенные триграммы и словарь близких понятий: «кошка» ≈ «питомец», «машина» ≈
            «автомобиль»). Находит другие формы слов, опечатки и близкие по теме фразы,
            но это не настоящее понимание смысла;
  ollama  — векторы смысла (embeddings) от модели в своей Ollama, например bge-m3 или
            nomic-embed-text. Модель выбирает хозяин в разделе «Память»; Джарвис её не скачивает.
            Векторы считаются один раз и хранятся в базе (таблица vectors), запрос — одно обращение
            к Ollama. Если Ollama не отвечает, поиск сам переходит на встроенный уровень.

Итоговая оценка — смесь: слова (FTS5) + встроенное сходство + смысл Ollama (если включён).
"""
from __future__ import annotations

import array
import hashlib
import math
import re
import threading
import zlib
from typing import Any, Callable, Iterable

SETTING = "embed_model"          # модель Ollama для векторов смысла (пусто — только встроенный поиск)
_WORD = re.compile(r"[\w-]+", re.UNICODE)
STOP = set("""и в во на не что это как а но или да нет у к ко с со по о об от до из за для про при же ли бы
то так там тут его её ее их он она оно они мы вы ты я мне меня мой моя мое моё мои твой твоя ваш ваша
хозяин хозяина хозяину хозяином хозяине the a an of to in on is are was be and or for with at by it this
that my your his her their our какой какая какое какие каков где когда кто куда откуда сколько почему
зачем чей чья чьё был была было были есть будет знаешь помнишь скажи расскажи what where when who which how
why do does did""".split())

# Близкие понятия: слово из группы добавляет к отпечатку общий признак группы. Основы — первые
# буквы слова (как в search_terms), поэтому группы ловят и падежи.
CONCEPTS: list[tuple[str, ...]] = [
    ("кошк", "кош", "кот", "котён", "котя", "питом", "собак", "пёс", "пес", "щенок", "щенк", "животн", "cat", "dog", "pet"),
    ("машин", "автомоб", "авто", "тачк", "car", "vehicle"),
    ("работ", "должност", "профес", "служб", "офис", "компан", "начальн", "коллег", "job", "work", "office"),
    ("живёт", "живет", "жив", "прожив", "город", "адрес", "переех", "квартир", "дом", "live", "city", "home"),
    ("любит", "любл", "нравит", "предпоч", "обожа", "любим", "like", "love", "prefer", "favorite"),
    ("не люб", "ненавид", "терпет", "не нрав", "избега", "hate", "dislike"),
    ("аллерг", "болезн", "болит", "здоров", "врач", "лекарс", "таблет", "allerg", "health", "doctor"),
    ("съел", "кушат", "еда", "еду", "пищ", "блюд", "кухн", "готов", "завтр", "обед", "ужин", "кофе", "чай", "food", "eat"),
    ("жена", "жены", "жене", "муж", "супруг", "wife", "husband", "spouse"),
    ("сын", "доч", "ребён", "ребен", "дет", "child", "son", "daughter", "kid"),
    ("мама", "мать", "папа", "отец", "родит", "брат", "сестр", "бабушк", "дедушк", "семь", "родн", "family",
     "mother", "father", "parent", "brother", "sister"),
    ("друг", "подруг", "приятел", "товарищ", "friend"),
    ("день рожд", "родил", "рождени", "birthday", "born"),
    ("проект", "разработ", "фича", "функци", "релиз", "версия", "версии", "project", "release", "feature"),
    ("задач", "дело", "дела", "todo", "сделат", "план", "deadline", "дедлайн", "срок", "task"),
    ("встреч", "событ", "мероприят", "свадьб", "поездк", "отпуск", "праздн", "event", "meeting", "trip"),
    ("компьют", "ноутбук", "пк", "видеокарт", "процесс", "памят", "диск", "rtx", "gpu", "cpu", "computer", "pc"),
    ("программ", "код", "python", "питон", "javascript", "скрипт", "сервер", "баз", "sql", "git", "code"),
    ("ошибк", "сбой", "баг", "не работ", "падает", "краш", "error", "bug", "crash", "exception"),
    ("язык", "русск", "английск", "казахск", "узбекск", "english", "russian", "language"),
    ("музык", "песн", "слуша", "гитар", "spotify", "music", "song"),
    ("спорт", "футбол", "трениров", "зал", "бег", "плаван", "хокке", "sport", "football", "gym"),
    ("фильм", "кино", "сериал", "смотр", "movie", "film", "series"),
    ("игр", "steam", "game", "gaming"),
    ("книг", "чита", "роман", "book", "read"),
    ("учёб", "учеб", "универ", "школ", "курс", "экзам", "study", "school", "university"),
    ("деньг", "зарплат", "бюджет", "цен", "стоим", "рубл", "доллар", "тенге", "money", "salary", "budget", "price"),
    ("телефон", "смартфон", "iphone", "android", "phone"),
    ("погод", "дожд", "снег", "холод", "жар", "weather"),
    ("имя", "зовут", "звать", "назыв", "name", "called"),
]
_PHRASES = [(stem, i) for i, group in enumerate(CONCEPTS) for stem in group if " " in stem]
_STEMS = [(stem, i) for i, group in enumerate(CONCEPTS) for stem in group if " " not in stem]


def concepts(low_words: list[str], low_text: str) -> set[int]:
    """Номера групп близких понятий в тексте. Короткая основа (до 3 букв) — только у короткого слова:
    «кот», «кота», «котом», но не «который»."""
    found = {i for stem, i in _PHRASES if " " + stem in " " + low_text}
    for w in low_words:
        for stem, i in _STEMS:
            if w.startswith(stem) and (len(stem) > 3 or len(w) <= len(stem) + 2):
                found.add(i)
    return found


_LAT = {"a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф", "g": "г", "h": "х", "i": "и", "j": "дж",
        "k": "к", "l": "л", "m": "м", "n": "н", "o": "о", "p": "п", "q": "к", "r": "р", "s": "с", "t": "т", "u": "у",
        "v": "в", "w": "в", "x": "кс", "y": "й", "z": "з"}


def _norm(text: str) -> str:
    return text.lower().replace("ё", "е")


def _translit(word: str) -> str:
    """Латиница → кириллица по звучанию (грубо): «altron» и «Альтрон» получают общие признаки."""
    return "".join(_LAT.get(ch, ch) for ch in word)


def _stem(word: str) -> str:
    return word if len(word) <= 4 else word[: max(4, len(word) - 2)]


def _h(feature: str) -> int:
    return zlib.crc32(feature.encode("utf-8"))


def features(text: str) -> dict[int, float]:
    """Отпечаток текста: основы слов (вес 1), триграммы букв (0,35) и понятия (0,8), нормированный."""
    low = _norm(text)
    vec: dict[int, float] = {}

    def add(f: str, w: float) -> None:
        k = _h(f)
        vec[k] = vec.get(k, 0.0) + w

    words = [w.strip("-_") for w in _WORD.findall(low)]
    for w in words:
        if not w or w in STOP or (len(w) < 3 and not w.isdigit()):
            continue
        if re.fullmatch(r"[a-z]+", w) and len(w) >= 3:
            w = _translit(w)
        w = w.replace("ь", "").replace("ъ", "")
        add("w:" + _stem(w), 1.0)
        if len(w) >= 5:
            add("p:" + w[:5], 0.7)
        padded = f" {w} "
        for i in range(len(padded) - 2):
            add("t:" + padded[i:i + 3], 0.35)
    for group in concepts(words, low):
        add(f"c:{group}", 0.8)
    norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
    return {k: v / norm for k, v in vec.items()}


def cosine_sparse(a: dict[int, float], b: dict[int, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(v * b.get(k, 0.0) for k, v in a.items())


def cosine(a: list[float] | array.array, b: list[float] | array.array) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


def similarity(a: str, b: str) -> float:
    """Насколько похожи два текста по встроенному отпечатку: 0 — ничего общего, 1 — одно и то же."""
    return cosine_sparse(features(a), features(b))


class _FeatureCache:
    """Отпечатки последних текстов (поиск по памяти считает их для всех фактов — это быстро, но не бесплатно)."""

    def __init__(self, size: int = 5000):
        self.size = size
        self.data: dict[str, dict[int, float]] = {}
        self.lock = threading.Lock()

    def get(self, text: str) -> dict[int, float]:
        with self.lock:
            hit = self.data.get(text)
        if hit is not None:
            return hit
        vec = features(text)
        with self.lock:
            if len(self.data) >= self.size:
                self.data.clear()
            self.data[text] = vec
        return vec


CACHE = _FeatureCache()


def _sig(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def _pack(vec: list[float]) -> bytes:
    return array.array("f", vec).tobytes()


def _unpack(blob: bytes) -> array.array:
    a = array.array("f")
    a.frombytes(blob)
    return a


class Semantic:
    """Оценка сходства запроса с набором текстов (факты, фрагменты документов).

    store — база Джарвиса, settings — функция, возвращающая (адрес Ollama, модель, ключ) или None,
    request — HTTP-запрос (providers.request_json; в тестах — подмена)."""

    def __init__(self, store: Any, settings: Callable[[], tuple[str, str, str] | None],
                 request: Callable[..., Any] | None = None):
        self.store = store
        self._settings = settings
        self._request = request
        self.last_error = ""

    # ---------- какой уровень работает ----------
    def ollama(self) -> tuple[str, str, str] | None:
        try:
            s = self._settings()
        except Exception:  # noqa: BLE001
            return None
        return s if s and s[1] else None

    def allowed(self, kind: str) -> bool:
        """Можно ли отправить тексты этой Ollama. Документы на чужой сервер — только с «Разрешать всегда»."""
        from .providers import is_local_url, ollama_base  # noqa: PLC0415

        s = self.ollama()
        return bool(s) and (kind != "chunk" or is_local_url(ollama_base(s[0]))
                            or self.store.get_setting("docs_external", "ask") == "always")

    def mode(self) -> dict:
        s = self.ollama()
        if s:
            return {"kind": "ollama", "model": s[1], "error": self.last_error,
                    "label": f"по смыслу: {s[1]} в Ollama" + (" (сейчас недоступна — встроенный)" if self.last_error else "")}
        return {"kind": "builtin", "model": "", "error": "",
                "label": "встроенный: формы слов, опечатки и близкие понятия"}

    # ---------- векторы Ollama ----------
    def _embed(self, texts: list[str]) -> list[list[float]]:
        from . import providers  # noqa: PLC0415 — providers тянет tools, а tools — нас

        s = self.ollama()
        if not s:
            return []
        url, model, key = s
        request = self._request or providers.request_json
        base = providers.ollama_base(url)
        out: list[list[float]] = []
        for i in range(0, len(texts), 32):
            batch = [t[:4000] for t in texts[i:i + 32]]
            try:
                data = request("POST", f"{base}/api/embed", {"Authorization": f"Bearer {key}"} if key else {},
                               {"model": model, "input": batch, "truncate": True})
            except Exception as e:  # noqa: BLE001
                raise providers.explain_ollama(base, model, e) from None
            embs = data.get("embeddings") if isinstance(data, dict) else None
            if not isinstance(embs, list) or len(embs) != len(batch):
                raise providers.ProviderError(f"Модель {model} не вернула векторы — это модель для текста, а не для "
                                              "векторов? Нужна модель embeddings, например bge-m3 или nomic-embed-text.")
            out += [[float(x) for x in e] for e in embs]
        return out

    def vectors(self, kind: str, items: list[tuple[int, str]]) -> dict[int, array.array]:
        """Векторы Ollama для (ref, текст): из базы, а недостающие (или устаревшие) — посчитать и сохранить."""
        s = self.ollama()
        if not s or not items:
            return {}
        model = s[1]
        refs = [r for r, _ in items]
        have: dict[int, tuple[str, array.array]] = {}
        for i in range(0, len(refs), 500):
            part = refs[i:i + 500]
            marks = ",".join("?" * len(part))
            for row in self.store.rows(f"SELECT ref, sig, vec FROM vectors WHERE kind = ? AND model = ? AND ref IN ({marks})",
                                       (kind, model, *part)):
                have[row["ref"]] = (row["sig"], _unpack(row["vec"]))
        out: dict[int, array.array] = {}
        missing: list[tuple[int, str]] = []
        for ref, text in items:
            sig = _sig(text)
            hit = have.get(ref)
            if hit and hit[0] == sig:
                out[ref] = hit[1]
            else:
                missing.append((ref, text))
        if missing:
            embs = self._embed([t for _, t in missing])
            with self.store.tx() as con:
                for (ref, text), vec in zip(missing, embs):
                    con.execute("INSERT INTO vectors(kind, ref, model, sig, vec) VALUES (?, ?, ?, ?, ?) "
                                "ON CONFLICT(kind, ref, model) DO UPDATE SET sig = excluded.sig, vec = excluded.vec",
                                (kind, ref, model, _sig(text), _pack(vec)))
                    out[ref] = array.array("f", vec)
        return out

    # ---------- оценка ----------
    def rank(self, query: str, items: Iterable[tuple[int, str]], kind: str = "fact",
             boost: dict[int, float] | None = None, min_score: float = 0.12) -> list[tuple[int, float]]:
        """[(ref, оценка)] по убыванию. boost — добавка за совпадение слов (FTS5)."""
        items = list(items)
        if not items or not query.strip():
            return []
        qf = features(query)
        scores = {ref: cosine_sparse(qf, CACHE.get(text)) for ref, text in items}
        dense: dict[int, float] = {}
        if self.allowed(kind):
            try:
                qv = self._embed([query])
                vecs = self.vectors(kind, items)
                if qv:
                    dense = {ref: cosine(qv[0], v) for ref, v in vecs.items()}
                self.last_error = ""
            except Exception as e:  # noqa: BLE001 — Ollama выключена: остаётся встроенный поиск
                self.last_error = getattr(e, "message", str(e))
        out = []
        for ref, _ in items:
            s = scores.get(ref, 0.0)
            if dense:
                # смысловые векторы обычно дают 0,3–0,5 даже чужим текстам: шкалу сдвигаем
                d = max(0.0, (dense.get(ref, 0.0) - 0.35) / 0.65)
                s = 0.4 * s + 0.6 * d
            s += (boost or {}).get(ref, 0.0)
            if s >= min_score:
                out.append((ref, round(s, 4)))
        out.sort(key=lambda x: -x[1])
        return out


_instances: dict[int, Semantic] = {}
_lock = threading.Lock()


def for_store(cfg: Any, store: Any, request: Callable[..., Any] | None = None) -> Semantic:
    """Один Semantic на базу. Модель векторов — из раздела «Память» (база), адрес Ollama — как у мозга."""
    with _lock:
        sem = _instances.get(id(store))
        if sem is None or sem.store is not store:
            sem = Semantic(store, lambda: embed_settings(cfg, store), request)
            _instances[id(store)] = sem
        elif request is not None:
            sem._request = request
        return sem


def embed_settings(cfg: Any, store: Any) -> tuple[str, str, str] | None:
    model = store.get_setting(SETTING, "").strip()
    if not model:
        return None
    url = store.get_setting("ollama_url", "") or str(cfg.get("ollama_url") or "") or "http://127.0.0.1:11434"
    return url, model, cfg.provider_key("ollama")
