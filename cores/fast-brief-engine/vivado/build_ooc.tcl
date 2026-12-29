# =============================================================================================
# NOT RUN — must be executed on the Vivado host (Vivado 2024.1); no results are claimed.
# =============================================================================================
# Out-of-context synthesis + implementation of fbe_top for xc7z020clg400-1 at 150 MHz.
#
# Usage (from the repository root):
#   vivado -mode batch -source vivado/build_ooc.tcl -tclargs [PATCH] [FREQ_MHZ]
#   (or vivado/run.sh)
# Outputs: build/vivado/p<PATCH>/  (checkpoints, utilization / timing / power reports)
#
# Notes
#  * OOC mode: no I/O buffers are inserted, ports are not placed; the clock is constrained with
#    an OOC-mode XDC generated below.  Results are block-level only (not a full Zynq system).
#  * Power numbers from report_power are vectorless estimates (default toggle rates) unless a
#    SAIF from simulation is read; treat them as rough.
#  * RTL defines SYNTHESIS for Vivado too (immediate asserts are guarded by `ifndef SYNTHESIS).
# =============================================================================================

set patch  [expr {[llength $argv] > 0 ? [lindex $argv 0] : 25}]
set freq   [expr {[llength $argv] > 1 ? [lindex $argv 1] : 150.0}]
set part   xc7z020clg400-1
set top    fbe_top
set root   [file normalize [file join [file dirname [info script]] ..]]
set outdir [file join $root build vivado "p${patch}"]
file mkdir $outdir
set period [format %.3f [expr {1000.0 / $freq}]]
puts "fbe: PATCH=$patch target=${freq} MHz (period ${period} ns) part=$part"

# ---- sources -------------------------------------------------------------------------------
set srcs {}
foreach f [lsort [glob -nocomplain [file join $root rtl *.sv]]] {
    # skip simulation-only checkers / bind files
    if {[regexp {(_sva|_bind|_chk|_checker|_tb)\.sv$} $f]} { continue }
    lappend srcs $f
}
read_verilog -sv $srcs
set_property include_dirs [list [file join $root rtl]] [current_fileset]

# ---- OOC clock constraint --------------------------------------------------------------------
set xdc [file join $outdir ooc_clk.xdc]
set fh [open $xdc w]
puts $fh "create_clock -name clk -period $period \[get_ports clk\]"
# Inputs/outputs are assumed registered at the block boundary in the surrounding design;
# give them half a period so I/O paths are not ignored entirely.
puts $fh "set_input_delay  -clock clk [expr {$period / 2.0}] \[get_ports -filter {DIRECTION == IN && NAME != clk}\]"
puts $fh "set_output_delay -clock clk [expr {$period / 2.0}] \[all_outputs\]"
close $fh
read_xdc -mode out_of_context $xdc

# ---- synthesis ---------------------------------------------------------------------------------
synth_design -top $top -part $part -mode out_of_context \
    -generic PATCH=$patch -verilog_define SYNTHESIS=1 \
    -flatten_hierarchy rebuilt -directive Default
write_checkpoint -force [file join $outdir post_synth.dcp]
report_utilization    -file [file join $outdir util_synth.rpt]
report_utilization -hierarchical -file [file join $outdir util_synth_hier.rpt]

# ---- implementation ------------------------------------------------------------------------
opt_design
place_design
phys_opt_design
route_design
write_checkpoint -force [file join $outdir post_route.dcp]

report_utilization           -file [file join $outdir util_impl.rpt]
report_utilization -hierarchical -file [file join $outdir util_impl_hier.rpt]
report_timing_summary -delay_type min_max -max_paths 20 -report_unconstrained \
                              -file [file join $outdir timing_summary.rpt]
report_timing -max_paths 10 -sort_by group -file [file join $outdir timing_paths.rpt]
report_power                 -file [file join $outdir power.rpt]
report_ram_utilization       -file [file join $outdir ram.rpt]
report_drc                   -file [file join $outdir drc.rpt]

set wns [get_property SLACK [get_timing_paths -max_paths 1 -nworst 1 -setup]]
set fmax [expr {1000.0 / ($period - $wns)}]
puts [format "fbe: PATCH=%s WNS=%.3f ns  -> Fmax estimate %.1f MHz (target %.1f)" $patch $wns $fmax $freq]
set fh [open [file join $outdir summary.txt] w]
puts $fh [format "patch=%s target_mhz=%.1f wns_ns=%.3f fmax_est_mhz=%.1f" $patch $freq $wns $fmax]
close $fh

# =============================================================================================
# Vitis Vision comparison plan (NOT RUN — no results are claimed)
# =============================================================================================
# Goal: compare this engine's FAST stage against AMD Vitis Vision Library xf::cv::fast
#       (Vitis_Libraries/vision, L1/include/imgproc/xf_fast.hpp) on the same part and clock.
#
# 1. Clone Vitis_Libraries (tag matching 2024.1) on the Vivado host.
# 2. HLS top (vitis_hls 2024.1):
#      void fast_accel(xf::cv::Mat<XF_8UC1,480,640,XF_NPPC1>& in,
#                      xf::cv::Mat<XF_8UC1,480,640,XF_NPPC1>& out, unsigned char thr) {
#        xf::cv::fast<1 /*NMS*/, XF_8UC1, 480, 640, XF_NPPC1>(in, out, thr);
#      }
#    with AXI4-Stream adapters (xf::cv::AXIvideo2xfMat / xfMat2AXIvideo), part xc7z020clg400-1,
#    clock 6.667 ns (150 MHz). csynth + export_design -flow impl (OOC) -> utilization + timing.
# 3. Functional comparison: run C-sim on the same frames used by model/check_fast_vs_cv2.py and
#    diff the corner maps against model/fast_golden.py.  Expected differences to document, not
#    hide: xf::cv::fast outputs a corner *mask* image (no score stream), its NMS/border handling
#    and score definition may differ from OpenCV's; quantify mismatches rather than assume parity.
# 4. Report side by side (same part, same clock, 640x480): LUT/FF/BRAM/DSP, Fmax/WNS, pixels per
#    clock, latency in lines, and keypoint parity vs cv2.  This engine's numbers come from this
#    script (MAX_W should be overridden to 640 for an apples-to-apples BRAM count:
#    add -generic MAX_W=640 -generic MAX_H=480 to synth_design).
# =============================================================================================
