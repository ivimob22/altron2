"""Запуск Джарвиса.

    python -m altron            — своё окно Джарвиса (Windows: WebView2); где окна нет — браузер
    python -m altron app        — своё окно (то же самое, явно)
    python -m altron serve      — окно чата в браузере (http://127.0.0.1:7777), для разработки и других систем
    python -m altron chat       — разговор в терминале
    python -m altron doctor     — проверить, всё ли готово
"""
from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import socket
import sys
import threading
import urllib.parse
import webbrowser

from . import __version__
from . import config as config_mod
from . import providers
from .brain import Brain
from .events import EventBus
from .providers import NAMES
from .scheduler import ReminderLoop, Services
from .storage import Store

ALREADY_RUNNING = False  # второй запуск: Джарвис уже работает, окно можно сразу закрыть
log = logging.getLogger("altron")


def _ensure_streams() -> None:
    """У pythonw.exe и у Jarvis.exe без консоли нет stdout и stderr: print и uvicorn тогда падают.
    Подставляем «пустые» потоки (Jarvis.exe дополнительно пишет их в журнал, см. packaging/altron_app.py)."""
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115 — до конца работы


def _build(home: str | None):
    cfg = config_mod.load(home)
    store = Store(cfg.db_path)
    bus = EventBus()
    brain = Brain(cfg, store, bus)
    return cfg, store, bus, brain


