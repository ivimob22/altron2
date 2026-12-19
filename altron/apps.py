"""Программы на этом компьютере: найти установленные и открыть нужную.

Джарвис запускает только то, что есть в списке программ системы (меню «Пуск», папка
«Программы», ярлыки .desktop), без произвольных команд и без параметров запуска.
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
from pathlib import Path

CACHE_SECONDS = 600


@dataclass(frozen=True)
class App:
    name: str
    target: str       # Windows: AppID или путь к ярлыку; macOS: путь к .app; Linux: путь к .desktop
    kind: str         # appid | shortcut | command | bundle | desktop


# Встроенные программы Windows, которых нет в меню «Пуск» под понятными именами.
WINDOWS_BUILTIN = [
    App("Блокнот (Notepad)", "notepad.exe", "command"),
    App("Калькулятор (Calculator)", "calc.exe", "command"),
    App("Проводник (File Explorer)", "explorer.exe", "command"),
    App("Paint", "mspaint.exe", "command"),
    App("Диспетчер задач (Task Manager)", "taskmgr.exe", "command"),
    App("Параметры Windows (Settings)", "ms-settings:", "command"),
]


def _norm(s: str) -> str:
    return re.sub(r"[^\w]+", " ", s.lower().replace("ё", "е")).strip()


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
    for b in WINDOWS_BUILTIN:
        apps.setdefault(_norm(b.name), b)
    return list(apps.values())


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


# ---------- выбор и запуск ----------
def find(apps: list[App], query: str) -> tuple[App | None, list[App]]:
    """Найти программу по названию: (точное совпадение или единственный вариант, похожие варианты)."""
    q = _norm(query)
    if not q:
        return None, []
    exact = [a for a in apps if _norm(a.name) == q]
    if exact:
        return exact[0], exact
    words = q.split()
    similar = [a for a in apps if all(w in _norm(a.name) for w in words)]
    if len(similar) == 1:
        return similar[0], similar
    # «Telegram Desktop» на запрос «телеграм» не найдётся по словам — пусть выберет модель из списка
    return None, similar


def launch(app: App) -> None:
    system = platform.system()
    if system == "Windows":
        if app.kind == "appid":
            subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app.target}"])  # noqa: S603,S607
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
