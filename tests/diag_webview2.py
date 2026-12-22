"""ВРЕМЕННО: где на самом деле уходит время при запуске двух окон WebView2 и когда появляется E_ABORT."""
import time

T0 = time.monotonic()

import subprocess  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
from pathlib import Path  # noqa: E402


def mark(name, *a):
    print(f"{time.monotonic() - T0:7.2f}  {name} {' '.join(str(x) for x in a)}", flush=True)


def load(stop):
    import psutil
    last = {}
    while not stop.wait(2.0):
        rows = []
        for p in psutil.process_iter(["pid", "name", "cpu_times"]):
            t = p.info["cpu_times"]
            if not t or p.info["pid"] == 0:
                continue
            total = t.user + t.system
            d = total - last.get(p.info["pid"], total)
            last[p.info["pid"]] = total
            if d > 0.15:
                rows.append((round(d / 2, 2), p.info["name"]))
        edge = sum(1 for p in psutil.process_iter(["name"]) if "webview2" in (p.info["name"] or "").lower())
        io = psutil.disk_io_counters()
        mark("load", f"cpu={psutil.cpu_percent()}% edge={edge} read={io.read_bytes >> 20}MB",
             sorted(rows, reverse=True)[:5])


def main(mode, quit_early):
    from altron import config, desktop
    from altron.brain import Brain
    from altron.events import EventBus
    from altron.server import create_app
    from altron.storage import Store
    from altron.widget import Widget

    from .test_desktop import FakeHotkey, FakeServices, FakeTray
    from .test_live_widget import BACKDROP

    mark("import altron", mode, "early" if quit_early else "", desktop.webview2_version())
    import webview  # noqa: F401
    from webview.platforms import edgechromium as ec
    mark("import webview")

    for name in ("__init__", "on_webview_ready", "on_navigation_start", "on_navigation_completed"):
        def wrap(old=getattr(ec.EdgeChrome, name), name=name):
            def new(self, *a):
                title = (a[1] if name == "__init__" else self.pywebview_window).title[:16]
                extra = ""
                if name == "on_webview_ready":
                    extra = "OK" if a[1].IsSuccess else "FAIL " + str(a[1].InitializationException).split("\n")[0]
                mark(name, repr(title), extra)
                out = old(self, *a)
                if name == "__init__":
                    self.webview.HandleDestroyed += lambda s, e: mark("webview.HandleDestroyed", repr(title))
                    self.form.HandleDestroyed += lambda s, e: mark("form.HandleDestroyed", repr(title))
                    mark("__init__ end", repr(title))
                return out
            return new
        setattr(ec.EdgeChrome, name, wrap())

    home = Path(tempfile.mkdtemp()) / "home"
    (home / "config").mkdir(parents=True)
    (home / "config" / "config.yaml").write_text(
        f"brain: ollama\nserver: {{host: 127.0.0.1, port: {desktop.free_port()}}}\n", encoding="utf-8")
    cfg = config.load(str(home))
    store, bus = Store(cfg.db_path), EventBus()
    brain = Brain(cfg, store, bus)
    made = []

    class W(Widget):
        def open(self):
            if mode == "seq":
                mark("main loaded?", self._webview.windows[0].events.loaded.wait(100))
            mark("widget.open")
            ok = super().open()
            mark("widget.open ->", ok)
            return ok

    def driver():
        while not made or not made[0].window:
            time.sleep(0.02)
        if not quit_early:
            t = time.monotonic()
            w, m = made[0].window, made[0]._webview.windows[0]
            mark("widget loaded:", w.events.loaded.wait(100))
            mark("main loaded:", m.events.loaded.wait(100))
            mark("RESULT", mode, "sec after widget window:", round(time.monotonic() - t, 1))
            time.sleep(1)
        mark("QUIT")
        FakeTray.made[0].actions["quit"]()

    stop = threading.Event()
    if not quit_early:
        threading.Thread(target=load, args=(stop,), daemon=True).start()
    back = subprocess.Popen([sys.executable, "-c", BACKDROP])
    time.sleep(2)
    threading.Thread(target=driver, daemon=True).start()
    mark("desktop.run")
    try:
        desktop.run(cfg, store, brain, bus, services=FakeServices(), create_app=create_app, start_hidden=mode != "visible",
                    tray_factory=FakeTray, hotkey_factory=FakeHotkey,
                    widget_factory=lambda *a: (made.append(W(*a)), made[0])[1])
        mark("desktop.run end")
    finally:
        stop.set()
        back.kill()


if __name__ == "__main__":
    main(sys.argv[1], len(sys.argv) > 2)
