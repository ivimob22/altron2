"""Своё окно Джарвиса (altron/desktop.py) без настоящего окна: pywebview и реестр Windows подменены."""
from __future__ import annotations

import functools
import json
import socket
import sys
import threading
import time
import types
import urllib.request

import pytest

from altron import cover, desktop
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
    page = desktop.error_html("порт <занят>", "C:\\Jarvis\\data\\altron.log")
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


class LoadedEvent(threading.Event):
    """events.loaded: его и ждут, и вешают на него обработчики."""

    def __init__(self):
        super().__init__()
        self.handlers = []

    def __iadd__(self, fn):
        self.handlers.append(fn)
        return self

    def set(self):
        super().set()
        for fn in self.handlers:
            fn()


class FakeWindow:
    slow = False   # True — WebView2 ещё запускается: страницу рисовать некому, loaded придёт позже

    def __init__(self, title, html, **kw):
        self.title, self.kw = title, kw
        self.pages = [("html", html)]
        self.destroyed = threading.Event()
        self.events = types.SimpleNamespace(resized=FakeEvent(), loaded=LoadedEvent(), closing=FakeEvent(),
                                            before_show=FakeEvent(), shown=threading.Event())
        self.shown = self.hidden = 0

    def load_url(self, url):
        self.pages.append(("url", url))
        if not self.slow:
            self.events.loaded.set()

    def load_html(self, html):
        self.pages.append(("html", html))

    def evaluate_js(self, code):
        # страница в окне спрашивает настоящий сервер: значит, интерфейс действительно ожил
        with urllib.request.urlopen(self.pages[-1][1] + "api/status", timeout=5) as r:
            ok = json.loads(r.read())["version"]
        return json.dumps({"ui": True, "core": True, "name": "Джарвис", "ready": bool(ok)})

    def restore(self):
        pass

    def show(self):
        self.shown += 1

    def hide(self):
        self.hidden += 1

    def close_button(self) -> bool:
        """Крестик, как в pywebview: обработчик closing может отменить закрытие, вернув False."""
        if any(fn() is False for fn in self.events.closing.handlers):
            return False
        self.destroy()
        return True

    def destroy(self):
        self.destroyed.set()


class FakeWebview:
    """Как pywebview: start() вызывает func в отдельном потоке и ждёт, пока окно закроют."""

    def __init__(self, user_closes=True, slow=False):
        self.slow = slow
        self.windows: list[FakeWindow] = []
        self.settings = {}
        self.renderer = "qt"
        self.start_kw = {}
        self.user_closes = user_closes
        self.closed_by_button = None
        self.after_hide = None   # что сделать, если крестик спрятал окно в трей (например, «Завершить работу»)

    def create_window(self, title, html=None, **kw):
        w = FakeWindow(title, html, **kw)
        w.slow = self.slow
        self.windows.append(w)
        return w

    def start(self, func, **kw):
        self.start_kw = kw
        self.windows[0].events.before_show.fire()
        self.windows[0].events.shown.set()
        t = threading.Thread(target=func)
        t.start()
        t.join(30)
        w = self.windows[0]
        if self.user_closes and not w.destroyed.is_set():
            w.events.resized.fire(1000, 700)
            self.closed_by_button = w.close_button()
            if not self.closed_by_button and self.after_hide:
                self.after_hide()
        assert w.destroyed.wait(30), "окно так и не закрыли"


class FakeServices:
    def __init__(self):
        self.started = self.stopped = 0

    def start(self):
        self.started += 1

    def stop(self):
        self.stopped += 1


class FakeTray:
    """Трей без pystray: запоминает действия меню и что показывал."""
    made: list = []

    def __init__(self, title, actions, works=True):
        self.title, self.actions, self.works = title, actions, works
        self.mic, self.notes, self.stopped = None, [], False
        FakeTray.made.append(self)

    def start(self):
        return self.works

    def set_mic(self, on):
        self.mic = on

    def notify(self, text):
        self.notes.append(text)

    def stop(self):
        self.stopped = True


class FakeHotkey:
    def __init__(self, callback):
        self.callback, self.started, self.stopped, self.error = callback, [], 0, ""

    def start(self, combo):
        self.started.append(combo)
        return True

    def stop(self):
        self.stopped += 1


@pytest.fixture
def window_env(cfg, store, monkeypatch):
    from altron import tray
    monkeypatch.setattr(tray, "_load_pystray", lambda: None)   # настоящий значок в тестах не нужен
    FakeTray.made = []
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
    assert callable(apps[0].state.on_quit) and wv.closed_by_button is True   # без трея крестик выключает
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
    assert kind == "html" and "Джарвис не запустился" in page and "altron.log" in page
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

    def listen():  # открытое окно чата: поток событий висит, пока Джарвис работает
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


