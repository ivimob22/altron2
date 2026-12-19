"""Инструменты Джарвиса: то, что он умеет делать сам, а не только говорить.

Каждый инструмент — описание для Claude (JSON Schema) и функция-исполнитель.
Входные данные от модели проверяются по схеме, пути к файлам — на выход из рабочей папки.
"""
from __future__ import annotations

import datetime as dt
import json
import platform
import time
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import apps as apps_mod
from . import hardware, websearch, winctl
from .config import Config
from .events import EventBus
from .storage import PROFILE_KEYS, Store, now_local

MAX_READ_CHARS = 100_000
MAX_LIST_ENTRIES = 200


class ToolError(Exception):
    """Ошибка, о которой нужно честно сказать модели (она уйдёт как tool_result с is_error)."""


def http_get_json(url: str, timeout: float = 10.0) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "Jarvis/0.1 (personal assistant)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 — только https-адреса ниже
        return json.loads(resp.read().decode("utf-8"))


@dataclass
class ToolContext:
    cfg: Config
    store: Store
    bus: EventBus | None = None
    source: str = "web"          # откуда пришла просьба: web, voice, telegram:<chat_id>, cli
    http_get: Callable[[str], Any] = http_get_json
    open_browser: Callable[[str], Any] = webbrowser.open
    list_apps: Callable[[], list] = lambda: apps_mod.installed_apps()      # программы на компьютере
    launch_app: Callable[[Any], Any] = lambda app: apps_mod.launch(app)
    open_path: Callable[[Path], Any] = lambda path: apps_mod.open_path(path)  # файл или папка программой по умолчанию
    windows: Callable[[], Any] = lambda: winctl.Win32Backend()                # окна Windows
    # Спросить хозяина в окне Джарвиса (опасные действия): (разрешил ли, почему нет). None — спросить негде.
    confirm: Callable[[str], tuple[bool, str]] | None = None
    # Хозяин нажал «Стоп»: инструменты этого ответа больше не запускаются.
    stopped: Callable[[], bool] = lambda: False


@dataclass
class Tool:
    name: str
    description: str
    schema: dict
    run: Callable[..., str]
    label: str = ""  # что показать в окне, пока инструмент работает

    def to_api(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.schema,
            # Ввод инструмента приходит потоком сразу, без буферизации на сервере;
            # поэтому проверяем его сами (validate ниже).
            "eager_input_streaming": True,
        }


def _obj(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or [], "additionalProperties": False}


_TYPES = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "array": list,
    "object": dict,
}


def validate(schema: dict, args: Any) -> str | None:
    """Проверка входа инструмента по его схеме. Возвращает текст ошибки или None."""
    if not isinstance(args, dict):
        return "ожидался объект с параметрами"
    props = schema.get("properties", {})
    for key in schema.get("required", []):
        if key not in args:
            return f"нет обязательного параметра «{key}»"
    for key, value in args.items():
        if key not in props:
            return f"неизвестный параметр «{key}»"
        spec = props[key]
        typ = _TYPES.get(spec.get("type", ""))
        if typ is None:
            continue
        if spec.get("type") == "integer" and isinstance(value, float) and value.is_integer():
            args[key] = value = int(value)  # Gemini и Grok присылают целые числа как 5.0
        if isinstance(value, bool) and spec.get("type") in ("integer", "number"):
            return f"«{key}»: ожидалось число"
        if not isinstance(value, typ):
            return f"«{key}»: ожидался тип {spec['type']}"
        if "enum" in spec and value not in spec["enum"]:
            return f"«{key}»: допустимо {', '.join(map(str, spec['enum']))}"
    return None


# ---------- память и профиль ----------
def _remember(ctx: ToolContext, fact: str, important: bool = False) -> str:
    fid, new = ctx.store.add_fact(fact)
    if important:
        ctx.store.update_fact(fid, important=True)
    return (f"Запомнил (#{fid})." if new else f"Это я уже помню (#{fid}).") + (" Отметил как важное." if important else "")


