"""Программы на этом компьютере: найти установленные и открыть нужную.

Джарвис запускает только то, что есть в списке программ системы (меню «Пуск», ярлыки на рабочем
столе, папка «Программы», ярлыки .desktop) и известные консольные программы из CONSOLE_APPS
(например, Claude Code), без произвольных команд и без параметров запуска.

Названия ищутся «на слух»: русская речь записывает английские названия кириллицей («клод код»,
«дискорд», «вс код»), поэтому запрос и названия сравниваются по звучанию (sound_key) и через
словарь привычных русских названий (ALIASES).
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

CACHE_SECONDS = 600


@dataclass(frozen=True)
class App:
    name: str
    target: str       # Windows: AppID или путь к ярлыку; macOS: путь к .app; Linux: путь к .desktop
    kind: str         # appid | shortcut | command | console | bundle | desktop


# Встроенные программы Windows, которых нет в меню «Пуск» под понятными именами.
WINDOWS_BUILTIN = [
    App("Блокнот (Notepad)", "notepad.exe", "command"),
    App("Калькулятор (Calculator)", "calc.exe", "command"),
    App("Проводник (File Explorer)", "explorer.exe", "command"),
    App("Paint", "mspaint.exe", "command"),
    App("Диспетчер задач (Task Manager)", "taskmgr.exe", "command"),
    App("Параметры Windows (Settings)", "ms-settings:", "command"),
]


# Консольные программы, которых нет в меню «Пуск»: (название, имя команды, где ещё искать).
# Открываются в новом окне терминала; команда и путь — только отсюда, не из запроса.
CONSOLE_APPS = [
    ("Claude Code", "claude", [r"%USERPROFILE%\.local\bin\claude.exe", r"%APPDATA%\npm\claude.cmd"]),
    ("Gemini CLI", "gemini", [r"%APPDATA%\npm\gemini.cmd"]),
    ("Codex CLI", "codex", [r"%APPDATA%\npm\codex.cmd"]),
]


def _norm(s: str) -> str:
    s = s.lower().replace("ё", "е").replace("++", " plus plus ")      # Notepad++ ≠ Notepad
    return re.sub(r"[^\w]+", " ", s).strip()


# ---------- сравнение названий на слух ----------
# Как по-русски называют программы, если звучание не помогает («вс код», «хром», «телега»).
ALIASES = {
    "visual studio code": ["вс код", "вскод", "ви эс код", "вэ эс код", "вижуал студио код", "визуал студио код",
                           "vs code", "vscode"],
    "google chrome": ["хром", "гугл хром"],
    "microsoft edge": ["эдж", "едж", "эйдж"],
    "telegram": ["телега", "тг"],
    "whatsapp": ["ватсап", "вацап", "вотсап", "ватсапп"],
    "powerpoint": ["пауэрпоинт", "поверпоинт", "пауэр поинт", "презентации"],
    "excel": ["эксель", "ексель", "таблицы"],
    "word": ["ворд"],
    "counter strike": ["кс", "кска", "контра", "контр страйк"],
    "dota 2": ["дота", "дота 2"],
    "chatgpt": ["чат гпт", "чатгпт", "гпт"],
    "command prompt": ["командная строка", "консоль", "cmd"],
    "terminal": ["терминал"],
    "settings": ["настройки", "параметры"],
    "microsoft store": ["магазин", "майкрософт стор"],
    "paint": ["пэинт", "паинт", "пейнт"],
    "obs studio": ["обс", "о б с"],
    "youtube": ["ютуб", "ютьюб"],
    "epic games": ["эпик геймс", "эпик гейм", "эпик"],
    "vlc": ["влс", "влц", "вэ эл си"],
}
# Слова, которые в названиях ничего не решают: «Microsoft Word», «Telegram Desktop», «Python 3.12 (64-bit)».
FILLER = {"microsoft", "google", "desktop", "app", "application", "the", "for", "windows", "bit", "x64", "x86",
          "launcher", "hub", "программа", "программу", "приложение", "приложения", "игра", "игру", "открой", "запусти", "включи"}

_RU = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
               ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "i", "k", "l", "m", "n", "o", "p", "r", "s",
                "t", "u", "f", "h", "ts", "ch", "sh", "sch", "", "i", "", "e", "yu", "ya"]))
# Английское написание → как это звучит, записанное по-русски латиницей. Порядок важен.
_EN = [("tion", "shn"), ("you", "yu"), ("ph", "f"), ("wh", "v"), ("chr", "hr"), ("ck", "k"), ("qu", "kv"),
       ("q", "k"), ("x", "ks"), ("w", "v"), ("th", "t"), ("j", "dzh"), ("oo", "u"), ("ee", "i"), ("ea", "i"),
       ("ou", "au"), ("au", "o"), ("y", "i")]


def sound_key(word: str) -> str:
    """Звучание слова латиницей: «клод» и «Claude» → klod, «дискорд» и «Discord» → diskord."""
    w = "".join(_RU.get(ch, ch) for ch in word.lower().replace("ё", "е"))
    w = re.sub(r"c(?=[eiy])", "s", w)
    for a, b in _EN:
        w = w.replace(a, b)
    w = w.replace("c", "k")
    if len(w) > 3 and w.endswith("e") and w[-2] not in "aeiou":
        w = w[:-1]                                     # немая e: code → kod, google → gugl
    return re.sub(r"(.)\1+", r"\1", w)                # двойные буквы: apps → aps


def _words(text: str, keep: tuple[str, ...] = ()) -> list[str]:
    """Слова названия на слух, без служебных (кроме тех, что есть в запросе: keep) и чисел."""
    words = [w for w in _norm(text).split() if not w.isdigit()]
    out = [sound_key(w) for w in words if w not in FILLER or sound_key(w) in keep]
    return out or [sound_key(w) for w in words]


def _queries(query: str) -> list[list[str]]:
    """Запрос как есть и с заменой привычных русских названий на английские."""
    q = f" {_norm(query)} "
    out = [_words(query)]
    for english, spoken in ALIASES.items():
        for alias in sorted(spoken, key=len, reverse=True):
            if f" {alias} " in q:
                out.append(_words(q.replace(f" {alias} ", f" {english} ")))
                break
    return [w for w in out if w]


def _score(qwords: list[str], name: str) -> float:
    """Насколько название похоже на запрос, от 0 до 1. Каждое слово запроса ищет своё слово в названии."""
    nwords = _words(name, keep=tuple(qwords)) or [sound_key(w) for w in _norm(name).split()]
    if not nwords:
        return 0.0
    if qwords == nwords:                                 # «телеграм» и «Telegram», «клод» и «Claude»
        return 1.0
    if "".join(qwords) == "".join(nwords):              # «вскод» и «VS Code»
        return 0.97
    used: set[int] = set()
    total = 0.0
    for qw in qwords:
        best, at = 0.0, -1
        for i, nw in enumerate(nwords):
            if i in used:
                continue
            r = (1.0 if qw == nw else 0.9 if len(qw) >= 3 and nw.startswith(qw)
                 else SequenceMatcher(None, qw, nw).ratio())
            if r > best:
                best, at = r, i
        if best >= 0.72:
            used.add(at)
            total += best
    return max(0.0, total / len(qwords) - 0.07 * (len(nwords) - len(used)))


# ---------- поиск программ ----------
def _windows_apps() -> list[App]:
    apps: dict[str, App] = {}
    try:  # все программы меню «Пуск», включая приложения из Microsoft Store
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"],
            capture_output=True, timeout=20, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.decode("utf-8", errors="replace").strip()
        data = json.loads(out) if out else []
        for item in data if isinstance(data, list) else [data]:
            name, appid = item.get("Name"), item.get("AppID")
            if name and appid:
                apps.setdefault(_norm(name), App(name, appid, "appid"))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    if not apps:  # запасной путь: ярлыки меню «Пуск»
        roots = [Path(os.environ.get("ProgramData", r"C:\ProgramData")),
                 Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))]
        for root in roots:
            start = root / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            for f in start.rglob("*") if start.exists() else []:
                if f.suffix.lower() in (".lnk", ".url", ".appref-ms"):
                    apps.setdefault(_norm(f.stem), App(f.stem, str(f), "shortcut"))
    # ярлыки на рабочем столе (в том числе в OneDrive) — там часто то, чего нет в «Пуске»
    home = Path.home()
    desktops = [home / "Desktop", home / "OneDrive" / "Desktop", home / "OneDrive" / "Рабочий стол",
                Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Desktop"]
    for d in desktops:
        for f in d.glob("*") if d.is_dir() else []:
            if f.suffix.lower() in (".lnk", ".url", ".appref-ms"):
                apps.setdefault(_norm(f.stem), App(f.stem, str(f), "shortcut"))
    for b in WINDOWS_BUILTIN:
        apps.setdefault(_norm(b.name), b)
    for c in console_apps():
        apps.setdefault(_norm(c.name), c)
    return list(apps.values())


def console_apps(which=shutil.which) -> list[App]:
    """Консольные программы из CONSOLE_APPS, которые установлены (в PATH или в обычных местах)."""
    found = []
    for name, command, places in CONSOLE_APPS:
        path = which(command)
        if not path:
            path = next((p for p in (os.path.expandvars(x) for x in places)
                         if "%" not in p and Path(p).is_file()), None)
        if path:
            found.append(App(name, path, "console"))
    return found


def _mac_apps() -> list[App]:
    apps: dict[str, App] = {}
    for root in (Path("/Applications"), Path("/System/Applications"), Path.home() / "Applications"):
        if not root.exists():
            continue
        for f in list(root.glob("*.app")) + list(root.glob("*/*.app")):
            apps.setdefault(_norm(f.stem), App(f.stem, str(f), "bundle"))
    return list(apps.values())


def _linux_apps() -> list[App]:
    apps: dict[str, App] = {}
    dirs = [Path.home() / ".local/share/applications", Path("/usr/share/applications"),
            Path("/usr/local/share/applications"), Path("/var/lib/flatpak/exports/share/applications")]
    for d in dirs:
        for f in d.glob("*.desktop") if d.exists() else []:
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if re.search(r"^NoDisplay\s*=\s*true", text, re.M | re.I):
                continue
            m = re.search(r"^Name\[ru\]\s*=\s*(.+)$", text, re.M) or re.search(r"^Name\s*=\s*(.+)$", text, re.M)
            if m:
                name = m.group(1).strip()
                apps.setdefault(_norm(name), App(name, str(f), "desktop"))
    return list(apps.values())


_cache: tuple[float, list[App]] | None = None
_cache_lock = threading.Lock()


def installed_apps(refresh: bool = False) -> list[App]:
    global _cache
    with _cache_lock:
        if _cache and not refresh and time.time() - _cache[0] < CACHE_SECONDS:
            return _cache[1]
        system = platform.system()
        found = _windows_apps() if system == "Windows" else _mac_apps() if system == "Darwin" else _linux_apps()
        found.sort(key=lambda a: a.name.lower())
        _cache = (time.time(), found)
        return found


def cached_apps() -> list[App]:
    """Уже найденные программы, без нового поиска (для подсказки распознаванию речи)."""
    with _cache_lock:
        return _cache[1] if _cache else []


# ---------- выбор и запуск ----------
SURE, CLEAR_LEAD, SIMILAR = 0.86, 0.06, 0.6


def find(apps: list[App], query: str) -> tuple[App | None, list[App]]:
    """Найти программу по названию, в том числе сказанному по-русски («клод код», «дискорд»):
    (уверенный выбор или None, похожие варианты — самые похожие первыми)."""
    q = _norm(query)
    if not q:
        return None, []
    exact = [a for a in apps if _norm(a.name) == q]
    if exact:
        return exact[0], exact
    variants = _queries(query)
    if not variants:
        return None, []
    scored = sorted(((max(_score(v, a.name) for v in variants), a) for a in apps), key=lambda x: -x[0])
    similar = [a for sc, a in scored if sc >= SIMILAR]
    if similar:
        best = scored[0][0]
        second = scored[1][0] if len(scored) > 1 else 0.0
        if best >= SURE and best - second >= CLEAR_LEAD:
            return scored[0][1], similar
        if len(similar) == 1 and best >= 0.75:
            return similar[0], similar
    return None, similar


def launch(app: App) -> None:
    system = platform.system()
    if system == "Windows":
        if app.kind == "appid":
            subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app.target}"])  # noqa: S603,S607
        elif app.kind == "console":
            # Своё окно терминала в домашней папке; путь — только из console_apps(), без параметров.
            subprocess.Popen(["cmd.exe", "/k", app.target], cwd=str(Path.home()),  # noqa: S603,S607
                             creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        else:
            os.startfile(app.target)  # type: ignore[attr-defined]  # noqa: S606
    elif system == "Darwin":
        subprocess.Popen(["open", "-a", app.target])  # noqa: S603,S607
    else:
        if shutil.which("gtk-launch"):
            subprocess.Popen(["gtk-launch", Path(app.target).name])  # noqa: S603,S607
        elif shutil.which("gio"):
            subprocess.Popen(["gio", "launch", app.target])  # noqa: S603,S607
        else:
            raise OSError("не нашёл gtk-launch или gio, чтобы запустить программу")


def open_path(path: Path) -> None:
    """Открыть файл или папку программой по умолчанию."""
    system = platform.system()
    if system == "Windows":
        os.startfile(str(path))  # type: ignore[attr-defined]  # noqa: S606
    elif system == "Darwin":
        subprocess.Popen(["open", str(path)])  # noqa: S603,S607
    else:
        subprocess.Popen(["xdg-open", str(path)])  # noqa: S603,S607
