"""Своё окно Джарвиса: настоящее приложение, а не вкладка браузера.

На Windows окно рисует Microsoft Edge WebView2 (через pywebview), на macOS и Linux — системный
движок, если он есть. Интерфейс тот же, что в браузере (altron/web), и говорит с тем же
FastAPI-сервером, только Chrome для этого не нужен.

Как устроено:
- окно живёт в главном потоке — так требует Windows; сервер (uvicorn), напоминания, Telegram
  и прогрев модели работают в фоновых потоках;
- окно сразу показывает заставку и переходит на интерфейс, только когда сервер ответил, а если
  сервер не поднялся — объясняет, что случилось: пустого окна не бывает;
- пока сам WebView2 запускается (на медленном диске — до полминуты) и если он не запустился, окно
  закрывает надпись Windows (altron/cover.py): страницу в это время показать ещё некому;
- без WebView2 окно не открывается (pywebview иначе молча взял бы старый движок Internet
  Explorer, и окно было бы пустым): Джарвис объясняет, как поставить WebView2, и открывается в браузере;
- второй запуск не поднимает второго Джарвиса, а показывает уже открытое окно;
- закрыли окно — останавливаются сервер и фоновые службы, своя модель выгружается из видеопамяти;
- в Windows рядом живёт второе окно — виджет: ядро поверх всех программ (altron/widget.py). Оно открывается,
  когда главное уже нарисовано (действия виджета выполняет его страница), и закрывается вместе с главным:
  иначе pywebview не завершил бы работу.
"""
from __future__ import annotations

import json
import logging
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from html import escape
from pathlib import Path
from typing import Any, Callable

from . import __version__

log = logging.getLogger("altron.desktop")

WEBVIEW2_GUID = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
WEBVIEW2_DOWNLOAD = "https://go.microsoft.com/fwlink/p/?LinkId=2124703"
WEBVIEW2_PAGE = "https://developer.microsoft.com/microsoft-edge/webview2/"
BG = "#01060d"
ICON_FILE = Path(__file__).resolve().parent.parent / "packaging" / "altron.ico"
DEFAULT_SIZE = (1200, 820)
MIN_SIZE = (760, 540)
READY_TIMEOUT = 30