def _recall(ctx: ToolContext, query: str, limit: int = 8) -> str:
    facts = ctx.store.search_facts(query, limit=max(1, min(limit, 30)))
    if not facts:
        return "В памяти ничего не нашлось."
    ctx.store.mark_used([f["id"] for f in facts])
    return "\n".join(f"#{f['id']} ({f['created'][:10]}): {f['text']}" for f in facts)


def _forget(ctx: ToolContext, fact_id: int) -> str:
    if ctx.store.delete_fact(fact_id):
        return f"Факт #{fact_id} забыт."
    raise ToolError(f"факта #{fact_id} нет в памяти")


def _update_profile(ctx: ToolContext, **values: str) -> str:
    prof = ctx.store.update_profile(**values)
    return "Профиль: " + (json.dumps(prof, ensure_ascii=False) if prof else "пусто")


# ---------- напоминания ----------
def _parse_when(when: str) -> dt.datetime:
    text = when.strip().replace(" ", "T", 1)
    try:
        t = dt.datetime.fromisoformat(text)
    except ValueError:
        raise ToolError("время нужно в формате ГГГГ-ММ-ДДTЧЧ:ММ, например 2026-12-31T18:30") from None
    if t.tzinfo is not None:  # всё храним в местном времени этого компьютера
        t = t.astimezone().replace(tzinfo=None)
    return t.replace(microsecond=0)


def _add_reminder(ctx: ToolContext, text: str, when: str = "", in_minutes: float | None = None,
                  repeat: str = "none") -> str:
    if in_minutes is not None:
        if in_minutes <= 0:
            raise ToolError("in_minutes должно быть больше нуля")
        due = now_local() + dt.timedelta(minutes=in_minutes)
    elif when:
        due = _parse_when(when)
    else:
        raise ToolError("укажи when (дата и время) или in_minutes")
    if due <= now_local() and repeat == "none":
        raise ToolError(f"это время уже прошло ({due:%d.%m.%Y %H:%M})")
    rid = ctx.store.add_reminder(text, due, repeat=repeat, source=ctx.source)
    rep = {"daily": ", каждый день", "weekly": ", каждую неделю"}.get(repeat, "")
    return f"Напоминание #{rid} поставлено на {due:%d.%m.%Y %H:%M}{rep}: {text}"


def _list_reminders(ctx: ToolContext) -> str:
    items = ctx.store.list_reminders()
    if not items:
        return "Активных напоминаний нет."
    rep = {"daily": " (каждый день)", "weekly": " (каждую неделю)"}
    return "\n".join(f"#{r['id']} {r['due'].replace('T', ' ')[:16]}{rep.get(r['repeat'], '')}: {r['text']}"
                     for r in items)


def _cancel_reminder(ctx: ToolContext, reminder_id: int) -> str:
    if ctx.store.cancel_reminder(reminder_id):
        return f"Напоминание #{reminder_id} отменено."
    raise ToolError(f"активного напоминания #{reminder_id} нет")


# ---------- погода (Open-Meteo, без ключа) ----------
WMO = {
    0: "ясно", 1: "в основном ясно", 2: "переменная облачность", 3: "пасмурно", 45: "туман", 48: "изморозь",
    51: "лёгкая морось", 53: "морось", 55: "сильная морось", 56: "ледяная морось", 57: "ледяная морось",
    61: "небольшой дождь", 63: "дождь", 65: "сильный дождь", 66: "ледяной дождь", 67: "ледяной дождь",
    71: "небольшой снег", 73: "снег", 75: "сильный снег", 77: "снежные зёрна", 80: "ливень", 81: "ливень",
    82: "сильный ливень", 85: "снегопад", 86: "сильный снегопад", 95: "гроза", 96: "гроза с градом",
    99: "гроза с сильным градом",
}


