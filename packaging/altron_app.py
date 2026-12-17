"""Точка входа для Altron.exe (PyInstaller). Двойной щелчок — запуск окна чата.

Если Альтрон упал или выключился, окно не закрывается сразу: в нём видно, что случилось.
Ошибки записываются ещё и в data/altron.log и data/altron-crash.log рядом с exe.
"""
import datetime as dt
import faulthandler
import sys
import traceback
from pathlib import Path

HOME = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent


def _wait(message: str) -> None:
    try:
        input(message)
    except (EOFError, KeyboardInterrupt):
        pass


def run() -> int:
    log_dir = HOME / "data"
    log_dir.mkdir(parents=True, exist_ok=True)
    crash_log = open(log_dir / "altron-crash.log", "a", encoding="utf-8")  # noqa: SIM115 — открыт до конца работы
    faulthandler.enable(crash_log)
    import altron.__main__ as cli
    try:
        code = cli.main()
    except KeyboardInterrupt:
        print("\nАльтрон выключен (нажали Ctrl+C).")
        code = 0
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except BaseException:  # noqa: BLE001
        text = traceback.format_exc()
        print("\nАльтрон упал с ошибкой:\n" + text)
        crash_log.write(f"--- {dt.datetime.now():%Y-%m-%d %H:%M:%S}\n{text}\n")
        crash_log.flush()
        code = 1
    if getattr(sys, "frozen", False) and len(sys.argv) == 1 and not cli.ALREADY_RUNNING:
        # Запущен двойным щелчком: не даём окну исчезнуть, пока человек не прочитает, что случилось.
        _wait("\nСфотографируйте это окно, если что-то пошло не так. Нажмите Enter, чтобы закрыть…")
    return code


if __name__ == "__main__":
    sys.exit(run())
