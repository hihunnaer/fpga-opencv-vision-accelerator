# =====================================================================================
#  NOT RUN — 尚未執行，需在 Vivado host (Vivado 2024.1) 上跑。
#  This script has never been executed in the build container (no Vivado there).
#  Nothing in README/STATUS claims results from it.
# =====================================================================================
# Usage (from repo root):  vivado -mode batch -source scripts/vivado/impl_xc7z020.tcl
# Non-project, out-of-context synth/opt/place/route of npu_top on xc7z020clg400-1
# at 100 MHz and 150 MHz. Reports land in build/vivado/<freq>MHz/.
set part xc7z020clg400-1
set top  npu_top
set rtl  [glob rtl/*.sv]
set rtl  [lsearch -all -inline -not -glob $rtl *_bind*]
foreach mhz {100 150} {
    set out build/vivado/${mhz}MHz
    file mkdir $out
    close_project -quiet
    create_project -in_memory -part $part
    read_verilog -sv $rtl
    synth_design -top $top -part $part -mode out_of_context -verilog_define SYNTHESIS
    set period [expr {1000.0 / $mhz}]
    create_clock -name clk -period $period [get_ports clk]
    set_input_delay  -clock clk [expr {$period * 0.2}] [all_inputs]
    set_output_delay -clock clk [expr {$period * 0.2}] [all_outputs]
    opt_design
    place_design
    phys_opt_design
    route_design
    report_utilization       -file $out/utilization.rpt
    report_utilization -hierarchical -file $out/utilization_hier.rpt
    # DSP48E1 mapping of the PE (u8 x s8) and PPU (33 x 31) multipliers:
    report_utilization -cells [get_cells -hier -filter {REF_NAME == DSP48E1}] -file $out/dsp48e1.rpt
    report_timing_summary -max_paths 20 -file $out/timing_summary.rpt
    report_power             -file $out/power.rpt
    write_checkpoint -force  $out/post_route.dcp
}
