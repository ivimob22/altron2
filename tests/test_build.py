"""Сборка Jarvis.exe: какие флаги получает PyInstaller (сам PyInstaller здесь не нужен)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_build():
    spec = importlib.util.spec_from_file_location("altron_build", ROOT / "packaging" / "build.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_default_build_is_onedir_without_console_and_without_models():
    b = load_build()
    args = b.pyinstaller_args(available=lambda m: False)
    assert "--onedir" in args and "--windowed" in args and "--onefile" not in args
    assert args[args.index("--name") + 1] == "Jarvis"
    assert "--splash" not in args                               # заставка нужна только одному файлу
    assert any(a.endswith(f"web{b.SEP}altron/web") for a in args)   # интерфейс внутри сборки
    for path in ("models/base", "training"):                    # JARVIS MiniBrain работает и в exe
        assert any(a.endswith(f"{b.SEP}{path}") for a in args), path
    # тяжёлый faster-whisper в exe не попадает; моделей среди файлов нет вовсе
    excluded = {args[i + 1] for i, a in enumerate(args) if a == "--exclude-module"}
    assert {"faster_whisper", "ctranslate2", "torch"} <= excluded
    assert not any(a.endswith((".gguf", ".onnx", ".bin")) for a in args)
    assert args[-1].endswith("altron_app.py")


def test_onefile_console_and_voice_options():
    b = load_build()
    args = b.pyinstaller_args(onefile=True, console=True, voice=True, available=lambda m: m in ("sherpa_onnx", "piper_tts"))
    assert "--onefile" in args and "--console" in args and "--splash" in args
    assert args[args.index("--name") + 1] == "Jarvis-console"
    collected = {args[i + 1] for i, a in enumerate(args) if a == "--collect-all"}
    assert collected == {"sherpa_onnx", "piper_tts"}            # только то, что установлено


def test_installer_keeps_user_data_and_installs_without_admin():
    iss = (ROOT / "packaging" / "altron.iss").read_text(encoding="utf-8")
    assert "PrivilegesRequired=lowest" in iss
    assert r"DefaultDirName={localappdata}\Programs\Jarvis" in iss
    assert "[UninstallDelete]" not in iss                       # config и data при удалении остаются
    assert '""{app}\\Jarvis.exe"" app --hidden' in iss          # тот же автозапуск, что и в autostart.py
    assert ".gguf" not in iss and "blobs" not in iss              # из Ollama — только текстовый Modelfile
