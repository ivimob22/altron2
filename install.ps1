# Установка Альтрона на Windows.
#   powershell -ExecutionPolicy Bypass -File install.ps1             — пакеты и настройки
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Autostart  — ещё и запуск при входе в Windows
param([switch]$Autostart)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$py = $null
foreach ($cand in @("py -3", "python")) {
    $exe, $rest = $cand.Split(" ", 2)
    if (Get-Command $exe -ErrorAction SilentlyContinue) {
        $ok = & $exe @($rest | Where-Object { $_ }) -c "import sys; print(int(sys.version_info >= (3, 10)))" 2>$null
        if ($ok -eq "1") { $py = $cand; break }
    }
}
if (-not $py) {
    Write-Host "Нужен Python 3.10 или новее: https://www.python.org/downloads/ (отметьте 'Add python.exe to PATH')"
    exit 1
}
$exe, $rest = $py.Split(" ", 2)
$pyArgs = @($rest | Where-Object { $_ })

if (-not (Test-Path "venv\Scripts\python.exe")) {
    Write-Host "-> Создаю окружение venv"
    & $exe @pyArgs -m venv venv
}
Write-Host "-> Ставлю пакеты"
& venv\Scripts\python.exe -m pip install --quiet --upgrade pip
& venv\Scripts\python.exe -m pip install --quiet -r requirements.txt

if (-not (Test-Path "config\config.yaml")) {
    Copy-Item "config\config.example.yaml" "config\config.yaml"
    Write-Host "-> Создал config\config.yaml"
}

if ($Autostart) {
    $startup = [Environment]::GetFolderPath("Startup")
    $cmd = Join-Path $startup "Altron.cmd"
    $root = (Get-Location).Path
    Set-Content -Path $cmd -Encoding ASCII -Value "@echo off`r`ncd /d `"$root`"`r`nstart `"`" /min `"$root\venv\Scripts\pythonw.exe`" -m altron serve --no-browser"
    Write-Host "-> Автозапуск включён: $cmd (удалите файл, чтобы выключить)"
}

& venv\Scripts\python.exe -m altron doctor
Write-Host ""
Write-Host "Готово. Запуск: altron.cmd  -> откроется окно Альтрона (altron.cmd serve - в браузере, http://127.0.0.1:7777)"