def _weather(ctx: ToolContext, city: str = "") -> str:
    city = city.strip() or ctx.store.profile().get("city", "")
    if not city:
        raise ToolError("не знаю город — спроси у хозяина или передай city")
    q = urllib.parse.urlencode({"name": city, "count": 1, "language": "ru", "format": "json"})
    geo = ctx.http_get(f"https://geocoding-api.open-meteo.com/v1/search?{q}")
    places = (geo or {}).get("results") or []
    if not places:
        raise ToolError(f"город «{city}» не найден")
    p = places[0]
    q = urllib.parse.urlencode({
        "latitude": p["latitude"], "longitude": p["longitude"], "timezone": "auto", "forecast_days": 3,
        "wind_speed_unit": "ms",
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,wind_speed_10m,weather_code",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
    })
    w = ctx.http_get(f"https://api.open-meteo.com/v1/forecast?{q}")
    cur = w.get("current", {})
    place = ", ".join(x for x in (p.get("name"), p.get("admin1"), p.get("country")) if x)
    lines = [
        f"{place}: сейчас {cur.get('temperature_2m')}°C (ощущается как {cur.get('apparent_temperature')}°C), "
        f"{WMO.get(cur.get('weather_code'), 'погода')}, ветер {cur.get('wind_speed_10m')} м/с, "
        f"влажность {cur.get('relative_humidity_2m')}%."
    ]
    d = w.get("daily", {})
    for i, day in enumerate(d.get("time", [])):
        lines.append(
            f"{day}: {d['temperature_2m_min'][i]}…{d['temperature_2m_max'][i]}°C, "
            f"{WMO.get(d['weather_code'][i], '')}, осадки {d['precipitation_probability_max'][i]}%"
        )
    return "\n".join(lines)


# ---------- файлы в рабочей папке ----------
def _safe_path(ctx: ToolContext, path: str) -> Path:
    root = ctx.cfg.workspace
    target = (root / (path or ".")).resolve()
    if not target.is_relative_to(root):
        raise ToolError("можно работать только внутри рабочей папки Джарвиса")
    return target


def _list_files(ctx: ToolContext, path: str = ".") -> str:
    target = _safe_path(ctx, path)
    if not target.exists():
        raise ToolError(f"нет такой папки: {path}")
    if target.is_file():
        return f"{path} — файл, {target.stat().st_size} байт"
    entries = sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
    lines = []
    for e in entries[:MAX_LIST_ENTRIES]:
        rel = e.relative_to(ctx.cfg.workspace).as_posix()
        lines.append(f"{rel}/" if e.is_dir() else f"{rel} ({e.stat().st_size} байт)")
    if len(entries) > MAX_LIST_ENTRIES:
        lines.append(f"… и ещё {len(entries) - MAX_LIST_ENTRIES}")
    return "\n".join(lines) or "Папка пуста."


def _read_file(ctx: ToolContext, path: str) -> str:
    target = _safe_path(ctx, path)
    if not target.is_file():
        raise ToolError(f"нет такого файла: {path}")
    raw = target.read_bytes()
    if b"\x00" in raw[:4096]:
        raise ToolError("это не текстовый файл")
    text = raw.decode("utf-8", errors="replace")
    if len(text) > MAX_READ_CHARS:
        return text[:MAX_READ_CHARS] + f"\n… [файл обрезан: показано {MAX_READ_CHARS} из {len(text)} символов]"
    return text


def _write_file(ctx: ToolContext, path: str, content: str, append: bool = False) -> str:
    target = _safe_path(ctx, path)
    if target == ctx.cfg.workspace or target.is_dir():
        raise ToolError("нужно имя файла, а не папки")
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a" if append else "w", encoding="utf-8", newline="") as f:  # без подмены \n на \r\n в Windows
        f.write(content)
    return f"{'Дописал' if append else 'Сохранил'} {target.relative_to(ctx.cfg.workspace).as_posix()} " \
           f"({len(content)} символов)."


