"""Текст → признаки для нейросети. Одинаково при обучении и в работе, поэтому без PyTorch и numpy.

Фраза делится на слова, слово — на буквенные куски по 3–5 букв. Так сеть узнаёт «погода», «погоду» и «погодка»
как родственные слова и терпит опечатки и ошибки распознавания речи. Кусок превращается в номер строки таблицы
векторов хешем (crc32): словарь хранить не нужно, а новые слова не меняют размер модели.
"""
from __future__ import annotations

import re
import zlib
from functools import lru_cache

WAKE_WORDS = {"джарвис", "джервис", "жарвис", "джарвиз", "джарвес", "ярвис", "jarvis"}
MAX_WORDS = 32          # длиннее команды не бывают: остальное — рассказ, его начало уже всё говорит
MAX_WORD_CHARS = 24
NGRAMS = (3, 4, 5)
_TOKEN = re.compile(r"[^\W\d_]+|\d+")


def clean(text: str) -> str:
    """Строчные буквы, «ё» → «е», лишние пробелы убраны. Знаки остаются: из этого текста берутся параметры."""
    return " ".join(str(text or "").lower().replace("ё", "е").split())


def words(text: str) -> list[str]:
    """Слова фразы без обращения «Джарвис» в начале и в конце. Числа заменяются на «0»: важно, что число есть."""
    out = ["0" if t.isdigit() else t[:MAX_WORD_CHARS] for t in _TOKEN.findall(clean(text))]
    while out and out[0] in WAKE_WORDS:
        out.pop(0)
    while out and out[-1] in WAKE_WORDS:
        out.pop()
    return out[:MAX_WORDS]


def key(text: str) -> str:
    """Одинаковые для сети фразы дают один ключ: «Джарвис, открой браузер!» и «открой браузер»."""
    return " ".join(words(text))


@lru_cache(maxsize=20_000)
def word_features(word: str, buckets: int) -> tuple[int, ...]:
    """Номера строк таблицы векторов для слова: само слово и его буквенные куски. 0 занят под «пусто»."""
    w = f"<{word}>"
    parts = {w}
    for n in NGRAMS:
        parts.update(w[i:i + n] for i in range(len(w) - n + 1))
    return tuple(sorted({zlib.crc32(p.encode("utf-8")) % (buckets - 1) + 1 for p in parts}))


def featurize(text: str, buckets: int) -> list[tuple[int, ...]]:
    """Фраза → признаки каждого слова."""
    return [word_features(w, buckets) for w in words(text)]
