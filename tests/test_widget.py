"""Виджет «Ядро поверх окон» (altron/widget.py) без Windows: окно и мышь подменены, сервер настоящий.

Настоящее окно проверяет tests/test_live_widget.py, страницы в браузере — tests/web/widget_check.js.
"""
from __future__ import annotations

import threading
import time
import types

import pytest
from fastapi.testclient import TestClient

from altron import desktop, tray, vision, winctl
from altron.brain import Brain
from altron.events import EventBus
from altron.server import create_app
from altron.widget import DEFAULT_SIZE, SIZES, Widget, WidgetApi, fit

from .test_desktop import FakeHotkey, FakeServices, FakeTray, FakeWebview, window_env  # noqa: F401

SCREEN = (0, 0, 1920, 1040)      # экран 1920×1080 с панелью задач снизу
SECOND = (1920, 0, 3840, 1080)   # второй монитор справа


class FakeWin:
    """Win32 из altron/widget.py на простых числах. path — точки, по которым едет мышь с нажатой кнопкой."""

    def __init__(self, scale=1.0):
        self.box, self.calls, self.visible, self.dpi = [0, 0, 0], [], False, scale
        self.path, self.mouse, self.button = [], (0, 0), False

    def style(self, hwnd): self.calls.append("style")
    def scale(self, hwnd): return self.dpi
    def move(self, hwnd, x, y): self.box[:2] = [x, y]
    def rect(self, hwnd): return tuple(self.box)

    def glass(self, hwnd):
        self.calls.append("glass")
        return True

    def place(self, hwnd, x, y, side):
        self.calls.append("place")
        self.box = [x, y, side]

    def show(self, hwnd):
        self.calls.append("show")
        self.visible = True

    def hide(self, hwnd):
        self.visible = False

    def cursor(self):
        return self.mouse

    def pressed(self):
        if self.path:
            self.mouse = self.path.pop(0)
            return True
        return self.button

    def work_area(self, x, y):
        return SECOND if x >= 1920 else SCREEN


class Event(threading.Event):
    def __init__(self):
        super().__init__()
        self.handlers = []

    def __iadd__(self, fn):
        self.handlers.append(fn)
        return self

    def fire(self):
        self.set()
        for fn in self.handlers:
            fn()


class WidgetWebview:
    """create_window, как в pywebview: у окна есть native.Handle и события loaded, closed."""

    def __init__(self):
        self.windows = []

    def create_window(self, title, **kw):
        w = types.SimpleNamespace(
            title=title, kw=kw, destroyed=0, events=types.SimpleNamespace(loaded=Event(), closed=Event()),
            native=types.SimpleNamespace(Handle=types.SimpleNamespace(ToInt64=lambda n=len(self.windows): 500 + n)))
        w.destroy = lambda: (setattr(w, "destroyed", w.destroyed + 1), w.events.closed.fire())
        self.windows.append(w)
        return w


@pytest.fixture
def made(store):
    """Виджет с поддельным окном; done — какие действия он попросил."""
    done = []
    wv, win = WidgetWebview(), FakeWin()
    w = Widget(wv, "http://127.0.0.1:1/widget", store, {n: (lambda n=n: done.append(n)) for n in ("talk", "mic", "open", "off")},
               win=win, clear_background=lambda _w: win.calls.append("clear"))
    yield types.SimpleNamespace(widget=w, wv=wv, win=win, store=store, done=done)
    w.close()
    assert not winctl.OVERLAYS


# ---------- окно ----------
def test_widget_opens_in_corner_on_top_and_only_when_drawn(made):
    assert made.widget.open() is True
    w = made.wv.windows[0]
    assert w.kw["on_top"] and w.kw["frameless"] and w.kw["hidden"] and w.kw["focus"] is False
    assert made.win.box == [1920 - 200 - 16, 1040 - 200 - 16, 200]
    assert made.win.calls == ["style", "glass", "clear", "place"] and not made.win.visible   # страница ещё не нарисована
    w.events.loaded.fire()
    assert made.win.visible
    assert made.widget.open() is True and len(made.wv.windows) == 1                          # второго не бывает


def test_widget_returns_to_saved_place_on_any_screen(made):
    made.store.set_setting("widget_pos", "2500,300")
    made.win.dpi = 1.5
    made.widget.open()
    assert made.win.box == [2500, 300, 300]                 # второй монитор, масштаб Windows 150 %
    made.widget.close()
    made.store.set_setting("widget_pos", "9000,-700")       # того монитора больше нет — ядро всё равно на экране
    made.widget.open()
    x, y, side = made.win.box
    assert 1920 <= x + side // 2 <= 3840 and 0 <= y + side // 2 <= 1080


