"""Точка входа для Altron.exe (PyInstaller, без консоли). Двойной щелчок — своё окно Альтрона.

У Altron.exe нет чёрного окна консоли: всё, что Альтрон печатает, пишется в data/altron-console.log,
ошибки — ещё и в data/altron.log и data/altron-crash.log рядом с exe, а если Альтрон упал —
он показывает окошко с ошибкой и путём к журналу.

Команды для терминала работают по-прежнему: «Altron.exe doctor», «Altron.exe chat»,
«Altron.exe serve» печатают в окно командной строки, из которого их запустили, а если такого
окна нет — открывают своё.
"""
import datetime as dt
import faulthandler
import os
import sys
import traceback
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)
_ROOT = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent.parent
TERMINAL_COMMANDS = {"chat", "doctor", "serve", "autostart", "bench", "--version", "-h", "--help"}
if not FROZEN and str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))  # pythonw.exe packaging\altron_app.py (автозапуск без exe) — найти пакет altron


def _home() -> Path:
    """Та же папка, что выберет Альтрон: --home, ALTRON_HOME, рядом с exe или в профиле пользователя."""
    args = sys.argv[1:]
    for i, a in enumerate(args):
        if a == "--home" and i + 1 < len(args):
            return Path(args[i + 1]).expanduser().resolve()
        if a.startswith("--home="):
            return Path(a.split("=", 1)[1]).expanduser().resolve()
    from altron.config import default_home  # noqa: PLC0415

    return default_home()


HOME = _home()


def _open_console(allocate: bool) -> str:
    """Подключиться к окну командной строки, из которого запустили exe («attached»), или открыть
    своё («allocated»). Пустая строка — консоли нет."""
    if os.name != "nt":
        return "attached" if sys.stdout is not None else ""
    import ctypes  # noqa: PLC0415

    kernel32 = ctypes.windll.kernel32
    if kernel32.AttachConsole(-1):  # -1: консоль родителя (cmd или PowerShell)
        how = "attached"
    elif allocate and kernel32.AllocConsole():
        how = "allocated"
    else:
        return ""
    kernel32.SetConsoleOutputCP(65001)
    kernel32.SetConsoleCP(65001)
    sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1)  # noqa: SIM115
    sys.stderr = open("CONOUT$", "w", encoding="utf-8", buffering=1)  # noqa: SIM115
    sys.stdin = open("CONIN$", "r", encoding="utf-8")  # noqa: SIM115
    return how


def _show_error(text: str) -> None:
    if os.name == "nt":
        try:
            import ctypes  # noqa: PLC0415
            ctypes.windll.user32.MessageBoxW(None, text, "Альтрон", 0x10 | 0x10000)  # MB_ICONERROR | MB_SETFOREGROUND
            return
        except Exception:  # noqa: BLE001
            pass
    print(text, file=sys.stderr)


def _close_splash() -> None:
    """Картинка «Запускаюсь…», пока Altron.exe распаковывается (--splash в PyInstaller): дальше — окно."""
    if "_PYI_SPLASH_IPC" not in os.environ:  # собран без --splash или запущен не из exe
        return
    try:
        import pyi_splash  # noqa: PLC0415 — есть только внутри собранного exe

        pyi_splash.close()
    except Exception:  # noqa: BLE001
        pass


def run() -> int:
    _close_splash()
    log_dir = HOME / "data"
    log_dir.mkdir(parents=True, exist_ok=True)
    crash_log = open(log_dir / "altron-crash.log", "a", encoding="utf-8")  # noqa: SIM115 — открыт до конца работы
    faulthandler.enable(crash_log)

    args = sys.argv[1:]
    terminal = any(a in TERMINAL_COMMANDS for a in args)
    console = ""
    if FROZEN and (sys.stdout is None or terminal):
        # Команда для терминала — нужна консоль (chat ещё и читает ввод). Окно — консоль не нужна.
        console = _open_console(allocate=any(c in args for c in ("chat", "doctor", "autostart", "bench")))
    if sys.stdout is None or sys.stderr is None:
        out = open(log_dir / "altron-console.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        out.write(f"--- {dt.datetime.now():%Y-%m-%d %H:%M:%S} {' '.join(args)}\n")
        sys.stdout = sys.stdout or out
        sys.stderr = sys.stderr or out

    import altron.__main__ as cli  # noqa: PLC0415 — после того как потоки вывода готовы
    try:
        code = cli.main()
    except KeyboardInterrupt:
        print("\nАльтрон выключен (нажали Ctrl+C).")
        code = 0
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except BaseException:  # noqa: BLE001
        text = traceback.format_exc()
        print("\nАльтрон упал с ошибкой:\n" + text, file=sys.stderr)
        crash_log.write(f"--- {dt.datetime.now():%Y-%m-%d %H:%M:%S}\n{text}\n")
        crash_log.flush()
        if FROZEN and not console:
            last = text.strip().splitlines()[-1] if text.strip() else "неизвестная ошибка"
            _show_error(f"Альтрон упал с ошибкой:\n{last}\n\nПодробности — в журнале:\n{log_dir / 'altron-crash.log'}")
        code = 1
    if console == "allocated" and any(c in args for c in ("doctor", "autostart", "bench")):
        # своё окно консоли закроется вместе с Альтроном — пусть человек успеет прочитать проверку
        try:
            input("\nНажмите Enter, чтобы закрыть…")
        except (EOFError, KeyboardInterrupt, OSError):
            pass
    return code


if __name__ == "__main__":
    code = run()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:  # noqa: BLE001
            pass
    # Окно закрыто, службы остановлены: не ждём фоновых потоков (сеть, Telegram) — выходим сразу.
    os._exit(code)