# ---------- компьютер ----------
def _system_info(ctx: ToolContext) -> str:
    lines = [f"Система: {platform.system()} {platform.release()} ({platform.machine()}), Python {platform.python_version()}"]
    try:
        import psutil
    except ImportError:
        return "\n".join(lines + ["(пакет psutil не установлен — подробностей нет)"])
    vm = psutil.virtual_memory()
    du = psutil.disk_usage(str(Path.home()))
    lines += [
        f"Процессор: {psutil.cpu_count()} ядер, загрузка {psutil.cpu_percent(interval=0.3)}%",
        f"Память: занято {vm.percent}% из {vm.total / 2**30:.1f} ГБ",
        f"Диск: свободно {du.free / 2**30:.1f} ГБ из {du.total / 2**30:.1f} ГБ",
        f"Работает без перезагрузки: {(time.time() - psutil.boot_time()) / 3600:.1f} ч",
    ]
    for g in hardware.gpus():
        lines.append(f"Видеокарта: {g.name}, видеопамять занята {hardware.gb(g.used)} из {hardware.gb(g.total)} ГБ "
                     f"(свободно {hardware.gb(g.free)} ГБ)")
    bat = psutil.sensors_battery() if hasattr(psutil, "sensors_battery") else None
    if bat:
        lines.append(f"Батарея: {bat.percent:.0f}%{' (заряжается)' if bat.power_plugged else ''}")
    return "\n".join(lines)


def _open_url(ctx: ToolContext, url: str) -> str:
    if not ctx.cfg.get("allow_open_url", True):
        raise ToolError("открытие ссылок выключено в настройках")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ToolError("можно открывать только адреса http(s)")
    ctx.open_browser(url)
    return f"Открыл {url}"


def _apps_allowed(ctx: ToolContext) -> None:
    if not ctx.cfg.get("allow_open_apps", True):
        raise ToolError("запуск программ выключен в настройках (allow_open_apps)")


def _list_apps(ctx: ToolContext, query: str = "") -> str:
    _apps_allowed(ctx)
    found = ctx.list_apps()
    if query:
        _, found = apps_mod.find(found, query)
    if not found:
        return "Ничего не нашёл." if query else "Не удалось получить список программ."
    names = [a.name for a in found[:MAX_LIST_ENTRIES]]
    more = f"\n… и ещё {len(found) - MAX_LIST_ENTRIES}" if len(found) > MAX_LIST_ENTRIES else ""
    return "\n".join(names) + more


def _open_app(ctx: ToolContext, name: str) -> str:
    _apps_allowed(ctx)
    app, similar = apps_mod.find(ctx.list_apps(), name)
    if app is None:
        if similar:
            options = ", ".join(a.name for a in similar[:15])
            raise ToolError(f"под «{name}» подходит несколько программ (похожие первыми): {options}. "
                            "Выбери одну и назови точно или спроси хозяина")
        raise ToolError(f"не нашёл программу «{name}». Посмотри list_apps — может, она называется иначе "
                        "или её нет в меню «Пуск»")
    ctx.launch_app(app)
    return f"Открыл {app.name}"


def _open_file(ctx: ToolContext, path: str = ".") -> str:
    _apps_allowed(ctx)
    target = _safe_path(ctx, path)
    if not target.exists():
        raise ToolError(f"нет такого файла или папки: {path}")
    ctx.open_path(target)
    shown = target.relative_to(ctx.cfg.workspace).as_posix()
    return f"Открыл {'рабочую папку' if shown == '.' else shown}"


# ---------- поиск в интернете (Gemini, Grok, Ollama) ----------
def _internet_search(ctx: ToolContext, query: str, count: int = 5) -> str:
    query = " ".join(query.split())[:300]
    if not query:
        raise ToolError("пустой запрос")
    try:
        service, results = websearch.search(ctx.cfg, query, count=count,
                                            lang=(ctx.store.profile().get("language") or "ru")[:2].lower())
    except websearch.SearchError as e:
        raise ToolError(str(e)) from None
    return websearch.format_results(service, results)


# ---------- окна Windows ----------
def _windows(ctx: ToolContext) -> Any:
    if not ctx.cfg.get("allow_window_control", True) or ctx.store.get_setting("window_control", "1") == "0":
        raise ToolError("управление окнами выключено в настройках (⚙️ «Окно и трей» или allow_window_control)")
    try:
        return ctx.windows()
    except winctl.WinError as e:
        raise ToolError(str(e)) from None


def _ask(ctx: ToolContext, text: str) -> None:
    """Опасное действие — только с разрешения хозяина в окне Джарвиса."""
    if ctx.confirm is None:
        raise ToolError("это действие нужно подтвердить в окне Джарвиса на компьютере, а отсюда спросить нельзя")
    ok, why = ctx.confirm(text)
    if not ok:
        raise ToolError(f"не выполнено: {why}")


