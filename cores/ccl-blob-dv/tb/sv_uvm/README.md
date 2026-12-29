# tb/sv_uvm — SystemVerilog UVM replay environment

**NOT RUN — 尚未執行，需在 Vivado 主機（Vivado 2024.1 xsim）上跑。** No Vivado exists in the cloud container; nothing
here has been compiled or simulated. It is the SV-UVM counterpart of the pyuvm environment (same class roles, see
docs/pyuvm_vs_sv_uvm.md), reading the same golden-model expectations:

1. In the cloud / any Python env: `python tb/sv_uvm/export_stim.py` -> build/sv_uvm/stim.txt, expect.txt
2. On a Vivado host: `cd build && vivado -mode batch -source ../scripts/vivado/xsim_sva.tcl`
   (also binds tb/sva/ccl_sva.sv, so the concurrent SVA runs in xsim as well).
