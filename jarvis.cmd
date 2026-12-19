@echo off
chcp 65001 >nul
rem Запуск Джарвиса: jarvis.cmd (своё окно), jarvis.cmd serve (в браузере), jarvis.cmd chat (терминал),
rem jarvis.cmd doctor (проверка)
cd /d "%~dp0"
if not exist venv\Scripts\python.exe (
  echo Сначала выполните install.ps1
  exit /b 1
)
rem Без параметров — своё окно без чёрной консоли; с параметрами — как раньше, в этой консоли.
if "%~1"=="" if exist venv\Scripts\pythonw.exe (
  start "" venv\Scripts\pythonw.exe -m altron
  exit /b 0
)
venv\Scripts\python.exe -m altron %*
