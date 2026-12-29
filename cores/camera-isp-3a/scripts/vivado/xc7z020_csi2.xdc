# NOT RUN (see xc7z020_csi2.tcl).  Out-of-context constraints for pnr_csi2 on xc7z020clg484-1.
# Targets as in the ECP5 gate: byte_clk 100 MHz (1:8 gearing = 800 Mb/s per lane), ISP clk 74.25 MHz.
create_clock -name byte_clk -period 10.000 [get_ports byte_clk]
create_clock -name clk      -period 13.468 [get_ports clk]
# The two domains only meet in csi2_afifo (gray pointers, 2-FF synchronizers), csi2_gcnt (gray
# counters), the toggle handshakes (frame number, embedded data) and the static CSR configuration.
# No set_clock_groups -asynchronous: it would also remove the bound below, which a gray-coded bus
# needs (all bits must arrive within one destination period).  Datapath-only max delay instead.
set_max_delay -datapath_only -from [get_clocks byte_clk] -to [get_clocks clk] 13.468
set_max_delay -datapath_only -from [get_clocks clk] -to [get_clocks byte_clk] 10.000
