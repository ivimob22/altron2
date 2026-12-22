"""Виджет «Ядро поверх окон»: маленькое прозрачное окно с плазменным ядром Джарвиса (только Windows).

Ядро висит поверх всех программ и показывает, чем занят Джарвис: слушает, думает, выполняет команду,
говорит. Его можно взять мышкой и поставить куда угодно — место и размер запоминаются.

Как устроено:
- это второе окно того же pywebview со страницей /widget: рисует то же ядро (web/plasma-core.js),
  что и главное окно, поэтому виджет не может выглядеть или вести себя иначе;
- сам виджет ничего не слушает и не решает: состояние присылает окно Джарвиса (/api/app/core → шина
  событий), а нажатия на виджет выполняет тоже оно (как пункты меню в трее);
- окно круглое: углы не перехватывают щелчки, предназначенные программам под ним;
- окно не забирает фокус (WS_EX_NOACTIVATE): можно печатать в другой программе и нажимать на ядро;
- прозрачность — per-pixel alpha от DWM (DwmEnableBlurBehindWindow с пустой областью, как в Tauri и GLFW).
  Если она не сработает, останется тёмный круг с ядром, а не чёрный квадрат.

Все координаты здесь — физические пиксели: так виджет не прыгает на мониторах с разным масштабом.
"""
from __future__ import annotations

import logging
import sys
import threading
import time
from typing import Any, Callable

from . import winctl

log = logging.getLogger("altron.widget")

TITLE = "Джарвис — виджет"
SIZES = {"small": 150, "medium": 200, "large": 270}  # сторона окна при масштабе Windows 100 %
DEFAULT_SIZE = "medium"
STATES = ("idle", "listening", "processing", "thinking", "executing", "speaking", "error")

DRAG_START = 4      # сдвиг меньше — это щелчок, а не перетаскивание
DRAG_LIMIT_S = 120  # перетаскивание не может длиться вечно, даже если отпускание кнопки потерялось
HALO = 0.16         # край окна вокруг ядра почти пустой: на эту долю виджет может заходить за край экрана
GAP = 16            # отступ от угла экрана, где виджет появляется в первый раз


def supported() -> bool:
    return sys.platform == "win32"


