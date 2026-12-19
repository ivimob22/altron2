"""Запуск Джарвиса при входе в Windows: запись «Jarvis» в HKCU\\...\\Run (только для этого пользователя,
без прав администратора). Джарвис запускается свёрнутым в трей (--hidden).

Прежний способ из install.ps1 -Autostart — файл Altron.cmd в папке «Автозагрузка»: он тоже
распознаётся, а при выключении автозапуска удаляется, чтобы Джарвис не запускался дважды.
Запись «Altron» от прежнего имени (Альтрон) удаляется при включении и выключении: иначе при входе
запустились бы оба и спорили за один порт.
На macOS и Linux автозапуск настраивает install.sh --autostart.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE = "Jarvis"
OLD_VALUES = ("Altron",)  # прежнее имя


def supported() -> bool:
    return sys.platform == "win32"


def command_line(home: Path) -> str:
    """Чем запускать: Jarvis.exe или pythonw.exe из venv проекта с точкой входа без консоли."""
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}" app --hidden'
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    if pythonw.exists():
        exe = pythonw
    entry = Path(__file__).resolve().parent.parent / "packaging" / "altron_app.py"
    home_arg = f' --home "{home}"' if home else ""
    return f'"{exe}" "{entry}" app --hidden{home_arg}'


def legacy_file() -> Path | None:
    """Altron.cmd в папке «Автозагрузка» от старого install.ps1 -Autostart."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "Altron.cmd"


def _winreg(mod: Any = None) -> Any:
    if mod is not None:
        return mod
    import winreg  # noqa: PLC0415
    return winreg


def status(winreg_mod: Any = None) -> dict:
    """{"supported", "enabled", "command", "legacy"} — включён ли автозапуск и чем."""
    if not supported() and winreg_mod is None:
        return {"supported": False, "enabled": False, "command": "", "legacy": False}
    wr = _winreg(winreg_mod)
    command = ""
    try:
        with wr.OpenKey(wr.HKEY_CURRENT_USER, RUN_KEY) as key:
            command = str(wr.QueryValueEx(key, VALUE)[0])
    except OSError:
        pass
    legacy = legacy_file()
    has_legacy = bool(legacy and legacy.exists())
    return {"supported": True, "enabled": bool(command) or has_legacy, "command": command, "legacy": has_legacy}


def _drop_old_values(wr: Any) -> None:
    for name in OLD_VALUES:
        try:
            with wr.OpenKey(wr.HKEY_CURRENT_USER, RUN_KEY, 0, wr.KEY_SET_VALUE) as key:
                wr.DeleteValue(key, name)
        except OSError:
            pass


def enable(home: Path, winreg_mod: Any = None) -> dict:
    if not supported() and winreg_mod is None:
        raise OSError("Автозапуск из окна настраивается только в Windows; на macOS и Linux — ./install.sh --autostart")
    wr = _winreg(winreg_mod)
    with wr.CreateKey(wr.HKEY_CURRENT_USER, RUN_KEY) as key:
        wr.SetValueEx(key, VALUE, 0, wr.REG_SZ, command_line(home))
    _drop_old_values(wr)
    legacy = legacy_file()
    if legacy and legacy.exists():  # прежний способ — убрать, иначе два Джарвиса при входе
        legacy.unlink()
    return status(winreg_mod)


def disable(winreg_mod: Any = None) -> dict:
    if not supported() and winreg_mod is None:
        return status(winreg_mod)
    wr = _winreg(winreg_mod)
    try:
        with wr.OpenKey(wr.HKEY_CURRENT_USER, RUN_KEY, 0, wr.KEY_SET_VALUE) as key:
            wr.DeleteValue(key, VALUE)
    except OSError:
        pass
    _drop_old_values(wr)
    legacy = legacy_file()
    if legacy and legacy.exists():
        legacy.unlink()
    return status(winreg_mod)