def _pick_window(backend: Any, query: str) -> winctl.Window:
    try:
        return winctl.find_window(backend.windows(), query)
    except winctl.WinError as e:
        raise ToolError(str(e)) from None


def _list_windows(ctx: ToolContext, query: str = "") -> str:
    found = _windows(ctx).windows()
    if query:
        low = query.lower()
        found = [w for w in found if low in w.title.lower() or low in w.process.lower()]
    if not found:
        return "Открытых окон не нашёл." if not query else f"Нет окон с «{query}»."
    more = f"\n… и ещё {len(found) - winctl.MAX_WINDOWS}" if len(found) > winctl.MAX_WINDOWS else ""
    return "\n".join(w.line() for w in found[:winctl.MAX_WINDOWS]) + more


def _active_window(ctx: ToolContext) -> str:
    active = next((w for w in _windows(ctx).windows() if w.active), None)
    return active.line() if active else "Активного окна нет (рабочий стол)."


def _window_action(ctx: ToolContext, window: str, action: str) -> str:
    backend = _windows(ctx)
    w = _pick_window(backend, window)
    if action in winctl.DANGEROUS:
        _ask(ctx, f"Закрыть окно «{w.title}»{f' ({w.process})' if w.process else ''}? "
                  "Если там есть несохранённое, программа обычно спросит сама.")
    try:
        backend.act(w.handle, action)
    except winctl.WinError as e:
        raise ToolError(str(e)) from None
    done = {"focus": "Переключился на", "minimize": "Свернул", "maximize": "Развернул", "restore": "Восстановил",
            "close": "Попросил закрыться"}[action]
    return f"{done} «{w.title}»"


def _open_windows_settings(ctx: ToolContext, page: str) -> str:
    backend = _windows(ctx)
    title, uri = winctl.SETTINGS_PAGES[page]
    backend.open_uri(uri)
    return f"Открыл «Параметры» → {title}"


def _window_controls(ctx: ToolContext, window: str) -> str:
    backend = _windows(ctx)
    w = _pick_window(backend, window)
    try:
        items = backend.controls(w.handle)
    except winctl.WinError as e:
        raise ToolError(str(e)) from None
    if not items:
        return f"В окне «{w.title}» не нашёл кнопок с названиями."
    return f"Окно «{w.title}»:\n" + "\n".join(f"- {name} ({kind})" for name, kind in items)


def _click_control(ctx: ToolContext, window: str, control: str) -> str:
    backend = _windows(ctx)
    w = _pick_window(backend, window)
    _ask(ctx, f"Нажать «{control}» в окне «{w.title}»{f' ({w.process})' if w.process else ''}?")
    try:
        backend.click(w.handle, control)
    except winctl.WinError as e:
        raise ToolError(str(e)) from None
    return f"Нажал «{control}» в окне «{w.title}»"


