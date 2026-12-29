# =====================================================================================
#  NOT RUN — 尚未執行，需在 Vivado 主機 (Vivado 2024.1 xsim) 上跑。
#  Runs the bound concurrent-SVA checker (tb/sva/ccl_sva.sv) with the SystemVerilog UVM stimulus-replay
#  environment in tb/sv_uvm/ (which reads the same stimulus/expected files as the Verilator/pyuvm benches).
#  Usage: cd build && vivado -mode batch -source ../scripts/vivado/xsim_sva.tcl
# =====================================================================================
set root [file normalize [file dirname [info script]]/../..]
set rtl {sdp_ram axis_skid eof_scanner cca_core record_fifo axil_regs frame_guard morph_open3 ccl_top}
set files {}
foreach f $rtl { lappend files $root/rtl/$f.sv }
lappend files $root/tb/sva/ccl_sva.sv
lappend files $root/tb/sv_uvm/ccl_uvm_pkg.sv $root/tb/sv_uvm/tb_top.sv
exec xvlog -sv -L uvm {*}$files
exec xelab -L uvm -debug typical -timescale 1ns/1ps -generic_top MAX_LABELS=256 tb_top -s ccl_uvm_sim
exec xsim ccl_uvm_sim -R -testplusarg UVM_TESTNAME=ccl_replay_test -testplusarg STIM=$root/build/sv_uvm/stim.txt -testplusarg EXP=$root/build/sv_uvm/expect.txt
