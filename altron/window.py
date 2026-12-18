"""Окно Альтрона: отдельное окно-приложение, без вкладок и адресной строки.

Альтрон открывается в Chrome или Edge в режиме приложения (--app) со своим профилем в data/window:
у окна своя иконка на панели задач, оно не смешивается с вкладками браузера, а голос работает —
распознавание речи умеют только сами Chrome, Edge и Safari, поэтому окно и строится на них.
Нет ни Chrome, ни Edge — Альтрон открывается обычной вкладкой браузера по умолчанию.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Callable

# Chromium последним: у него нет распознавания речи Google, но окно без вкладок лучше, чем ничего.
LINUX_BROWSERS = ["google-chrome", "google-chrome-stable", "microsoft-edge", "microsoft-edge-stable",
                  "chromium", "chromium-browser"]


def _candidates() -> list[Path]:
    if sys.platform == "win32":
        roots = [os.environ.get(v) for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
        rels = [r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe"]
        return [Path(root) / rel for rel in rels for root in roots if root]
    if sys.platform == "darwin":
        apps = ["Google Chrome.app/Contents/MacOS/Google Chrome", "Microsoft Edge.app/Contents/MacOS/Microsoft Edge"]
        return [root / app for app in apps for root in (Path("/Applications"), Path.home() / "Applications")]
    return [Path(found) for name in LINUX_BROWSERS if (found := shutil.which(name))]


def find_browser() -> str | None:
    """Chrome или Edge на этом компьютере (сначала Chrome), иначе None."""
    for path in _candidates():
        if path.is_file():
            return str(path)
    return None


def app_command(browser: str, url: str, profile: Path) -> list[str]:
    return [browser, f"--app={url}", f"--user-data-dir={profile}", "--window-size=1100,820",
            "--no-first-run", "--no-default-browser-check"]


def open_window(url: str, profile: Path, mode: str = "app", *,
                finder: Callable[[], str | None] = find_browser,
                popen: Callable[..., object] = subprocess.Popen,
                browser_open: Callable[[str], object] = webbrowser.open) -> str:
    """Открыть окно Альтрона. Возвращает, чем открыли: «app» (своё окно) или «browser» (вкладка)."""
    if mode == "app":
        exe = finder()
        if exe:
            kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
            if os.name == "nt":
                # Окно живёт само по себе: Ctrl+C в чёрном окне Альтрона его не закрывает.
                kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            else:
                kwargs["start_new_session"] = True
            try:
                profile.mkdir(parents=True, exist_ok=True)
                popen(app_command(exe, url, profile), **kwargs)
                return "app"
            except OSError:
                pass
    browser_open(url)
    return "browser"
