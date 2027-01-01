# ArcLens environment setup for Windows.
# Requires Python 3.12 on PATH (py -3.12).
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Venv = if ($env:ARCLENS_VENV) { $env:ARCLENS_VENV } else { Join-Path $env:USERPROFILE "arclens-venv" }

py -3.12 -m venv $Venv
& "$Venv\Scripts\python.exe" -m pip install -U pip
& "$Venv\Scripts\python.exe" -m pip install -r (Join-Path $Root "requirements.txt")

if ($args -contains "--gpu") {
  & "$Venv\Scripts\python.exe" -m pip uninstall -y onnxruntime
  & "$Venv\Scripts\python.exe" -m pip install -r (Join-Path $Root "requirements-gpu.txt")
  Write-Host "GPU libraries installed."
}

Write-Host "Environment ready at $Venv"
Write-Host "Activate with: $Venv\Scripts\Activate.ps1"
