# =====================================================================================
#  NOT RUN — 尚未執行，需在 Vivado 主機 (Vivado 2024.1) 上跑。Written in the cloud without Vivado.
#  Out-of-context synth / place / route of the product build (pnr_wrapper: MAX_W=1024,
#  MAX_LABELS=4096) on xc7z020clg400-1 at 150 MHz, with utilization, timing and power reports.
#  Usage (from the repo root):  vivado -mode batch -source scripts/vivado/impl_xc7z020.tcl
# =====================================================================================
set root [file normalize [file dirname [info script]]/../..]
set out  $root/build/vivado_xc7z020
file mkdir $out
set_part xc7z020clg400-1
foreach f {sdp_ram axis_skid eof_scanner cca_core record_fifo axil_regs frame_guard morph_open3 ccl_top pnr_wrapper} {
    read_verilog -sv $root/rtl/$f.sv
}
synth_design -top pnr_wrapper -mode out_of_context -flatten_hierarchy rebuilt
create_clock -name clk -period 6.667 [get_ports clk]
opt_design
place_design
phys_opt_design
route_design
report_utilization    -file $out/utilization.rpt
report_timing_summary -file $out/timing_summary.rpt -max_paths 20
report_power          -file $out/power.rpt
report_ram_utilization -file $out/ram.rpt
write_checkpoint -force $out/post_route.dcp
puts "WNS: [get_property SLACK [get_timing_paths -max_paths 1 -nworst 1 -setup]]"
