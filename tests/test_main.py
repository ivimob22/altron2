"""Запуск из командной строки: команда по умолчанию, откат в браузер, работа без консоли."""
from __future__ import annotations

import sys

from altron import __main__ as main_mod
from altron import desktop


def test_default_command_opens_window(monkeypatch):
    seen = []
    monkeypatch.setitem(main_mod.COMMANDS, "app", lambda args: seen.append(args) or 0)
    assert main_mod.main([]) == 0
    assert main_mod.main(["--port", "7790", "--no-browser"]) == 0
    assert seen[0].cmd == "app" and seen[1].port == 7790 and seen[1].no_browser is True


def test_old_commands_still_work(monkeypatch):
    seen = []
    for name in ("serve", "chat", "doctor"):
        monkeypatch.setitem(main_mod.COMMANDS, name, lambda args: seen.append(args.cmd) or 0)
    for name in ("serve", "chat", "doctor"):
        assert main_mod.main([name]) == 0
    assert seen == ["serve", "chat", "doctor"]


def _home(cfg, ui: str):
    path = cfg.home / "config" / "config.yaml"
    path.write_text(path.read_text(encoding="utf-8") + f"ui: {ui}\n", encoding="utf-8")
    return str(cfg.home)


def test_browser_mode_on_request(cfg, monkeypatch):
    served = []
    monkeypatch.setattr(main_mod, "_serve", lambda *a, **k: served.append(k) or 0)
    monkeypatch.setattr(desktop, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("окно не просили")))
    assert main_mod.main(["app", "--home", _home(cfg, "browser"), "--no-browser"]) == 0
    assert served == [{"no_browser": True}]


def test_falls_back_to_browser_without_pywebview(cfg, monkeypatch):
    served = []
    monkeypatch.setattr(main_mod, "_serve", lambda *a, **k: served.append(a) or 0)
    monkeypatch.setattr(desktop, "window_support", lambda: (False, "pywebview"))
    home = _home(cfg, "window")
    assert main_mod.main(["app", "--home", home]) == 0 and len(served) == 1
    assert main_mod.main(["app", "--home", home, "--smoke-test"]) == 1  # проверка сборки должна упасть
    assert len(served) == 1


def test_missing_webview2_is_explained(cfg, monkeypatch):
    explained = []
    monkeypatch.setattr(main_mod, "_serve", lambda *a, **k: 0)
    monkeypatch.setattr(desktop, "window_support", lambda: (False, "webview2"))
    monkeypatch.setattr(desktop, "explain_missing_webview2", lambda: explained.append(True))
    assert main_mod.main(["app", "--home", _home(cfg, "window")]) == 0
    assert explained == [True]


def test_window_crash_falls_back_with_fresh_services(cfg, monkeypatch):
    served = []
    monkeypatch.setattr(main_mod, "_log_to_file", lambda cfg: None)
    monkeypatch.setattr(desktop, "window_support", lambda: (True, ""))

    def broken_window(cfg, store, brain, bus, **kw):
        kw["services"].start = lambda: None
        bus.close()  # как после остановки служб окна
        raise RuntimeError("нет движка окна")

    monkeypatch.setattr(desktop, "run", broken_window)
    monkeypatch.setattr(main_mod, "_serve", lambda cfg, store, bus, brain, no_browser: served.append(bus) or 0)
    assert main_mod.main(["app", "--home", _home(cfg, "window")]) == 0
    assert served and served[0].closed is False and served[0] is not None


def test_works_without_console(monkeypatch):
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    main_mod._ensure_streams()
    print("Альтрон работает без консоли")  # не падает
    sys.stderr.write("и журнал тоже\n")
    assert sys.stdout is not None and sys.stderr is not None
