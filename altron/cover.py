"""Окно Джарвиса, пока WebView2 ещё запускается, и если он не запустился (только Windows).

И заставку, и страницу с ошибкой рисует WebView2. Но сам он после включения компьютера читается с диска
несколько секунд, на медленном — и полминуты, а иногда не запускается вовсе (тогда pywebview только пишет
об этом в журнал). Всё это время окно было бы пустым, поэтому:

- поверх страницы лежит надпись самой Windows: «Запускаюсь…», а когда страница нарисована, её убирают;
- не запустился — пробуем ещё раз (так советует Microsoft: обновление WebView2, прежний процесс ещё
  закрывается), а если не вышло и теперь — пишем об этом прямо в окне, с кнопкой «Открыть в браузере».

E_ABORT («Operation aborted») в журнале сразу после закрытия окна — не причина, а следствие: так WebView2
отвечает, если окно закрыли раньше, чем он успел запуститься.
"""
from __future__ import annotations

import logging
import threading
import webbrowser
from typing import Any, Callable

log = logging.getLogger("altron.cover")

BG, TEXT, ACCENT = "#01060d", "#e4f3fc", "#2ec8ff"
STARTING = "Джарвис\n\nЗапускаюсь…"
RETRY_DELAY = 1.5


def failed_text(why: str, log_path: str = "") -> str:
    return ("Окно Джарвиса не открылось\n\n"
            "Не запустился Microsoft Edge WebView2 — он рисует это окно.\n" + (why.strip() + "\n" if why.strip() else "")
            + "\nСам Джарвис работает, его можно открыть в браузере. Чтобы вернуть окно, выключите Джарвиса "
              "и откройте снова, а если не поможет — перезагрузите компьютер."
            + (f"\n\nПодробности — в журнале: {log_path}" if log_path else ""))


def in_window_thread(window: Any, fn: Callable[[], None]) -> None:
    """Выполнить fn в потоке окна Windows и дождаться.

    Свойства окна (TopMost, Text, …) меняются только так. pythonnet отпускает GIL, когда вызывают метод .NET,
    но не когда пишут свойство: фоновый поток держал бы GIL и ждал поток окна, а тот — GIL для своего
    обработчика на Python (таймер pywebview, сдвиг окна, запрос страницы). Так Джарвис замирал бы целиком."""
    from System import Func, Type  # noqa: PLC0415 — .NET: pywebview его уже загрузил

    window.native.Invoke(Func[Type](fn))


