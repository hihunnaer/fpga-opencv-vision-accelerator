# =============================================================================
#  尚未執行 / NOT YET RUN -- must be run on the Vivado host (Vivado 2024.1).
#  This script was written in a container without Vivado; no result from it is
#  claimed anywhere in this project.
#
#  usage:  vivado -mode batch -source vivado/build_xc7z020.tcl -tclargs [freq_MHz]
#  out:    vivado/out/{utilization,timing_summary,power}.rpt, h264_enc_top.dcp
# =============================================================================
set freq 100
if {[llength $argv] > 0} { set freq [lindex $argv 0] }
set period [format %.3f [expr {1000.0 / $freq}]]
set here [file dirname [file normalize [info script]]]
set root [file normalize "$here/.."]
set out  "$here/out"
file mkdir $out

create_project -in_memory -part xc7z020clg400-1
set_property target_language Verilog [current_project]
foreach f [glob $root/rtl/*.sv] { read_verilog -sv $f }
set_property include_dirs [list $root/rtl] [current_fileset]

# clock-only constraints (out-of-context style: I/O are not pinned)
set xdc "$out/clk.xdc"
set fh [open $xdc w]
puts $fh "create_clock -name clk -period $period \[get_ports clk\]"
puts $fh "set_input_delay  -clock clk 0.5 \[all_inputs\]"
puts $fh "set_output_delay -clock clk 0.5 \[all_outputs\]"
close $fh
read_xdc -mode out_of_context $xdc

synth_design -top h264_enc_top -part xc7z020clg400-1 -mode out_of_context \
    -generic MAX_W=2048 -generic MAX_H=2048 -flatten_hierarchy rebuilt
report_utilization -file $out/utilization_synth.rpt
opt_design
place_design
phys_opt_design
route_design
report_utilization     -file $out/utilization.rpt
report_timing_summary  -file $out/timing_summary.rpt -max_paths 20
report_power           -file $out/power.rpt
write_checkpoint -force $out/h264_enc_top.dcp
puts "DONE: see $out/timing_summary.rpt (WNS) and $out/utilization.rpt"
