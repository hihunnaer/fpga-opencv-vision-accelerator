# Vivado (NOT YET RUN / 尚未執行)

`run_xc7z020.tcl` performs out-of-context synthesis + implementation of `aruco_frontend`
for `xc7z020clg400-1` at a 100 MHz target and writes utilisation/timing/power reports to
`vivado/out/`. **It has not been executed** (no Vivado in the build container); run it on a
Vivado host (Vivado 2024.1):

    vivado -mode batch -source vivado/run_xc7z020.tcl

Expected (estimate only, from the ECP5 numbers): ~70-80 BRAM18 for the state planes, a handful of DSP48.
No result from this script is claimed anywhere in this repository.
