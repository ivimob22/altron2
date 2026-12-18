"""Своё окно Альтрона (altron/desktop.py) без настоящего окна: pywebview и реестр Windows подменены."""
from __future__ import annotations

import json
import socket
import sys
import threading
import time
import types
import urllib.request

import pytest

from altron import desktop
from altron.brain import Brain
from altron.events import EventBus
from altron.server import create_app


def fake_sys(monkeypatch, platform: str) -> None:
    """Другая система — только для desktop.py: uvicorn и asyncio должны видеть настоящую."""
    monkeypatch.setattr(desktop, "sys", types.SimpleNamespace(platform=platform, stderr=sys.stderr))


# ---------- WebView2 ----------
class FakeWinreg:
    HKEY_LOCAL_MACHINE = "HKLM"
    HKEY_CURRENT_USER = "HKCU"

    def __init__(self, values: dict):
        self.values = values  # (улей, путь) -> значение pv

    def OpenKey(self, hive, path):  # noqa: N802 — как в winreg
        if (hive, path) not in self.values:
            raise OSError("нет ключа")
        return _Key(self.values[(hive, path)])

    def QueryValueEx(self, key, name):  # noqa: N802
        return key.value, 1


class _Key:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _path(prefix: str) -> str:
    return rf"{prefix}\Microsoft\EdgeUpdate\Clients\{desktop.WEBVIEW2_GUID}"


