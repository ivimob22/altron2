"""Что Джарвис делает по каждому намерению.

Действие — это генератор: он отдаёт Call(инструмент, параметры), получает (результат, ошибка ли) и в конце возвращает
ответ хозяину. Сам он ничего не запускает: вызовы выполняет Brain через altron.tools.run_tool — ту же систему
инструментов, что и у больших моделей, с её проверкой параметров, «Стоп» и вопросом «Разрешить?». Инструмент не из
списка ALLOWED не выполнится, что бы ни ответила нейросеть.

Если команду нельзя выполнить уверенно (не хватает параметра, в фразе две просьбы), действие бросает Handoff:
в режиме Hybrid ответит большая модель, а в MiniBrain Only Джарвис скажет Handoff.say.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Generator

from altron import apps as apps_mod

from . import slots, when
from .slots import low

# Инструменты, которые вообще доступны MiniBrain. Удаления, нажатия кнопок и записи файлов здесь нет.
ALLOWED = {"open_url", "open_app", "open_file", "window_action", "list_windows", "documents", "get_weather", "system_info",
           "add_reminder", "list_reminders", "task", "remember", "open_windows_settings"}
# Из них — для своих команд хозяина (действие с заранее заданными параметрами).
CUSTOM = ("open_url", "open_app", "open_file", "open_windows_settings", "window_action", "documents", "get_weather",
          "system_info", "list_reminders", "add_reminder", "task")
TASK_ACTIONS = {"add", "list"}           # удалить или отметить дело своей командой нельзя
MAX_CALLS = 6


@dataclass(frozen=True)
class Call:
    tool: str
    args: dict[str, Any] = field(default_factory=dict)


class Handoff(Exception):
    """MiniBrain сам не справится: пусть ответит большая модель. say — что сказать, если её нет."""

    def __init__(self, reason: str, say: str):
        super().__init__(reason)
        self.reason, self.say = reason, say


Plan = Generator[Call, tuple[str, bool], str]


@dataclass
class Env:
    """Что нужно действию, кроме самой фразы."""
    text: str
    now: dt.datetime
    voice: bool = False                       # ответ будет озвучен
    strict: bool = False                      # есть кому передать фразу: сомнения решает большая модель
    local: bool = True                        # просят с этого компьютера, а не из Telegram
    web_answers: bool = False                 # большая модель сама ищет в интернете и ответит словами
    config: dict[str, Any] = field(default_factory=dict)
    apps: Callable[[], list] = list           # программы на компьютере


# ---------- ответы ----------
def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def problem(out: str, what: str = "") -> str:
    """Ошибка инструмента человеческими словами: без подсказок, которые написаны для модели."""
    if out.startswith("Сбой инструмента"):
        net = any(x in out for x in ("URLError", "Timeout", "ConnectionError", "HTTPError", "gaierror", "RemoteDisconnected"))
        return f"{what or 'Не получилось'}: {'нет связи с интернетом или сервис не отвечает' if net else 'внутренняя ошибка инструмента'}."
    text = re.sub(r"^не выполнено:\s*", "", out)
    text = re.split(r"\.\s+(?=[А-ЯA-Z])", text)[0]
    text = re.split(r"\s+—\s+спроси|\s+или передай|\. Посмотри", text)[0].strip(" .")
    return f"{what or 'Не получилось'}: {text}."


def refused(out: str) -> bool:
    return out.startswith("не выполнено") or "остановил ответ" in out


def _listing(items: list[str], voice: bool, limit: int = 5) -> str:
    """Короткий список: через точку с запятой для голоса, строками — в окне."""
    limit = limit if voice else 20
    more = len(items) - limit
    tail = f" и ещё {more}" if more > 0 else ""
    if voice or len(items) == 1:
        return "; ".join(items[:limit]) + tail
    return "\n" + "\n".join(f"— {x}" for x in items[:limit]) + (f"\n…{tail}" if tail else "")


# ---------- действия ----------
def open_browser(env: Env) -> Plan:
    t = low(env.text)
    named = slots.site(env.text)
    if named and not re.search(r"гугл\w*\s+(?:хром|браузер)|яндекс\w*\s+браузер", t):
        return (yield from _open_site(*named))
    app = re.search(r"хром\w*|опер[ауеы]|файрфокс\w*|мозил\w+|эдж\w*|chrome|firefox|opera|edge|яндекс\w*\s+браузер\w*|сафари", t)
    if app:
        return (yield from _open_program(env, app[0]))
    if re.search(r"инкогнито|приватн", t):
        raise Handoff("особый режим браузера", "Открыть браузер в режиме инкогнито я не умею — только обычное окно.")
    out, err = yield Call("open_url", {"url": str(env.config.get("home_page") or "https://www.google.com")})
    return problem(out) if err else "Открываю браузер."


def _open_site(title: str, url: str) -> Plan:
    out, err = yield Call("open_url", {"url": url})
    return problem(out) if err else f"Открываю {title}."


def _open_program(env: Env, name: str) -> Plan:
    """Программа ищется среди установленных; называется она так, как в системе."""
    installed = env.apps()
    similar: list = []
    for form in slots.nominatives(name):
        app, near = apps_mod.find(installed, form)
        if app is not None:
            out, err = yield Call("open_app", {"name": app.name})
            return problem(out) if err else f"Открываю {app.name}."
        similar = similar or near
    named = slots.site(name)
    if named:                                    # программы нет, но есть сайт: «запусти ютуб»
        return (yield from _open_site(*named))
    if similar:
        names = ", ".join(a.name for a in similar[:4])
        raise Handoff("подходит несколько программ", f"Под «{name}» подходит несколько программ: {names}. Какую открыть?")
    raise Handoff("нет такой программы", f"Не нашёл на компьютере программу «{name}».")


def open_application(env: Env) -> Plan:
    name = slots.target(env.text)
    if not name:
        raise Handoff("программа не названа", "Какую программу открыть?")
    if name in ("браузер", "интернет"):
        return (yield from open_browser(env))
    return (yield from _open_program(env, name))


def open_website(env: Env) -> Plan:
    named = slots.site(env.text)
    if named:
        # «Открой телеграм»: если программа установлена, нужна она, а не сайт (когда «сайт» не сказано прямо).
        if named[0] in ("Discord", "Telegram Web", "Spotify", "Claude", "ChatGPT") and not re.search(
                r"сайт|веб|браузер|страниц|вкладк|\.\w{2,}", low(env.text)):
            app, _ = apps_mod.find(env.apps(), slots.target(env.text))
            if app is not None:
                return (yield from _open_program(env, slots.target(env.text)))
        return (yield from _open_site(*named))
    name = slots.target(env.text)
    if not name:
        raise Handoff("сайт не назван", "Какой сайт открыть?")
    app, _ = apps_mod.find(env.apps(), name)
    if app is not None:
        return (yield from _open_program(env, name))
    raise Handoff("незнакомый сайт", f"Не знаю адрес сайта «{name}». Можно назвать его целиком, например habr.com.")


def close_window(env: Env) -> Plan:
    name = slots.target(env.text)
    if re.search(r"\bвсе\b", low(env.text)):
        raise Handoff("закрыть сразу всё", "Закрывать всё сразу я не буду. Какое окно закрыть?")
    if not name:
        raise Handoff("окно не названо", "Какое окно закрыть?")
    out, err = yield Call("list_windows")
    if err:
        return problem(out)
    # Строки «#123: Заголовок — программа.exe (активное)». Ищется по имени программы и частям заголовка.
    windows: list[tuple[str, str]] = []
    names: list[apps_mod.App] = []
    for line in out.splitlines():
        m = re.match(r"#(\d+): (.*?)(?: — ([^—]+?\.exe))?(?: \((?:активное|свёрнуто)\))*$", line, re.I)
        if not m:
            continue
        windows.append((m[1], m[2]))
        parts = [m[3].rsplit(".", 1)[0]] if m[3] else []
        parts += [p for p in re.split(r"\s+[-–—|]\s+", m[2]) if p]
        names += [apps_mod.App(p, m[1], "window") for p in dict.fromkeys(parts)]
    if "браузер" in name:
        found = [a for a in names if re.search(r"chrome|firefox|msedge|opera|browser|safari|vivaldi|brave", a.name, re.I)]
    else:
        found = []
        for form in slots.nominatives(name):
            best, similar = apps_mod.find(names, form)
            found = [a for a in names if best and a.name == best.name] or similar
            if found:
                break
    handles = list(dict.fromkeys(a.target for a in found))
    if not handles:
        say = f"Открытого окна «{name}» не вижу."
        if env.strict:                       # «закрой шкаф»: возможно, просили вовсе не об окне
            raise Handoff("такого окна нет", say)
        return say
    if len(handles) > 1:
        titles = "; ".join(t for h, t in windows if h in handles[:4])
        raise Handoff("подходит несколько окон", f"Подходит несколько окон: {titles}. Какое закрыть?")
    out, err = yield Call("window_action", {"window": f"#{handles[0]}", "action": "close"})
    title = next(t for h, t in windows if h == handles[0])
    if err:
        return f"Не закрываю «{title}»." if "не разрешил" in out else problem(out)
    return f"Закрываю «{title}»."


def search_file(env: Env) -> Plan:
    stems, ext = slots.document(env.text)
    # Инструмент ищет часть названия: спрашиваем по самому длинному слову, остальные — чтобы упорядочить.
    key = max(stems, key=len, default="") or ext
    if not key and not re.search(r"файл|документ|папк|\bдоки\b", low(env.text)):    # просто «поищи»
        raise Handoff("не сказано, что найти", "Что найти?")
    out, err = yield Call("documents", {"query": key} if key else {})
    if err:
        return problem(out)
    rows = [line.split(" — ")[0] for line in out.splitlines() if " — " in line]
    if ext:
        rows = [r for r in rows if low(r).endswith(ext)]
    if len(stems) > 1:
        best = max((sum(s in low(r) for s in stems) for r in rows), default=0)
        rows = [r for r in rows if sum(s in low(r) for s in stems) == best]
    what = " ".join(stems) or ext
    if rows:
        head = f"Нашёл {when.count(len(rows), 'документ', 'документа', 'документов')}"
        return f"{head}: {_listing(rows, env.voice)}" + ("." if env.voice or len(rows) == 1 else "")
    if not key:
        return "В рабочей папке пока нет документов."
    if stems:                                     # в названиях нет — ищем внутри документов (их индекс хранится здесь же)
        out, err = yield Call("documents", {"search": " ".join(stems)})
        inside = list(dict.fromkeys(re.findall(r"^\[(.+?), часть \d+", out, flags=re.M))) if not err else []
        if inside:
            return f"В названиях такого нет, но об этом есть внутри: {_listing(inside, env.voice)}" + ("." if env.voice or len(inside) == 1 else "")
    return f"Документов по «{what}» в рабочей папке не нашёл."


def search_web(env: Env) -> Plan:
    query, engine = slots.search(env.text)
    if not query:
        raise Handoff("запрос не назван", "Что найти в интернете?")
    if not env.local or (env.web_answers and not engine):
        # Хозяину нужен ответ, а не страница поиска, и есть модель, которая умеет искать сама.
        raise Handoff("ответит модель с поиском в интернете", f"Открыть поиск я могу только на компьютере: «{query}».")
    default = str(env.config.get("search_url") or slots.SEARCH_URLS["google"])
    out, err = yield Call("open_url", {"url": slots.search_url(query, engine, default)})
    where = {"youtube": " на YouTube", "yandex": " в Яндексе", "google": " в Google"}.get(engine, "")
    return problem(out) if err else f"Ищу{where}: {query}."


def get_time(env: Env) -> Plan:
    t = low(slots.tidy(env.text))
    place = re.search(r"\b(?:в|во|на|по)\s+(?!часах|дворе|компьютере|компе|ноутбуке|данный|этот|это|сейчас|самом|моих|улице|времени)[а-я]{3,}", t)
    now = f"{when.say_time(env.now, env.voice)}"
    if place and not re.search(r"день|дня|ночи|утра|вечера", place[0]):
        raise Handoff("время в другом месте", f"Я знаю только местное время. Сейчас {now}.")
    return f"Сейчас {now}."
    yield  # noqa: unreachable — делает функцию генератором, как остальные действия


def get_date(env: Env) -> Plan:
    t = low(env.text)
    days, name = next(((n, w) for w, n in (("послезавтра", 2), ("позавчера", -2), ("завтра", 1), ("вчера", -1)) if w in t), (0, "сегодня"))
    m = re.search(rf"через\s+({when.NUM})\s+(?:день|дня|дней|сут\w+)", t)
    if m:
        days = int(when.number(m[1]))
        name = f"через {when.count(days, 'день', 'дня', 'дней')}"
    elif re.search(r"через|назад|сколько\s+дней|\d{1,2}\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)", t):
        raise Handoff("нужен расчёт даты", f"Сегодня {_date_words(env.now)}. Считать даты в этом режиме я не умею.")
    d = env.now + dt.timedelta(days=days)
    if re.search(r"\bгод\b", t) and "дн" not in t and not days:
        return f"Сейчас {d.year} год."
    if re.search(r"\bмесяц\b", t) and not re.search(r"числ|дат|день", t):
        return f"Сейчас {when.MONTH_NAMES[d.month - 1]} {d.year} года."
    was = " был" if days < 0 else ""
    if was and d.weekday() in (2, 4, 5):
        was = " была"
    elif was and d.weekday() == 6:
        was = " было"
    return f"{_cap(name)}{was} {_date_words(d)}."
    yield  # noqa: unreachable


def _date_words(d: dt.datetime) -> str:
    return f"{when.DAY_NAMES[d.weekday()]}, {d.day} {when.MONTHS[d.month - 1]} {d.year} года"


def _degrees(x: str, voice: bool) -> str:
    n = round(float(x))
    if not voice:
        return f"{n:+d}°" if n else "0°"
    return ("минус " if n < 0 else "") + when.count(abs(n), "градус", "градуса", "градусов")


def get_weather(env: Env) -> Plan:
    t = low(env.text)
    asked = slots.city(env.text)
    out, err = "", True
    for args in [{"city": c} for c in asked[:4]] or [{}]:
        out, err = yield Call("get_weather", args)
        if not err or "не найден" not in out:
            break
    if err:
        if "не знаю город" in out:
            raise Handoff("город неизвестен", "Не знаю, для какого города. Можно спросить так: «погода в Москве».")
        if "не найден" in out:
            raise Handoff("город не найден", f"Не нашёл город «{asked[0]}».")
        return problem(out, "Погоду узнать не получилось")
    head = re.match(r"(.+?): сейчас (-?[\d.]+)°C \(ощущается как (-?[\d.]+)°C\), (.+?), ветер ([\d.]+) м/с, влажность (\d+)%", out)
    days = re.findall(r"^\d{4}-\d\d-\d\d: (-?[\d.]+)…(-?[\d.]+)°C, (.*?), осадки (\w+)%", out, flags=re.M)
    if not head:
        return out
    place = head[1].split(",")[0]

    def day(i: int, name: str) -> str:
        lo, hi, text, rain = days[i]
        a, b = _degrees(lo, env.voice), _degrees(hi, env.voice)
        s = f"{name} от {a} до {b}, {text}" if env.voice else f"{name} {a}…{b}, {text}"
        return s + (f", вероятность осадков {rain}%" if rain.isdigit() and int(rain) >= 10 else ", без осадков" if rain == "0" else "")

    offset = next((n for w, n in (("послезавтра", 2), ("завтра", 1)) if w in t), None)
    if offset is None:
        for i, rx in enumerate(when._WEEKDAY):
            if re.search(rf"\b{rx}\b", t):
                offset = (i - env.now.weekday()) % 7
    if "выходн" in t:
        offset = (5 - env.now.weekday()) % 7 if env.now.weekday() < 5 else 0
    if offset is not None and offset >= len(days) or re.search(r"недел|месяц", t):
        lines = [day(i, n) for i, n in enumerate(("сегодня", "завтра", "послезавтра")[:len(days)])]
        return f"{place}. Прогноз у меня только на три дня: {'; '.join(lines)}."
    if offset:
        return f"{place}, {day(offset, {1: 'завтра', 2: 'послезавтра'}[offset])}."
    now_text = f"{place}: сейчас {_degrees(head[2], env.voice)}, {head[4]}"
    if abs(float(head[2]) - float(head[3])) >= 2:
        now_text += f", ощущается как {_degrees(head[3], env.voice)}"
    return f"{now_text}. {_cap(day(0, 'днём и ночью'))}." if days else f"{now_text}."


_INFO = [  # (о чём спросили, начало строки инструмента)
    (r"процессор|\bцпу\b|\bcpu\b|ядер|ядра", "Процессор"),
    (r"видеокарт|видеопамят|\bgpu\b|\bгпу\b|видюх", "Видеокарта"),
    (r"(?<!видео)памят|оператив|\bозу\b|\bram\b", "Память"),
    (r"\bдиск|мест[оа]\b|\bssd\b|накопител", "Диск"),
    (r"батаре|заряд|заряж|зарядк|разряж", "Батарея"),
    (r"без\s+перезагруз|аптайм|врем\w+\s+работы|давно\s+(?:ли\s+)?(?:включен|работает)|(?:сколько|уже)\s+(?:\w+\s+)?(?:работает|включен)", "Работает без перезагрузки"),
    (r"операционн|верси\w+\s+(?:системы|виндовс)|какая\s+система|виндовс", "Система"),
]


def get_system_info(env: Env) -> Plan:
    t = low(env.text)
    if re.search(r"температур|греется|градус|\bfps\b|\bфпс\b|вентилятор|кулер", t):
        raise Handoff("датчиков температуры нет", "Температуру я не вижу — только загрузку, память, диск и батарею.")
    out, err = yield Call("system_info")
    if err:
        return problem(out)
    rows = {k.strip(): v.strip() for k, _, v in (line.partition(":") for line in out.splitlines()) if v}
    # «31.2 ГБ» → «31,2 ГБ»: так число правильно и пишется, и произносится. Версии системы не трогаем.
    rows = {k: v if k == "Система" else re.sub(r"(\d)\.0\b(?=\s|%)", r"\1", v) for k, v in rows.items()}
    rows = {k: v if k == "Система" else re.sub(r"(\d)\.(\d)", r"\1,\2", v) for k, v in rows.items()}
    rows = {k: re.sub(r"^(\d+) ядер", lambda m: when.count(int(m[1]), "ядро", "ядра", "ядер"), v) for k, v in rows.items()}
    asked = [start for rx, start in _INFO if re.search(rx, t)]
    if "Видеокарта" in asked and "видеопамят" in t and "Память" in asked and not re.search(r"оператив|\bозу\b", t):
        asked.remove("Память")
    shown = [k for k in asked if k in rows]
    if asked and not shown:
        return {"Батарея": "Батареи у этого компьютера нет.", "Видеокарта": "Видеокарту NVIDIA я не вижу."}.get(
            asked[0], "Этих сведений у меня нет.")
    if not shown:
        shown = [k for k in ("Процессор", "Память", "Видеокарта", "Диск", "Батарея") if k in rows]
    parts = [f"{k.lower() if i else k}: {rows[k]}" for i, k in enumerate(shown)]
    text = "; ".join(parts) + "." if env.voice or len(parts) == 1 else "\n".join(f"{k}: {rows[k]}" for k in shown)
    return text


def play_music(env: Env) -> Plan:
    query, own = slots.song(env.text), str(env.config.get("music") or "").strip()
    if not env.local:
        raise Handoff("музыка на другом устройстве", "Музыку я включаю только на компьютере.")
    if own.startswith(("http://", "https://")) and (query or "{q}" not in own):
        out, err = yield Call("open_url", {"url": slots.search_url(query, "", own) if "{q}" in own else own})
        return problem(out) if err else "Открываю музыку."
    if not query:
        installed = env.apps()
        for name in [own] if own else ["Spotify", "Яндекс Музыка", "Yandex Music", "Apple Music", "VK Музыка"]:
            app, _ = apps_mod.find(installed, name)
            if app is not None:
                out, err = yield Call("open_app", {"name": app.name})
                return problem(out) if err else f"Открываю {app.name}."
        out, err = yield Call("open_url", {"url": "https://music.youtube.com"})
        return problem(out) if err else "Открываю YouTube Music."
    out, err = yield Call("open_url", {"url": slots.search_url(query, "", "https://music.youtube.com/search?q=")})
    return problem(out) if err else f"Открываю в YouTube Music: {query}."


def set_reminder(env: Env) -> Plan:
    try:
        w = when.parse(slots.tidy(env.text), env.now)
    except when.WhenError as e:
        raise Handoff(str(e), f"{_cap(str(e))}. Например: «напомни завтра в 9 утра позвонить врачу».") from None
    text = slots.reminder(w.rest)
    kind = "Будильник" if re.search(r"будильник|разбуди|подними", low(env.text)) else "Таймер" if re.search(
        r"таймер|засеки", low(env.text)) else "Напоминание"
    if not text and kind == "Напоминание" and env.strict:
        raise Handoff("не сказано, о чём напомнить", "О чём напомнить?")
    out, err = yield Call("add_reminder", {"text": _cap(text) or kind, "when": w.due.isoformat(), "repeat": w.repeat})
    if err:
        return problem(out)
    due = when.say_due(w.due, env.now, env.voice)
    every = {"daily": "каждый день", "weekly": "каждую неделю"}.get(w.repeat)
    if every:
        due = f"{every} в {when.say_time(w.due, env.voice)}, первый раз — {when.say_date(w.due.date(), env.now)}"
    if kind == "Таймер" and w.relative:
        return f"Таймер поставлен, сработает в {when.say_time(w.due, env.voice)}."
    if kind == "Будильник" and not text:
        return f"Будильник поставлен: {due}."
    return f"Напомню {due}{f': {text}' if text else ''}."


def list_reminders(env: Env) -> Plan:
    out, err = yield Call("list_reminders")
    if err:
        return problem(out)
    items = []
    for m in re.finditer(r"^#\d+ (\d{4}-\d\d-\d\d) (\d\d:\d\d)(?: \((каждый день|каждую неделю)\))?: (.+)$", out, flags=re.M):
        due = dt.datetime.fromisoformat(f"{m[1]}T{m[2]}")
        items.append((due, m[3], m[4]))
    t = low(env.text)
    day = next((n for w, n in (("послезавтра", 2), ("завтра", 1), ("сегодня", 0)) if w in t), None)
    if day is not None:
        want = env.now.date() + dt.timedelta(days=day)
        items = [i for i in items if i[0].date() == want or (i[1] == "каждый день" and i[0].date() <= want)]
        if not items:
            return f"На {('сегодня', 'завтра', 'послезавтра')[day]} напоминаний нет."
    if not items:
        return "Напоминаний нет."
    items.sort(key=lambda i: i[0])
    lines = [f"{when.say_due(d, env.now, env.voice)}{f', {rep}' if rep else ''} — {text}" for d, rep, text in items]
    return f"{when.count(len(items), 'напоминание', 'напоминания', 'напоминаний')}: {_listing(lines, env.voice)}" + ("." if env.voice else "")


def add_task(env: Env) -> Plan:
    text, due = slots.task(env.text), ""
    m = re.search(r"\bна\s+(сегодня|завтра|послезавтра|(?:понедельник|вторник|среду|четверг|пятницу|субботу|воскресенье))\b", low(text))
    if m:
        try:
            due = (when._date(when._Text(m[0]), env.now) or env.now.date()).isoformat()
        except when.WhenError:
            due = ""
        text = " ".join(f"{text[:m.start()]} {text[m.end():]}".split())
    if not text:
        raise Handoff("задача не названа", "Что записать в список дел?")
    out, err = yield Call("task", {"action": "add", "text": _cap(text), **({"due": due} if due else {})})
    if err:
        return problem(out)
    note = f" на {when.say_date(dt.date.fromisoformat(due), env.now)}" if due and (dt.date.fromisoformat(due) - env.now.date()).days < 3 else ""
    return f"Записал в дела{note}: {text}."


def list_tasks(env: Env) -> Plan:
    out, err = yield Call("task", {"action": "list"})
    if err:
        return problem(out)
    items = [(m[1], m[2]) for m in re.finditer(r"^#\d+(?: ❗)? (.+?)(?: \(срок (\d{4}-\d\d-\d\d)\))?$", out, flags=re.M)]
    if not items or not out.startswith("#"):
        return "Открытых дел нет."
    lines = [t + (f" ({when.say_date(dt.date.fromisoformat(d), env.now)})" if d else "") for t, d in items]
    return f"{when.count(len(items), 'открытое дело', 'открытых дела', 'открытых дел')}: {_listing(lines, env.voice)}" + ("." if env.voice else "")


def remember_fact(env: Env) -> Plan:
    text = slots.fact(env.text)
    if len(text) < 6 or low(text) in {"это все", "все это", "вот это", "это"} or len(text.split()) < 2:
        raise Handoff("не сказано, что запомнить", "Что именно запомнить?")
    out, err = yield Call("remember", {"fact": f"Хозяин просил запомнить: {text}"})
    if err:
        return problem(out, "Не запомнил")
    return "Это я уже помню." if out.startswith("Это я уже помню") else f"Запомнил: {text}."


HANDLERS: dict[str, Callable[[Env], Plan]] = {
    "OPEN_BROWSER": open_browser, "OPEN_APPLICATION": open_application, "OPEN_WEBSITE": open_website,
    "CLOSE_WINDOW": close_window, "SEARCH_FILE": search_file, "SEARCH_WEB": search_web, "GET_TIME": get_time,
    "GET_DATE": get_date, "GET_WEATHER": get_weather, "GET_SYSTEM_INFO": get_system_info, "PLAY_MUSIC": play_music,
    "SET_REMINDER": set_reminder, "LIST_REMINDERS": list_reminders, "ADD_TASK": add_task, "LIST_TASKS": list_tasks,
    "REMEMBER_FACT": remember_fact,
}
FREE_TEXT = {"REMEMBER_FACT", "ADD_TASK", "SET_REMINDER"}     # в самой команде может быть «не» и любые слова
ALLOW_COMPOUND = {"REMEMBER_FACT"}                           # запоминается вся фраза как есть


def custom_plan(action: dict[str, Any], title: str) -> Callable[[Env], Plan]:
    """Своя команда хозяина: действие и параметры заданы заранее, из фразы ничего не берётся."""
    def run(env: Env) -> Plan:
        act = check_action(action)                # датасет могли поправить руками — проверяем и перед запуском
        if not act["tool"]:
            return act["say"]
        out, err = yield Call(act["tool"], dict(act["args"]))
        if err:
            return problem(out)
        return act["say"] or (out if act["tool"] in ("documents", "get_weather", "system_info", "list_reminders") or
                              act["args"].get("action") == "list" else f"{title}: готово.")
    return run


def check_action(action: Any) -> dict[str, Any]:
    """Проверить действие своей команды: только инструменты из CUSTOM и только параметры по их схеме."""
    from altron import tools  # noqa: PLC0415

    from .dataset import DatasetError  # noqa: PLC0415

    if not isinstance(action, dict):
        raise DatasetError("действие: {tool, args, say}")
    tool, args = str(action.get("tool") or "").strip(), action.get("args") or {}
    say = " ".join(str(action.get("say") or "").split())[:300]
    if not tool:
        if not say:
            raise DatasetError("выберите действие или напишите, что ответить")
        return {"tool": "", "args": {}, "say": say}
    if tool not in CUSTOM:
        raise DatasetError(f"инструмент {tool} для своих команд недоступен")
    args = {k: v for k, v in dict(args).items() if v not in ("", None)} if isinstance(args, dict) else args
    wrong = tools.validate(tools.BY_NAME[tool].schema, args)
    if wrong:
        raise DatasetError(f"{tool}: {wrong}")
    if tool == "task" and args.get("action") not in TASK_ACTIONS:
        raise DatasetError("task: своей команде можно только add и list")
    if tool == "open_url" and not str(args.get("url", "")).startswith(("http://", "https://")):
        raise DatasetError("адрес должен начинаться с https://")
    return {"tool": tool, "args": args, "say": say}
