# =====================================================================
#  NOT YET RUN — must be executed on a Vivado host (Vivado 2024.1).
#  Nothing in this repository claims results from this script.
#  usage:  vivado -mode batch -source vivado/run_xc7z020.tcl
#  Out-of-context synth + impl of aruco_frontend on xc7z020clg400-1,
#  100 MHz target, utilisation / timing / power reports in vivado/out/.
# =====================================================================
set part xc7z020clg400-1
set top  aruco_frontend
set here [file dirname [file normalize [info script]]]
set root [file normalize $here/..]
set out  $here/out
file mkdir $out
create_project -in_memory -part $part
foreach f [glob $root/rtl/*.v] { read_verilog $f }
set_property verilog_define SYNTHESIS [current_fileset]
# 640x480 does not fit the 4.9 Mbit of a 7z020 with ping-pong either; keep 320x240
synth_design -top $top -part $part -mode out_of_context \
    -generic MAX_W=320 -generic MAX_H=240 -flatten_hierarchy rebuilt
create_clock -name clk -period 10.000 [get_ports clk]
set_input_delay  -clock clk 1.0 [all_inputs]
set_output_delay -clock clk 1.0 [all_outputs]
report_utilization    -file $out/post_synth_util.rpt
opt_design
place_design
phys_opt_design
route_design
report_utilization    -file $out/post_route_util.rpt
report_utilization -hierarchical -file $out/post_route_util_hier.rpt
report_timing_summary -file $out/post_route_timing.rpt -max_paths 20
report_power          -file $out/post_route_power.rpt
report_ram_utilization -file $out/post_route_ram.rpt
write_checkpoint -force $out/post_route.dcp
puts "DONE: see $out"