# ---------- реестр ----------
TOOLS: list[Tool] = [
    Tool("remember", "Запомнить надолго факт о хозяине или его делах (предпочтения, люди, планы, договорённости). "
         "Пиши факт одной законченной фразой от третьего лица, например «Хозяин не ест острое».",
         _obj({"fact": {"type": "string", "description": "Факт одной фразой"},
               "important": {"type": "boolean", "description": "true — важное, что нужно помнить всегда "
                                                              "(аллергия, имена близких, главные правила хозяина)"}},
              ["fact"]), _remember, "Запоминаю"),
    Tool("recall", "Найти в долгой памяти факты по словам запроса. Используй, когда нужен контекст о хозяине, "
         "которого нет в разговоре.",
         _obj({"query": {"type": "string"}, "limit": {"type": "integer", "description": "Сколько фактов, по умолчанию 8"}},
              ["query"]), _recall, "Вспоминаю"),
    Tool("forget", "Удалить факт из памяти по номеру (номер даёт recall).",
         _obj({"fact_id": {"type": "integer"}}, ["fact_id"]), _forget, "Забываю"),
    Tool("update_profile", "Сохранить основные данные хозяина: имя, город, язык общения, обращение «ты» или «вы», "
         "коротко о себе. Передавай только то, что меняется; пустая строка удаляет поле.",
         _obj({
             "name": {"type": "string"},
             "city": {"type": "string"},
             "language": {"type": "string", "description": "Язык ответов, например «русский»"},
             "address": {"type": "string", "enum": ["ты", "вы", ""]},
             "about": {"type": "string", "description": "Коротко о хозяине: работа, интересы"},
         }), _update_profile, "Записываю профиль"),
    Tool("add_reminder", "Поставить напоминание. Укажи when (местное время ГГГГ-ММ-ДДTЧЧ:ММ) "
         "или in_minutes (через сколько минут). repeat — повтор.",
         _obj({
             "text": {"type": "string", "description": "О чём напомнить, коротко"},
             "when": {"type": "string", "description": "Местное время, например 2026-12-31T18:30"},
             "in_minutes": {"type": "number"},
             "repeat": {"type": "string", "enum": ["none", "daily", "weekly"]},
         }, ["text"]), _add_reminder, "Ставлю напоминание"),
    Tool("list_reminders", "Показать активные напоминания.", _obj({}), _list_reminders, "Смотрю напоминания"),
    Tool("cancel_reminder", "Отменить напоминание по номеру.",
         _obj({"reminder_id": {"type": "integer"}}, ["reminder_id"]), _cancel_reminder, "Отменяю напоминание"),
    Tool("get_weather", "Погода сейчас и на 3 дня. Без city — для города хозяина.",
         _obj({"city": {"type": "string"}}), _weather, "Смотрю погоду"),
    Tool("list_files", "Список файлов в рабочей папке Джарвиса (путь относительно неё).",
         _obj({"path": {"type": "string"}}), _list_files, "Смотрю файлы"),
    Tool("read_file", "Прочитать текстовый файл из рабочей папки.",
         _obj({"path": {"type": "string"}}, ["path"]), _read_file, "Читаю файл"),
    Tool("write_file", "Создать или перезаписать текстовый файл в рабочей папке (append=true — дописать в конец). "
         "Подходит для заметок, списков, черновиков, HTML-страниц.",
         _obj({"path": {"type": "string"}, "content": {"type": "string"}, "append": {"type": "boolean"}},
              ["path", "content"]), _write_file, "Пишу файл"),
    Tool("system_info", "Состояние этого компьютера: система, процессор, память, видеокарта, диск, батарея.",
         _obj({}), _system_info, "Смотрю компьютер"),
    Tool("open_url", "Открыть сайт или ссылку в браузере на компьютере хозяина. Если хозяин назвал сайт "
         "без адреса («открой ютуб»), подставь адрес сам: https://www.youtube.com. Для поиска — "
         "https://www.google.com/search?q=… или https://yandex.ru/search/?text=…",
         _obj({"url": {"type": "string"}}, ["url"]), _open_url, "Открываю сайт"),
    Tool("list_apps", "Список программ, установленных на компьютере хозяина. query — название или его часть, "
         "можно как услышал по-русски («клод», «дискорд»): похожие по звучанию идут первыми.",
         _obj({"query": {"type": "string"}}), _list_apps, "Ищу программы"),
    Tool("open_app", "Запустить программу на компьютере хозяина по названию, например «Блокнот», «Telegram», "
         "«Spotify», «Steam», «Claude Code». Название можно передать как услышал, даже русскими буквами "
         "(«клод код», «дискорд», «вс код») — программа ищется по звучанию. Если не найдена, посмотри list_apps.",
         _obj({"name": {"type": "string"}}, ["name"]), _open_app, "Открываю программу"),
    Tool("open_file", "Открыть файл или папку из рабочей папки Джарвиса программой по умолчанию "
         "(без path — саму рабочую папку).",
         _obj({"path": {"type": "string"}}), _open_file, "Открываю файл"),
    Tool("internet_search", "Найти в интернете свежие сведения (новости, курсы, расписания, факты), если подключён "
         "поисковый сервис. Возвращает заголовки, ссылки и отрывки.",
         _obj({"query": {"type": "string", "description": "Поисковый запрос"},
               "count": {"type": "integer", "description": "Сколько результатов, 1–10"}}, ["query"]),
         _internet_search, "Ищу в интернете"),
    Tool("list_windows", "Окна, открытые сейчас на компьютере хозяина (Windows): номер, заголовок, программа. "
         "query — часть заголовка или имени программы.",
         _obj({"query": {"type": "string", "description": "Часть заголовка, например «Chrome»"}}),
         _list_windows, "Смотрю окна"),
    Tool("active_window", "Какое окно сейчас активно на компьютере хозяина (Windows).", _obj({}),
         _active_window, "Смотрю активное окно"),
    Tool("window_action", "Переключиться на окно (focus), свернуть, развернуть, восстановить или закрыть его. "
         "window — номер из list_windows (например «#1234») или часть заголовка. Закрыть можно только "
         "с разрешения хозяина: он подтвердит в окне Джарвиса.",
         _obj({"window": {"type": "string", "description": "Номер окна (#1234) или часть заголовка"},
               "action": {"type": "string", "enum": list(winctl.ACTIONS), "description": "Что сделать"}},
              ["window", "action"]), _window_action, "Управляю окном"),
    Tool("open_windows_settings", "Открыть страницу «Параметров Windows»: экран, звук, Bluetooth, сеть, Wi-Fi, "
         "уведомления, питание, память, приложения, доступ к микрофону и камере, обновления и другие.",
         _obj({"page": {"type": "string", "enum": list(winctl.SETTINGS_PAGES), "description": "Какая страница"}},
              ["page"]), _open_windows_settings, "Открываю параметры"),
    Tool("window_controls", "Кнопки и пункты меню в окне программы (через UI Automation) — чтобы потом нажать "
         "нужную через click_control.",
         _obj({"window": {"type": "string", "description": "Номер окна (#1234) или часть заголовка"}}, ["window"]),
         _window_controls, "Смотрю кнопки"),
    Tool("click_control", "Нажать кнопку или пункт меню в окне программы по названию (из window_controls). "
         "Каждое нажатие хозяин подтверждает в окне Джарвиса.",
         _obj({"window": {"type": "string", "description": "Номер окна (#1234) или часть заголовка"},
               "control": {"type": "string", "description": "Название кнопки, как в window_controls"}},
              ["window", "control"]), _click_control, "Нажимаю кнопку"),
]

