"""Живая проверка виджета в настоящем окне Windows: прозрачность, «поверх всех», мышь, состояние, выключение.

    $env:ALTRON_LIVE_WIDGET = 1; python -m pytest tests/test_live_widget.py -s

Только Windows с WebView2 и только с переменной: на полминуты занимает экран и двигает мышь. Ключи, сеть и модель
не нужны (отвечает tests/web/fake_ollama.py). Снимки виджета — в папке ALTRON_LIVE_SHOTS, если она задана.
Без Windows то же самое на подменённом окне проверяет tests/test_widget.py.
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

ROOT = Path(__file__).resolve().parents[1]
BACKDROP = ("import tkinter as t; r = t.Tk(); r.configure(bg='#ffffff'); r.attributes('-fullscreen', True); "
            "r.after(300, r.focus_force); r.mainloop()")
LIMIT_S = 170  # обычно проверка идёт около минуты


def run_child(args: list[str], log: Path, limit: float) -> int | None:
    """Код выхода программы или None, если она не уложилась в limit (тогда остановлена со всеми, кого запустила).

    Не subprocess.run(capture_output=…, timeout=…): на Windows после остановки он без срока ждёт, пока закроют
    вывод, а его держат открытым белое окно и WebView2 — проверка висела бы до конца задания и молчала."""
    with log.open("wb") as out:
        p = subprocess.Popen(args, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT)
        try:
            return p.wait(limit)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30)
            p.wait(30)
            return None


@pytest.mark.skipif(sys.platform != "win32", reason="taskkill есть только в Windows")
def test_hung_check_is_stopped_and_shows_its_log(tmp_path):
    """Зависшая проверка останавливается вовремя, даже если её вывод держит открытым запущенная ею программа."""
    held = "import subprocess, sys, time; print('начало', flush=True); " \
           "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); time.sleep(60)"
    t = time.monotonic()
    assert run_child([sys.executable, "-X", "utf8", "-c", held], tmp_path / "log.txt", 3) is None
    assert time.monotonic() - t < 30
    assert "начало" in (tmp_path / "log.txt").read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform != "win32" or os.environ.get("ALTRON_LIVE_WIDGET") != "1",
                    reason="нужны Windows и ALTRON_LIVE_WIDGET=1")
def test_real_widget_on_windows(tmp_path):
    shots = Path(os.environ.get("ALTRON_LIVE_SHOTS") or tmp_path / "shots")
    shots.mkdir(parents=True, exist_ok=True)
    report = tmp_path / "report.json"
    log = tmp_path / "log.txt"
    code = run_child([sys.executable, "-X", "utf8", "-m", "tests.test_live_widget", str(tmp_path / "home"), str(report), str(shots)],
                     log, LIMIT_S)
    print(log.read_text(encoding="utf-8", errors="replace")[-20000:])
    assert code is not None, f"проверка не закончилась за {LIMIT_S} с: где она стоит — в журнале выше"
    r = json.loads(report.read_text(encoding="utf-8"))
    print(json.dumps(r, ensure_ascii=False, indent=1))
    assert "error" not in r, r["error"]
    assert r["corner"] == [255, 255, 255], "угол окна должен быть вырезан: там видно то, что под виджетом"
    assert min(r["edge"]) > 150, "край вокруг ядра должен просвечивать, а не быть чёрным"
    assert r["center"][0] < 120, "в середине — тёмное ядро"
    assert r["on_top"], "другая программа не должна закрывать виджет"
    assert r["page"] == {"hidden": False, "api": True, "ready": "1"}
    assert r["taskbar"] is False
    assert r["moved"] == [-300, -200] and r["drag_actions"] == []
    assert r["moved_late"] == [120, 80], "нажатие дошло с опозданием — ядро всё равно под курсором"
    assert r["moved_after"] == [-90, 60], "нажатие дошло, когда мышь уже отпустили"
    assert "widget_talk" in r["click_actions"], "щелчок должен включать разговор"
    assert r["front"] == r["front_drag"] == ["другая программа"], "виджет не должен отнимать фокус у программы"
    assert "thinking" in r["states"], "окно спрятано в трей, а виджет показывает, что Джарвис думает"
    assert code == 0 and r["quit_s"] < 15


# ---------- сама проверка: отдельный процесс, потому что окну нужен главный поток ----------
def main(home: str, out: str, shots: str) -> int:
    import ctypes
    import logging
    from ctypes import wintypes
    from http.server import ThreadingHTTPServer

    from PIL import ImageGrab

    from altron import config, desktop
    from altron.brain import Brain
    from altron.events import EventBus
    from altron.server import create_app
    from altron.storage import Store
    from altron.widget import Widget

    from .test_desktop import FakeHotkey, FakeServices, FakeTray
    from .web import fake_ollama

    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    faulthandler.dump_traceback_later(LIMIT_S - 20)  # зависли — в журнале будет, где стоит каждый поток
    u = ctypes.WinDLL("user32")
    u.WindowFromPoint.argtypes, u.WindowFromPoint.restype = [wintypes.POINT], wintypes.HWND
    u.GetAncestor.argtypes, u.GetAncestor.restype = [wintypes.HWND, wintypes.UINT], wintypes.HWND
    u.GetForegroundWindow.restype = wintypes.HWND
    u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]

    ollama = ThreadingHTTPServer(("127.0.0.1", 0), fake_ollama.Handler)
    threading.Thread(target=ollama.serve_forever, daemon=True).start()
    (Path(home) / "config").mkdir(parents=True)
    (Path(home) / "config" / "config.yaml").write_text(
        f"brain: ollama\nollama_url: http://127.0.0.1:{ollama.server_port}\nollama_model: 'fake:1b'\n"
        f"server: {{host: 127.0.0.1, port: {desktop.free_port()}}}\n", encoding="utf-8")
    cfg = config.load(home)
    store, bus = Store(cfg.db_path), EventBus()
    brain = Brain(cfg, store, bus)
    made: list[Widget] = []
    report: dict = {}
    events: list[dict] = []
    q = bus.subscribe(watcher=True)
    threading.Thread(target=lambda: [events.append(ev) for ev in iter(q.get, None)], daemon=True).start()

    def wait(what: str, fn, seconds: float = 40):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            got = fn()
            if got:
                return got
            time.sleep(0.05)
        raise TimeoutError(what)

    def grab(name: str):
        x, y, side = made[0]._win.rect(made[0].hwnd)
        im = ImageGrab.grab((x, y, x + side, y + side), all_screens=True).convert("RGB")
        im.save(Path(shots) / f"{name}.png")
        return im

    def actions() -> list[str]:
        return [e["action"] for e in events if e.get("type") == "ui"]

    def mouse(dx: int, dy: int) -> None:
        x, y, side = made[0]._win.rect(made[0].hwnd)
        cx, cy = x + side // 2, y + side // 2 - side // 10
        u.SetCursorPos(cx, cy)
        time.sleep(0.4)
        u.mouse_event(0x2, 0, 0, 0, 0)
        for i in range(1, 11):
            time.sleep(0.04)
            u.SetCursorPos(cx + dx * i // 10, cy + dy * i // 10)
        time.sleep(0.1)
        u.mouse_event(0x4, 0, 0, 0, 0)
        time.sleep(0.6)

    def front() -> str:
        """Чьё окно сейчас впереди."""
        h = u.GetForegroundWindow() or 0
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if h == made[0].hwnd:
            return "виджет"
        return {os.getpid(): "Джарвис", back.pid: "другая программа"}.get(pid.value, f"неизвестно {h}")

    def watch_front(do) -> list[str]:
        """Кто был впереди, пока выполнялось do(): по порядку, без повторов подряд."""
        seen, done = [front()], threading.Event()

        def look() -> None:
            while not done.is_set():
                now = front()
                if now != seen[-1]:
                    seen.append(now)
                time.sleep(0.005)
        t = threading.Thread(target=look)
        t.start()
        do()
        done.set()
        t.join()
        return seen

    def check() -> None:
        w = wait("виджет не открылся", lambda: made and made[0].hwnd and made[0])
        js = w.window.evaluate_js
        wait("страница виджета не загрузилась", lambda: js("document.body && document.body.dataset.ready") == "1")
        wait("главная страница не загрузилась", lambda: bus.listeners)
        u.SetCursorPos(5, 5)
        time.sleep(2)
        im = grab("idle")
        side = im.width
        report["side"] = side
        report["corner"] = list(im.getpixel((3, 3)))
        r = side * 0.455                              # между кольцом и краем круга
        edge = [im.getpixel((int(side / 2 + r * a), int(side / 2 + r * b))) for a, b in
                ((.707, .707), (-.707, .707), (.707, -.707), (-.707, -.707), (0, 1), (1, 0), (-1, 0))]
        report["edge_points"] = [list(p) for p in edge]
        report["edge"] = [sorted(p[i] for p in edge)[len(edge) // 2] for i in range(3)]
        box = im.crop((side // 2 - 20, side // 2 - 20, side // 2 + 20, side // 2 + 20)).resize((1, 1))
        report["center"] = list(box.getpixel((0, 0)))
        report["page"] = js("({hidden: document.hidden, ready: document.body.dataset.ready, "
                            "api: !!(window.pywebview && window.pywebview.api && window.pywebview.api.drag)})")
        report["taskbar"] = not u.GetWindowLongW(w.hwnd, -20) & 0x80

        def top() -> bool:
            x, y, s = w._win.rect(w.hwnd)
            return u.GetAncestor(u.WindowFromPoint(wintypes.POINT(x + s // 2, y + s // 2)), 2) == w.hwnd
        report["on_top"] = top()

        # перетащить
        x0, y0, _ = w._win.rect(w.hwnd)
        before = len(actions())
        report["front_drag"] = watch_front(lambda: mouse(-300, -200))
        x1, y1, _ = w._win.rect(w.hwnd)
        report["moved"] = [x1 - x0, y1 - y0]
        for name, delay, dx, dy in (("moved_late", 0.25, 120, 80), ("moved_after", 1.0, -90, 60)):
            x0, y0, _ = w._win.rect(w.hwnd)
            w.drag = lambda *a, d=delay: (time.sleep(d), Widget.drag(w, *a))[1]   # медленный компьютер
            mouse(dx, dy)
            time.sleep(delay)
            x1, y1, _ = w._win.rect(w.hwnd)
            report[name] = [x1 - x0, y1 - y0]
        del w.drag
        report["drag_actions"] = actions()[before:]
        report["saved"] = store.get_setting("widget_pos", "")
        # думает: главное окно при этом спрятано
        u.SetCursorPos(5, 5)
        brain_window = desktop_window[0]
        brain_window.evaluate_js("window.Jarvis.send('расскажи долго'); 1")
        wait("виджет не показал ответ", lambda: js("document.documentElement.dataset.state") in ("thinking", "executing", "speaking"), 15)
        time.sleep(0.7)
        grab("thinking")
        wait("ответ не закончился", lambda: js("document.documentElement.dataset.state") == "idle", 40)
        report["states"] = [e["state"] for e in events if e.get("type") == "core" and e.get("state")]
        report["frames"] = js("(window.PlasmaCore.stats && JSON.stringify(window.PlasmaCore.stats())) || ''")
        # щелчок сам по себе: кто впереди до, во время и после (разговор на этот раз не начинается)
        talk, w._actions["talk"] = w._actions["talk"], lambda: None
        report["front"] = watch_front(lambda: mouse(0, 0))
        w._actions["talk"] = talk
        # щелчок по-настоящему: здесь микрофон не разрешён, и Джарвис откроет главное окно, чтобы спросить
        before = len(actions())
        report["front_talk"] = watch_front(lambda: mouse(0, 0))
        report["click_actions"] = actions()[before:]
        time.sleep(1.5)
        grab("click")
        report["after_click"] = [{k: v for k, v in e.items() if k != "type"} for e in events if e.get("type") == "core"][-6:]

    desktop_window: list = []
    quit_at: list[float] = []

    def driver() -> None:
        try:
            wait("нет главного окна", lambda: made)
            desktop_window.append(made[0]._webview.windows[0])
            # Первый WebView2 на холодном сервере запускается 6–12 секунд, а бывает и дольше 20 — столько ждёт
            # evaluate_js, прежде чем бросить «Main window failed to start». Поэтому сначала ждём само окно.
            t = time.monotonic()
            wait("WebView2 не нарисовал главное окно за 90 секунд", desktop_window[0].events.loaded.is_set, 90)
            report["start_s"] = round(time.monotonic() - t, 1)
            check()
        except Exception as e:  # noqa: BLE001 — причина нужна в отчёте
            report["error"] = f"{type(e).__name__}: {e}"
        quit_at.append(time.monotonic())
        FakeTray.made[0].actions["quit"]()

    def widget(*a) -> Widget:
        made.append(Widget(*a))
        return made[0]

    back = subprocess.Popen([sys.executable, "-c", BACKDROP])  # белое окно «другой программы» под виджетом
    time.sleep(2)
    try:
        threading.Thread(target=driver, daemon=True).start()
        code = desktop.run(cfg, store, brain, bus, services=FakeServices(), create_app=create_app, start_hidden=True,
                           tray_factory=FakeTray, hotkey_factory=FakeHotkey, widget_factory=widget)
        report["quit_s"] = round(time.monotonic() - quit_at[0], 1) if quit_at else -1
    finally:
        back.kill()
        Path(out).write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:4]))
