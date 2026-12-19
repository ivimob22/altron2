"""Трей, глобальная клавиша и автозапуск без Windows: pystray, user32 и реестр подменены."""
from __future__ import annotations

import threading
import types

import pytest

from altron import autostart, tray


@pytest.mark.parametrize("text,mods,vk", [
    ("Ctrl+Alt+A", 0x0003, ord("A")),
    ("ctrl + shift + space", 0x0006, 0x20),
    ("Win+F12", 0x0008, 0x7B),
    ("Alt+1", 0x0001, ord("1")),
])
def test_hotkey_is_parsed(text, mods, vk):
    assert tray.parse_hotkey(text) == (mods, vk)


@pytest.mark.parametrize("text", ["A", "Shift+A", "Ctrl+Alt+ЯЯ", "Hyper+A", ""])
def test_bad_hotkey_is_rejected(text):
    with pytest.raises(ValueError):
        tray.parse_hotkey(text)


def test_hotkey_is_normalized():
    assert tray.normalize_hotkey("control + alt + a") == "Ctrl+Alt+A"
    assert tray.normalize_hotkey("ctrl+shift+space") == "Ctrl+Shift+Space"


class FakeUser32:
    """RegisterHotKey и очередь сообщений: одно нажатие, потом ждём WM_QUIT."""

    def __init__(self, register_ok=True):
        self.register_ok = register_ok
        self.registered, self.unregistered = [], 0
        self.quit = threading.Event()
        self.sent = False

    def RegisterHotKey(self, hwnd, ident, mods, vk):  # noqa: N802
        self.registered.append((ident, mods, vk))
        return self.register_ok

    def UnregisterHotKey(self, hwnd, ident):  # noqa: N802
        self.unregistered += 1

    def GetMessageW(self, pmsg, hwnd, a, b):  # noqa: N802
        msg = pmsg._obj
        if not self.sent:
            self.sent = True
            msg.message, msg.wParam = tray.WM_HOTKEY, tray.HOTKEY_ID
            return 1
        self.quit.wait(5)
        return 0

    def PostThreadMessageW(self, tid, msg, w, lp):  # noqa: N802
        assert msg == tray.WM_QUIT
        self.quit.set()


def test_hotkey_thread_calls_back_and_releases():
    pressed = threading.Event()
    u = FakeUser32()
    hk = tray.Hotkey(pressed.set, user32=u, kernel32=types.SimpleNamespace(GetCurrentThreadId=lambda: 42))
    assert hk.start("Ctrl+Alt+A") is True
    assert pressed.wait(2)
    assert u.registered == [(tray.HOTKEY_ID, 0x0003 | tray.MOD_NOREPEAT, ord("A"))]
    hk.stop()
    assert u.unregistered == 1 and hk.combo == ""


def test_busy_hotkey_is_explained():
    hk = tray.Hotkey(lambda: None, user32=FakeUser32(register_ok=False),
                     kernel32=types.SimpleNamespace(GetCurrentThreadId=lambda: 1))
    assert hk.start("Ctrl+Alt+A") is False and "занято" in hk.error
    assert hk.start("Shift+A") is False and "Ctrl, Alt или Win" in hk.error


class FakePystray:
    """Как pystray: Icon, Menu, MenuItem; запоминает, что показали."""

    class MenuItem:
        def __init__(self, text, action, default=False):
            self.text, self.action, self.default = text, action, default

    class Menu:
        SEPARATOR = "---"

        def __init__(self, *items):
            self.items = items

    class Icon:
        last = None

        def __init__(self, name, icon, title, menu):
            self.name, self.icon, self.title, self.menu = name, icon, title, menu
            self.notes, self.stopped, self.detached = [], False, False
            FakePystray.Icon.last = self

        def run_detached(self):
            self.detached = True

        def notify(self, text, title):
            self.notes.append(text)

        def stop(self):
            self.stopped = True


