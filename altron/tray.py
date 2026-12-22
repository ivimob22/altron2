"""Значок Джарвиса в области уведомлений (System Tray) и глобальная клавиша вызова окна.

Трей — пакет pystray (ставится вместе с Джарвисом на Windows). Если его нет или он не запустился,
Джарвис работает как раньше — обычным окном, которое закрывается крестиком. В macOS и Linux трей
включается только переменной ALTRON_TRAY=1: там значок виден не во всех оболочках.

Глобальная клавиша — RegisterHotKey из Windows (без перехвата всей клавиатуры и без сторонних
пакетов): Джарвис узнаёт только о нажатии своего сочетания. На других системах её нет.
"""
from __future__ import annotations

import logging
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("altron.tray")

ICON_PNG = Path(__file__).resolve().parent / "web" / "tray.png"
DEFAULT_HOTKEY = "Ctrl+Alt+A"

# Пункты меню: (надпись, действие). Действия выполняет окно (desktop.run).
MENU = [
    ("Открыть Джарвиса", "show"),
    ("Включить микрофон", "mic_on"),
    ("Выключить микрофон", "mic_off"),
    ("Приостановить голос", "voice_pause"),
    ("Настройки", "settings"),
    ("Завершить работу", "quit"),
]
WIDGET_ITEM = ("Показать или спрятать виджет", "widget")  # только там, где виджет есть (Windows)


def _load_pystray() -> Any:
    # В Linux значок виден не везде (в GNOME и без оболочки системного трея нет), а pystray об этом
    # не сообщает — окно пряталось бы «в никуда». Поэтому вне Windows трей только по ALTRON_TRAY=1.
    if sys.platform != "win32" and os.environ.get("ALTRON_TRAY") != "1":
        return None
    try:
        import pystray  # noqa: PLC0415 — на Linux без дисплея падает уже при импорте
        return pystray
    except Exception as e:  # noqa: BLE001
        log.info("трей недоступен: %s: %s", type(e).__name__, e)
        return None


def _icon_image(mic: bool = False) -> Any:
    """Картинка для трея; с включённым микрофоном — красная точка в углу: микрофон не включается скрытно."""
    from PIL import Image, ImageDraw  # noqa: PLC0415 — Pillow приходит вместе с pystray

    try:
        img = Image.open(ICON_PNG).convert("RGBA").resize((64, 64))
    except OSError:
        img = Image.new("RGBA", (64, 64), (7, 16, 31, 255))
        ImageDraw.Draw(img).ellipse((10, 10, 54, 54), outline=(0, 229, 255, 255), width=6)
    if mic:
        ImageDraw.Draw(img).ellipse((38, 38, 62, 62), fill=(255, 59, 92, 255), outline=(7, 16, 31, 255), width=3)
    return img


class Tray:
    """Значок в трее с меню. actions — {"show": fn, "mic_on": fn, …}; вызовы идут из потока трея."""

    def __init__(self, title: str, actions: dict[str, Callable[[], Any]], pystray_mod: Any = None,
                 image: Callable[[bool], Any] = _icon_image):
        self.title = title
        self.actions = actions
        self._pystray = pystray_mod
        self._image = image
        self.icon: Any = None
        self.mic = False

    def _do(self, action: str) -> Callable[..., None]:
        def handler(*_a: Any) -> None:
            fn = self.actions.get(action)
            if not fn:
                return
            try:
                fn()
            except Exception:  # noqa: BLE001 — ошибка одного пункта не должна ронять трей
                log.exception("пункт трея %s", action)
        return handler

    def start(self) -> bool:
        """Показать значок. False — трей недоступен (Джарвис работает без него)."""
        ps = self._pystray or _load_pystray()
        if ps is None:
            return False
        try:
            menu = MENU[:-1] + [WIDGET_ITEM] * ("widget" in self.actions) + MENU[-1:]
            items = [ps.MenuItem(label, self._do(action), default=(action == "show"))
                     for label, action in menu]
            items.insert(len(items) - 1, ps.Menu.SEPARATOR)
            try:
                self.icon = ps.Icon("altron", self._image(False), self.title, ps.Menu(*items))
                self.icon.run_detached()
            except UnicodeEncodeError:
                # Xorg в Linux (python-xlib) не принимает кириллицу в заголовке значка
                self.title = "Jarvis"
                self.icon = ps.Icon("altron", self._image(False), self.title, ps.Menu(*items))
                self.icon.run_detached()
        except Exception as e:  # noqa: BLE001
            log.warning("трей не запустился: %s: %s", type(e).__name__, e)
            self.icon = None
            return False
        return True

    @property
    def running(self) -> bool:
        return self.icon is not None

    def set_mic(self, on: bool) -> None:
        """Показать в трее, что микрофон слушает (подсказка и красная точка на значке)."""
        self.mic = bool(on)
        if not self.icon:
            return
        try:
            self.icon.title = f"{self.title} — микрофон включён" if on else self.title
            self.icon.icon = self._image(self.mic)
        except Exception:  # noqa: BLE001
            pass

    def notify(self, text: str) -> None:
        if not self.icon:
            return
        try:
            self.icon.notify(text, self.title)
        except Exception:  # noqa: BLE001 — не все оболочки умеют всплывающие уведомления
            pass

    def stop(self) -> None:
        icon, self.icon = self.icon, None
        if icon is not None:
            try:
                icon.stop()
            except Exception:  # noqa: BLE001
                pass


