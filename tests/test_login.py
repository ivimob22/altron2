"""Вход в Anthropic без ключа (`ant auth login`): Джарвис видит его на всех системах."""
from __future__ import annotations

import json

from altron import config as config_mod
from altron.brain import Brain


def _login(base, profile="default"):
    (base / "configs").mkdir(parents=True)
    (base / "configs" / f"{profile}.json").write_text(json.dumps({"authentication": {"type": "user_oauth"}}))


def test_ant_auth_login_is_seen_without_key(cfg, store, monkeypatch, tmp_path):
    brain = Brain(cfg, store)
    assert not brain.available("claude")
    base = config_mod.anthropic_config_dir()
    (base / "credentials").mkdir(parents=True)  # папка есть, а входа нет — ещё не считается
    assert not brain.available("claude")
    _login(base)
    assert brain.available("claude")


def test_ant_auth_login_on_windows_lives_in_appdata(cfg, store, monkeypatch, tmp_path):
    monkeypatch.setattr(config_mod.sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    assert config_mod.anthropic_config_dir() == tmp_path / "Roaming" / "Anthropic"
    _login(tmp_path / "Roaming" / "Anthropic")
    assert Brain(cfg, store).available("claude")


def test_ant_auth_login_active_profile_and_token(cfg, store, monkeypatch, tmp_path):
    base = tmp_path / "ant"
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(base))
    _login(base, "work")
    assert not Brain(cfg, store).available("claude")  # активный профиль — default, его нет
    (base / "active_config").write_text("work\n")
    assert Brain(cfg, store).available("claude")
    (base / "active_config").write_text("../evil")
    assert not Brain(cfg, store).available("claude")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "x")
    assert Brain(cfg, store).available("claude")
