"""Сборка Jarvis.exe через PyInstaller.

    python packaging/build.py                    # основная сборка: папка dist/Jarvis (onedir) — быстрый запуск
    python packaging/build.py --onefile          # один файл dist/Jarvis.exe — удобно переносить, запуск медленнее
    python packaging/build.py --console          # для разработчика: с окном консоли, весь вывод виден сразу
    python packaging/build.py --voice            # положить в сборку sherpa-onnx и Piper, если они установлены

Что НЕ попадает в сборку: веса моделей Ollama, модели распознавания речи (Whisper, sherpa-onnx)
и голоса Piper — их человек ставит сам и только по согласию (кнопки в окне Джарвиса или папка data/voice).
Настройки, ключи и память живут не во временной папке PyInstaller, а рядом с exe
или в %LOCALAPPDATA%\\Jarvis (altron.config.default_home).
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEP = ";" if os.name == "nt" else ":"


def has(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except Exception:  # noqa: BLE001 — пакет есть, но не грузится здесь (например, pystray без экрана)
        return False


def pyinstaller_args(onefile: bool = False, console: bool = False, voice: bool = False,
                     name: str | None = None, available=has) -> list[str]:
    name = name or ("Jarvis-console" if console else "Jarvis")
    args = ["--noconfirm", "--clean", "--name", name,
            "--onefile" if onefile else "--onedir",
            "--console" if console else "--windowed",
            "--icon", str(ROOT / "packaging" / "altron.ico"),
            "--paths", str(ROOT),
            "--add-data", f"{ROOT / 'altron' / 'web'}{SEP}altron/web",
            # JARVIS MiniBrain: готовая модель, датасет и контрольный набор (обучение — в версии из исходников)
            "--add-data", f"{ROOT / 'models' / 'base'}{SEP}models/base",
            "--add-data", f"{ROOT / 'training' / 'dataset.json'}{SEP}training",
            "--add-data", f"{ROOT / 'training' / 'control.json'}{SEP}training",
            "--collect-submodules", "uvicorn",
            # модули, которые подключаются только внутри функций
            "--hidden-import", "altron.desktop", "--hidden-import", "altron.tray"]
    if onefile:
        # картинка «Запускаюсь…», пока один файл распаковывается во временную папку
        args += ["--splash", str(ROOT / "packaging" / "splash.png")]
    if sys.platform == "win32":
        args += ["--hidden-import", "pystray._win32"]
    for pkg in ("pywinauto", "comtypes"):
        if available(pkg):
            args += ["--collect-submodules", pkg]
    # Документы и зрение подключаются внутри функций; у python-docx в пакете ещё и шаблон документа.
    for pkg in ("pypdf", "openpyxl", "fpdf", "PIL"):
        if available(pkg):
            args += ["--collect-submodules", pkg]
    if available("docx"):
        args += ["--collect-all", "docx"]
    if available("webview"):
        args += ["--collect-submodules", "webview"]
    # faster-whisper (CTranslate2, PyAV, токенизаторы — сотни МБ) в exe не кладём: распознавание Whisper —
    # в версии из исходников; в exe — sherpa-onnx или распознавание браузера.
    for pkg in ("faster_whisper", "ctranslate2", "av", "tokenizers", "hf_xet", "torch"):
        args += ["--exclude-module", pkg]
    if voice:
        # Только сами движки (без моделей): onnxruntime и sherpa-onnx тянут свои библиотеки.
        for pkg in ("sherpa_onnx", "piper_tts", "piper", "onnxruntime"):
            if available(pkg):
                args += ["--collect-all", pkg]
    return args + [str(ROOT / "packaging" / "altron_app.py")]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--onefile", action="store_true", help="один файл вместо папки")
    ap.add_argument("--console", action="store_true", help="сборка с консолью для разработчика")
    ap.add_argument("--voice", action="store_true", help="включить sherpa-onnx и Piper, если установлены")
    ap.add_argument("--name", help="имя exe (по умолчанию Jarvis или Jarvis-console)")
    ap.add_argument("--dry-run", action="store_true", help="только показать команду")
    a = ap.parse_args(argv)
    args = pyinstaller_args(a.onefile, a.console, a.voice, a.name)
    cmd = [sys.executable, "-m", "PyInstaller", *args]
    print(" ".join(f'"{c}"' if " " in c else c for c in cmd))
    if a.dry_run:
        return 0
    return subprocess.call(cmd, cwd=ROOT)


if __name__ == "__main__":
    sys.exit(main())
