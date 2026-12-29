################################################################################################
# vivado/haar_top.xdc -- timing constraints for the out-of-context haar_top build
#
#   NOT RUN -- to be executed on a Vivado host (Vivado 2024.1); no results are claimed.
#   尚未執行，需在裝有 Vivado 的主機上跑（Vivado 2024.1）；本檔案不宣稱任何結果。
#
# NOT pinned to a board: no PACKAGE_PIN / IOSTANDARD constraints.  haar_top is built out of
# context, so its ports become partition pins, not package pins.
# 未綁定任何開發板：沒有 PACKAGE_PIN / IOSTANDARD 約束。
################################################################################################

# Single clock domain: 100 MHz target (10.0 ns).  Change the period here to probe Fmax.
create_clock -name clk -period 10.000 [get_ports clk]

# I/O timing is not meaningful for a core without a board or a surrounding block design:
# every port other than clk (AXI4-Stream in/out, AXI4-Lite CSR, synchronous rst) is cut so
# that the reports show register-to-register paths only.  In a real Zynq integration these
# ports connect to on-chip AXI interconnect / DMA registers in the same clock domain and are
# timed as internal paths; remove these false paths there.
set_false_path -from [get_ports -filter {DIRECTION == IN && NAME != clk}]
set_false_path -to   [get_ports -filter {DIRECTION == OUT}]