@pytest.mark.parametrize("pos", ["", "мусор", "10", "1,2,3"])
def test_broken_saved_place_means_corner(made, pos):
    made.store.set_setting("widget_pos", pos)
    made.widget.open()
    assert made.win.box == [1704, 824, 200]


def test_fit_keeps_core_on_screen():
    assert fit(100, 100, 200, SCREEN) == (100, 100)
    assert fit(-500, -500, 200, SCREEN) == (-32, -32)       # за край уходит только пустая кромка
    assert fit(5000, 5000, 200, SCREEN) == (1920 - 200 + 32, 1040 - 200 + 32)


def test_failed_window_does_not_break_jarvis(made):
    def broken(_hwnd):
        raise OSError("нет такого окна")
    made.win.style = broken
    assert made.widget.open() is False
    assert made.wv.windows[0].destroyed == 1 and made.widget.window is None
    assert made.widget.set_enabled(True) is False


def test_windows_own_tools_do_not_see_widget(made):
    made.widget.open()
    assert winctl.OVERLAYS == {500}
    made.widget.close()
    assert winctl.OVERLAYS == set()


def test_closed_from_outside_can_be_opened_again(made):
    made.widget.open()
    made.wv.windows[0].destroy()                            # закрыли через Alt+F4
    assert made.widget.window is None and made.widget.hwnd == 0
    assert made.widget.open() is True and len(made.wv.windows) == 2


def test_on_off_is_remembered_and_shutdown_is_final(made):
    assert made.widget.enabled is True                      # по умолчанию включён
    assert made.widget.set_enabled(True) is True
    assert made.widget.set_enabled(False) is False
    assert made.store.get_setting("widget") == "0" and made.wv.windows[0].destroyed == 1
    assert made.widget.set_enabled(True) is True
    made.widget.close(finish=True)
    assert made.widget.open() is False and len(made.wv.windows) == 2
    assert made.widget.enabled is True                      # выключение Джарвиса — не выключение виджета


def test_hidden_while_screenshot_is_taken(made):
    made.widget.open()
    made.widget.pause()
    made.wv.windows[0].events.loaded.fire()                 # страница догрузилась посреди снимка
    assert not made.win.visible
    made.widget.resume()
    assert made.win.visible


# ---------- мышь ----------
def test_drag_moves_window_and_saves_place(made):
    made.widget.open()
    made.win.mouse = (1800, 900)
    made.win.path = [(1801, 900), (1500, 700), (1000, 500)]
    assert WidgetApi(made.widget).drag(1, 96, 76) == {"moved": True}
    assert made.win.box == [1704 - 800, 824 - 400, 200]
    assert made.store.get_setting("widget_pos") == "904,424"


def test_late_drag_call_keeps_core_under_cursor(made):
    """Нажатие дошло с опозданием: мышь уже уехала на 90 точек. Ядро догоняет её, а не отстаёт навсегда."""
    made.widget.open()
    made.win.mouse = (1710, 840)                            # взяли за (1800, 900)
    made.win.path = [(1700, 830), (1500, 700)]
    assert WidgetApi(made.widget).drag(1, 96, 76) == {"moved": True}
    assert made.win.box == [1704 - 300, 824 - 200, 200]


def test_quick_flick_is_not_a_click(made):
    """Подвинули и отпустили раньше, чем нажатие дошло: виджет встаёт туда, куда его бросили."""
    made.widget.open()
    api = WidgetApi(made.widget)
    made.win.mouse = (400, 400)                             # мышь уже далеко, важно место отпускания
    api.release(1, 96 - 150, 76 - 40)
    assert api.drag(1, 96, 76) == {"moved": True}
    assert made.win.box == [1704 - 150, 824 - 40, 200] and made.store.get_setting("widget_pos") == "1554,784"
    api.release(2, 97, 75)
    assert api.drag(2, 96, 76) == {"moved": False}          # а это щелчок


def test_dragged_away_core_returns_to_screen(made):
    made.widget.open()
    made.win.mouse = (1800, 900)
    made.win.path = [(1800, 900), (1800, 1079)]
    assert made.widget.drag(1, (96, 76)) is True
    assert made.win.box[1] == 1040 - 200 + 32               # не под панелью задач


def test_shaky_click_is_still_a_click(made):
    made.widget.open()
    made.win.mouse = (1800, 900)
    made.win.path = [(1801, 901), (1802, 899)]
    assert WidgetApi(made.widget).drag(1, 96, 76) == {"moved": False}
    assert made.win.box[:2] == [1704, 824] and made.store.get_setting("widget_pos", "") == ""


