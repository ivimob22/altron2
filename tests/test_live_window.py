"""Живая проверка запуска главного окна в настоящем Windows: медленный WebView2 и WebView2, который не запускается.

    $env:ALTRON_LIVE_WIDGET = 1; python -m pytest tests/test_live_window.py -s

Только Windows с WebView2 и только с переменной. Пустого окна быть не должно ни в одном случае: сначала надпись
самой Windows (altron/cover.py), потом интерфейс или объяснение. На подменённом окне то же — в tests/test_desktop.py.
"""
from __future__ import annotations

import faulthandler
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from .test_live_widget import run_child

LIMIT_S = 150
SHOWS = 150
FROZEN_S = 25   # дольше 20 секунд, которые pywebview готов ждать сам: на этом проверка виджета и падала
# Чужая программа держит тот же профиль WebView2 с другими параметрами — второй запуск получает отказ.
BLOCKER = ("import sys, webview; webview.settings['REMOTE_DEBUGGING_PORT'] = 9347; "
           "w = webview.create_window('профиль занят', html='занято', hidden=True); "
           "webview.start(lambda: (w.events.loaded.wait(90), print('готово', flush=True)), gui='edgechromium', "
           "private_mode=False, storage_path=sys.argv[1])")


def run_case(case: str, tmp_path: Path, limit: float = LIMIT_S) -> dict:
    """Случай — в отдельном процессе: окну нужен главный поток."""
    shots = Path(os.environ.get("ALTRON_LIVE_SHOTS") or tmp_path / "shots")
    shots.mkdir(parents=True, exist_ok=True)
    out, log = tmp_path / "report.json", tmp_path / "log.txt"
    code = run_child([sys.executable, "-X", "utf8", "-m", "tests.test_live_window", case, str(tmp_path / "home"),
                      str(out), str(shots), str(limit)], log, limit)
    print(log.read_text(encoding="utf-8", errors="replace")[-20000:])
    assert code is not None, f"проверка не закончилась за {limit} с: где она стоит — в журнале выше"
    r = json.loads(out.read_text(encoding="utf-8"))
    print(json.dumps(r, ensure_ascii=False, indent=1))
    assert "error" not in r, r["error"]
    return r


live = pytest.mark.skipif(sys.platform != "win32" or os.environ.get("ALTRON_LIVE_WIDGET") != "1",
                          reason="нужны Windows и ALTRON_LIVE_WIDGET=1")


@live
def test_slow_webview2_shows_splash_then_everything_works(tmp_path):
    r = run_case("slow", tmp_path)
    assert r["loaded_s"] > 20, "WebView2 должен был запускаться дольше, чем ждёт pywebview"
    assert r["cover"] == ["Джарвис\n\nЗапускаюсь…", None]
    assert r["bright"] > 300, "пока WebView2 запускается, в окне должна быть видна надпись"
    assert r["widget_early"] is False, "виджет открывается только после главного окна"
    assert r["ui"] and r["widget"] and r["code"] == 0


@live
def test_webview2_second_chance(tmp_path):
    r = run_case("second", tmp_path)
    # Неудач бывает и больше одной: load_url сам просит WebView2 запуститься ещё раз, не дожидаясь второй попытки.
    assert r["cover"] == ["Джарвис\n\nЗапускаюсь…", None] and r["fails"] >= 1
    assert r["ui"] and r["widget"] and r["code"] == 0


@live
def test_dead_webview2_is_explained_in_window(tmp_path):
    r = run_case("dead", tmp_path)
    assert r["fails"] >= 2 and len(r["cover"]) == 2 and "Окно Джарвиса не открылось" in r["cover"][1]
    assert r["bright"] > 300, "объяснение должно быть видно в окне"
    assert r["button_on_screen"], "кнопка не должна прятаться под панелью задач"
    assert r["opened"] == [r["url"]] and r["server"] and r["widget"] is False and r["code"] == 1


@live
def test_showing_window_never_freezes(tmp_path):
    """Окно показывают (трей, клавиша, виджет), пока оно само занято: раньше Джарвис при этом изредка замирал."""
    r = run_case("show", tmp_path, 75)
    assert r["shown"] >= SHOWS and r["moves"] >= SHOWS and r["code"] == 0


