@echo off
chcp 65001 >nul
rem Запуск Альтрона: altron.cmd (окно чата), altron.cmd chat (терминал), altron.cmd doctor (проверка)
cd /d "%~dp0"
if not exist venv\Scripts\python.exe (
  echo Сначала выполните install.ps1
  exit /b 1
)
venv\Scripts\python.exe -m altron %*