def _log_to_file(cfg) -> None:
    """Ошибки пишутся ещё и в data/altron.log — по нему видно, что сломалось, даже если окно закрыли."""
    root = logging.getLogger()
    if any(getattr(h, "_altron", False) for h in root.handlers):
        return
    handler = logging.handlers.RotatingFileHandler(cfg.data_dir / "altron.log", maxBytes=1_000_000,
                                                   backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler._altron = True  # type: ignore[attr-defined]
    root.addHandler(handler)
    root.setLevel(logging.WARNING)


def _windows_console() -> None:
    """Щелчок мышью по чёрному окну Windows включает «выделение» и замораживает программу. Выключаем это."""
    if os.name != "nt":
        return
    try:
        import ctypes
        kernel = ctypes.windll.kernel32
        handle = kernel.GetStdHandle(-10)  # ввод консоли
        mode = ctypes.c_uint32()
        if kernel.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel.SetConsoleMode(handle, (mode.value & ~0x0040) | 0x0080)  # без QuickEdit
            kernel.SetConsoleTitleW("Джарвис — не закрывайте это окно")
    except Exception:  # noqa: BLE001 — не консоль или нет прав: просто работаем дальше
        pass


def _apply_server_args(cfg, args: argparse.Namespace) -> None:
    if getattr(args, "host", None):
        cfg.data.setdefault("server", {})["host"] = args.host
    if getattr(args, "port", None):
        cfg.data.setdefault("server", {})["port"] = args.port


def _print_brains(brain: Brain) -> None:
    ready, _ = brain.candidates()
    if ready:
        print("Мозги: " + ", ".join(NAMES[b] + (f" ({brain.ollama_model()})" if b == "ollama" else "") for b in ready))
    else:
        print("⚠ Нет ни одного мозга: вставьте ключ Claude, Gemini или Grok в окне Джарвиса (⚙️ «Мозг и ключи») "
              "или подключите там свою модель в Ollama.")


def _network_needs_token(cfg) -> bool:
    if not cfg.is_local_only and not cfg.token:
        print("Джарвис слушает сеть, а не только этот компьютер: задайте server.token в config/config.yaml "
              "(или ALTRON_TOKEN), иначе любой в сети сможет им пользоваться.", file=sys.stderr)
        return True
    return False


# ---------- браузер ----------
def cmd_serve(args: argparse.Namespace, built=None) -> int:
    cfg, store, bus, brain = built or _build(args.home)
    _apply_server_args(cfg, args)
    if _network_needs_token(cfg):
        return 2
    return _serve(cfg, store, bus, brain, no_browser=bool(getattr(args, "no_browser", False)))


def _serve(cfg, store, bus, brain, no_browser: bool) -> int:
    from .desktop import make_server, make_url, probe_altron
    from .server import create_app

    url = f"http://{'127.0.0.1' if cfg.is_local_only else cfg.host}:{cfg.port}/"
    if cfg.token:
        url += "?" + urllib.parse.urlencode({"token": cfg.token})
    with socket.socket() as probe:
        busy = probe.connect_ex(("127.0.0.1", cfg.port)) == 0
    if busy:
        if probe_altron(cfg.port, cfg.token):
            # Второй двойной щелчок: Джарвис уже работает — просто открываем его.
            global ALREADY_RUNNING
            ALREADY_RUNNING = True
            print(f"Джарвис уже запущен — открываю {url}")
            if not no_browser:
                webbrowser.open(make_url(cfg.port, cfg.token))
            return 0
        print(f"Порт {cfg.port} занят другой программой. Запустите Джарвиса на другом: --port 7778 "
              "(или server.port в config/config.yaml).", file=sys.stderr)
        return 2

    _log_to_file(cfg)
    _windows_console()
    services = Services(cfg, store, brain, bus)
    services.start()
    _print_brains(brain)
    print(f"Джарвис {__version__} — {url}")
    print("Не закрывайте это окно: пока оно открыто, Джарвис работает. Свернуть можно кнопкой «—».")
    if not no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    app = create_app(cfg, store, brain, bus)
    # Ctrl+C или «Выключить»: сначала закрыть шину — открытые окна чата сразу отпустят сервер.
    server = make_server(app, cfg.host, cfg.port, on_shutdown=bus.close)
    # «Выключить Джарвиса» из окна чата: без консоли (pythonw, автозапуск) по-другому его не остановить.
    app.state.on_quit = lambda: setattr(server, "should_exit", True)
    try:
        server.run()
    finally:
        services.stop()
    print("Джарвис выключен.")
    return 0


# ---------- своё окно ----------
def cmd_app(args: argparse.Namespace) -> int:
    from . import desktop
    from .server import create_app

    built = _build(args.home)
    cfg, store, bus, brain = built
    _apply_server_args(cfg, args)
    if _network_needs_token(cfg):
        return 2
    ui = str(cfg.get("ui", "auto")).strip().lower()
    smoke = bool(getattr(args, "smoke_test", False))
    wants_window = smoke or ui == "window" or (ui == "auto" and (sys.platform == "win32" or getattr(sys, "frozen", False)))
    if not wants_window:
        return _serve(cfg, store, bus, brain, no_browser=args.no_browser)

    ok, why = desktop.window_support()
    if not ok:
        if why == "webview2":
            desktop.explain_missing_webview2()
        else:
            print("Своё окно недоступно: не установлен пакет pywebview (pip install pywebview). "
                  "Открываю Джарвиса в браузере.", file=sys.stderr)
        return 1 if smoke else _serve(cfg, store, bus, brain, no_browser=args.no_browser)

    _log_to_file(cfg)
    services = Services(cfg, store, brain, bus)
    try:
        return desktop.run(cfg, store, brain, bus, services=services, create_app=create_app, smoke_test=smoke,
                           start_hidden=bool(getattr(args, "hidden", False)))
    except Exception as e:  # noqa: BLE001 — движок окна не запустился (например, нет GTK или Qt в Linux)
        log.exception("своё окно не открылось")
        if smoke:
            print(f"smoke: окно не открылось: {type(e).__name__}: {e}", file=sys.stderr)
            return 1
        print(f"Своё окно не открылось ({type(e).__name__}: {e}). Открываю Джарвиса в браузере.", file=sys.stderr)
        bus = EventBus()  # прежняя шина закрыта вместе со службами окна
        return _serve(cfg, store, bus, Brain(cfg, store, bus), no_browser=args.no_browser)


# ---------- терминал ----------
def cmd_chat(args: argparse.Namespace) -> int:
    cfg, store, bus, brain = _build(args.home)
    loop = ReminderLoop(store, bus)
    bus.on(lambda ev: print(f"\n{ev['message']}\n> ", end="", flush=True) if ev.get("type") == "reminder" else None)
    loop.start()
    chat_id = store.create_chat(title="Терминал")
    print(f"Джарвис {__version__}. Пиши сообщение; пустая строка или Ctrl+D — выход, /new — новый разговор.")
    while True:
        try:
            text = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not text:
            return 0
        if text == "/new":
            chat_id = store.create_chat(title="Терминал")
            print("Новый разговор.")
            continue
        for ev in brain.run(chat_id, text, channel="cli"):
            if ev["type"] == "text":
                print(ev["text"], end="", flush=True)
            elif ev["type"] == "tool":
                print(f"\n[{ev['label']}…]", flush=True)
            elif ev["type"] == "error":
                print(f"\n⚠ {ev['message']}")
        print()


# ---------- проверка ----------
def cmd_doctor(args: argparse.Namespace) -> int:
    from . import hardware, providers

    ok = True

    def line(good: bool, text: str, hint: str = "", soft: bool = False) -> None:
        """soft — не ошибка, а совет: значок ⚠ и «Всё готово» не портит."""
        nonlocal ok
        ok = ok and (good or soft)
        print(("✅ " if good else "⚠️ " if soft else "❌ ") + text + (f"\n   → {hint}" if hint and not good else ""))

    line(sys.version_info >= (3, 10), f"Python {sys.version.split()[0]}", "нужен Python 3.10 или новее")
    for mod in ("anthropic", "fastapi", "uvicorn", "yaml"):
        try:
            __import__(mod)
            line(True, f"пакет {mod}")
        except ImportError:
            line(False, f"пакет {mod}", "выполните ./install.sh (или pip install -r requirements.txt)")
    # Документы и зрение: без этих пакетов Джарвис работает, но не читает и не пишет эти форматы.
    for mod, pip, what in (("pypdf", "pypdf", "чтение PDF"), ("docx", "python-docx", "Word"),
                           ("openpyxl", "openpyxl", "Excel"), ("fpdf", "fpdf2", "запись PDF"),
                           ("PIL", "Pillow", "снимки экрана и картинки")):
        try:
            __import__(mod)
            line(True, f"пакет {pip} ({what})")
        except ImportError:
            line(False, f"пакет {pip} ({what})", f"pip install {pip} (или ./install.sh)", soft=True)
    try:
        cfg = config_mod.load(args.home)
        cfg_file = cfg.home / "config" / "config.yaml"
        line(True, f"настройки: {cfg_file}" + ("" if cfg_file.exists() else " — файла нет, работают значения по умолчанию"))
    except Exception as e:  # noqa: BLE001
        line(False, f"настройки: {e}")
        return 1
    store = Store(cfg.db_path)
    line(True, f"база: {cfg.db_path} (поиск FTS5: {'да' if store.has_fts else 'нет, будет LIKE'})")
    line(True, f"рабочая папка: {cfg.workspace}")

    # своё окно
    from . import desktop
    window_ok, why = desktop.window_support()
    if sys.platform == "win32":
        line(window_ok, "своё окно (pywebview + Microsoft Edge WebView2" +
             (f" {desktop.webview2_version()})" if window_ok else ")"),
             "установите WebView2: " + desktop.WEBVIEW2_PAGE if why == "webview2" else "pip install pywebview",
             soft=True)
    else:
        line(window_ok, "своё окно: pywebview " + ("есть (нужен ещё GTK или Qt; иначе — браузер)" if window_ok
                                                  else "не установлен — Джарвис откроется в браузере"),
             "необязательно: pip install pywebview", soft=True)
    if window_ok:
        from . import autostart, tray  # noqa: PLC0415
        has_tray = tray._load_pystray() is not None
        line(has_tray, "значок в трее: " + ("есть" if has_tray else "недоступен — крестик закрывает Джарвиса"),
             "pip install pystray Pillow", soft=True)
        if autostart.supported():
            st = autostart.status()
            line(True, "автозапуск при входе: " + ("включён" if st["enabled"] else "выключен (⚙️ «Окно и трей»)"))

    brain = Brain(cfg, store)
    ready = [b for b in NAMES if brain.available(b)]
    line(bool(ready), "мозги: " + (", ".join(NAMES[b] for b in ready) or "нет ни одного"),
         "вставьте ключ Claude, Gemini или Grok в окне Джарвиса (⚙️ «Мозг и ключи») "
         "или положите его в config/anthropic.key, gemini.key или xai.key; "
         f"или подключите там свою модель в Ollama ({providers.OLLAMA_RECOMMENDED})")

    mini = brain.minibrain.status()
    if mini["ready"]:
        test = (mini["metrics"] or {}).get("test") or {}
        line(True, f"JARVIS MiniBrain: режим {mini['mode']}, модель {mini['version']}, намерений {mini['labels']}"
             + (f", на тесте верно {test['correct']} из {test['n']}" if test.get("n") else ""))
    else:
        line(False, f"JARVIS MiniBrain: {mini['error']}", "Джарвис работает и без неё; поставить пакеты: ./install.sh", soft=True)

    for g in hardware.gpus():
        line(True, f"видеокарта {g.name}: свободно {hardware.gb(g.free)} из {hardware.gb(g.total)} ГБ видеопамяти")
    mem = hardware.memory()
    if mem:
        line(True, f"оперативная память: свободно {hardware.gb(mem.available)} из {hardware.gb(mem.total)} ГБ")

    if brain.available("ollama"):
        s = brain.ollama_settings()
        okey = cfg.provider_key("ollama")
        try:
            version = providers.ollama_version(url=s.url, key=okey)
            listing = providers.ollama_list(url=s.url, key=okey)
        except providers.ProviderError as e:
            line(False, f"Ollama ({s.url})", e.message)
        else:
            new_enough = providers.version_tuple(version) >= providers.OLLAMA_RECOMMENDED_NEEDS
            line(new_enough, f"Ollama {version} ({s.url})",
                 "для моделей qwen3.5 нужна Ollama 0.30 или новее — обновите с ollama.com/download", soft=True)
            names = [m["name"] for m in listing]
            for model, role in ((s.model, "основная"), (s.smart_model, "для SMART")):
                if not model:
                    continue
                found = providers.has_model(names, model)
                line(found, f"модель {role}: {model}", f"скачайте её: ollama pull {model} (или кнопкой в ⚙️)")
                if found and providers.is_local_url(s.url):
                    fit = brain.ollama_fit(s, model)
                    line(fit.verdict in ("gpu", "unknown"), f"   {model}: {fit.message}",
                         "это не ошибка, но ответы будут медленнее", soft=fit.ok)
            print(f"   режим {s.mode.upper()}, num_ctx {s.num_ctx}, num_predict {s.num_predict}, "
                  f"temperature {s.temperature}, keep_alive {s.keep_alive}")
    if cfg.get("allow_open_apps", True):
        from .apps import installed_apps
        line(True, f"программы на компьютере: найдено {len(installed_apps())}")
    with socket.socket() as s_:
        busy = s_.connect_ex(("127.0.0.1", cfg.port)) == 0
    line(True, f"порт {cfg.port}: {'занят (возможно, Джарвис уже запущен)' if busy else 'свободен'}")
    if cfg.get("telegram.enabled"):
        line(bool(cfg.telegram_token), "токен Telegram", "положите токен бота в config/telegram.key")
        line(bool(cfg.get("telegram.allowed_user_ids")), "список Telegram ID",
             "добавьте свой ID в telegram.allowed_user_ids (бот подскажет его в ответ на /start)")
    print("Всё готово." if ok else "Есть что поправить (см. выше).")
    return 0 if ok else 1


def cmd_autostart(args: argparse.Namespace) -> int:
    from . import autostart  # noqa: PLC0415

    cfg = config_mod.load(args.home)
    if not autostart.supported():
        print("Автозапуск этой командой настраивается в Windows. На macOS и Linux: ./install.sh --autostart")
        return 1
    if args.action == "on":
        st = autostart.enable(cfg.home)
    elif args.action == "off":
        st = autostart.disable()
    else:
        st = autostart.status()
    if st["enabled"]:
        print("Автозапуск включён: Джарвис запускается при входе в Windows свёрнутым в трей.")
        if st["legacy"]:
            print("(старым способом — файлом Jarvis.cmd в «Автозагрузке»; «altron autostart on» заменит его)")
    else:
        print("Автозапуск выключен.")
    return 0


def cmd_bench(args: argparse.Namespace) -> int:
    """Замер скорости своей модели: загрузка, первый токен, ток/с, видеопамять, память, инструменты."""
    from . import bench  # noqa: PLC0415

    cfg, store, _bus, brain = _build(args.home)
    s = brain.ollama_settings()
    print("Замеряю скорость своей модели — модели не скачиваются. Это займёт до пары минут…", flush=True)
    try:
        result = bench.run(cfg, store, s, key=brain._ollama_key(), models=args.model or None, smart=args.smart,
                           runs=args.runs, save_dir=cfg.data_dir / "bench")
    except providers.ProviderError as e:
        print(f"⚠ {e.message}")
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(bench.report(result))
        print(f"\nПодробности сохранены: {result['saved_to']}")
    return 0 if any("error" not in m for m in result["models"]) else 1


COMMANDS = {"app": cmd_app, "serve": cmd_serve, "chat": cmd_chat, "doctor": cmd_doctor, "autostart": cmd_autostart,
            "bench": cmd_bench}


def main(argv: list[str] | None = None) -> int:
    _ensure_streams()
    argv = list(sys.argv[1:] if argv is None else argv)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--home", help="папка Джарвиса (по умолчанию — папка проекта или ALTRON_HOME)")
    net = argparse.ArgumentParser(add_help=False)
    net.add_argument("--host")
    net.add_argument("--port", type=int)
    net.add_argument("--no-browser", action="store_true", help="не открывать браузер")
    p = argparse.ArgumentParser(prog="altron", description="Джарвис — личный ИИ-помощник")
    p.add_argument("--version", action="version", version=f"altron {__version__}")
    sub = p.add_subparsers(dest="cmd")
    a = sub.add_parser("app", parents=[common, net], help="своё окно Джарвиса (по умолчанию)")
    a.add_argument("--smoke-test", action="store_true", help=argparse.SUPPRESS)  # проверка сборки в CI
    a.add_argument("--hidden", action="store_true", help="запуститься свёрнутым в трей (для автозапуска)")
    au = sub.add_parser("autostart", parents=[common], help="запуск при входе в Windows: on, off или status")
    au.add_argument("action", choices=["on", "off", "status"], nargs="?", default="status")
    sub.add_parser("serve", parents=[common, net], help="окно чата в браузере")
    sub.add_parser("chat", parents=[common], help="разговор в терминале")
    sub.add_parser("doctor", parents=[common], help="проверить установку")
    b = sub.add_parser("bench", parents=[common], help="замерить скорость своей модели на этом компьютере")
    b.add_argument("--model", action="append", help="какую модель замерить (можно несколько раз); по умолчанию — основную")
    b.add_argument("--smart", action="store_true", help="ещё и в режиме SMART (с моделью для SMART, если она задана)")
    b.add_argument("--runs", type=int, default=3, help="сколько ответов на модель (по умолчанию 3)")
    b.add_argument("--json", action="store_true", help="вывести результат в JSON")
    if not any(a_ in COMMANDS for a_ in argv) and not any(a_ in ("-h", "--help", "--version") for a_ in argv):
        argv.insert(0, "app")
    args = p.parse_args(argv)
    if args.cmd is None:
        p.print_help()
        return 0
    return COMMANDS[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