# ---------- трей и глобальная клавиша ----------
def test_close_button_hides_to_tray_and_quit_from_menu(window_env):
    cfg, store, bus, brain = window_env
    wv, services = FakeWebview(), FakeServices()
    hotkeys = []
    wv.after_hide = lambda: FakeTray.made[0].actions["quit"]()
    apps = []

    def make_app(*a):
        apps.append(create_app(*a))
        return apps[0]

    def hk(cb):
        hotkeys.append(FakeHotkey(cb))
        return hotkeys[0]

    code = desktop.run(cfg, store, brain, bus, services=services, create_app=make_app, webview_mod=wv,
                       tray_factory=FakeTray, hotkey_factory=hk)
    assert code == 0
    w, tray = wv.windows[0], FakeTray.made[0]
    assert wv.closed_by_button is False                 # крестик не выключил, а спрятал
    deadline = time.monotonic() + 5
    while not w.hidden and time.monotonic() < deadline:
        time.sleep(0.01)
    assert w.hidden == 1 and "в трее" in tray.notes[0]
    assert [label for label, _ in __import__("altron.tray", fromlist=["MENU"]).MENU] == [
        "Открыть Джарвиса", "Включить микрофон", "Выключить микрофон", "Приостановить голос", "Настройки",
        "Завершить работу"]
    assert w.destroyed.is_set() and tray.stopped and services.stopped == 1
    assert hotkeys[0].stopped >= 1                      # клавиша отпущена при выходе
    assert apps[0].state.desktop["tray"] is True


def test_tray_menu_and_mic_indicator(window_env):
    cfg, store, bus, brain = window_env
    q = bus.subscribe()
    wv = FakeWebview()
    apps = []

    def make_app(*a):
        apps.append(create_app(*a))
        return apps[0]

    def after_hide():
        tray = FakeTray.made[0]
        from fastapi.testclient import TestClient
        client = TestClient(apps[0], base_url="http://127.0.0.1:7777")
        tray.actions["mic_on"]()
        tray.actions["settings"]()
        tray.actions["voice_pause"]()
        assert client.post("/api/app/mic", json={"on": True}).json() == {"ok": True}
        assert tray.mic is True
        st = client.get("/api/app/settings").json()
        assert st["tray"] is True and st["close_to_tray"] is True and st["hotkey"] == "Ctrl+Alt+A"
        r = client.post("/api/app/settings", json={"hotkey": "ctrl + shift + space", "close_to_tray": False})
        assert r.status_code == 200 and r.json()["hotkey"] == "Ctrl+Shift+Space"
        assert client.post("/api/app/settings", json={"hotkey": "Shift+A"}).status_code == 400
        assert wv.windows[0].close_button() is True     # трей в настройках выключен — крестик закрывает
    wv.after_hide = after_hide
    desktop.run(cfg, store, brain, bus, services=FakeServices(), create_app=make_app, webview_mod=wv,
                tray_factory=FakeTray, hotkey_factory=FakeHotkey)
    actions = []
    while not q.empty():
        ev = q.get_nowait()
        if ev and ev.get("type") == "ui":
            actions.append(ev["action"])
    assert actions == ["mic_on", "settings", "voice_pause"]
    assert wv.windows[0].shown >= 2                    # микрофон и настройки — только вместе с окном


def test_hidden_start_needs_working_tray(window_env):
    cfg, store, bus, brain = window_env
    wv = FakeWebview()
    wv.after_hide = lambda: FakeTray.made[-1].actions["quit"]()
    desktop.run(cfg, store, brain, bus, services=FakeServices(), create_app=create_app, webview_mod=wv,
                start_hidden=True, tray_factory=FakeTray, hotkey_factory=FakeHotkey)
    assert wv.windows[0].kw["hidden"] is True
    wv = FakeWebview()
    desktop.run(cfg, store, brain, bus.__class__(), services=FakeServices(), create_app=create_app, webview_mod=wv,
                start_hidden=True, tray_factory=lambda t, a: FakeTray(t, a, works=False), hotkey_factory=FakeHotkey)
    assert wv.windows[0].kw["hidden"] is False          # трея нет — окно не прячем, иначе его не найти


def test_reminder_is_shown_by_tray_when_window_is_hidden(window_env):
    cfg, store, bus, brain = window_env
    wv = FakeWebview()

    def after_hide():
        bus.publish({"type": "reminder", "text": "чай", "message": "⏰ Напоминание: чай"})
        FakeTray.made[0].actions["quit"]()
    wv.after_hide = after_hide
    desktop.run(cfg, store, brain, bus, services=FakeServices(), create_app=create_app, webview_mod=wv,
                tray_factory=FakeTray, hotkey_factory=FakeHotkey)
    assert "⏰ Напоминание: чай" in FakeTray.made[0].notes


# ---------- пока WebView2 запускается и если не запустился (altron/cover.py) ----------
E_ABORT = "(0x80004004): Operation aborted (Exception from HRESULT: 0x80004004 (E_ABORT))"


class FakeNative:
    """Надпись и WebView2 вместо WinForms. fails — сколько первых попыток запустить WebView2 не удастся."""
    made: list = []
    fails = 0

    def __init__(self, window):
        self.window, self.shown, self.buttons, self.log, self.tries = window, None, {}, [], 0
        FakeNative.made.append(self)

    def show(self, text, button="", on_click=None):
        self.shown = text
        self.log.append(text)
        if button:
            self.buttons[button] = on_click

    def hide(self):
        self.shown = None

    def watch(self, done):
        self.done = done

    def retry(self):
        self.engine()

    def engine(self):
        """WebView2 закончил запускаться: удачно (и страница загрузилась) или нет."""
        self.tries += 1
        ok = self.tries > self.fails
        self.done(ok, "" if ok else E_ABORT)
        if ok:
            self.window.events.loaded.set()