def test_tray_menu_runs_actions_and_shows_mic():
    done = []
    t = tray.Tray("Джарвис", {"show": lambda: done.append("show"), "quit": lambda: done.append("quit"),
                              "mic_on": lambda: 1 / 0}, pystray_mod=FakePystray, image=lambda mic: ("img", mic))
    assert t.start() is True
    icon = FakePystray.Icon.last
    items = [i for i in icon.menu.items if i != "---"]
    assert [i.text for i in items] == [label for label, _ in tray.MENU]
    assert items[0].default is True and icon.menu.items[-2] == "---"   # «Завершить» отделён чертой
    items[0].action()
    items[1].action()                  # ошибка пункта меню не роняет трей
    items[-1].action()
    assert done == ["show", "quit"]
    t.set_mic(True)
    assert icon.title.endswith("микрофон включён") and icon.icon == ("img", True)
    t.notify("привет")
    t.stop()
    assert icon.notes == ["привет"] and icon.stopped and not t.running


def test_tray_unavailable_is_not_an_error(monkeypatch):
    monkeypatch.setattr(tray, "_load_pystray", lambda: None)
    t = tray.Tray("Джарвис", {})
    assert t.start() is False
    t.set_mic(True)
    t.stop()


def test_icon_image_marks_mic():
    pytest.importorskip("PIL")      # Pillow ставится вместе с треем только в Windows
    plain, mic = tray._icon_image(False), tray._icon_image(True)
    assert plain.size == (64, 64) and plain.getpixel((50, 50)) != mic.getpixel((50, 50))


# ---------- автозапуск ----------
class FakeReg:
    HKEY_CURRENT_USER, KEY_SET_VALUE, REG_SZ = "HKCU", 2, 1

    def __init__(self):
        self.values: dict = {}

    class _K:
        def __init__(self, reg):
            self.reg = reg

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def OpenKey(self, hive, path, *a):  # noqa: N802
        return self._K(self)

    CreateKey = OpenKey

    def QueryValueEx(self, key, name):  # noqa: N802
        if name not in self.values:
            raise OSError("нет")
        return self.values[name], 1

    def SetValueEx(self, key, name, _r, _t, value):  # noqa: N802
        self.values[name] = value

    def DeleteValue(self, key, name):  # noqa: N802
        if name not in self.values:
            raise OSError("нет")
        del self.values[name]


def test_autostart_on_off_replaces_old_startup_file(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    legacy = autostart.legacy_file()
    legacy.parent.mkdir(parents=True)
    legacy.write_text("@echo off", encoding="ascii")
    reg = FakeReg()
    st = autostart.status(reg)
    assert st == {"supported": True, "enabled": True, "command": "", "legacy": True}
    st = autostart.enable(tmp_path / "Jarvis", reg)
    assert st["enabled"] and not st["legacy"] and not legacy.exists()   # не два Джарвиса при входе
    assert "app --hidden" in st["command"] and "altron_app.py" in st["command"]
    assert autostart.disable(reg)["enabled"] is False and reg.values == {}


def test_autostart_drops_old_altron_value(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    reg = FakeReg()
    reg.values["Altron"] = '"C:\\Altron\\Altron.exe" app --hidden'   # автозапуск прежнего имени
    autostart.enable(tmp_path, reg)
    assert set(reg.values) == {"Jarvis"}                                 # при входе не запустятся оба
    reg.values["Altron"] = "old"
    autostart.disable(reg)
    assert reg.values == {}


def test_autostart_command_for_exe(monkeypatch, tmp_path):
    exe = tmp_path / "Jarvis.exe"
    monkeypatch.setattr(autostart.sys, "frozen", True, raising=False)
    monkeypatch.setattr(autostart.sys, "executable", str(exe))
    assert autostart.command_line(tmp_path) == f'"{exe.resolve()}" app --hidden'


def test_autostart_is_windows_only_without_registry(monkeypatch):
    monkeypatch.setattr(autostart.sys, "platform", "linux")
    assert autostart.status()["supported"] is False
    with pytest.raises(OSError):
        autostart.enable(None)


def test_tray_outside_windows_only_on_request(monkeypatch):
    monkeypatch.setattr(tray.sys, "platform", "linux")
    monkeypatch.delenv("ALTRON_TRAY", raising=False)
    assert tray._load_pystray() is None      # в GNOME значка не видно — не прячем окно в никуда
