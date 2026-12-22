"""Джарвис с виджетом без Windows — стенд для tests/web/widget_check.js.

    python tests/web/widget_host.py --port 7795

Настоящие: сервер, desktop.run, Widget, страницы окна и виджета. Подменены: pywebview, вызовы Windows
(окно и мышь — простые числа), модель (fake_ollama.py). Управляет стендом сама проверка — через /test/….
"""
from __future__ import annotations

import argparse
import sys
import tempfile
import threading
import types
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests" / "web")]

import fake_ollama  # noqa: E402

from altron import config, desktop  # noqa: E402
from altron.brain import Brain  # noqa: E402
from altron.events import EventBus  # noqa: E402
from altron.server import create_app  # noqa: E402
from altron.storage import Store  # noqa: E402
from altron.widget import Widget  # noqa: E402


class Event(threading.Event):
    def __init__(self) -> None:
        super().__init__()
        self.handlers: list = []

    def __iadd__(self, fn):
        self.handlers.append(fn)
        return self


class Window:
    def __init__(self, title: str, **kw) -> None:
        self.title, self.kw, self.log = title, kw, []
        self.events = types.SimpleNamespace(loaded=Event(), closed=Event(), closing=Event(), resized=Event(),
                                            before_show=Event(), shown=Event())
        self.native = types.SimpleNamespace(Handle=types.SimpleNamespace(ToInt64=lambda: 4242))
        self.gone = threading.Event()

    def load_url(self, url: str) -> None:
        self.log.append("load")
        self.events.loaded.set()  # главное окно готово — можно открывать виджет

    load_html = load_url

    def show(self) -> None:
        self.log.append("show")

    def hide(self) -> None:
        self.log.append("hide")

    def restore(self) -> None:
        pass

    def destroy(self) -> None:
        self.gone.set()


class Webview:
    def __init__(self) -> None:
        self.windows: list[Window] = []
        self.settings: dict = {}

    def create_window(self, title: str, **kw) -> Window:
        self.windows.append(Window(title, **kw))
        return self.windows[-1]

    def start(self, func, **kw) -> None:
        self.windows[0].events.shown.set()
        threading.Thread(target=func).start()
        self.windows[0].gone.wait()


class Win:
    """Экран 1920×1080 с панелью задач 40 пикселей; мышь двигает проверка."""

    def __init__(self) -> None:
        self.box, self.mouse, self.down, self.visible = [0, 0, 0], [0, 0], False, False

    def style(self, hwnd): pass
    def glass(self, hwnd): return True
    def scale(self, hwnd): return 1.0
    def place(self, hwnd, x, y, side): self.box = [x, y, side]
    def move(self, hwnd, x, y): self.box[:2] = [x, y]
    def show(self, hwnd): self.visible = True
    def hide(self, hwnd): self.visible = False
    def rect(self, hwnd): return tuple(self.box)
    def cursor(self): return tuple(self.mouse)
    def pressed(self): return self.down
    def work_area(self, x, y): return 0, 0, 1920, 1040


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=7795)
    port = ap.parse_args().port
    # Окно сообщает виджету последнее состояние, а промежуточные склеивает: мгновенную команду на нём не увидеть.
    fake_ollama.AFTER_TOOL = 1.5
    ollama = ThreadingHTTPServer(("127.0.0.1", 0), fake_ollama.Handler)
    threading.Thread(target=ollama.serve_forever, daemon=True).start()

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        (Path(tmp) / "config").mkdir()
        (Path(tmp) / "config" / "config.yaml").write_text(
            f"brain: ollama\nollama_url: http://127.0.0.1:{ollama.server_port}\nollama_model: 'fake:1b'\n"
            f"server: {{host: 127.0.0.1, port: {port}}}\n"
            # здесь проверяется ход большой модели: JARVIS MiniBrain выполнила бы «запомни…» быстрее, чем видно
            "minibrain: {mode: ollama}\n", encoding="utf-8")
        cfg = config.load(tmp)
        store, bus, win, webview = Store(cfg.db_path), EventBus(), Win(), Webview()
        brain = Brain(cfg, store, bus)
        made: list[Widget] = []

        def widget(*args) -> Widget:
            made.append(Widget(*args, win=win, clear_background=lambda _w: None))
            return made[0]

        def app(*args):
            a = create_app(*args)

            @a.post("/test/mouse")
            def mouse(body: dict) -> dict:
                win.mouse, win.down = [body["x"], body["y"]], bool(body["down"])
                return {}

            @a.post("/test/api/{name}")
            def api(name: str, body: dict) -> object:
                """window.pywebview.api страницы виджета: те же методы, но по HTTP."""
                return getattr(made[0].window.kw["js_api"], name)(*body["args"])

            @a.post("/test/loaded")
            def loaded() -> dict:
                made[0].window.events.loaded.set()
                for fn in made[0].window.events.loaded.handlers:
                    fn()
                return {}

            @a.post("/test/ask")
            def ask() -> dict:
                threading.Thread(target=brain.confirmations.ask, args=("Закрыть Блокнот?", 20), daemon=True).start()
                return {}

            @a.get("/test/state")
            def state() -> dict:
                return {"box": win.box, "visible": win.visible, "main": webview.windows[0].log, "open": bool(made[0].window),
                        "pos": store.get_setting("widget_pos", ""), "size": made[0].size, "listeners": bus.listeners}
            return a

        services = types.SimpleNamespace(start=lambda: None, stop=lambda: None)
        desktop.run(cfg, store, brain, bus, services=services, create_app=app, webview_mod=webview, widget_factory=widget)


if __name__ == "__main__":
    main()
