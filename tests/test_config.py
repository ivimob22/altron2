

def test_default_home_for_exe(tmp_path, monkeypatch):
    from altron import config as cfg_mod
    monkeypatch.delenv("ALTRON_HOME", raising=False)
    exe_dir = tmp_path / "Jarvis"
    exe_dir.mkdir()
    # переносная папка или установка в %LOCALAPPDATA%\Programs: данные рядом с exe, не во временной папке
    assert cfg_mod.default_home(frozen=True, exe_dir=exe_dir) == exe_dir
    assert (exe_dir / "data").is_dir()
    assert cfg_mod.default_home(frozen=False) == cfg_mod.PROJECT_ROOT
    monkeypatch.setenv("ALTRON_HOME", str(tmp_path / "custom"))
    assert cfg_mod.default_home(frozen=True, exe_dir=exe_dir) == (tmp_path / "custom").resolve()


def test_readonly_exe_dir_moves_to_profile_and_keeps_memory(tmp_path, monkeypatch):
    from altron import config as cfg_mod
    monkeypatch.delenv("ALTRON_HOME", raising=False)
    exe_dir = tmp_path / "Program Files" / "Jarvis"
    (exe_dir / "data").mkdir(parents=True)
    (exe_dir / "data" / "altron.db").write_bytes(b"memory")
    (exe_dir / "config").mkdir()
    (exe_dir / "config" / "gemini.key").write_text("k")
    profile = tmp_path / "profile" / "Jarvis"
    monkeypatch.setattr(cfg_mod, "user_home", lambda: profile)
    monkeypatch.setattr(cfg_mod, "_writable", lambda folder: False)
    assert cfg_mod.default_home(frozen=True, exe_dir=exe_dir) == profile
    assert (profile / "data" / "altron.db").read_bytes() == b"memory"       # копия, оригинал на месте
    assert (exe_dir / "data" / "altron.db").exists() and (profile / "config" / "gemini.key").exists()
    (profile / "data" / "altron.db").write_bytes(b"newer")
    cfg_mod.default_home(frozen=True, exe_dir=exe_dir)                      # второй запуск ничего не затирает
    assert (profile / "data" / "altron.db").read_bytes() == b"newer"


def test_user_home_on_windows(monkeypatch, tmp_path):
    from altron import config as cfg_mod
    monkeypatch.setattr(cfg_mod.sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    assert cfg_mod.user_home() == tmp_path / "Local" / "Jarvis"


def test_first_jarvis_run_adopts_altron_memory(tmp_path, monkeypatch):
    """Альтрон переименован в Джарвиса: первый запуск Jarvis.exe берёт копию прежних настроек и памяти."""
    from altron import config as cfg_mod
    monkeypatch.delenv("ALTRON_HOME", raising=False)
    monkeypatch.setattr(cfg_mod.sys, "platform", "win32")
    local = tmp_path / "Local"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    old = local / "Programs" / "Altron"
    (old / "data").mkdir(parents=True)
    (old / "data" / "altron.db").write_bytes(b"memory")
    (old / "config").mkdir()
    (old / "config" / "config.yaml").write_text("assistant_name: Альтрон\n", encoding="utf-8")
    exe_dir = local / "Programs" / "Jarvis"
    exe_dir.mkdir(parents=True)
    assert cfg_mod.default_home(frozen=True, exe_dir=exe_dir) == exe_dir
    assert (exe_dir / "data" / "altron.db").read_bytes() == b"memory"
    assert (old / "data" / "altron.db").exists()                          # оригинал на месте
    (exe_dir / "data" / "altron.db").write_bytes(b"newer")
    cfg_mod.default_home(frozen=True, exe_dir=exe_dir)                     # второй запуск ничего не затирает
    assert (exe_dir / "data" / "altron.db").read_bytes() == b"newer"
    assert cfg_mod.load(exe_dir).get("assistant_name") == "Джарвис"


def test_old_name_and_wake_words_become_jarvis(tmp_path):
    from altron import config as cfg_mod
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text(
        "assistant_name: Альтрон\nvoice:\n  wake_words: [альтрон, алтрон, ультрон, altron, ultron]\n", encoding="utf-8")
    cfg = cfg_mod.load(tmp_path)
    assert cfg.get("assistant_name") == "Джарвис"
    assert cfg.get("voice.wake_words") == ["джарвис", "джервис", "жарвис", "jarvis"]
    (tmp_path / "config" / "config.yaml").write_text(
        "assistant_name: Пятница\nvoice:\n  wake_words: [пятница]\n", encoding="utf-8")
    cfg = cfg_mod.load(tmp_path)                                           # своё имя человека не трогаем
    assert cfg.get("assistant_name") == "Пятница" and cfg.get("voice.wake_words") == ["пятница"]
