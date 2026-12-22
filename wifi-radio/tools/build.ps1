# Build Wi-Fi Activity Radio firmware (ESP32, ESP-IDF v5.4)
# Usage:  powershell -ExecutionPolicy Bypass -File tools\build.ps1
$ErrorActionPreference = 'Continue'
$env:PATH = 'C:\Users\buddh\AppData\Local\Programs\Python\Python311;C:\Users\buddh\AppData\Local\Programs\Python\Python311\Scripts;C:\Program Files\Git\cmd;' + $env:PATH
$env:IDF_PATH = 'C:\Projects\esp-idf'
$env:IDF_TOOLS_PATH = 'C:\Projects\esp-tools'
Set-Location 'C:\Projects\esp-idf'
. .\export.ps1 *> $null
$py = Join-Path $env:IDF_PYTHON_ENV_PATH 'Scripts\python.exe'
$idfpy = Join-Path $env:IDF_PATH 'tools\idf.py'
$firmware = Join-Path (Split-Path -Parent $PSScriptRoot) 'firmware'
Set-Location $firmware
if (-not (Test-Path 'sdkconfig')) {
    & $py $idfpy set-target esp32 *>&1 | Out-String -Stream | Select-Object -Last 25
}
& $py $idfpy build *>&1 | Out-String -Stream | Select-Object -Last 40
exit $LASTEXITCODE
