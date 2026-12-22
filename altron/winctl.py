"""Управление окнами Windows: список открытых окон, активное окно, переключение, свернуть и развернуть,
открыть страницу «Параметров» из белого списка, посмотреть и нажать кнопку в программе.

Границы (то, чего здесь нет нарочно):
- никаких команд, скриптов и ввода произвольного текста в чужие программы;
- закрыть окно и нажать кнопку в программе можно только после подтверждения хозяином в окне
  Джарвиса (altron/confirm.py); из Telegram и терминала эти действия не выполняются;
- страницы «Параметров» — только из списка SETTINGS_PAGES;
- всё выключается настройкой allow_window_control (config.yaml) или в окне ⚙️.

Список окон, фокус и сворачивание — через user32 (ctypes), без сторонних пакетов. Кнопки внутри
программ — через UI Automation пакета pywinauto, если он установлен (pip install pywinauto).
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import Any

MAX_WINDOWS = 60
MAX_CONTROLS = 80

# Страницы «Параметров Windows», которые Джарвис может открыть: id → (название, адрес).
SETTINGS_PAGES = {
    "display": ("Экран", "ms-settings:display"),
    "sound": ("Звук", "ms-settings:sound"),
    "bluetooth": ("Bluetooth и устройства", "ms-settings:bluetooth"),
    "network": ("Сеть и Интернет", "ms-settings:network"),
    "wifi": ("Wi-Fi", "ms-settings:network-wifi"),
    "notifications": ("Уведомления", "ms-settings:notifications"),
    "power": ("Питание", "ms-settings:powersleep"),
    "storage": ("Память устройства", "ms-settings:storagesense"),
    "apps": ("Приложения", "ms-settings:appsfeatures"),
    "default_apps": ("Приложения по умолчанию", "ms-settings:defaultapps"),
    "microphone_privacy": ("Доступ к микрофону", "ms-settings:privacy-microphone"),
    "camera_privacy": ("Доступ к камере", "ms-settings:privacy-webcam"),
    "windows_update": ("Центр обновления Windows", "ms-settings:windowsupdate"),
    "personalization": ("Персонализация", "ms-settings:personalization"),
    "date_time": ("Дата и время", "ms-settings:dateandtime"),
    "language": ("Язык и регион", "ms-settings:regionlanguage"),
    "mouse": ("Мышь", "ms-settings:mousetouchpad"),
    "startup_apps": ("Автозагрузка", "ms-settings:startupapps"),
}
ACTIONS = ("focus", "minimize", "maximize", "restore", "close")
OVERLAYS: set[int] = set()  # виджет Джарвиса: в списке окон его нет, свернуть или закрыть его инструментом нельзя
DANGEROUS = {"close"}


class WinError(Exception):
    pass


@dataclass
class Window:
    handle: int
    title: str
    process: str = ""
    active: bool = False
    minimized: bool = False

    def line(self) -> str:
        marks = (" (активное)" if self.active else "") + (" (свёрнуто)" if self.minimized else "")
        proc = f" — {self.process}" if self.process else ""
        return f"#{self.handle}: {self.title}{proc}{marks}"


class Win32Backend:
    """Настоящие окна Windows через user32."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise WinError("Управление окнами работает только в Windows.")
        import ctypes  # noqa: PLC0415
        from ctypes import wintypes  # noqa: PLC0415

        self.ctypes, self.wintypes = ctypes, wintypes
        self.user32 = ctypes.windll.user32

    def _title(self, hwnd: int) -> str:
        n = self.user32.GetWindowTextLengthW(hwnd)
        buf = self.ctypes.create_unicode_buffer(n + 1)
        self.user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value

    def _process(self, hwnd: int) -> str:
        pid = self.wintypes.DWORD()
        self.user32.GetWindowThreadProcessId(hwnd, self.ctypes.byref(pid))
        try:
            import psutil  # noqa: PLC0415
            return psutil.Process(pid.value).name()
        except Exception:  # noqa: BLE001
            return ""

    def windows(self) -> list[Window]:
        found: list[int] = []
        proto = self.ctypes.WINFUNCTYPE(self.wintypes.BOOL, self.wintypes.HWND, self.wintypes.LPARAM)

        def cb(hwnd: int, _lp: int) -> bool:
            # только видимые окна верхнего уровня с заголовком, без «служебных» (у которых есть владелец)
            if self.user32.IsWindowVisible(hwnd) and self.user32.GetWindowTextLengthW(hwnd) and \
                    not self.user32.GetWindow(hwnd, 4) and int(hwnd) not in OVERLAYS:  # 4 — GW_OWNER
                found.append(int(hwnd))
            return True
        self.user32.EnumWindows(proto(cb), 0)
        active = int(self.user32.GetForegroundWindow() or 0)
        return [Window(h, self._title(h), self._process(h), h == active, bool(self.user32.IsIconic(h)))
                for h in found]

    def act(self, hwnd: int, action: str) -> None:
        if not self.user32.IsWindow(hwnd):
            raise WinError("окна уже нет")
        show = {"minimize": 6, "maximize": 3, "restore": 9}  # SW_MINIMIZE, SW_MAXIMIZE, SW_RESTORE
        if action == "focus":
            if self.user32.IsIconic(hwnd):
                self.user32.ShowWindow(hwnd, 9)
            if not self.user32.SetForegroundWindow(hwnd):
                raise WinError("Windows не дала переключиться на это окно — щёлкните по нему сами")
        elif action in show:
            self.user32.ShowWindow(hwnd, show[action])
        elif action == "close":
            self.user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE: как крестик — программа может спросить про сохранение
        else:
            raise WinError(f"нет действия {action}")

    def _uia(self, hwnd: int) -> Any:
        try:
            from pywinauto import Desktop  # noqa: PLC0415
        except ImportError:
            raise WinError("Кнопки внутри программ видны через UI Automation: установите pywinauto "
                           "(pip install pywinauto).") from None
        return Desktop(backend="uia").window(handle=hwnd)

    def controls(self, hwnd: int) -> list[tuple[str, str]]:
        out = []
        for c in self._uia(hwnd).descendants():
            info = c.element_info
            name, kind = (info.name or "").strip(), info.control_type or ""
            if name and kind in ("Button", "MenuItem", "TabItem", "CheckBox", "RadioButton", "Hyperlink", "ListItem"):
                out.append((name, kind))
            if len(out) >= MAX_CONTROLS:
                break
        return out

    def click(self, hwnd: int, name: str) -> None:
        for c in self._uia(hwnd).descendants():
            if (c.element_info.name or "").strip().lower() == name.lower():
                try:
                    c.invoke()
                except Exception:  # noqa: BLE001 — не у всех элементов есть Invoke
                    c.click_input()
                return
        raise WinError(f"в окне нет кнопки «{name}»")

    def open_uri(self, uri: str) -> None:
        os.startfile(uri)  # type: ignore[attr-defined]  # noqa: S606 — только адреса из SETTINGS_PAGES


def find_window(windows: list[Window], query: str) -> Window:
    """Окно по номеру (#123) или части заголовка / имени программы. Неоднозначно — ошибка со списком."""
    q = query.strip().lstrip("#")
    if q.isdigit():
        for w in windows:
            if w.handle == int(q):
                return w
    low = query.strip().lower()
    exact = [w for w in windows if w.title.lower() == low]
    if len(exact) == 1:
        return exact[0]
    hits = [w for w in windows if low in w.title.lower() or (w.process and low in w.process.lower())]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise WinError(f"нет открытого окна «{query}». Посмотри list_windows")
    raise WinError("под «%s» подходит несколько окон: %s. Укажи номер окна" %
                   (query, "; ".join(w.line() for w in hits[:10])))
