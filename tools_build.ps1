# Build ESP-SDR for the original ESP32 with a 1 Mbaud UART default (CP2102-safe).
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File C:\Projects\esp-sdr\tools_build.ps1
$ErrorActionPreference = 'Continue'
$env:PATH = 'C:\Users\buddh\AppData\Local\Programs\Python\Python311;C:\Users\buddh\AppData\Local\Programs\Python\Python311\Scripts;C:\Program Files\Git\cmd;' + $env:PATH
$env:IDF_PATH = 'C:\Projects\esp-idf'
$env:IDF_TOOLS_PATH = 'C:\Projects\esp-tools'
Set-Location 'C:\Projects\esp-idf'
. .\export.ps1 *> $null
$py = Join-Path $env:IDF_PYTHON_ENV_PATH 'Scripts\python.exe'
$idfpy = Join-Path $env:IDF_PATH 'tools\idf.py'
$src = 'C:\Projects\esp-sdr\src'
$def = Join-Path $src 'sdkconfig.defaults.esp32'
(Get-Content $def) -replace '^CONFIG_ESP_SDR_UART_BAUD=.*$', 'CONFIG_ESP_SDR_UART_BAUD=1000000' | Set-Content $def
Set-Location $src
if (Test-Path 'sdkconfig') { Remove-Item 'sdkconfig' -Force }
if (Test-Path 'build-1m') { Remove-Item 'build-1m' -Recurse -Force }
& $py $idfpy -B build-1m -DIDF_TARGET=esp32 -DSDKCONFIG=build-1m/sdkconfig -DSDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.defaults.esp32" set-target esp32 *>&1 | Out-String -Stream | Select-Object -Last 20
& $py $idfpy -B build-1m -DIDF_TARGET=esp32 -DSDKCONFIG=build-1m/sdkconfig -DSDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.defaults.esp32" build *>&1 | Out-String -Stream | Select-Object -Last 30
exit $LASTEXITCODE