# ---------- глобальная клавиша (Windows) ----------
MODIFIERS = {"ctrl": 0x0002, "control": 0x0002, "alt": 0x0001, "shift": 0x0004, "win": 0x0008}
MOD_NOREPEAT = 0x4000
NAMED_KEYS = {"space": 0x20, "пробел": 0x20, "enter": 0x0D, "esc": 0x1B, "tab": 0x09, "home": 0x24, "end": 0x23,
              "insert": 0x2D, "pause": 0x13, "`": 0xC0, "~": 0xC0}
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
HOTKEY_ID = 0xA170


def parse_hotkey(text: str) -> tuple[int, int]:
    """«Ctrl+Alt+A» → (модификаторы, код клавиши). Нужен хотя бы один из Ctrl, Alt, Win: иначе сочетание
    перехватит обычный набор текста. ValueError — сочетание не понято."""
    parts = [p.strip().lower() for p in re.split(r"\s*\+\s*", text or "") if p.strip()]
    if len(parts) < 2:
        raise ValueError("Нужно сочетание вроде Ctrl+Alt+A: модификатор и клавиша.")
    *mods, key = parts
    mask = 0
    for m in mods:
        if m not in MODIFIERS:
            raise ValueError(f"Непонятный модификатор «{m}»: можно Ctrl, Alt, Shift, Win.")
        mask |= MODIFIERS[m]
    if not mask & (MODIFIERS["ctrl"] | MODIFIERS["alt"] | MODIFIERS["win"]):
        raise ValueError("В сочетании нужен Ctrl, Alt или Win — иначе оно мешало бы печатать.")
    if re.fullmatch(r"[a-z0-9]", key):
        vk = ord(key.upper())
    elif re.fullmatch(r"f([1-9]|1[0-9]|2[0-4])", key):
        vk = 0x70 + int(key[1:]) - 1
    elif key in NAMED_KEYS:
        vk = NAMED_KEYS[key]
    else:
        raise ValueError(f"Непонятная клавиша «{key}»: можно буквы A–Z, цифры, F1–F24, Space, Enter.")
    return mask, vk


def normalize_hotkey(text: str) -> str:
    """Проверить и записать сочетание единообразно: «ctrl + alt + a» → «Ctrl+Alt+A»."""
    parse_hotkey(text)
    *mods, key = [p.strip() for p in re.split(r"\s*\+\s*", text) if p.strip()]
    names = {"control": "Ctrl"}
    return "+".join([names.get(m.lower(), m.capitalize()) for m in mods] + [key.upper() if len(key) <= 3 else key.capitalize()])


class Hotkey:
    """Глобальное сочетание клавиш через RegisterHotKey: свой поток с очередью сообщений Windows."""

    def __init__(self, callback: Callable[[], Any], user32: Any = None, kernel32: Any = None):
        self.callback = callback
        self._user32 = user32
        self._kernel32 = kernel32
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self.combo = ""
        self.error = ""

    def _libs(self) -> tuple[Any, Any] | None:
        if self._user32 is not None:
            return self._user32, self._kernel32
        if sys.platform != "win32":
            return None
        import ctypes  # noqa: PLC0415
        return ctypes.windll.user32, ctypes.windll.kernel32

    def start(self, combo: str) -> bool:
        """Включить сочетание (прежнее выключается). False и self.error — если не вышло
        (например, его уже заняла другая программа)."""
        self.stop()
        self.error = ""
        if not combo:
            return False
        try:
            mods, vk = parse_hotkey(combo)
        except ValueError as e:
            self.error = str(e)
            return False
        libs = self._libs()
        if libs is None:
            self.error = "Глобальная клавиша работает только в Windows."
            return False
        user32, kernel32 = libs
        ready = threading.Event()
        result: dict[str, bool] = {}

        def loop() -> None:
            import ctypes  # noqa: PLC0415
            from ctypes import wintypes  # noqa: PLC0415

            self._thread_id = kernel32.GetCurrentThreadId()
            ok = bool(user32.RegisterHotKey(None, HOTKEY_ID, mods | MOD_NOREPEAT, vk))
            result["ok"] = ok
            ready.set()
            if not ok:
                return
            msg = wintypes.MSG()
            try:
                while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                    if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                        try:
                            self.callback()
                        except Exception:  # noqa: BLE001
                            log.exception("глобальная клавиша")
            finally:
                user32.UnregisterHotKey(None, HOTKEY_ID)

        self._thread = threading.Thread(target=loop, name="altron-hotkey", daemon=True)
        self._thread.start()
        ready.wait(3)
        if not result.get("ok"):
            self._thread = None
            self.error = f"Сочетание {combo} уже занято другой программой — выберите другое."
            return False
        self.combo = combo
        return True

    def stop(self) -> None:
        thread, self._thread = self._thread, None
        if thread is not None and self._thread_id:
            libs = self._libs()
            if libs:
                libs[0].PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            thread.join(2)
        self.combo = ""
