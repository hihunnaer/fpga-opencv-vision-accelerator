# Rebuild the test vectors, run the software tests, then launch Vitis HLS.
param(
    [string]$VitisHls = "C:\Xilinx\Vitis_HLS\2024.1\bin\vitis_hls.bat",
    [ValidateSet("csim", "synth", "cosim", "export")]
    [string]$Mode = "cosim"
)
$ErrorActionPreference = "Stop"

function Invoke-ProjectPython {
    & .\.venv\Scripts\python.exe @args
    if ($LASTEXITCODE -ne 0) { throw "Python failed ($LASTEXITCODE) running $args" }
}

Push-Location (Split-Path $PSScriptRoot -Parent)
try {
    if (-not (Test-Path .\.venv\Scripts\python.exe)) {
        python -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw "Could not create .venv" }
    }
    Invoke-ProjectPython -m pip install -q -r requirements.txt
    Invoke-ProjectPython python\golden.py
    Invoke-ProjectPython -m pytest -q tests

    New-Item -ItemType Directory -Force build | Out-Null
    & $VitisHls -f scripts/run_hls.tcl ($Mode.ToLowerInvariant()) *> build\hls_run.log
    if ($LASTEXITCODE -ne 0) { throw "Vitis HLS failed, see build\hls_run.log" }
    Select-String -Path build\hls_run.log -Pattern "SUMMARY|co-simulation finished|Vivado IP archive" |
        ForEach-Object { $_.Line }
} finally {
    Pop-Location
}