# ---------- Windows ----------
class Win32:
    """То, чего нет в pywebview: круглая область, прозрачность, «не забирать фокус», мышь и мониторы."""

    GWL_EXSTYLE = -20
    WS_EX_TOOLWINDOW, WS_EX_APPWINDOW, WS_EX_NOACTIVATE = 0x80, 0x40000, 0x08000000
    HWND_TOPMOST = -1
    SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE, SWP_ASYNC = 0x1, 0x2, 0x4, 0x10, 0x4000

    def __init__(self) -> None:
        import ctypes  # noqa: PLC0415
        from ctypes import wintypes as w  # noqa: PLC0415

        # Свои экземпляры библиотек: типы аргументов не должны мешать pywebview, у которого они общие.
        self.c, self.w = ctypes, w
        self.user32 = u = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi32 = g = ctypes.WinDLL("gdi32")
        self.dwmapi = d = ctypes.WinDLL("dwmapi")

        class MonitorInfo(ctypes.Structure):
            _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT), ("dwFlags", w.DWORD)]

        class BlurBehind(ctypes.Structure):
            _fields_ = [("dwFlags", w.DWORD), ("fEnable", w.BOOL), ("hRgnBlur", w.HRGN),
                        ("fTransitionOnMaximized", w.BOOL)]

        self.MonitorInfo, self.BlurBehind = MonitorInfo, BlurBehind
        for fn, args, res in (
            (u.GetWindowLongW, [w.HWND, ctypes.c_int], w.LONG),
            (u.SetWindowLongW, [w.HWND, ctypes.c_int, w.LONG], w.LONG),
            (u.SetWindowPos, [w.HWND, w.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.UINT], w.BOOL),
            (u.ShowWindow, [w.HWND, ctypes.c_int], w.BOOL),
            (u.SetWindowRgn, [w.HWND, w.HRGN, w.BOOL], ctypes.c_int),
            (u.GetWindowRect, [w.HWND, ctypes.POINTER(w.RECT)], w.BOOL),
            (u.GetCursorPos, [ctypes.POINTER(w.POINT)], w.BOOL),
            (u.GetAsyncKeyState, [ctypes.c_int], ctypes.c_short),
            (u.GetSystemMetrics, [ctypes.c_int], ctypes.c_int),
            (u.MonitorFromPoint, [w.POINT, w.DWORD], w.HMONITOR),
            (u.GetMonitorInfoW, [w.HMONITOR, ctypes.POINTER(MonitorInfo)], w.BOOL),
            (g.CreateEllipticRgn, [ctypes.c_int] * 4, w.HRGN),
            (g.CreateRectRgn, [ctypes.c_int] * 4, w.HRGN),
            (g.DeleteObject, [w.HGDIOBJ], w.BOOL),
            (d.DwmEnableBlurBehindWindow, [w.HWND, ctypes.POINTER(BlurBehind)], ctypes.c_long),
        ):
            fn.argtypes, fn.restype = args, res

    def style(self, hwnd: int) -> None:
        """Без кнопки на панели задач и в Alt+Tab; щелчок по виджету не отнимает фокус у другой программы."""
        old = self.user32.GetWindowLongW(hwnd, self.GWL_EXSTYLE)
        new = (old | self.WS_EX_TOOLWINDOW | self.WS_EX_NOACTIVATE) & ~self.WS_EX_APPWINDOW
        self.user32.SetWindowLongW(hwnd, self.GWL_EXSTYLE, new)

    def glass(self, hwnd: int) -> bool:
        """Windows смешивает окно с тем, что под ним, по прозрачности каждой точки (без размытия)."""
        empty = self.gdi32.CreateRectRgn(0, 0, -1, -1)
        try:
            bb = self.BlurBehind(0x1 | 0x2, True, empty, False)  # DWM_BB_ENABLE | DWM_BB_BLURREGION
            return self.dwmapi.DwmEnableBlurBehindWindow(hwnd, self.c.byref(bb)) == 0
        finally:
            self.gdi32.DeleteObject(empty)

    def place(self, hwnd: int, x: int, y: int, side: int) -> None:
        """Поставить окно и вырезать из него круг (областью дальше владеет Windows)."""
        self.user32.SetWindowPos(hwnd, self.HWND_TOPMOST, x, y, side, side, self.SWP_NOACTIVATE)
        self.user32.SetWindowRgn(hwnd, self.gdi32.CreateEllipticRgn(0, 0, side + 1, side + 1), True)

    def move(self, hwnd: int, x: int, y: int) -> None:
        self.user32.SetWindowPos(hwnd, None, x, y, 0, 0,
                                 self.SWP_NOSIZE | self.SWP_NOZORDER | self.SWP_NOACTIVATE | self.SWP_ASYNC)

    def show(self, hwnd: int) -> None:
        self.user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
        self.user32.SetWindowPos(hwnd, self.HWND_TOPMOST, 0, 0, 0, 0,
                                 self.SWP_NOMOVE | self.SWP_NOSIZE | self.SWP_NOACTIVATE)

    def hide(self, hwnd: int) -> None:
        self.user32.ShowWindow(hwnd, 0)

    def rect(self, hwnd: int) -> tuple[int, int, int]:
        """(x, y, сторона)."""
        r = self.w.RECT()
        self.user32.GetWindowRect(hwnd, self.c.byref(r))
        return r.left, r.top, r.right - r.left

    def cursor(self) -> tuple[int, int]:
        p = self.w.POINT()
        self.user32.GetCursorPos(self.c.byref(p))
        return p.x, p.y

    def pressed(self) -> bool:
        """Нажата ли основная кнопка мыши (у левшей — правая)."""
        return bool(self.user32.GetAsyncKeyState(2 if self.user32.GetSystemMetrics(23) else 1) & 0x8000)

    def work_area(self, x: int, y: int) -> tuple[int, int, int, int]:
        """Монитор, ближайший к точке, без панели задач: (слева, сверху, справа, снизу)."""
        info = self.MonitorInfo()
        info.cbSize = self.c.sizeof(info)
        mon = self.user32.MonitorFromPoint(self.w.POINT(x, y), 2)  # MONITOR_DEFAULTTONEAREST
        self.user32.GetMonitorInfoW(mon, self.c.byref(info))
        r = info.rcWork
        return r.left, r.top, r.right, r.bottom

    def scale(self, hwnd: int) -> float:
        try:
            return (self.user32.GetDpiForWindow(hwnd) or 96) / 96
        except AttributeError:  # Windows 10 до 1607
            return 1.0


def _clear_background(window: Any) -> None:
    """Прозрачный фон у страницы (WebView2). Менять его можно только в потоке окна."""
    from System import Func, Type  # noqa: PLC0415 — .NET: pywebview его уже загрузил
    from System.Drawing import Color  # noqa: PLC0415

    form = window.native

    def do() -> None:
        form.webview.DefaultBackgroundColor = Color.Transparent

    form.Invoke(Func[Type](do))


