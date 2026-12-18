"""Настоящие окна Windows (запускается только в Windows, например в CI на windows-latest)."""
from __future__ import annotations

import subprocess
import sys
import time

import pytest

from altron import winctl

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="только Windows")


def test_real_windows_api_does_not_crash():
    backend = winctl.Win32Backend()
    wins = backend.windows()
    assert all(isinstance(w.handle, int) and w.title for w in wins)
    with pytest.raises(winctl.WinError):
        backend.act(1, "minimize")           # такого окна нет — понятная ошибка, а не сбой


def test_notepad_can_be_found_minimized_and_closed():
    proc = subprocess.Popen(["notepad.exe"])
    try:
        backend = winctl.Win32Backend()
        found = None
        for _ in range(40):
            found = next((w for w in backend.windows() if w.process.lower() == "notepad.exe"), None)
            if found:
                break
            time.sleep(0.25)
        if found is None:
            pytest.skip("Блокнот не показал окно (нет рабочего стола в этой сессии)")
        assert winctl.find_window(backend.windows(), f"#{found.handle}").handle == found.handle
        backend.act(found.handle, "minimize")
        time.sleep(0.3)
        assert next(w for w in backend.windows() if w.handle == found.handle).minimized
        backend.act(found.handle, "restore")
        try:
            names = [n for n, _ in backend.controls(found.handle)]
            print("кнопки Блокнота:", names[:10])
        except winctl.WinError as e:
            print("UI Automation:", e)
        backend.act(found.handle, "close")
        proc.wait(10)
    finally:
        if proc.poll() is None:
            proc.kill()