BY_NAME = {t.name: t for t in TOOLS}


CLAUDE_SKIP = {"internet_search"}  # у Claude поиск свой (web_search) — всегда без этого инструмента


def api_tools(cfg: Config) -> list[dict]:
    """Все инструменты для запроса к Claude. Набор постоянный, чтобы кэш и разговор не ломались."""
    tools = [t.to_api() for t in TOOLS if t.name not in CLAUDE_SKIP]
    if cfg.get("web_search", True):
        tools += [
            {"type": "web_search_20260318", "name": "web_search", "max_uses": 5},
            {"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": 5},
        ]
    return tools


def run_tool(ctx: ToolContext, name: str, args: Any) -> tuple[str, bool]:
    """Выполнить инструмент. Возвращает (результат, ошибка ли)."""
    tool = BY_NAME.get(name)
    if tool is None:
        return f"Нет инструмента {name}", True
    if ctx.stopped():
        return "Хозяин остановил ответ — не выполнено.", True
    problem = validate(tool.schema, args)
    if problem:
        return f"INVALID_INPUT: {problem}. Получено: {json.dumps(args, ensure_ascii=False)[:500]}", True
    started = time.monotonic()
    result: tuple[str, bool]
    try:
        result = tool.run(ctx, **args), False
    except ToolError as e:
        result = str(e), True
    except Exception as e:  # noqa: BLE001 — любая поломка инструмента уходит модели как ошибка, а не роняет разговор
        result = f"Сбой инструмента {name}: {type(e).__name__}: {e}", True
    from . import monitor  # noqa: PLC0415 — monitor зависит от hardware, а не от tools: без круга импортов
    monitor.METRICS.add_tool(name, (time.monotonic() - started) * 1000, not result[1])
    return result
