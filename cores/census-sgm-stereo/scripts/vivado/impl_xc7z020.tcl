# =====================================================================================
#  NOT RUN — 尚未執行 (Vivado 2024.1).
#  This script has never been executed in the development container (no Vivado there).
#  No number from it appears anywhere in this repository.
# =====================================================================================
# Out-of-context synthesis + implementation of sgm_top on xc7z020clg400-1 at 50 and 75 MHz.
# Reports: utilization (LUT6 / CARRY4 / FF / RAMB36 / RAMB18 / DSP), BRAM use of the
# path row buffers, WNS/TNS, and the critical path (expected: the horizontal-path
# min-tree loop in path_h). Compare LUT6/carry-chain Fmax with the ECP5 numbers in
# reports/ppa.md.
#
# usage (from the core directory on a Vivado host):
#   vivado -mode batch -source scripts/vivado/impl_xc7z020.tcl -tclargs 64 4
#   vivado -mode batch -source scripts/vivado/impl_xc7z020.tcl -tclargs 64 4 stereo_top    (v2.0)
# results land in build/vivado/<top>_D<D>_P<PATHS>_<MHz>MHz/
set D     [expr {[llength $argv] > 0 ? [lindex $argv 0] : 64}]
set PATHS [expr {[llength $argv] > 1 ? [lindex $argv 1] : 4}]
set part  xc7z020clg400-1
set root  [file normalize [file dirname [info script]]/../..]
set rtl   {sdp_ram.sv sdp_banked.sv min_tree.sv argmin_tree.sv census5x5.sv census_win.sv cost_unit.sv
           path_h.sv path_diag.sv post_wta.sv sgm_core.sv median3x3.sv axil_regs.sv frame_guard.sv sgm_top.sv
           axis_fifo2.sv rect_line_buf.sv rect_mapgen.sv rect_core.sv rect_regs.sv stereo_top.sv}
set top   [expr {[llength $argv] > 2 ? [lindex $argv 2] : "sgm_top"}]   ;# or stereo_top (v2.0)

foreach mhz {50 75} {
    set out $root/build/vivado/${top}_D${D}_P${PATHS}_${mhz}MHz
    file mkdir $out
    create_project -in_memory -part $part
    foreach f $rtl { read_verilog -sv $root/rtl/$f }
    set_property include_dirs $root/rtl [current_fileset]
    synth_design -top $top -part $part -mode out_of_context \
        -generic D=$D -generic PATHS=$PATHS -flatten_hierarchy rebuilt
    set period [format %.3f [expr {1000.0 / $mhz}]]
    create_clock -name clk -period $period [get_ports clk]
    # OOC: constrain I/O relative to the clock so the stream ports are timed too
    set_input_delay  -clock clk [expr {$period * 0.2}] [get_ports -filter {DIRECTION == IN && NAME != clk}]
    set_output_delay -clock clk [expr {$period * 0.2}] [get_ports -filter {DIRECTION == OUT}]
    write_checkpoint -force $out/post_synth.dcp
    report_utilization -file $out/util_synth.rpt
    report_utilization -hierarchical -hierarchical_depth 4 -file $out/util_synth_hier.rpt
    opt_design
    place_design
    phys_opt_design
    route_design
    write_checkpoint -force $out/post_route.dcp
    report_utilization -file $out/util_route.rpt
    report_utilization -hierarchical -hierarchical_depth 4 -file $out/util_route_hier.rpt
    report_ram_utilization -file $out/ram_util.rpt
    report_timing_summary -max_paths 20 -file $out/timing_summary.rpt
    report_timing -max_paths 5 -nworst 1 -path_type full -file $out/critical_paths.rpt
    set wns [get_property SLACK [get_timing_paths -max_paths 1 -nworst 1 -setup]]
    set fp [open $out/summary.txt w]
    puts $fp "part=$part D=$D PATHS=$PATHS target_mhz=$mhz WNS_ns=$wns"
    puts $fp "fmax_estimate_mhz=[format %.1f [expr {1000.0 / ($period - $wns)}]]"
    close $fp
    close_project
}
puts "done: see build/vivado/*/summary.txt (expected BRAM: 3 x 390-bit row buffers ->"
puts "      11 RAMB36 (36 b wide) each in SDP mode; census/median line buffers 2-3 RAMB18)"