@pytest.fixture
def slow_start(window_env, monkeypatch):
    """Запуск, в котором WebView2 оживает (или нет), только когда скажет тест: при нём идёт during(native, wv)."""
    cfg, store, bus, brain = window_env
    FakeNative.made = []

    def go(during, *, fails=0, services=None, **kw):
        monkeypatch.setattr(FakeNative, "fails", fails)
        wv = FakeWebview(user_closes=False, slow=True)
        errors = []

        def script():
            try:
                wait_for(lambda: wv.windows and wv.windows[0].pages[-1][0] == "url")   # интерфейс уже попросили открыть
                during(FakeNative.made[0], wv)
            except Exception as e:  # noqa: BLE001 — иначе ошибка потеряется в потоке
                errors.append(e)
            finally:
                FakeTray.made[0].actions["quit"]()
        t = threading.Thread(target=script)
        t.start()
        code = desktop.run(cfg, store, brain, bus, services=services or FakeServices(), create_app=create_app, webview_mod=wv,
                           tray_factory=FakeTray, hotkey_factory=FakeHotkey,
                           cover_factory=functools.partial(cover.Cover, native=FakeNative, delay=0.05), **kw)
        t.join(10)
        if errors:
            raise errors[0]
        return code
    return go


def wait_for(fn, seconds=10):
    end = time.monotonic() + seconds
    while not fn():
        assert time.monotonic() < end, "не дождались"
        time.sleep(0.01)


def test_window_is_not_empty_while_webview2_starts(slow_start):
    def during(native, wv):
        assert native.log == [cover.STARTING] and native.shown == cover.STARTING   # страницы ещё нет, но окно не пустое
        native.engine()
        assert native.shown is None                                                # страница нарисована — надписи нет
    assert slow_start(during) == 0


def test_webview2_gets_second_chance(slow_start):
    def during(native, wv):
        native.engine()
        assert native.shown == cover.STARTING              # первая неудача: ещё не ошибка
        wait_for(lambda: native.tries == 2 and native.shown is None)
        assert native.buttons == {} and wv.windows[0].events.loaded.is_set()
    assert slow_start(during, fails=1) == 0


def test_dead_webview2_is_explained_in_window(slow_start, monkeypatch):
    opened, services = [], FakeServices()
    monkeypatch.setattr(cover.webbrowser, "open", opened.append)

    def during(native, wv):
        native.engine()
        wait_for(lambda: native.buttons)
        assert "не открылось" in native.shown and "E_ABORT" in native.shown and "altron.log" in native.shown
        native.buttons["Открыть в браузере"]()
        assert desktop.probe_altron(int(opened[0].split(":")[2].strip("/")))        # сам Джарвис работает
        assert native.tries == 2 and not services.stopped
        assert FakeTray.made[0].notes == []                # окно на виду — всё написано в нём
    assert slow_start(during, fails=9, services=services) == 1


def test_dead_webview2_is_reported_from_tray(slow_start):
    def during(native, wv):
        native.engine()
        wait_for(lambda: FakeTray.made[0].notes)
        assert "не запустился WebView2" in FakeTray.made[0].notes[0]
    assert slow_start(during, fails=9, start_hidden=True) == 1


def test_abort_after_closing_is_not_a_failure(slow_start, caplog):
    """Окно закрыли, пока WebView2 запускался: он отвечает E_ABORT, и это не повод пробовать ещё раз."""
    natives = []

    def during(native, wv):
        natives.append(native)
        old = wv.windows[0].destroy
        wv.windows[0].destroy = lambda: (native.done(False, E_ABORT), old())       # как DestroyWindow в Windows
    assert slow_start(during) == 0
    time.sleep(0.2)
    assert natives[0].tries == 0 and natives[0].log == [cover.STARTING]
    assert "следствие" in caplog.text and "не запустился" not in caplog.text


def test_window_is_raised_only_in_its_own_thread(monkeypatch):
    """pythonnet не отпускает GIL, пока пишет свойство окна: из чужого потока это изредка вешало бы всего Джарвиса."""
    fake_sys(monkeypatch, "win32")
    kind = object()
    monkeypatch.setitem(sys.modules, "System", types.SimpleNamespace(Func={kind: lambda fn: fn}, Type=kind))

    class Window(FakeWindow):
        inside, raised = False, []

        @property
        def native(self):
            return self

        def Invoke(self, fn):  # noqa: N802 — как в WinForms: выполняет fn в потоке окна
            self.inside = True
            fn()
            self.inside = False

        def __setattr__(self, name, value):
            if name == "on_top":
                self.raised.append((value, self.inside))
            else:
                super().__setattr__(name, value)
    w = Window("Джарвис", "")
    desktop._bring_to_front(w)
    assert w.shown == 1 and w.raised == [(True, True), (False, True)]
