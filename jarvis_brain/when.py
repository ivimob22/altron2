"""Время и числа по-русски: «завтра в полседьмого утра» → дата, и обратно — как это произнести.

Ничего не угадывается молча: если время названо так, что его не понять однозначно (или повтор, которого напоминания
Джарвиса не умеют), parse() бросает WhenError, и напоминание не ставится наугад.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

DAY_NAMES = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
          "ноября", "декабря"]
MONTH_NAMES = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь",
               "ноябрь", "декабрь"]

# ---------- числа словами ----------
_UNITS = {"один": 1, "одну": 1, "одна": 1, "одного": 1, "два": 2, "две": 2, "двух": 2, "три": 3, "трех": 3, "четыре": 4,
          "четырех": 4, "пять": 5, "пяти": 5, "шесть": 6, "шести": 6, "семь": 7, "семи": 7, "восемь": 8, "восьми": 8,
          "девять": 9, "девяти": 9}
_TEENS = {"ноль": 0, "десять": 10, "десяти": 10, "одиннадцать": 11, "одиннадцати": 11, "двенадцать": 12, "двенадцати": 12,
          "тринадцать": 13, "четырнадцать": 14, "пятнадцать": 15, "пятнадцати": 15, "шестнадцать": 16, "семнадцать": 17,
          "восемнадцать": 18, "девятнадцать": 19}
_TENS = {"двадцать": 20, "двадцати": 20, "тридцать": 30, "тридцати": 30, "сорок": 40, "сорока": 40, "пятьдесят": 50,
         "шестьдесят": 60, "семьдесят": 70, "восемьдесят": 80, "девяносто": 90}
_HALF = {"первого": 1, "второго": 2, "третьего": 3, "четвертого": 4, "пятого": 5, "шестого": 6, "седьмого": 7,
         "восьмого": 8, "девятого": 9, "десятого": 10, "одиннадцатого": 11, "двенадцатого": 12}
_ORDINALS = {**_HALF, "тринадцатого": 13, "четырнадцатого": 14, "пятнадцатого": 15, "шестнадцатого": 16,
             "семнадцатого": 17, "восемнадцатого": 18, "девятнадцатого": 19, "двадцатого": 20, "тридцатого": 30,
             **{f"двадцать {k}": 20 + v for k, v in _HALF.items() if v < 10}, "тридцать первого": 31}


def _any(words: dict[str, int]) -> str:
    return "|".join(sorted(words, key=len, reverse=True))


NUM = rf"(?:\d{{1,4}}(?:[.,]5)?|(?:{_any(_TENS)})(?:\s+(?:{_any(_UNITS)}))?|{_any(_TEENS)}|{_any(_UNITS)}|пару|пара)"
_ORD = rf"(?:\d{{1,2}}|{_any(_ORDINALS)})"


def number(text: str) -> float:
    """«25», «двадцать пять», «пару» → число."""
    t = text.strip().replace(",", ".")
    if t[0].isdigit():
        return float(t)
    if t in ("пару", "пара"):
        return 2
    return sum(_TENS.get(w, _TEENS.get(w, _UNITS.get(w, 0))) for w in t.split())


def plural(n: float, one: str, few: str, many: str) -> str:
    if n != int(n):
        return few
    n = abs(int(n))
    if n % 100 in range(11, 15):
        return many
    return one if n % 10 == 1 else few if n % 10 in (2, 3, 4) else many


def count(n: int, one: str, few: str, many: str) -> str:
    return f"{n} {plural(n, one, few, many)}"


def say_time(t: dt.datetime | dt.time, voice: bool = False) -> str:
    """14:05 — для чата, «14 часов 5 минут» — для голоса."""
    if not voice:
        return f"{t.hour}:{t.minute:02d}"
    hours = count(t.hour, "час", "часа", "часов")
    return hours if not t.minute else f"{hours} {count(t.minute, 'минута', 'минуты', 'минут')}"


def say_date(d: dt.date, now: dt.datetime | None = None) -> str:
    """«завтра», «в пятницу, 25 декабря» или «7 марта»."""
    if now is not None:
        days = (d - now.date()).days
        if days in (-1, 0, 1, 2):
            return {-1: "вчера", 0: "сегодня", 1: "завтра", 2: "послезавтра"}[days]
        if 2 < days < 7:
            return f"{_IN_DAY[d.weekday()]}, {d.day} {MONTHS[d.month - 1]}"
        if d.year != now.year:
            return f"{d.day} {MONTHS[d.month - 1]} {d.year} года"
    return f"{d.day} {MONTHS[d.month - 1]}"


_IN_DAY = ["в понедельник", "во вторник", "в среду", "в четверг", "в пятницу", "в субботу", "в воскресенье"]


def say_due(due: dt.datetime, now: dt.datetime, voice: bool = False) -> str:
    return f"{say_date(due.date(), now)} в {say_time(due, voice)}"


# ---------- когда напомнить ----------
class WhenError(ValueError):
    """Время не названо или понять его нельзя. Текст — для человека."""


@dataclass(frozen=True)
class When:
    due: dt.datetime
    repeat: str = "none"              # none | daily | weekly — как у инструмента add_reminder
    relative: bool = False            # «через 20 минут»
    rest: str = ""                    # фраза без слов о времени


_WEEKDAY = [r"понедельник\w*", r"вторник\w*", r"сред[ауы]", r"четверг\w*", r"пятниц\w*", r"суббот\w*", r"воскресень\w*"]
_PART = {"утр": 9, "дн": 13, "обед": 13, "вечер": 19, "ноч": 23}
_CLOCK_PART = r"(утра|утром|дня|днем|вечера|вечером|ночи|ночью)"
_ALARM = re.compile(r"будильник|разбуди|подними|проспать|\bвстать|\bвстава|просну")
_UNSUPPORTED = re.compile(r"\bкажд\w+\s+(?:час|минут|месяц|год|\d|втор|треть|будн|выходн|раб)|ежечасн|ежемесячн|ежегодн|"
                          r"\bпо\s+(?:утрам|вечерам|ночам|будням|выходным|понедельникам|вторникам|средам|четвергам|"
                          r"пятницам|субботам|воскресеньям)\b")
_LEFT = re.compile(rf"\bчерез\b|\bпозже\b|\bраньше\b|\bспустя\b|\bкажд\w+|\bвыходны|\bчисл[ао]\b|\bнедел|\bмесяц|\b(?:{'|'.join(MONTHS)})\b|"
                   r"\d{1,2}[:.]\d\d|\bполудн|\bк\s+\d")


class _Text:
    """Фраза, из которой по кусочкам вынимаются слова о времени."""

    def __init__(self, text: str):
        self.raw = text
        self.low = text.lower().replace("ё", "е")     # длина та же: позиции совпадают с исходной фразой

    def take(self, pattern: str) -> re.Match[str] | None:
        m = re.search(pattern, self.low)
        if m:
            a, b = m.span()
            self.raw = f"{self.raw[:a]} {self.raw[b:]}"
            self.low = f"{self.low[:a]} {self.low[b:]}"
        return m


_UNIT = r"(сек\w*|мин(?:ут\w*)?|час\w*|дн\w+|день|сут\w+|недел\w+)"
_MINUTES = {"с": 1 / 60, "м": 1.0, "ч": 60.0, "д": 1440.0, "су": 1440.0, "н": 10080.0}


def _unit(word: str) -> float:
    return _MINUTES["су"] if word.startswith("су") else _MINUTES[word[0]]


def _duration(t: _Text, lead: str) -> float | None:
    """Промежуток после слова lead («через», «на») в минутах."""
    if t.take(rf"{lead}полчас[аик]?\w*"):
        return 30
    if t.take(rf"{lead}полтор[аы]\s+час\w*"):
        return 90
    if t.take(rf"{lead}полтор[аы]\s+минут\w*"):
        return 1.5
    if t.take(rf"{lead}четверть\s+часа"):
        return 15
    m = t.take(rf"{lead}(?:({NUM})\s*)?час(?:а|ов|ик|ика)?\s+(?:и\s+)?({NUM})\s*мин\w*")
    if m:
        return (number(m[1]) if m[1] else 1) * 60 + number(m[2])
    m = t.take(rf"{lead}(?:({NUM})\s*)?(?:часа\s+полтора|{_UNIT})\b(?!\s+(?:дня|ночи|утра|вечера))")
    if m and m[2]:
        return (number(m[1]) if m[1] else 1) * _unit(m[2])
    return None


def _clock(t: _Text) -> tuple[int, int, str] | None:
    """Время по часам: (час, минуты, часть суток словом или пусто)."""
    if t.take(r"\b(?:в|к|на)\s+полдень\b|\bв\s+12\s+дня\b"):
        return 12, 0, "дня"
    if t.take(r"\b(?:в|к|на)\s+полночь\b|\bв\s+12\s+ночи\b"):
        return 0, 0, "ночи"
    part = rf"(?:\s+{_CLOCK_PART})?"
    m = t.take(rf"\b(?:в|к|на)\s+пол(?:овин[уе]\s+)?({_any(_HALF)})\b{part}")
    if m:
        return (_HALF[m[1]] - 1) or 12, 30, m[2] or ""
    m = t.take(rf"\b(?:(?:в|к|на)\s+)?без\s+({NUM}|четверти)(?:\s+минут)?\s+({NUM}|час)\b{part}")
    if m:
        hour = 1 if m[2] == "час" else int(number(m[2]))
        return (hour - 1) or 12, 60 - (15 if m[1] == "четверти" else int(number(m[1]))), m[3] or ""
    m = t.take(rf"\b(?:(?:в|к|на)\s+)?(\d{{1,2}})(?::|\.|\s)([0-5]\d)\b(?!\s*(?:минут|час|\.))(?:\s*час\w*)?{part}")
    if m:
        return int(m[1]), int(m[2]), m[3] or ""
    m = t.take(rf"\b(?:в|к|на)\s+({NUM})\s+час(?:а|ов)?\s+(?:и\s+)?({NUM})(?:\s*мин\w*)?\b{part}")
    if m:
        return int(number(m[1])), int(number(m[2])), m[3] or ""
    m = t.take(rf"\b(?:в|к|на)\s+час\b(?:\s+(дня|ночи))?")
    if m:
        return 1, 0, m[1] or "дня"
    m = t.take(rf"\b(?:в|к|на)\s+({_any(_TENS)}|{_any(_TEENS)}|{_any(_UNITS)})\s+({_any(_TENS)})(?:\s+минут\w*)?\b{part}")
    if m and number(m[1]) < 24:
        return int(number(m[1])), int(number(m[2])), m[3] or ""
    m = t.take(rf"\b(?:в|к|на)\s+({NUM})\s*час(?:а|ов)?\b{part}")
    if not m:
        m = t.take(rf"\b(?:в|к|на)\s+({NUM})\b(?!\s*(?:мин|сек|час|день|дней|сут|недел|числ|{'|'.join(MONTHS)})){part}")
    if m:
        return int(number(m[1])), 0, m[2] or ""
    m = t.take(rf"\b({NUM})(?:\s+час\w*)?\s+(утра|вечера|дня|ночи)\b")
    if m:
        return int(number(m[1])), 0, m[2]
    return None


def _date(t: _Text, now: dt.datetime) -> dt.date | None:
    today = now.date()
    for word, days in (("послезавтра", 2), ("завтра", 1), ("сегодня", 0)):
        if t.take(rf"\b(?:на\s+)?{word}(?:шн\w+\s+день)?\b"):
            return today + dt.timedelta(days=days)
    for i, name in enumerate(_WEEKDAY):
        if t.take(rf"\b(?:в|во|на|к)\s+(?:эт\w+\s+|следующ\w+\s+|ближайш\w+\s+)?{name}\b"):
            return today + dt.timedelta(days=(i - today.weekday()) % 7 or 7)
    m = t.take(rf"\b(?:на\s+)?({_ORD})\s+({'|'.join(MONTHS)})\b")
    if m:
        day, month = int(m[1]) if m[1].isdigit() else _ORDINALS[m[1]], MONTHS.index(m[2]) + 1
        try:
            d = dt.date(today.year, month, day)
            return d if d >= today else dt.date(today.year + 1, month, day)
        except ValueError:
            raise WhenError("такой даты нет в календаре") from None
    return None


def _repeat(t: _Text) -> tuple[str, int | None, str]:
    """(повтор, день недели, часть суток)."""
    if t.take(r"\bкажд\w+\s+день\b|\bежедневно\b"):
        return "daily", None, ""
    m = t.take(r"\bкажд\w+\s+(утро|вечер|ночь)\b")
    if m:
        return "daily", None, {"утро": "утр", "вечер": "вечер", "ночь": "ноч"}[m[1]]
    for i, name in enumerate(_WEEKDAY):
        if t.take(rf"\bкажд\w+\s+{name}\b"):
            return "weekly", i, ""
    if t.take(r"\bкажд\w+\s+неделю\b|\bеженедельно\b"):
        return "weekly", None, ""
    return "none", None, ""


def parse(text: str, now: dt.datetime) -> When:
    """Когда напомнить. now — местное время. WhenError — время не названо или не понято."""
    t = _Text(text)
    alarm = bool(_ALARM.search(t.low))
    if _UNSUPPORTED.search(t.low):
        raise WhenError("такой повтор я не умею: только каждый день или каждую неделю")
    repeat, weekday, part = _repeat(t)
    lead = r"\bчерез\s+"
    minutes = _duration(t, lead)
    if minutes is None and re.search(r"таймер|засеки|засечь", t.low):
        minutes = _duration(t, r"\b(?:на\s+)?")
    if minutes is not None:
        if repeat != "none" or minutes <= 0:
            raise WhenError("не понял, когда напомнить")
        # «Через три дня в 10»: дни — это дата, а время — отдельно.
        if minutes >= 1440 and (clock := _clock(t)):
            day = now.date() + dt.timedelta(minutes=minutes)
            return When(_at(clock, day, now, alarm), rest=_rest(t))
        return When((now + dt.timedelta(minutes=minutes)).replace(microsecond=0), relative=True, rest=_rest(t))

    day = _date(t, now)
    alarm = alarm or repeat != "none"                 # «каждый день в 10» — это утро, даже если сейчас день
    if weekday is not None:
        day = now.date() + dt.timedelta(days=(weekday - now.weekday()) % 7)
    clock = _clock(t)
    m = t.take(r"\b(утром|вечером|ночью|днем|в\s+обед|после\s+обеда|на\s+(?:утро|вечер|ночь|обед))\b")
    if m and not part:
        part = next(k for k in ("обед", "утр", "вечер", "ноч", "дн") if k in m[1])
    if clock is None:
        if part:
            clock = (_PART[part], 0, "")
        elif day is not None and repeat == "none":
            raise WhenError("день понял, а время — нет")
        else:
            raise WhenError("время не названо")
        due = _at((clock[0], 0, "24"), day, now, alarm)
    else:
        words = {"утр": "утра", "вечер": "вечера", "ноч": "ночи", "дн": "дня", "обед": "дня"}
        due = _at((clock[0], clock[1], clock[2] or words.get(part, "")), day, now, alarm)
    if weekday is not None and due <= now:
        due += dt.timedelta(days=7)
    if due <= now:
        raise WhenError(f"это время уже прошло: {say_due(due, now)}")
    return When(due, repeat=repeat, rest=_rest(t))


def _at(clock: tuple[int, int, str], day: dt.date | None, now: dt.datetime, alarm: bool) -> dt.datetime:
    hour, minute, part = clock
    if not (0 <= hour <= 24 and 0 <= minute < 60):
        raise WhenError("такого времени не бывает")
    hour %= 24
    sure = part == "24" or hour > 12 or hour == 0
    if part.startswith(("вечер", "дн")) and hour < 12:
        hour, sure = hour + 12, True
    elif part.startswith(("утр", "ноч")):
        hour, sure = (0 if hour == 12 else hour), True
        if part.startswith("ноч") and 9 <= hour <= 11:
            hour += 12
    if not sure and alarm:
        sure = True                                   # «будильник на 7» — это утро
    base = day or now.date()

    def when(h: int, d: dt.date) -> dt.datetime:
        return dt.datetime.combine(d, dt.time(h % 24, minute))
    if sure:
        due = when(hour, base)
        # «Напомни в 9 утра», когда уже день, — значит, завтра; после «сегодня» день не меняется.
        return due if day is not None or due > now else due + dt.timedelta(days=1)
    # Час без «утра» и «вечера»: ближайшее время, когда люди не спят (с 7 до 23).
    waking = [h for h in (hour, hour + 12) if 7 <= h % 24 <= 23]
    if base == now.date():
        for h in waking:
            if when(h, base) > now:
                return when(h, base)
        if day is not None:
            return when(waking[-1], base)
        base += dt.timedelta(days=1)
    return when(waking[0], base)


def _rest(t: _Text) -> str:
    if _LEFT.search(t.low):
        raise WhenError("не понял время целиком")
    return " ".join(t.raw.split())