# ---------- сам случай ----------
def main(case: str, home: str, out: str, shots: str, limit: str) -> int:
    import ctypes
    import logging
    from ctypes import wintypes
    from functools import partial

    from PIL import ImageGrab

    from altron import config, cover, desktop
    from altron.brain import Brain
    from altron.events import EventBus
    from altron.server import create_app
    from altron.storage import Store
    from altron.widget import Widget, Win32

    from .slow_webview2 import freeze_first
    from .test_desktop import FakeHotkey, FakeServices, FakeTray

    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    faulthandler.dump_traceback_later(float(limit) - 15)  # зависли — в журнале будет, где стоит каждый поток
    port = desktop.free_port()
    (Path(home) / "config").mkdir(parents=True)
    (Path(home) / "config" / "config.yaml").write_text(
        f"brain: ollama\nserver: {{host: 127.0.0.1, port: {port}}}\n", encoding="utf-8")
    cfg = config.load(home)
    store, bus = Store(cfg.db_path), EventBus()
    report: dict = {"cover": [], "fails": 0, "opened": [], "url": desktop.make_url(port)}
    cover.webbrowser.open = report["opened"].append
    natives, widgets = [], []
    started = time.monotonic()
    blocker = None
    closing = threading.Event()

    class Spy(cover.WinForms):
        """Настоящая надпись, которая ещё и запоминает, что показывала."""

        def __init__(self, window):
            super().__init__(window)
            self.window = window
            natives.append(self)

        def show(self, text, button="", on_click=None):
            super().show(text, button, on_click)
            report["cover"].append(text)

        def hide(self):
            super().hide()
            if report["cover"][-1] is not None:
                report["cover"].append(None)

        def watch(self, done):
            def seen(ok, why):
                report["fails"] += not ok and not closing.is_set()
                done(ok, why)
            super().watch(seen)

        def retry(self):
            if case == "second":  # чужая программа закрылась — профиль свободен
                blocker.kill()
                blocker.wait()
                time.sleep(2)
            super().retry()

    def wait(what, fn, seconds=100):
        end = time.monotonic() + seconds
        while not fn():
            if time.monotonic() > end:
                raise TimeoutError(what)
            time.sleep(0.05)

    def bright(name):
        """Сколько светлых точек (букв) в окне без заголовка; снимок — в папку."""
        form = natives[0]._form
        r = wintypes.RECT()
        ctypes.windll.user32.GetWindowRect(wintypes.HWND(form.Handle.ToInt64()), ctypes.byref(r))
        im = ImageGrab.grab((r.left + 12, r.top + 50, r.right - 12, r.bottom - 12), all_screens=True).convert("RGB")
        im.save(Path(shots) / f"{name}.png")
        return sum(n for n, c in im.getcolors(im.width * im.height) if min(c) > 180)

    def hammer(window):
        """Показывать окно много раз подряд, пока поток окна занят событиями (его непрерывно чуть-чуть двигают)."""
        u, hwnd, stop, moves = ctypes.WinDLL("user32"), window.native.Handle.ToInt64(), threading.Event(), []
        u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
        window.events.moved += lambda x, y: moves.append(x)

        def jitter():
            i = 0
            while not stop.is_set():
                i += 1
                u.SetWindowPos(hwnd, None, 40 + i % 2, 40, 0, 0, 0x1 | 0x4 | 0x10 | 0x4000)  # только место, асинхронно
                time.sleep(0.002)
        threading.Thread(target=jitter, daemon=True).start()
        n = 0
        while n < SHOWS or len(moves) < SHOWS:  # на медленной машине событий меньше — показываем дольше
            FakeTray.made[0].actions["show"]()
            n = report["shown"] = n + 1
            if n % 25 == 0:
                print("показано", n, "сдвигов", len(moves), flush=True)
        stop.set()
        report["moves"] = len(moves)

    def driver():
        try:
            wait("окно не появилось", lambda: natives and report["cover"])
            window = natives[0].window
            if case == "dead":
                wait("нет объяснения", lambda: len(report["cover"]) == 2)
                time.sleep(1)
                report["bright"] = bright("window-dead")
                panel = natives[0]._panel
                button, box = panel.Controls[0], wintypes.RECT()
                ctypes.windll.user32.GetWindowRect(wintypes.HWND(button.Handle.ToInt64()), ctypes.byref(box))
                report["button_on_screen"] = 0 < box.top and box.bottom <= Win32().work_area(0, 0)[3]
                natives[0]._ui(lambda: button.PerformClick())
                wait("кнопка не сработала", lambda: report["opened"], 5)
                report["server"] = bool(desktop.probe_altron(port))
                report["widget"] = bool(widgets[0].window)
                return
            if case == "slow":
                time.sleep(6)
                report["bright"] = bright("window-slow")
                report["widget_early"] = bool(widgets[0].window)
            wait("страница не загрузилась", window.events.loaded.is_set)
            report["loaded_s"] = round(time.monotonic() - started, 1)
            js = window.evaluate_js
            wait("интерфейс не ожил", lambda: js("document.body && document.body.dataset.ready") == "1", 30)
            report["ui"] = True
            wait("виджет не открылся", lambda: widgets[0].window and widgets[0].window.events.loaded.is_set(), 30)
            report["widget"] = True
            if case == "show":
                hammer(window)
                return
            time.sleep(1)
            bright(f"window-{case}-ready")
        except Exception as e:  # noqa: BLE001 — причина нужна в отчёте
            report["error"] = f"{type(e).__name__}: {e}"
        finally:
            closing.set()
            FakeTray.made[0].actions["quit"]()

    if case == "show":
        pass
    elif case == "slow":
        threading.Thread(target=freeze_first, args=(FROZEN_S,), daemon=True).start()
    else:
        blocker = subprocess.Popen([sys.executable, "-X", "utf8", "-c", BLOCKER, str(cfg.data_dir / "webview")],
                                   stdout=subprocess.PIPE, text=True, encoding="utf-8")
        assert "готово" in blocker.stdout.readline()
    try:
        threading.Thread(target=driver, daemon=True).start()
        report["code"] = desktop.run(
            cfg, store, Brain(cfg, store, bus), bus, services=FakeServices(), create_app=create_app, tray_factory=FakeTray,
            hotkey_factory=FakeHotkey, cover_factory=partial(cover.Cover, native=Spy),
            widget_factory=lambda *a: (widgets.append(Widget(*a)), widgets[0])[1])
    finally:
        if blocker is not None:
            blocker.kill()
        Path(out).write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:6]))