def test_release_from_page_ends_drag_when_windows_hides_button(made):
    """Впереди программа администратора: GetAsyncKeyState всегда 0, об отпускании говорит только страница."""
    made.widget.open()
    made.win.mouse = (1800, 900)
    api, got = WidgetApi(made.widget), []
    t = threading.Thread(target=lambda: got.append(api.drag(7, 96, 76)))
    t.start()
    time.sleep(0.05)
    assert t.is_alive() and api.drag(8, 96, 76) == {"moved": True}  # второе нажатие, пока ведём первое, — не щелчок
    api.release(7, 96, 76)
    t.join(2)
    assert got == [{"moved": False}]
    assert api.drag(7, 96, 76) == {"moved": False}                  # отпустили раньше, чем Джарвис начал вести


def test_wheel_changes_size_from_center(made):
    made.widget.open()
    api = WidgetApi(made.widget)
    made.win.box[:2] = [800, 400]
    assert api.resize(1) == "large" and made.win.box == [900 - 135, 500 - 135, 270]
    assert api.resize(1) == "large"
    assert api.resize(-1) == "medium" and made.win.box == [800, 400, 200]
    assert made.store.get_setting("widget_pos") == "800,400"
    with pytest.raises(ValueError):
        made.widget.set_size("огромный")
    made.store.set_setting("widget_size", "огромный")
    assert made.widget.size == DEFAULT_SIZE in SIZES


def test_widget_page_can_ask_only_known_actions(made):
    api = WidgetApi(made.widget)
    assert api.action("talk") and api.action("open")
    assert api.action("quit") is False and api.action("__class__") is False
    made.widget._actions["mic"] = lambda: 1 / 0
    assert api.action("mic") is False
    assert made.done == ["talk", "open"]


# ---------- сервер ----------
@pytest.fixture
def web(cfg, store, made):
    bus = EventBus()
    app = create_app(cfg, store, Brain(cfg, store, bus), bus)
    return types.SimpleNamespace(app=app, bus=bus, client=TestClient(app, base_url="http://127.0.0.1:7777"))


def test_core_state_goes_to_widget(web, made):
    c = web.client
    assert "PlasmaCore" in c.get("/static/plasma-core.js").text and 'id="orb"' in c.get("/widget").text
    q = web.bus.subscribe(watcher=True)
    assert c.post("/api/app/core", json={"state": "listening", "mic": True}).json() == {"on": False}
    assert q.empty()                                        # виджета нет — лишних событий нет
    assert c.get("/api/widget").json() == {"available": False, "on": False, "size": "medium",
                                           "core": {"state": "listening", "label": "", "mic": True}}
    web.app.state.widget = made.widget
    assert c.post("/api/app/core", json={"state": "thinking", "label": "думаю", "mic": False}).json() == {"on": True}
    assert q.get_nowait() == {"type": "core", "state": "thinking", "label": "думаю", "mic": False}
    c.post("/api/app/core", json={"kick": 0.4})
    assert q.get_nowait() == {"type": "core", "kick": 0.4}
    assert c.get("/api/widget").json()["core"] == {"state": "thinking", "label": "думаю", "mic": False}
    assert c.post("/api/app/core", json={"state": "танцую"}).status_code == 400
    assert c.post("/api/app/core", json={"kick": 7}).status_code == 422


def test_widget_is_not_a_window_that_can_answer(web):
    """Открыт только виджет: спрашивать «Разрешить?» и напоминать в нём некому."""
    web.bus.subscribe(watcher=True)
    assert web.bus.listeners == 0 and web.bus.receivers == 0
    web.bus.subscribe()
    assert web.bus.listeners == 1


def test_click_is_done_by_one_page(web):
    first = web.client.post("/api/app/claim", json={"id": "a1"}).json()
    assert (first, web.client.post("/api/app/claim", json={"id": "a1"}).json()) == ({"ok": True}, {"ok": False})
    assert web.client.post("/api/app/claim", json={"id": "a2"}).json() == {"ok": True}


def test_widget_settings(web, made):
    c = web.client
    assert c.get("/api/app/settings").json()["widget"] == {"available": False, "on": False, "size": "medium"}
    assert c.post("/api/app/settings", json={"widget": True}).status_code == 400
    web.app.state.widget = made.widget
    q = web.bus.subscribe()
    r = c.post("/api/app/settings", json={"widget": True, "widget_size": "small"}).json()["widget"]
    assert r == {"available": True, "on": True, "size": "small"} and made.win.box[2] == 150
    assert q.get_nowait() == {"type": "widget", **r}
    assert c.get("/api/status").json()["app"]["widget"] is True
    assert c.post("/api/app/settings", json={"widget_size": "giant"}).status_code == 400
    assert c.post("/api/app/settings", json={"widget": False}).json()["widget"]["on"] is False
    made.widget.close(finish=True)
    assert c.post("/api/app/settings", json={"widget": True}).status_code == 500


