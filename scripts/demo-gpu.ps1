# Demo de ConstructIQ con la voz en la GPU (Windows, NVIDIA).
#
# Requisitos, una sola vez, desde la raíz del repo:
#   .venv\Scripts\python.exe -m pip install -r backend\integraciones\requirements-voz.txt
#   .venv\Scripts\python.exe -m pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
#
# Uso, desde cualquier carpeta:
#   powershell -ExecutionPolicy Bypass -File scripts\demo-gpu.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\demo-gpu.ps1 -Red   # para abrirla desde el celular
#
# Abre http://127.0.0.1:8732/ (portada: chat del jefe de obra y gerencia).

param(
    [int]$Puerto = 8732,
    [switch]$Red
)

$ErrorActionPreference = "Stop"
$raiz = Split-Path -Parent $PSScriptRoot
$python = Join-Path $raiz ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Error "No se encontró $python. Crea el entorno virtual en la raíz del repo."
}

# faster-whisper (CTranslate2) busca cublas64_12.dll y cudnn en el PATH: las ruedas de NVIDIA las
# dejan en site-packages\nvidia\...\bin.
$nvidia = Join-Path $raiz ".venv\Lib\site-packages\nvidia"
$bins = @((Join-Path $nvidia "cublas\bin"), (Join-Path $nvidia "cudnn\bin"))
foreach ($bin in $bins) {
    if (-not (Test-Path $bin)) {
        Write-Warning "Falta $bin. Instala: pip install nvidia-cublas-cu12 `"nvidia-cudnn-cu12==9.*`""
    }
}
$env:PATH = ($bins -join ";") + ";" + $env:PATH

$env:CONSTRUCTIQ_VOZ_PRECARGAR = "1"
$env:CONSTRUCTIQ_VOZ_DISPOSITIVO = "cuda"

$hostUvicorn = if ($Red) { "0.0.0.0" } else { "127.0.0.1" }
Write-Host "ConstructIQ en http://127.0.0.1:$Puerto/ (voz en la GPU; los modelos cargan en segundo plano)"
Set-Location $raiz
& $python -m uvicorn backend.integraciones.api:crear_app_demo --factory --host $hostUvicorn --port $Puerto