# ---------- где стоит виджет ----------
def fit(x: int, y: int, side: int, area: tuple[int, int, int, int]) -> tuple[int, int]:
    """Сдвинуть виджет так, чтобы ядро целиком было на экране (пустой край вокруг ядра — не в счёт)."""
    left, top, right, bottom = area
    halo = int(side * HALO)
    return (max(left - halo, min(x, right - side + halo)), max(top - halo, min(y, bottom - side + halo)))


# ---------- что виджет может попросить из JavaScript ----------
class WidgetApi:
    """window.pywebview.api на странице /widget. Только сам виджет и действия, как в меню трея."""

    def __init__(self, widget: "Widget"):
        self._widget = widget

    def drag(self, press: int, x: float, y: float) -> dict:
        """Кнопку нажали в точке (x, y) окна: вести его за мышью, пока не отпустят. {"moved": False} — щелчок."""
        return {"moved": self._widget.drag(int(press), (round(x), round(y)))}

    def release(self, press: int, x: float, y: float) -> None:
        self._widget.release(int(press), (round(x), round(y)))

    def action(self, name: str) -> bool:
        return self._widget.act(str(name))

    def resize(self, step: int) -> str:
        return self._widget.step_size(1 if int(step) > 0 else -1)


class Widget:
    """Окно виджета. actions — {"talk": fn, "mic": fn, "open": fn, "off": fn}: выполняет главное окно."""

    def __init__(self, webview: Any, url: str, store: Any, actions: dict[str, Callable[[], Any]], *,
                 win: Any = None, clear_background: Callable[[Any], None] = _clear_background):
        self._webview, self._url, self._store, self._actions = webview, url, store, actions
        self._win = win
        self._clear_background = clear_background
        self._lock = threading.RLock()
        self._drag_lock = threading.Lock()
        self._released = 0      # номер последнего отпущенного нажатия (номера даёт страница)
        self._release_at = (0, 0)  # и точка окна, над которой его отпустили
        self._paused = False    # спрятан на время снимка экрана
        self._finished = False  # Джарвис выключается: новое окно не дало бы ему закрыться
        self.window: Any = None
        self.hwnd = 0

    # --- настройки ---
    @property
    def enabled(self) -> bool:
        return self._store.get_setting("widget", "1") == "1"

    @property
    def size(self) -> str:
        s = self._store.get_setting("widget_size", DEFAULT_SIZE)
        return s if s in SIZES else DEFAULT_SIZE

    def _side(self) -> int:
        return round(SIZES[self.size] * self._win.scale(self.hwnd))

    def _saved_place(self, side: int) -> tuple[int, int]:
        """Прежнее место; в первый раз — правый нижний угол главного экрана."""
        try:
            x, y = (int(v) for v in self._store.get_setting("widget_pos", "").split(","))
        except ValueError:
            left, top, right, bottom = self._win.work_area(0, 0)
            x, y = right - side - GAP, bottom - side - GAP
        return fit(x, y, side, self._win.work_area(x + side // 2, y + side // 2))

    # --- окно ---
    def open(self) -> bool:
        """Показать виджет. False — не получилось (Джарвис работает и без него)."""
        with self._lock:
            if self.window is not None or self._finished:
                return not self._finished
            try:
                if self._win is None:
                    self._win = Win32()
                px = SIZES[self.size]
                window = self._webview.create_window(
                    TITLE, url=self._url, js_api=WidgetApi(self), width=px, height=px, min_size=(60, 60),
                    resizable=False, frameless=True, easy_drag=False, shadow=False, focus=False, on_top=True,
                    hidden=True, background_color="#000000")
                self.window = window
                self.hwnd = int(window.native.Handle.ToInt64())
                winctl.OVERLAYS.add(self.hwnd)
                window.events.closed += lambda: self._forget(window)
                self._win.style(self.hwnd)
                if not self._win.glass(self.hwnd):
                    log.info("виджет: Windows не дала прозрачность — фон останется тёмным кругом")
                self._clear_background(window)
                side = self._side()
                self._win.place(self.hwnd, *self._saved_place(side), side)
                # Показывается, когда страница нарисована: пустого круга на экране не бывает.
                window.events.loaded += self.show
                if window.events.loaded.is_set():
                    self.show()
                return True
            except Exception:  # noqa: BLE001 — виджет не должен мешать Джарвису запуститься
                log.exception("виджет не открылся")
                self.close()
                return False

    def _forget(self, window: Any) -> None:
        with self._lock:
            if self.window is window:
                winctl.OVERLAYS.discard(self.hwnd)
                self.window, self.hwnd = None, 0

    def close(self, finish: bool = False) -> None:
        """Закрыть окно виджета. finish — Джарвис выключается, больше не открывать."""
        with self._lock:
            self._finished = self._finished or finish
            window = self.window
            self._forget(window)
        if window is not None:
            try:
                window.destroy()
            except Exception:  # noqa: BLE001
                log.exception("виджет не закрылся")

    def show(self) -> None:
        if self.hwnd and not self._paused:
            self._win.show(self.hwnd)

    def pause(self) -> None:
        """Спрятать на время снимка экрана: на снимке должен быть экран хозяина, а не ядро."""
        self._paused = True
        if self.hwnd:
            self._win.hide(self.hwnd)

    def resume(self) -> None:
        self._paused = False
        self.show()

    def set_enabled(self, on: bool) -> bool:
        """Включить или выключить (запоминается). Возвращает, что получилось."""
        if on and not self.open():
            return False
        self._store.set_setting("widget", "1" if on else "0")
        if not on:
            self.close()
        return on

    def set_size(self, size: str) -> str:
        if size not in SIZES:
            raise ValueError("размер виджета: " + ", ".join(SIZES))
        self._store.set_setting("widget_size", size)
        with self._lock:
            if self.hwnd:
                x, y, old = self._win.rect(self.hwnd)
                side = self._side()
                cx, cy = x + old // 2, y + old // 2  # растёт из центра, а не из угла
                x, y = fit(cx - side // 2, cy - side // 2, side, self._win.work_area(cx, cy))
                self._win.place(self.hwnd, x, y, side)
                self._store.set_setting("widget_pos", f"{x},{y}")
        return size

    def step_size(self, step: int) -> str:
        names = list(SIZES)
        return self.set_size(names[max(0, min(len(names) - 1, names.index(self.size) + step))])

    # --- мышь ---
    def drag(self, press: int, grab: tuple[int, int]) -> bool:
        """Вести окно за мышью, пока кнопка нажата. True — окно двигали, False — это щелчок.

        grab — за какую точку окна взяли (физические пиксели). Её сообщает страница: пока нажатие дошло сюда,
        мышь могла уехать, и если считать от того места, где она сейчас, ядро отставало бы от курсора.
        Конец — по настоящей кнопке мыши или по отпусканию, о котором сообщила страница: когда впереди
        программа с правами администратора, Windows не говорит нам о кнопке, и остаётся только страница."""
        hwnd = self.hwnd
        if not hwnd or not self._drag_lock.acquire(blocking=False):
            return True  # уже ведём: второе нажатие — не щелчок
        try:
            win = self._win
            x0, y0, side = win.rect(hwnd)
            cx, cy = x0 + grab[0], y0 + grab[1]
            moved = seen = False
            last = (x0, y0)
            deadline = time.monotonic() + DRAG_LIMIT_S
            while self.hwnd == hwnd and self._released < press and time.monotonic() < deadline:
                if win.pressed():
                    seen = True
                elif seen:
                    break
                mx, my = win.cursor()
                if moved or max(abs(mx - cx), abs(my - cy)) >= DRAG_START:
                    moved = True
                    spot = (x0 + mx - cx, y0 + my - cy)
                    if spot != last:
                        last = spot
                        win.move(hwnd, *spot)
                time.sleep(0.008)
            if not moved and self._released == press and self.hwnd == hwnd:
                # Подвинули и отпустили раньше, чем нажатие дошло: поставить туда, где отпустили.
                dx, dy = self._release_at[0] - grab[0], self._release_at[1] - grab[1]
                if max(abs(dx), abs(dy)) >= DRAG_START:
                    moved, last = True, (x0 + dx, y0 + dy)
                    win.move(hwnd, *last)
            if moved and self.hwnd == hwnd:
                x, y = fit(*last, side, win.work_area(last[0] + side // 2, last[1] + side // 2))
                if (x, y) != last:
                    win.move(hwnd, x, y)  # утащили за край — вернуть ядро на экран
                self._store.set_setting("widget_pos", f"{x},{y}")
            return moved
        finally:
            self._drag_lock.release()

    def release(self, press: int, at: tuple[int, int]) -> None:
        if press > self._released:
            self._release_at, self._released = at, press

    def act(self, name: str) -> bool:
        fn = self._actions.get(name)
        if fn is None:
            return False
        try:
            fn()
        except Exception:  # noqa: BLE001
            log.exception("действие виджета %s", name)
            return False
        return True
