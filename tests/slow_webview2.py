"""Медленный компьютер для живых проверок окна (Windows): python -m tests.slow_webview2 25

Ждёт первый процесс WebView2 и замораживает его на столько секунд. Так же выглядит холодный запуск
с медленного диска: окно уже есть, а рисовать в нём ещё некому.
"""
from __future__ import annotations

import sys
import time

import psutil


def freeze_first(seconds: float, wait: float = 90) -> bool:
    """True — заморозил и отпустил; False — WebView2 за wait секунд так и не запустился."""
    old = set(psutil.pids())
    end = time.monotonic() + wait
    while time.monotonic() < end:
        for p in psutil.process_iter(["name"]):
            if p.pid not in old and (p.info["name"] or "").lower() == "msedgewebview2.exe":
                p.suspend()
                print(f"WebView2 заморожен на {seconds:.0f} с", flush=True)
                try:
                    time.sleep(seconds)
                finally:
                    p.resume()
                print("WebView2 отпущен", flush=True)
                return True
        time.sleep(0.02)
    return False


if __name__ == "__main__":
    sys.exit(0 if freeze_first(float(sys.argv[1])) else 1)
