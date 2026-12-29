# NOT RUN — 尚未執行 (run on a machine with Vivado: vitis_hls -f vivado/hls/run_hls.tcl)
open_project -reset build_hls_peak
set_top peak_unit_hls
add_files vivado/hls/peak_unit_hls.cpp
open_solution -reset sol1 -flow_target vivado
set_part xc7z020clg400-1
create_clock -period 10
csynth_design
export_design -format ip_catalog