# ---------- вместе с главным окном ----------
def test_widget_lives_and_closes_with_main_window(window_env):  # noqa: F811
    cfg, store, bus, brain = window_env
    q = bus.subscribe()
    wv, win, apps, made_widgets, seen = FakeWebview(), FakeWin(), [], [], {}
    extra = WidgetWebview()

    def widget(_wv, url, store_, actions):
        made_widgets.append(Widget(extra, url, store_, actions, win=win, clear_background=lambda _w: None))
        return made_widgets[0]

    def make_app(*a):
        apps.append(create_app(*a))
        return apps[0]

    def after_hide():                                       # крестик спрятал окно в трей — виджет остался
        actions = FakeTray.made[0].actions
        seen["open"] = made_widgets[0].window is not None
        api = extra.windows[0].kw["js_api"]
        api.action("talk")
        shown = wv.windows[0].shown
        api.action("open")
        seen["shown"] = wv.windows[0].shown - shown
        vision.WINDOW["hide"]()
        seen["hidden_for_shot"] = not win.visible
        vision.WINDOW["show"]()
        actions["widget"]()
        seen["off"] = made_widgets[0].window is None
        actions["widget"]()
        seen["on"] = made_widgets[0].window is not None
        actions["quit"]()
    wv.after_hide = after_hide
    desktop.run(cfg, store, brain, bus, services=FakeServices(), create_app=make_app, webview_mod=wv,
                tray_factory=FakeTray, hotkey_factory=FakeHotkey, widget_factory=widget)
    assert seen == {"open": True, "shown": 1, "hidden_for_shot": True, "off": True, "on": True}
    assert apps[0].state.widget is made_widgets[0]
    assert extra.windows[0].kw["url"] == f"http://127.0.0.1:{cfg.port}/widget"
    assert made_widgets[0].window is None and made_widgets[0].open() is False   # иначе Джарвис не закрылся бы
    ui = [ev for ev in iter(lambda: q.get_nowait() if not q.empty() else None, None) if ev.get("type") == "ui"]
    assert [e["action"] for e in ui] == ["widget_talk"] and ui[0]["id"] and ui[0]["pages"] == 1


@pytest.mark.parametrize("quit_early", [False, True])
def test_widget_waits_for_main_window(window_env, quit_early):  # noqa: F811
    """Холодный WebView2 запускается и 20 секунд. Второе окно в это время не создаётся: ни мешать первому, ни ждать
    вместе с ним ему незачем. Выключили Джарвиса раньше — виджет не появляется вовсе."""
    cfg, store, bus, brain = window_env
    wv, extra, seen = FakeWebview(user_closes=False, slow=True), WidgetWebview(), {}

    def script():
        deadline = time.monotonic() + 10
        while (not wv.windows or wv.windows[0].pages[-1][0] != "url") and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.5)
        seen["while_starting"] = len(extra.windows)
        if not quit_early:
            wv.windows[0].events.loaded.set()
            while not extra.windows and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(0.1)
        seen["after"] = len(extra.windows)
        FakeTray.made[0].actions["quit"]()
    t = threading.Thread(target=script)
    t.start()
    desktop.run(cfg, store, brain, bus, services=FakeServices(), create_app=create_app, webview_mod=wv,
                tray_factory=FakeTray, hotkey_factory=FakeHotkey, start_hidden=True,
                widget_factory=lambda _wv, *a: Widget(extra, *a, win=FakeWin(), clear_background=lambda _w: None))
    t.join(10)
    assert seen == {"while_starting": 0, "after": 0 if quit_early else 1}
    assert len(extra.windows) == seen["after"]


def test_no_widget_outside_windows_and_in_smoke_test(window_env):  # noqa: F811
    cfg, store, bus, brain = window_env
    wv = FakeWebview()
    desktop.run(cfg, store, brain, bus, services=FakeServices(), create_app=create_app, webview_mod=wv,
                tray_factory=lambda t, a: FakeTray(t, a, works=False), hotkey_factory=FakeHotkey)
    assert len(wv.windows) == 1 and "widget" not in FakeTray.made[0].actions


def test_sound_allowed_without_click(monkeypatch):
    name = "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"
    monkeypatch.setenv(name, "--lang=ru")
    desktop._allow_sound_without_click()
    desktop._allow_sound_without_click()
    assert desktop.os.environ[name] == "--lang=ru --autoplay-policy=no-user-gesture-required"


def test_tray_has_widget_item_only_with_widget():
    from .test_tray import FakePystray
    done = []
    actions = {"quit": lambda: None, "widget": lambda: done.append(1)}
    assert tray.Tray("Джарвис", actions, pystray_mod=FakePystray, image=lambda mic: "img").start()
    texts = [i.text for i in FakePystray.Icon.last.menu.items if i != "---"]
    assert texts[-2:] == [tray.WIDGET_ITEM[0], "Завершить работу"]
    [i for i in FakePystray.Icon.last.menu.items if i != "---"][-2].action()
    assert done == [1]