# ---------- можно ли открыть своё окно ----------
def webview2_version(winreg_mod: Any = None) -> str | None:
    """Версия Microsoft Edge WebView2 Runtime, или None, если его нет (по правилам Microsoft:
    значение pv в EdgeUpdate\\Clients\\{GUID} есть и не равно 0.0.0.0)."""
    if winreg_mod is None:
        if os.name != "nt":
            return None
        import winreg as winreg_mod  # noqa: PLC0415
    places = [
        (winreg_mod.HKEY_LOCAL_MACHINE, rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{WEBVIEW2_GUID}"),
        (winreg_mod.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{WEBVIEW2_GUID}"),
        (winreg_mod.HKEY_CURRENT_USER, rf"Software\Microsoft\EdgeUpdate\Clients\{WEBVIEW2_GUID}"),
    ]
    for hive, path in places:
        try:
            with winreg_mod.OpenKey(hive, path) as key:
                pv, _ = winreg_mod.QueryValueEx(key, "pv")
        except OSError:
            continue
        if pv and str(pv).strip() not in ("", "0.0.0.0"):
            return str(pv).strip()
    return None


def window_support() -> tuple[bool, str]:
    """(можно ли, причина если нельзя): «pywebview» — нет пакета, «webview2» — нет WebView2 на Windows."""
    try:
        import webview  # noqa: F401, PLC0415
    except ImportError:
        return False, "pywebview"
    if sys.platform == "win32" and not webview2_version():
        return False, "webview2"
    return True, ""


def message_box(text: str, title: str = "Джарвис", ask: bool = False) -> bool:
    """Окошко с сообщением (Windows). ask=True — кнопки «Да/Нет», возвращает True на «Да».
    На других системах и без окон — просто печатает."""
    if os.name == "nt":
        try:
            import ctypes  # noqa: PLC0415
            flags = (0x04 | 0x20) if ask else 0x40  # MB_YESNO|MB_ICONQUESTION или MB_ICONINFORMATION
            return ctypes.windll.user32.MessageBoxW(None, text, title, flags | 0x10000) == 6  # MB_SETFOREGROUND, IDYES
        except Exception:  # noqa: BLE001
            pass
    print(f"{title}: {text}", file=sys.stderr)
    return False


def explain_missing_webview2() -> None:
    text = ("Для собственного окна Джарвису нужен компонент Microsoft Edge WebView2 Runtime. "
            "В Windows 11 он есть всегда, в Windows 10 обычно ставится вместе с Edge.\n\n"
            "Скачать его сейчас? Откроется страница Microsoft: запустите скачанный файл, "
            "дождитесь установки и откройте Джарвиса снова.\n\n"
            "А пока Джарвис откроется в браузере.")
    if message_box(text, "Джарвис: нужен WebView2", ask=True):
        webbrowser.open(WEBVIEW2_DOWNLOAD)


# ---------- сервер в фоне ----------
def make_url(port: int, token: str = "") -> str:
    return f"http://127.0.0.1:{port}/" + (f"?{urllib.parse.urlencode({'token': token})}" if token else "")


def probe_altron(port: int, token: str = "", timeout: float = 1.5) -> dict | None:
    """Если на этом порту уже работает Джарвис — его /api/status, иначе None."""
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/status",
                                 headers={"x-altron-token": token} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 — только 127.0.0.1
            data = json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return None
    return data if isinstance(data, dict) and data.get("version") and "providers" in data else None


def ask_running(port: int, action: str, token: str = "") -> bool:
    """Попросить уже запущенного Джарвиса показать окно (action=show) и т. п. True — он справился."""
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/app/{action}", data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json",
                                          **({"x-altron-token": token} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:  # noqa: S310 — только 127.0.0.1
            return bool(json.loads(resp.read().decode("utf-8")).get("ok"))
    except (OSError, ValueError, urllib.error.URLError):
        return False


def port_free(host: str, port: int) -> bool:
    with socket.socket() as s:
        if os.name != "nt":
            # как у uvicorn: порт, где только что работал прежний Джарвис (TIME_WAIT), свободен.
            # На Windows этот флаг значит другое — там TIME_WAIT и так не мешает.
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


RUNNING_FILE = "running.json"  # на каком порту работает открытое окно, если обычный порт был занят


def find_running(cfg: Any, token: str = "") -> int | None:
    """Порт уже запущенного Джарвиса: обычный или запасной (из data/running.json), иначе None."""
    ports = [cfg.port]
    try:
        saved = int(json.loads((cfg.data_dir / RUNNING_FILE).read_text(encoding="utf-8")).get("port") or 0)
        if saved and saved not in ports:
            ports.append(saved)
    except (OSError, ValueError, AttributeError):
        pass
    return next((p for p in ports if probe_altron(p, token)), None)


def _mark_running(cfg: Any, port: int | None) -> None:
    """Запомнить порт открытого окна (port=None — окно закрыто: стереть, если запись наша)."""
    path = cfg.data_dir / RUNNING_FILE
    try:
        if port is not None:
            path.write_text(json.dumps({"port": port, "pid": os.getpid()}), encoding="utf-8")
        elif json.loads(path.read_text(encoding="utf-8")).get("pid") == os.getpid():
            path.unlink()
    except (OSError, ValueError, AttributeError):
        pass


def free_port(host: str = "127.0.0.1") -> int:
    with socket.socket() as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


def make_server(app: Any, host: str, port: int, *, on_shutdown: Callable[[], None] | None = None,
                **config: Any) -> Any:
    """uvicorn.Server, который перед остановкой сначала вызывает on_shutdown (закрыть шину событий):
    иначе открытый поток /api/events держал бы сервер до конца тайм-аута."""
    import uvicorn  # noqa: PLC0415

    class AltronServer(uvicorn.Server):
        async def shutdown(self, sockets: Any = None) -> None:
            if on_shutdown:
                try:
                    on_shutdown()
                except Exception:  # noqa: BLE001
                    log.exception("остановка служб перед сервером")
            await super().shutdown(sockets=sockets)

    return AltronServer(uvicorn.Config(app, host=host, port=port, log_level="warning",
                                       timeout_graceful_shutdown=3, **config))


class ServerThread:
    """uvicorn в фоновом потоке: окно остаётся в главном, а Ctrl+C и сигналы не нужны."""

    def __init__(self, app: Any, host: str, port: int, on_shutdown: Callable[[], None] | None = None):
        # log_config=None: uvicorn не трогает журнал и не спрашивает консоль (её у окна нет).
        self.server = make_server(app, host, port, on_shutdown=on_shutdown, log_config=None)
        self.port = port
        self.error: BaseException | None = None
        self.thread = threading.Thread(target=self._run, name="altron-server", daemon=True)

    def _run(self) -> None:
        try:
            self.server.run()
        except BaseException as e:  # noqa: BLE001 — в том числе SystemExit, если порт занят
            self.error = e
            log.exception("сервер не запустился")

    def start(self) -> "ServerThread":
        self.thread.start()
        return self

    def wait_ready(self, timeout: float = READY_TIMEOUT) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.server.started:
                return True
            if not self.thread.is_alive():
                return False
            time.sleep(0.05)
        return False

    def stop(self, timeout: float = 5.0) -> None:
        self.server.should_exit = True
        self.thread.join(timeout)


# ---------- что окно может попросить из JavaScript ----------
class WindowApi:
    """window.pywebview.api в интерфейсе. Только простые и безопасные действия."""

    def __init__(self, url: str):
        self._url = url

    def info(self) -> dict:
        return {"desktop": True, "version": __version__, "webview2": webview2_version() or ""}

    def open_external(self, url: str) -> bool:
        """Открыть ссылку в обычном браузере (только http и https)."""
        parsed = urllib.parse.urlparse(str(url))
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return False
        webbrowser.open(str(url))
        return True

    def open_in_browser(self) -> bool:
        """Тот же Джарвис в браузере: там работает распознавание речи Edge и Chrome."""
        webbrowser.open(self._url)
        return True


# ---------- страницы заставки и ошибки ----------
_PAGE = """<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8"><title>Джарвис</title><style>
html,body{height:100%;margin:0;background:%BG%;color:#e4f3fc;font:15px/1.5 "Segoe UI",system-ui,sans-serif}
body{display:grid;place-items:center;overflow:hidden}
.box{text-align:center;max-width:560px;padding:24px}
.orb{width:150px;height:150px;margin:0 auto 28px;border-radius:50%;position:relative;
 background:radial-gradient(circle at 50% 50%,#fff8e6 0,#ffd36b 16%,#2ec8ff 40%,rgba(4,40,80,.9) 66%,transparent 70%);
 box-shadow:0 0 60px rgba(46,200,255,.45),0 0 140px rgba(255,197,61,.14);animation:pulse 2.4s ease-in-out infinite}
.orb:before,.orb:after{content:"";position:absolute;inset:-18px;border-radius:50%;border:2px solid rgba(255,197,61,.35);
 border-top-color:rgba(46,200,255,.95);animation:spin 2.8s linear infinite}
.orb:after{inset:-34px;border-width:1px;border-color:rgba(46,200,255,.18);border-right-color:rgba(255,211,107,.8);
 animation-duration:5s;animation-direction:reverse}
h1{margin:0 0 6px;font-size:28px;letter-spacing:.04em;background:linear-gradient(90deg,#2ec8ff,#ffc53d);
 -webkit-background-clip:text;background-clip:text;color:transparent}
p{color:#87a3b8;margin:4px 0}.err{color:#ffb4b4;text-align:left;background:rgba(255,77,90,.1);
 border:1px solid rgba(255,77,90,.35);border-radius:10px;padding:12px 14px;margin-top:16px;white-space:pre-wrap}
code{font-family:Consolas,monospace;font-size:13px;color:#e4f3fc}
@keyframes spin{to{transform:rotate(360deg)}}@keyframes pulse{50%{transform:scale(1.05);filter:brightness(1.2)}}
@media (prefers-reduced-motion:reduce){.orb,.orb:before,.orb:after{animation:none}}
</style></head><body><div class="box"><div class="orb"></div>%BODY%</div></body></html>"""


def splash_html() -> str:
    body = f"<h1>Джарвис</h1><p>Запускаюсь…</p><p style='font-size:12px;opacity:.6'>версия {__version__}</p>"
    return _PAGE.replace("%BG%", BG).replace("%BODY%", body)


def error_html(message: str, log_path: str = "") -> str:
    body = ("<h1>Джарвис не запустился</h1><div class='err'>" + escape(message) + "</div>"
            + (f"<p>Подробности — в журнале: <code>{escape(log_path)}</code></p>" if log_path else "")
            + "<p>Закройте окно и откройте Джарвиса снова. Если повторится — пришлите журнал разработчику.</p>")
    return _PAGE.replace("%BG%", BG).replace("%BODY%", body)


OLD_ENGINE_HTML = """<html><head><meta charset="utf-8"></head><body style="font-family:Segoe UI,Arial;padding:24px">
<h2>Нужен Microsoft Edge WebView2</h2><p>Окно Джарвиса работает на движке WebView2, а его на этом компьютере нет.</p>
<p>Скачайте его: <b>""" + WEBVIEW2_PAGE + """</b> («Evergreen Bootstrapper»), установите и откройте Джарвиса снова.</p>
</body></html>"""


# ---------- окно ----------
def _bring_to_front(window: Any) -> None:
    for step in (window.restore, window.show):
        try:
            step()
        except Exception:  # noqa: BLE001
            pass
    def on_top() -> None:
        window.on_top = True
        window.on_top = False

    try:  # Windows не даёт фоновой программе просто вытащить окно наверх — короткое «поверх всех» помогает
        if sys.platform == "win32":
            from .cover import in_window_thread  # noqa: PLC0415
            in_window_thread(window, on_top)  # прямо отсюда нельзя: Джарвис изредка замирал бы целиком
        else:
            on_top()
    except Exception:  # noqa: BLE001
        pass


def _saved_size(store: Any) -> tuple[int, int]:
    try:
        w, h = (int(x) for x in store.get_setting("window_size", "").split("x"))
        if w >= MIN_SIZE[0] and h >= MIN_SIZE[1]:
            return min(w, 4000), min(h, 3000)
    except (ValueError, AttributeError):
        pass
    return DEFAULT_SIZE


def _is_foreground(window: Any) -> bool | None:
    """Окно Джарвиса сейчас активно? None — не узнать (не Windows)."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes  # noqa: PLC0415
        hwnd = int(window.native.Handle.ToInt64())
        return int(ctypes.windll.user32.GetForegroundWindow() or 0) == hwnd
    except Exception:  # noqa: BLE001
        return None


def _allow_sound_without_click() -> None:
    """WebView2 не даёт странице звук и обработку микрофона, пока по ней не щёлкнули. А Джарвис бывает
    запущен свёрнутым в трей, и щёлкают по виджету: без этого он «слушал» бы тишину и отвечал молча."""
    name, flag = "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "--autoplay-policy=no-user-gesture-required"
    old = os.environ.get(name, "")
    if "--autoplay-policy" not in old:
        os.environ[name] = f"{old} {flag}".strip()


def run(cfg: Any, store: Any, brain: Any, bus: Any, *, services: Any, create_app: Callable[..., Any],
        smoke_test: bool = False, start_hidden: bool = False, webview_mod: Any = None,
        tray_factory: Callable[..., Any] | None = None, hotkey_factory: Callable[..., Any] | None = None,
        widget_factory: Callable[..., Any] | None = None, cover_factory: Callable[..., Any] | None = None) -> int:
    """Открыть окно Джарвиса и вернуть код выхода, когда его закроют.

    services — фоновые службы (напоминания, Telegram, своя модель): start() после запуска сервера,
    stop() после закрытия окна. smoke_test — для проверки сборки: открыть окно, убедиться, что
    интерфейс загрузился, и выйти (0 — всё хорошо, 1 — нет). start_hidden — запуститься свёрнутым
    в трей (автозапуск); без трея окно всё равно показывается.

    Если работает значок в трее, крестик прячет окно в трей (настройка close_to_tray), а выключает
    Джарвиса пункт «Завершить работу». Глобальная клавиша (настройка hotkey) показывает и прячет окно."""
    webview = webview_mod
    if webview is None:
        import webview  # noqa: PLC0415

    token = cfg.token
    port = cfg.port
    server: ServerThread | None = None
    app = None
    running = None if smoke_test else find_running(cfg, token)
    if running:
        # Джарвис уже работает: пусть он покажет своё окно. Если это сервер без окна (запущен
        # для браузера) — откроем окно к нему, второго сервера не поднимаем.
        port = running
        if ask_running(port, "show", token):
            return 0
        log.info("Джарвис уже работает на порту %s — открываю окно к нему", port)
    else:
        bind_host = cfg.host
        if not port_free(bind_host, port):
            port = free_port(bind_host if bind_host not in ("0.0.0.0", "::") else "127.0.0.1")
            log.warning("порт %s занят другой программой — Джарвис работает на %s", cfg.port, port)
        app = create_app(cfg, store, brain, bus)
        server = ServerThread(app, bind_host, port, on_shutdown=bus.close).start()

    url = make_url(port, token)
    width, height = _saved_size(store)
    title = cfg.get("assistant_name", "Джарвис")
    state = {"visible": True, "quitting": False, "hinted": False}
    holder: dict[str, Any] = {}

    def show() -> None:
        state["visible"] = True
        _bring_to_front(holder["window"])

    def hide() -> None:
        state["visible"] = False
        try:
            holder["window"].hide()
        except Exception:  # noqa: BLE001
            pass

    def quit_() -> None:
        state["quitting"] = True
        close_widget()
        holder["window"].destroy()

    def close_widget() -> None:
        if holder.get("widget") is not None:
            holder["widget"].close(finish=True)

    def ui(action: str, *, front: bool = False) -> Callable[[], None]:
        def do() -> None:
            if front:
                show()
            bus.publish({"type": "ui", "action": action})
        return do

    # Виджет: ядро поверх всех программ. Действия выполняет страница главного окна, как и пункты трея;
    # микрофон при этом не скрыт — на виджете видно, что Джарвис слушает.
    from . import widget as widget_mod  # noqa: PLC0415
    if app is not None and not smoke_test and (widget_factory or sys.platform == "win32"):
        def ask_page(action: str) -> Callable[[], None]:
            # pages — сколько страниц это увидит: окно и, может быть, вкладка браузера. Выполнит одна (/api/app/claim).
            return lambda: bus.publish({"type": "ui", "action": action, "id": uuid.uuid4().hex, "pages": bus.listeners})

        def set_widget(on: bool) -> None:
            holder["widget"].set_enabled(on)
            bus.publish({"type": "widget", "available": True, "on": holder["widget"].enabled,
                         "size": holder["widget"].size})

        holder["widget"] = app.state.widget = (widget_factory or widget_mod.Widget)(
            webview, f"http://127.0.0.1:{port}/widget" + (f"?{urllib.parse.urlencode({'token': token})}" if token else ""),
            store, {"talk": ask_page("widget_talk"), "mic": ask_page("widget_mic"), "open": show, "off": lambda: set_widget(False)})

    # Значок в трее. Микрофон из трея включается только вместе с показом окна: скрытно он не слушает.
    from . import tray as tray_mod  # noqa: PLC0415
    tray = None
    if not smoke_test and app is not None:  # к чужому серверу (Джарвис для браузера) трей не цепляем
        tray = (tray_factory or tray_mod.Tray)(title, {
            "show": show, "mic_on": ui("mic_on", front=True), "mic_off": ui("mic_off"),
            "voice_pause": ui("voice_pause"), "settings": ui("settings", front=True), "quit": quit_,
            **({"widget": lambda: set_widget(not holder["widget"].enabled)} if holder.get("widget") else {})})
        if not tray.start():
            tray = None

    def on_reminder(ev: dict) -> None:
        """Окно в трее, за другими окнами или ещё грузится: напоминание — уведомлением Windows, иначе его не увидеть."""
        if ev.get("type") == "reminder" and tray is not None and (
                not state["visible"] or not bus.listeners or _is_foreground(holder.get("window")) is False):
            tray.notify(str(ev.get("message") or ev.get("text") or ""))

    if tray is not None:
        bus.on(on_reminder)

    def toggle() -> None:
        if not state["visible"]:
            show()
        elif tray is not None and _is_foreground(holder["window"]) is not False:
            hide()  # окно впереди — прячем в трей
        else:
            show()  # окно за другими — вытаскиваем наверх

    hotkey = None if smoke_test or app is None else (hotkey_factory or tray_mod.Hotkey)(toggle)

    def set_hotkey(combo: str) -> tuple[bool, str]:
        if hotkey is None:
            return False, "недоступно"
        if not combo:
            hotkey.stop()
            return True, ""
        ok = hotkey.start(combo)
        return ok, hotkey.error

    hidden = bool(start_hidden and tray is not None)
    state["visible"] = not hidden
    window = webview.create_window(
        title, html=splash_html(), js_api=WindowApi(url), hidden=hidden,
        width=width, height=height, min_size=MIN_SIZE, background_color=BG, text_select=True, zoomable=True)
    holder["window"] = window
    result = {"code": 0}

    def engine_failed(_why: str) -> None:
        result["code"] = 1
        if tray is not None and not state["visible"]:
            tray.notify("Окно Джарвиса не открылось: не запустился WebView2. Откройте окно — там подробности.")

    cover = None
    if cover_factory or sys.platform == "win32":
        from . import cover as cover_mod  # noqa: PLC0415
        cover = (cover_factory or cover_mod.Cover)(window, url, closing=lambda: state["quitting"], on_failed=engine_failed,
                                                   log_path=str(cfg.data_dir / "altron.log"))

    def wait_window(event: Any) -> bool:
        """Дождаться события окна. Без срока: холодный WebView2 на медленном диске запускается и полминуты,
        а pywebview сам ждёт 20 секунд и бросает исключение. False — окно закрывают или WebView2 не запустился."""
        while not event.wait(0.1):
            if state["quitting"] or (cover is not None and cover.failed):
                return False
        return True

    size: dict[str, tuple[int, int]] = {}

    def on_closing() -> bool:
        """Крестик: при работающем трее — спрятать окно, а не выключать Джарвиса."""
        if state["quitting"] or tray is None or store.get_setting("close_to_tray", "1") != "1":
            state["quitting"] = True
            threading.Thread(target=close_widget, daemon=True).start()  # обработчик идёт в потоке окна
            return True
        state["visible"] = False
        threading.Thread(target=window.hide, daemon=True).start()  # обработчик идёт в потоке окна
        if not state["hinted"]:
            state["hinted"] = True
            tray.notify("Джарвис работает в трее. Выключить — правой кнопкой по значку → «Завершить работу».")
        return False

    try:
        window.events.closing += on_closing
    except Exception:  # noqa: BLE001
        pass

    if app is not None:
        app.state.on_show = show
        # Снимок экрана (раздел «Зрение»): окно Джарвиса прячется на миг и возвращается, только если было видно.
        shot_state = {"was_visible": False}

        def hide_for_shot() -> None:
            shot_state["was_visible"] = state["visible"]
            if state["visible"]:
                hide()
            if holder.get("widget"):
                holder["widget"].pause()

        def show_after_shot() -> None:
            if shot_state.pop("was_visible", False):
                show()
            shot_state["was_visible"] = False
            if holder.get("widget"):
                holder["widget"].resume()

        from . import vision  # noqa: PLC0415

        vision.WINDOW.update(hide=hide_for_shot, show=show_after_shot)
        app.state.on_quit = quit_
        app.state.on_mic = (lambda on: tray.set_mic(on)) if tray is not None else None
        app.state.on_hotkey = set_hotkey
        app.state.desktop = {"tray": tray is not None, "hotkey": hotkey is not None and sys.platform == "win32"}

    def remember_size(w: int, h: int) -> None:
        size["last"] = (int(w), int(h))

    try:
        window.events.resized += remember_size
    except Exception:  # noqa: BLE001 — размер окна не так важен, чтобы мешать запуску
        pass

    def boot() -> None:
        renderer = getattr(webview, "renderer", None)
        if sys.platform == "win32" and renderer and renderer != "edgechromium":
            # WebView2 нет, а старый движок Internet Explorer интерфейс не покажет.
            window.load_html(OLD_ENGINE_HTML)
            result["code"] = 1
            if smoke_test:
                window.destroy()
            return
        if server is not None:
            if not server.wait_ready():
                why = f"{type(server.error).__name__}: {server.error}" if server.error else "сервер не ответил вовремя"
                if wait_window(window.events.shown):
                    window.load_html(error_html(f"Не запустился внутренний сервер на порту {port}.\n{why}",
                                                str(cfg.data_dir / "altron.log")))
                result["code"] = 1
                if smoke_test:
                    window.destroy()
                return
            services.start()
            _mark_running(cfg, port)
            if hotkey is not None:
                combo = store.get_setting("hotkey", tray_mod.DEFAULT_HOTKEY)
                if combo and sys.platform == "win32" and not hotkey.start(combo):
                    log.warning("глобальная клавиша: %s", hotkey.error)
        if wait_window(window.events.shown):
            window.load_url(url)
        # Виджет — только после главного окна: два холодных WebView2 сразу не нужны, и без его страницы
        # нажатия на виджет некому выполнить.
        if holder.get("widget") and wait_window(window.events.loaded) and holder["widget"].enabled and not state["quitting"]:
            holder["widget"].open()
        if smoke_test:
            result["code"] = 0 if _smoke_check(window) else 1
            window.destroy()

    settings = getattr(webview, "settings", None)
    if isinstance(settings, dict) or hasattr(settings, "__setitem__"):
        settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True  # ссылки target=_blank — в обычный браузер
    if sys.platform == "win32":
        _allow_sound_without_click()
    storage = cfg.data_dir / "webview"  # здесь окно хранит localStorage и разрешение на микрофон
    extra = {}
    icon = ICON_FILE
    if icon.exists() and not getattr(sys, "frozen", False):  # у Jarvis.exe иконка уже своя
        extra["icon"] = str(icon)
    try:
        webview.start(boot, gui="edgechromium" if sys.platform == "win32" else None, private_mode=False,
                      storage_path=str(storage), debug=bool(os.environ.get("ALTRON_DEBUG")), **extra)
    finally:
        # окно закрыто: останавливаем всё, что запускали
        state["quitting"] = True  # и boot(), если он ещё ждёт окно
        try:
            if "last" in size and not smoke_test:
                store.set_setting("window_size", "%dx%d" % size["last"])
            if hotkey is not None:
                hotkey.stop()
            if tray is not None:
                tray.stop()
            services.stop()
        finally:
            if server is not None:
                _mark_running(cfg, None)
                server.stop()
    return result["code"]


def _smoke_check(window: Any, timeout: float = 30, load_timeout: float = 75) -> bool:
    """Проверка сборки: интерфейс загрузился, скрипты работают, сервер отвечает изнутри окна.
    load_timeout больше: первый запуск WebView2 на сервере сборки бывает и дольше 20 секунд."""
    if not window.events.loaded.wait(load_timeout):
        print("smoke: страница не загрузилась", file=sys.stderr)
        return False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            state = window.evaluate_js(
                "JSON.stringify({ui: !!document.getElementById('composer'), core: !!window.AltronCore,"
                " name: (document.getElementById('assistantName') || {}).textContent || '',"
                " ready: document.body.dataset.ready === '1'})")
            data = json.loads(state) if isinstance(state, str) else (state or {})
        except Exception as e:  # noqa: BLE001
            data = {"error": str(e)}
        if data.get("ui") and data.get("core") and data.get("ready"):
            print(f"smoke: окно работает ({data})")
            return True
        time.sleep(0.5)
    print(f"smoke: интерфейс не ожил: {data}", file=sys.stderr)
    return False
