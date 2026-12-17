"""Точка входа для Altron.exe (PyInstaller). Двойной щелчок — запуск окна чата."""
import sys

from altron.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