def test_webview2_found_in_any_place():
    reg = FakeWinreg({("HKCU", _path("Software")): "131.0.2903.70"})
    assert desktop.webview2_version(reg) == "131.0.2903.70"
    reg = FakeWinreg({("HKLM", rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{desktop.WEBVIEW2_GUID}"): "130.0.1"})
    assert desktop.webview2_version(reg) == "130.0.1"


@pytest.mark.parametrize("value", ["", "0.0.0.0", None])
def test_webview2_missing_or_broken(value):
    assert desktop.webview2_version(FakeWinreg({})) is None
    assert desktop.webview2_version(FakeWinreg({("HKLM", _path("SOFTWARE")): value})) is None


def test_window_support_needs_webview2_on_windows(monkeypatch):
    monkeypatch.setitem(sys.modules, "webview", types.ModuleType("webview"))
    fake_sys(monkeypatch, "win32")
    monkeypatch.setattr(desktop, "webview2_version", lambda: None)
    assert desktop.window_support() == (False, "webview2")
    monkeypatch.setattr(desktop, "webview2_version", lambda: "131.0")
    assert desktop.window_support() == (True, "")


def test_window_api_opens_only_web_links(monkeypatch):
    opened = []
    monkeypatch.setattr(desktop.webbrowser, "open", opened.append)
    api = desktop.WindowApi("http://127.0.0.1:7777/")
    assert api.open_external("https://ollama.com/download") is True
    assert api.open_external("file:///C:/Windows/System32/calc.exe") is False
    assert api.open_external("javascript:alert(1)") is False
    assert api.open_in_browser() is True
    assert opened == ["https://ollama.com/download", "http://127.0.0.1:7777/"]


def test_pages_never_empty():
    assert "Запускаюсь" in desktop.splash_html()
    page = desktop.error_html("порт <занят>", "C:\\Altron\\data\\altron.log")
    assert "порт &lt;занят&gt;" in page and "altron.log" in page


# ---------- окно целиком: поддельный pywebview, настоящий сервер ----------
class FakeEvent:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, fn):
        self.handlers.append(fn)
        return self

    def fire(self, *a):
        for fn in self.handlers:
            fn(*a)


class FakeWindow:
    def __init__(self, title, html, **kw):
        self.title, self.kw = title, kw
        self.pages = [("html", html)]
        self.destroyed = threading.Event()
        self.events = types.SimpleNamespace(resized=FakeEvent(), loaded=threading.Event())
        self.shown = 0

    def load_url(self, url):
        self.pages.append(("url", url))
        self.events.loaded.set()

    def load_html(self, html):
        self.pages.append(("html", html))

    def evaluate_js(self, code):
        # страница в окне спрашивает настоящий сервер: значит, интерфейс действительно ожил
        with urllib.request.urlopen(self.pages[-1][1] + "api/status", timeout=5) as r:
            ok = json.loads(r.read())["version"]
        return json.dumps({"ui": True, "core": True, "name": "Альтрон", "ready": bool(ok)})

    def restore(self):
        pass

    def show(self):
        self.shown += 1

    def destroy(self):
        self.destroyed.set()


class FakeWebview:
    """Как pywebview: start() вызывает func в отдельном потоке и ждёт, пока окно закроют."""

    def __init__(self, user_closes=True):
        self.windows: list[FakeWindow] = []
        self.settings = {}
        self.renderer = "qt"
        self.start_kw = {}
        self.user_closes = user_closes

    def create_window(self, title, html=None, **kw):
        w = FakeWindow(title, html, **kw)
        self.windows.append(w)
        return w

    def start(self, func, **kw):
        self.start_kw = kw
        t = threading.Thread(target=func)
        t.start()
        t.join(30)
        w = self.windows[0]
        if self.user_closes and not w.destroyed.is_set():
            w.events.resized.fire(1000, 700)
            w.destroy()
        assert w.destroyed.wait(30), "окно так и не закрыли"


class FakeServices:
    def __init__(self):
        self.started = self.stopped = 0

    def start(self):
        self.started += 1

    def stop(self):
        self.stopped += 1


@pytest.fixture
def window_env(cfg, store, monkeypatch):
    cfg.data["server"] = {"host": "127.0.0.1", "port": desktop.free_port()}
    bus = EventBus()
    brain = Brain(cfg, store, bus)
    fake_sys(monkeypatch, "linux")
    return cfg, store, bus, brain


def test_window_shows_splash_then_ui_and_stops_everything(window_env):
    cfg, store, bus, brain = window_env
    wv, services = FakeWebview(), FakeServices()
    apps = []

    def make_app(*a):
        apps.append(create_app(*a))
        return apps[0]

    code = desktop.run(cfg, store, brain, bus, services=services, create_app=make_app, webview_mod=wv)
    assert code == 0
    w = wv.windows[0]
    assert w.pages[0][0] == "html" and "Запускаюсь" in w.pages[0][1]          # сразу заставка, не пустое окно
    assert w.pages[1] == ("url", f"http://127.0.0.1:{cfg.port}/")              # потом интерфейс
    assert w.kw["min_size"] == desktop.MIN_SIZE and w.kw["background_color"] == desktop.BG
    assert wv.start_kw["private_mode"] is False                                # разрешение на микрофон запоминается
    assert wv.start_kw["storage_path"].endswith("webview")
    assert wv.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] is True
    assert services.started == 1 and services.stopped == 1
    assert apps[0].state.on_quit == w.destroy
    assert store.get_setting("window_size") == "1000x700"
    assert not (cfg.data_dir / desktop.RUNNING_FILE).exists()
    assert desktop.port_free("127.0.0.1", cfg.port)                            # сервер остановлен
    assert desktop.probe_altron(cfg.port) is None


def test_saved_size_is_used_next_time(window_env):
    cfg, store, bus, brain = window_env
    store.set_setting("window_size", "1400x900")
    wv = FakeWebview()
    desktop.run(cfg, store, brain, bus, services=FakeServices(), create_app=create_app, webview_mod=wv)
    assert (wv.windows[0].kw["width"], wv.windows[0].kw["height"]) == (1400, 900)
    store.set_setting("window_size", "100x50")  # слишком маленькое — не берём
    assert desktop._saved_size(store) == desktop.DEFAULT_SIZE


def test_server_failure_shows_error_instead_of_empty_window(window_env, monkeypatch):
    cfg, store, bus, brain = window_env
    monkeypatch.setattr(desktop.ServerThread, "wait_ready", lambda self, timeout=0: False)
    wv, services = FakeWebview(), FakeServices()
    code = desktop.run(cfg, store, brain, bus, services=services, create_app=create_app, webview_mod=wv)
    assert code == 1
    kind, page = wv.windows[0].pages[-1]
    assert kind == "html" and "Альтрон не запустился" in page and "altron.log" in page
    assert services.started == 0


def test_old_engine_on_windows_explains_webview2(window_env, monkeypatch):
    cfg, store, bus, brain = window_env
    fake_sys(monkeypatch, "win32")
    wv = FakeWebview()
    wv.renderer = "mshtml"
    code = desktop.run(cfg, store, brain, bus, services=FakeServices(), create_app=create_app, webview_mod=wv)
    assert code == 1 and "WebView2" in wv.windows[0].pages[-1][1]
    assert wv.start_kw["gui"] == "edgechromium"


def test_smoke_test_checks_live_ui(window_env):
    cfg, store, bus, brain = window_env
    wv = FakeWebview(user_closes=False)
    code = desktop.run(cfg, store, brain, bus, services=FakeServices(), create_app=create_app,
                       smoke_test=True, webview_mod=wv)
    assert code == 0 and wv.windows[0].destroyed.is_set()


def test_second_start_shows_existing_window(window_env):
    cfg, store, bus, brain = window_env
    first_wv = FakeWebview(user_closes=False)
    done = {}
    t = threading.Thread(target=lambda: done.setdefault("code", desktop.run(
        cfg, store, brain, bus, services=FakeServices(), create_app=create_app, webview_mod=first_wv)))
    t.start()
    try:
        for _ in range(200):
            if desktop.probe_altron(cfg.port):
                break
            time.sleep(0.05)
        second_wv = FakeWebview()
        code = desktop.run(cfg, store, brain, EventBus(), services=FakeServices(), create_app=create_app,
                           webview_mod=second_wv)
        assert code == 0 and second_wv.windows == []     # второго окна и второго сервера нет
        assert first_wv.windows[0].shown == 1            # первое окно вытащено наверх
    finally:
        first_wv.windows[0].destroy()
        t.join(10)
    assert done["code"] == 0


def test_second_start_finds_window_on_spare_port(window_env):
    cfg, store, bus, brain = window_env
    with socket.socket() as busy:  # обычный порт занят чужой программой
        busy.bind(("127.0.0.1", cfg.port))
        busy.listen()
        first_wv = FakeWebview(user_closes=False)
        t = threading.Thread(target=desktop.run, args=(cfg, store, brain, bus),
                             kwargs={"services": FakeServices(), "create_app": create_app, "webview_mod": first_wv})
        t.start()
        try:
            running = cfg.data_dir / desktop.RUNNING_FILE
            for _ in range(200):
                if running.exists():
                    break
                time.sleep(0.05)
            spare = json.loads(running.read_text())["port"]
            assert spare != cfg.port and desktop.probe_altron(spare)
            assert desktop.find_running(cfg) == spare
        finally:
            first_wv.windows[0].destroy()
            t.join(10)
    assert not running.exists()


def test_port_free_after_restart():
    port = desktop.free_port()
    assert desktop.port_free("127.0.0.1", port)
    with socket.socket() as s:
        s.bind(("127.0.0.1", port))
        s.listen()
        assert not desktop.port_free("127.0.0.1", port)


def test_open_event_stream_does_not_hold_shutdown(window_env):
    cfg, store, bus, brain = window_env
    port = desktop.free_port()
    server = desktop.ServerThread(create_app(cfg, store, brain, bus), "127.0.0.1", port, on_shutdown=bus.close).start()
    assert server.wait_ready(10)
    got = {}

    def listen():  # открытое окно чата: поток событий висит, пока Альтрон работает
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/events", timeout=10) as r:
            got["body"] = r.read().decode()

    t = threading.Thread(target=listen)
    t.start()
    for _ in range(100):
        if bus._queues:
            break
        time.sleep(0.02)
    started = time.monotonic()
    server.stop()
    t.join(5)
    assert bus.closed and not server.thread.is_alive()
    assert time.monotonic() - started < 2.5   # не ждали тайм-аута сервера
    assert got["body"].startswith("retry:")