class WinForms:
    """Настоящее окно: надпись поверх WebView2 и его события. Методы можно звать из любого потока."""

    def __init__(self, window: Any):
        self._window, self._form = window, window.native
        self._panel: Any = None

    def _ui(self, fn: Callable[[], None]) -> None:
        in_window_thread(self._window, fn)

    def show(self, text: str, button: str = "", on_click: Callable[[], Any] | None = None) -> None:
        import System.Windows.Forms as F  # noqa: N812, PLC0415
        from System.Drawing import ColorTranslator, ContentAlignment, Font  # noqa: PLC0415

        def do() -> None:
            self._drop()
            panel, label = F.Panel(), F.Label()
            panel.Dock = F.DockStyle.Fill
            panel.BackColor, label.ForeColor = ColorTranslator.FromHtml(BG), ColorTranslator.FromHtml(TEXT)
            label.Font = Font("Segoe UI", 11.0 if button else 16.0)
            label.Padding = F.Padding(40, 0, 40, 24)
            label.Text = text
            if button:
                # Кнопка сразу под текстом, а не внизу окна: на маленьком экране низ окна — под панелью задач.
                b = F.Button()
                b.Text, b.Font, b.Dock, b.Height = button, Font("Segoe UI", 12.0), F.DockStyle.Top, 64
                b.FlatStyle = F.FlatStyle.Flat
                b.BackColor, b.ForeColor = ColorTranslator.FromHtml(BG), ColorTranslator.FromHtml(ACCENT)
                b.Click += lambda _s, _e: threading.Thread(target=on_click, daemon=True).start()  # окно не ждёт
                panel.Controls.Add(b)
                label.Dock, label.Height = F.DockStyle.Top, int(self._form.ClientSize.Height * 0.55)
                label.TextAlign = ContentAlignment.BottomCenter
            else:
                label.Dock, label.TextAlign = F.DockStyle.Fill, ContentAlignment.MiddleCenter
            panel.Controls.Add(label)
            self._form.Controls.Add(panel)
            panel.BringToFront()
            self._panel = panel
        self._ui(do)

    def _drop(self) -> None:
        panel, self._panel = self._panel, None
        if panel is not None:
            self._form.Controls.Remove(panel)
            panel.Dispose()

    def hide(self) -> None:
        self._ui(self._drop)

    def watch(self, done: Callable[[bool, str], None]) -> None:
        """done(получилось, почему нет) — после каждой попытки запустить WebView2."""
        def do() -> None:
            view = getattr(self._form, "webview", None)
            if hasattr(view, "CoreWebView2InitializationCompleted"):  # у старого движка IE такого нет
                view.CoreWebView2InitializationCompleted += lambda _s, a: done(
                    bool(a.IsSuccess), "" if a.IsSuccess else str(a.InitializationException.Message))
        self._ui(do)

    def retry(self) -> None:
        def do() -> None:
            self._form.webview.EnsureCoreWebView2Async(None)  # после неудачи начинает заново
        self._ui(do)


class Cover:
    """Следит за запуском WebView2 в главном окне. closing() — окно уже закрывают; on_failed(почему) — не запустился."""

    def __init__(self, window: Any, url: str, *, closing: Callable[[], bool], on_failed: Callable[[str], None],
                 log_path: str = "", native: Callable[[Any], Any] = WinForms, delay: float = RETRY_DELAY):
        self._window, self._url, self._log_path = window, url, log_path
        self._closing, self._on_failed = closing, on_failed
        self._make_native, self._native, self._delay = native, None, delay
        self._retries = 1
        self._waiting = False   # следующая попытка назначена: неудачи до неё не считаются
        self.failed = False
        # before_show — окно Windows уже есть, но ещё не показано: пустым его никто не увидит
        window.events.before_show += self._attach
        window.events.loaded += self._loaded

    def _attach(self) -> None:
        try:
            native = self._make_native(self._window)
            native.show(STARTING)
            native.watch(self._started)
            self._native = native
        except Exception:  # noqa: BLE001 — без надписи Джарвис всё равно должен запуститься
            log.exception("надпись «Запускаюсь…» не показалась")

    def _loaded(self) -> None:
        """Страница нарисована: надпись больше не нужна."""
        self.failed = False
        if self._native is not None and not self._closing():
            self._native.hide()

    def _started(self, ok: bool, why: str) -> None:
        if ok or self._waiting or self.failed:
            return
        if self._closing():
            log.warning("окно закрыли раньше, чем WebView2 успел запуститься; ошибка выше — следствие этого: %s", why)
            return
        if self._retries:
            self._retries -= 1
            self._waiting = True
            log.warning("WebView2 не запустился (%s) — пробую ещё раз", why)
            t = threading.Timer(self._delay, self._retry)
            t.daemon = True
            t.start()
            return
        self.failed = True
        log.error("WebView2 не запустился и со второго раза: %s", why)
        self._native.show(failed_text(why, self._log_path), "Открыть в браузере", lambda: webbrowser.open(self._url))
        self._on_failed(why)

    def _retry(self) -> None:
        self._waiting = False
        if self._closing():
            return
        try:
            self._native.retry()
        except Exception as e:  # noqa: BLE001 — окно могли закрыть в эту самую секунду
            log.exception("повторный запуск WebView2")
            self._started(False, f"{type(e).__name__}: {e}")
