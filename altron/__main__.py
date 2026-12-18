"""Запуск Альтрона.

    python -m altron            — окно чата с голосом (http://127.0.0.1:7777)
    python -m altron chat       — разговор в терминале
    python -m altron doctor     — проверить, всё ли готово
"""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import socket
import sys
import threading

from . import __version__
from . import config as config_mod
from .brain import Brain
from .events import EventBus
from .providers import NAMES
from .scheduler import ReminderLoop
from .storage import Store
from .window import open_window


ALREADY_RUNNING = False  # второй запуск: Альтрон уже работает, окно можно сразу закрыть


def _build(home: str | None):
    cfg = config_mod.load(home)
    store = Store(cfg.db_path)
    bus = EventBus()
    brain = Brain(cfg, store, bus)
    return cfg, store, bus, brain


def _log_to_file(cfg) -> None:
    """Ошибки пишутся ещё и в data/altron.log — по нему видно, что сломалось, даже если окно закрыли."""
    handler = logging.handlers.RotatingFileHandler(cfg.data_dir / "altron.log", maxBytes=1_000_000,
                                                   backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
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
        kernel.SetConsoleTitleW("Альтрон — не закрывайте это окно")
    except Exception:  # noqa: BLE001 — не консоль или нет прав: просто работаем дальше
        pass


def _show(cfg, url: str) -> None:
    """Открыть окно Альтрона: своё окно (Chrome или Edge без вкладок) или вкладку браузера."""
    how = open_window(url, cfg.data_dir / "window", str(cfg.get("window", "app")))
    if how == "browser" and cfg.get("window", "app") == "app":
        print("Chrome и Edge не найдены — открываю Альтрона во вкладке браузера.")


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .server import create_app

    cfg, store, bus, brain = _build(args.home)
    if args.host:
        cfg.data.setdefault("server", {})["host"] = args.host
    if args.port:
        cfg.data.setdefault("server", {})["port"] = args.port
    if not cfg.is_local_only and not cfg.token:
        print("Альтрон слушает сеть, а не только этот компьютер: задайте server.token в config/config.yaml "
              "(или ALTRON_TOKEN), иначе любой в сети сможет им пользоваться.", file=sys.stderr)
        return 2

    ReminderLoop(store, bus).start()
    if cfg.get("telegram.enabled"):
        if cfg.telegram_token:
            from .telegram_bot import TelegramBot
            TelegramBot(cfg, store, brain, bus).start()
            print("Telegram: бот запущен.")
        else:
            print("Telegram включён, но нет токена: положите его в config/telegram.key.", file=sys.stderr)
    ready, _ = brain.candidates()
    if ready:
        print("Мозги: " + ", ".join(NAMES[b] + (f" ({brain.ollama_model()})" if b == "ollama" else "") for b in ready))
    else:
        print("⚠ Нет ни одного мозга: вставьте ключ Claude, Gemini или Grok в окне Альтрона (⚙️ «Мозг и ключи») "
              "или подключите там свою модель в Ollama.")

    url = f"http://{'127.0.0.1' if cfg.is_local_only else cfg.host}:{cfg.port}/"
    if cfg.token:
        url += f"?token={cfg.token}"
    with socket.socket() as probe:
        busy = probe.connect_ex(("127.0.0.1", cfg.port)) == 0
    if busy:
        # Второй двойной щелчок по Altron.exe: Альтрон уже работает — просто открываем его окно.
        global ALREADY_RUNNING
        ALREADY_RUNNING = True
        print(f"Альтрон уже запущен — открываю {url}")
        if not args.no_browser:
            _show(cfg, url)
        return 0

    _log_to_file(cfg)
    _windows_console()
    print(f"Альтрон {__version__} — {url}")
    print("Не закрывайте это окно: пока оно открыто, Альтрон работает. Свернуть можно кнопкой «—».")
    if not args.no_browser:
        threading.Timer(1.2, lambda: _show(cfg, url)).start()
    uvicorn.run(create_app(cfg, store, brain, bus), host=cfg.host, port=cfg.port, log_level="warning")
    print("Альтрон выключен.")
    return 0


def cmd_chat(args: argparse.Namespace) -> int:
    cfg, store, bus, brain = _build(args.home)
    loop = ReminderLoop(store, bus)
    bus.on(lambda ev: print(f"\n{ev['message']}\n> ", end="", flush=True) if ev.get("type") == "reminder" else None)
    loop.start()
    chat_id = store.create_chat(title="Терминал")
    print(f"Альтрон {__version__}. Пиши сообщение; пустая строка или Ctrl+D — выход, /new — новый разговор.")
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


def cmd_doctor(args: argparse.Namespace) -> int:
    ok = True

    def line(good: bool, text: str, hint: str = "") -> None:
        nonlocal ok
        ok = ok and good
        print(("✅ " if good else "❌ ") + text + (f"\n   → {hint}" if hint and not good else ""))

    line(sys.version_info >= (3, 10), f"Python {sys.version.split()[0]}", "нужен Python 3.10 или новее")
    for mod in ("anthropic", "fastapi", "uvicorn", "yaml"):
        try:
            __import__(mod)
            line(True, f"пакет {mod}")
        except ImportError:
            line(False, f"пакет {mod}", "выполните ./install.sh (или pip install -r requirements.txt)")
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
    brain = Brain(cfg, store)
    ready = [b for b in NAMES if brain.available(b)]
    line(bool(ready), "мозги: " + (", ".join(NAMES[b] for b in ready) or "нет ни одного"),
         "вставьте ключ Claude, Gemini или Grok в окне Альтрона (⚙️ «Мозг и ключи») "
         "или положите его в config/anthropic.key, gemini.key или xai.key; "
         "или подключите там свою модель в Ollama")
    if brain.available("ollama"):
        from .providers import ProviderError, ollama_models
        model = brain.ollama_model()
        try:
            models = ollama_models(url=brain.ollama_url(), key=cfg.provider_key("ollama"))
        except ProviderError as e:
            line(False, f"Ollama ({brain.ollama_url()})", e.message)
        else:
            found = model in models or f"{model}:latest" in models
            line(found, f"Ollama ({brain.ollama_url()}): модель {model}",
                 f"модели {model} нет в Ollama — скачайте её: ollama pull {model}")
    if cfg.get("allow_open_apps", True):
        from .apps import installed_apps
        line(True, f"программы на компьютере: найдено {len(installed_apps())}")
    with socket.socket() as s:
        busy = s.connect_ex(("127.0.0.1", cfg.port)) == 0
    line(True, f"порт {cfg.port}: {'занят (возможно, Альтрон уже запущен)' if busy else 'свободен'}")
    if cfg.get("telegram.enabled"):
        line(bool(cfg.telegram_token), "токен Telegram", "положите токен бота в config/telegram.key")
        line(bool(cfg.get("telegram.allowed_user_ids")), "список Telegram ID",
             "добавьте свой ID в telegram.allowed_user_ids (бот подскажет его в ответ на /start)")
    print("Всё готово." if ok else "Есть что поправить (см. выше).")
    return 0 if ok else 1


COMMANDS = {"serve": cmd_serve, "chat": cmd_chat, "doctor": cmd_doctor}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--home", help="папка Альтрона (по умолчанию — папка проекта или ALTRON_HOME)")
    p = argparse.ArgumentParser(prog="altron", description="Альтрон — личный ИИ-помощник")
    p.add_argument("--version", action="version", version=f"altron {__version__}")
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("serve", parents=[common], help="окно чата с голосом (по умолчанию)")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    s.add_argument("--no-browser", action="store_true", help="не открывать окно Альтрона")
    sub.add_parser("chat", parents=[common], help="разговор в терминале")
    sub.add_parser("doctor", parents=[common], help="проверить установку")
    if not any(a in COMMANDS for a in argv) and not any(a in ("-h", "--help", "--version") for a in argv):
        argv.insert(0, "serve")
    args = p.parse_args(argv)
    if args.cmd is None:
        p.print_help()
        return 0
    return COMMANDS[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
