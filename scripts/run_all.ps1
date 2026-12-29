# Reproduce everything: golden-model tests, then Vitis HLS csim + csynth + cosim.
param([string]$VitisHls = "C:\Xilinx\Vitis_HLS\2024.1\bin\vitis_hls.bat")
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

if (-not (Test-Path .venv)) { python -m venv .venv }
.\.venv\Scripts\python.exe -m pip install -q -r requirements.txt
.\.venv\Scripts\python.exe python\golden.py
.\.venv\Scripts\python.exe -m pytest -q tests
if ($LASTEXITCODE -ne 0) { throw "pytest failed" }

New-Item -ItemType Directory -Force build | Out-Null
cmd /c "`"$VitisHls`" -f scripts\run_hls.tcl cosim > build\hls_run.log 2>&1"
if ($LASTEXITCODE -ne 0) { throw "Vitis HLS failed, see build\hls_run.log" }
Select-String -Path build\hls_run.log -Pattern "SUMMARY|co-simulation finished" | ForEach-Object { $_.Line }
Copy-Item build\hls_prj\sol1\syn\report\sobel_accel_csynth.rpt reports\ -Force
Copy-Item build\hls_prj\sol1\sim\report\sobel_accel_cosim.rpt reports\ -Force
