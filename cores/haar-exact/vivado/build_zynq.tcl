################################################################################################
# vivado/build_zynq.tcl -- out-of-context synthesis + implementation of haar_top on a Zynq-7020
#
#   NOT RUN -- to be executed on a Vivado host (Vivado 2024.1); no results are claimed.
#   尚未執行，需在裝有 Vivado 的主機上跑（Vivado 2024.1）；本檔案不宣稱任何結果。
#
#   This script was written on a machine without Vivado and has never been executed.  Expect
#   to fix small Tcl/attribute issues on the first run.  The repository's measured numbers come
#   from the open-source ECP5 flow (syn/, Yosys + nextpnr), not from this script.
#   此腳本在沒有安裝 Vivado 的環境撰寫，從未實際執行；第一次跑時可能需要修正小問題。
#   專案中的實測數據來自開源 ECP5 流程（syn/，Yosys + nextpnr），不是來自本腳本。
#
# Usage (from the repository root):
#   vivado -mode batch -source vivado/build_zynq.tcl
#   vivado -mode batch -source vivado/build_zynq.tcl -tclargs NENG=4 NCOPY=2 MAX_W=320 MAX_H=240
#
# Arguments (KEY=VALUE, all optional):
#   NENG (4) NCOPY (2) MAX_W (320) MAX_H (240) COEF_AW (13) PART (xc7z020clg400-1)
#   ROM_FILE (<repo>/rtl/gen/cascade_rom.hex, absolute path)  OUT (vivado/reports)
#   IMPL (1: also opt/place/route; 0: synthesis only)
#
# Not pinned to a board: the design is synthesised out of context (no I/O buffers, no package
# pins).  It is a resource / timing estimate of the accelerator core only; integrating it with
# the Zynq PS (AXI4-Lite CSR + AXI-Stream DMA) needs a block design that is not part of this repo.
# 未綁定任何開發板：以 out-of-context 模式合成（無 I/O buffer、無腳位），僅估計加速器核心的
# 資源與時序；與 Zynq PS（AXI4-Lite + AXI-Stream DMA）的整合需要另外的 block design。
################################################################################################

set script_dir [file dirname [file normalize [info script]]]
set repo       [file normalize [file join $script_dir ..]]

# ---------------------------------------------------------------- arguments
array set P [list \
  NENG     4 \
  NCOPY    2 \
  MAX_W    320 \
  MAX_H    240 \
  COEF_AW  13 \
  PART     xc7z020clg400-1 \
  ROM_FILE [file join $repo rtl gen cascade_rom.hex] \
  OUT      [file join $repo vivado reports] \
  IMPL     1 \
]
foreach a $argv {
  if {[regexp {^([A-Z_]+)=(.*)$} $a -> k v]} {
    if {![info exists P($k)]} { error "unknown argument $k" }
    set P($k) $v
  } else {
    error "arguments must be KEY=VALUE, got '$a'"
  }
}
set P(ROM_FILE) [file normalize $P(ROM_FILE)]
if {![file exists $P(ROM_FILE)]} {
  error "ROM file $P(ROM_FILE) not found (run `make rom` first)"
}
set tag   "e$P(NENG)c$P(NCOPY)_$P(MAX_W)x$P(MAX_H)"
set out   [file join $P(OUT) $tag]
file mkdir $out
puts "haar-exact Vivado build: $tag on $P(PART) -> $out"

# ---------------------------------------------------------------- sources
# In-memory project (non-project mode).  All RTL is SystemVerilog; cascade_stage.vh is
# `included from rtl/gen.
set_part $P(PART)
set rtl [lsort [glob -directory [file join $repo rtl] *.sv]]
read_verilog -sv $rtl
read_xdc [file join $script_dir haar_top.xdc]

# ---------------------------------------------------------------- synthesis
# -mode out_of_context: no IBUF/OBUF insertion, so the ~170 AXI port bits do not have to fit
# the 125 user I/Os of the CLG400 package.
# The ROM_FILE string generic is passed with escaped quotes (Verilog string parameter).
synth_design -top haar_top -part $P(PART) -mode out_of_context \
  -include_dirs [list [file join $repo rtl gen] [file join $repo rtl]] \
  -verilog_define SYNTHESIS=1 \
  -generic NENG=$P(NENG) \
  -generic NCOPY=$P(NCOPY) \
  -generic MAX_W=$P(MAX_W) \
  -generic MAX_H=$P(MAX_H) \
  -generic COEF_AW=$P(COEF_AW) \
  -generic [format {ROM_FILE="%s"} $P(ROM_FILE)] \
  -flatten_hierarchy rebuilt

write_checkpoint -force [file join $out post_synth.dcp]
report_utilization                -file [file join $out utilization_synth.rpt]
report_utilization -hierarchical  -file [file join $out utilization_synth_hier.rpt]
report_timing_summary -max_paths 20 -file [file join $out timing_synth.rpt]
# BRAM / DSP inference details (synthesis log also lists the inferred RAMs)
if {[catch {report_ram_utilization -file [file join $out ram_utilization_synth.rpt]} e]} {
  puts "note: report_ram_utilization unavailable: $e"
}

if {!$P(IMPL)} {
  puts "IMPL=0: synthesis only, done."
  return
}

# ---------------------------------------------------------------- implementation
opt_design
place_design
phys_opt_design
route_design

write_checkpoint -force [file join $out post_route.dcp]
report_utilization                -file [file join $out utilization_route.rpt]
report_utilization -hierarchical  -file [file join $out utilization_route_hier.rpt]
report_timing_summary -max_paths 50 -report_unconstrained -file [file join $out timing_route.rpt]
report_clock_utilization          -file [file join $out clock_utilization.rpt]
report_drc                        -file [file join $out drc.rpt]
report_methodology                -file [file join $out methodology.rpt]
report_power                      -file [file join $out power.rpt]

set wns [get_property SLACK [get_timing_paths -max_paths 1 -nworst 1 -setup]]
puts "haar-exact $tag: post-route WNS = $wns ns at the clock in vivado/haar_top.xdc"
puts "reports in $out"
