# Установка Джарвиса на Windows.
#   powershell -ExecutionPolicy Bypass -File install.ps1             — пакеты и настройки
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Autostart  — ещё и запуск при входе в Windows
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Training   — ещё и PyTorch, чтобы обучать JARVIS MiniBrain
param([switch]$Autostart, [switch]$Training)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# Ошибка программы (pip, venv) сама по себе скрипт не останавливает — проверяем код выхода.
function Test-Step($what) {
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Не получилось: $what (код $LASTEXITCODE). Проверьте интернет и место на диске и запустите install.ps1 ещё раз."
        exit 1
    }
}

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
    Test-Step "создать окружение venv"
}
Write-Host "-> Ставлю пакеты"
& venv\Scripts\python.exe -m pip install --quiet --upgrade pip
& venv\Scripts\python.exe -m pip install --quiet -r requirements.txt
Test-Step "поставить пакеты"
# Голос прямо в окне: только движок (≈20 МБ). Модель скачивается потом, кнопкой в окне и с согласия.
& venv\Scripts\python.exe -m pip install --quiet "sherpa-onnx>=2.0.4"
if ($LASTEXITCODE -ne 0) { Write-Host "-> Распознавание речи на этом компьютере не поставилось: голос будет работать через браузер" }
if ($Training) {
    & venv\Scripts\python.exe -m pip install --quiet -r requirements-training.txt
    Test-Step "поставить PyTorch для обучения JARVIS MiniBrain"
}

if (-not (Test-Path "config\config.yaml")) {
    Copy-Item "config\config.example.yaml" "config\config.yaml"
    Write-Host "-> Создал config\config.yaml"
}

if ($Autostart) {
    # Запись в HKCU\...\Run: Джарвис запускается при входе свёрнутым в трей. Выключить — в окне
    # (⚙️ «Окно и трей») или командой: venv\Scripts\python.exe -m altron autostart off
    & venv\Scripts\python.exe -m altron autostart on
}

& venv\Scripts\python.exe -m altron doctor
Write-Host ""
Write-Host "Готово. Запуск: jarvis.cmd  -> откроется окно Джарвиса (jarvis.cmd serve - в браузере, http://127.0.0.1:7777)"
