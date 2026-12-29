# Formal (SymbiYosys, yosys-0.33 tag; engines smtbmc z3 and abc pdr)

`make formal` runs the jobs in `FORMAL_JOBS` (axil, res, argmax) with `$(SBY)`: either an existing install, or
one built into tools/ from a git clone of the yosys-0.33 tag.

| file | target | properties | engine | result |
|---|---|---|---|---|
| axil.sby | rtl/axil_regs.sv | AXI4-Lite slave: BVALID held until BREADY; RVALID held + RDATA stable until RREADY; OKAY responses; no B/R without an accepted AW+W / AR; no window write while BUSY; ≤ 1 outstanding | smtbmc z3 (BMC depth 24) + abc pdr (unbounded) | PASS |
| res.sby | rtl/result_unit.sv with the top-level ce = !(TVALID && !TREADY) | m_axis_res TVALID held until TREADY, TDATA/TLAST stable while stalled, class index < n, TLAST exactly on beat n (reduced: n_classes ≤ 5) | abc pdr (unbounded) | PASS |
| argmax.sby | rtl/result_unit.sv, as res.sby | beat 0 == lowest index among the maximal int8 logits (numpy.argmax rule), reduced to n_classes ≤ 3 | abc pdr (unbounded) | PASS (~70 s) |
| seq.sby (task pdr; **not** in `make formal`) | rtl/sequencer.sv, one compiler-legal anyconst descriptor (H,W ≤ 5, Cin/Cout ≤ 12, any w_base/p_base), free environment handshakes | S1 ASRAM source address < tensor size (incl. FC and packed conv1); S2 dest address < Ho·Wo·CGo; S3 WSRAM address within [w_base, w_base+NT·KT·8); S4 PSRAM within [p_base, p_base+NT·8); S5 ACC address < Ho·Wo; S6 DESC address < NUM_LAYERS | abc pdr | **bounded only**: no counterexample through pdr frame 40 (42 min, 4 GB cap). A flattened retry (perf counters pruned, 373 flops left) reached frame 27 in 15 min. smtbmc z3 BMC ran out of memory |

Mutants used as non-vacuity checks:
* axil: BVALID dropped without BREADY → FAIL at step 0.
* res: TLAST one beat early → FAIL.
* argmax: the tie rule `>` changed to `>=` (picks the highest index) → FAIL.

Not done:
* argmax for the full n_classes ≤ 16 (pdr did not converge in 25 min).
* The logit payload beats as a formal property. This is covered by simulation: REGTEST packets and every program's logits.
* An unbounded proof of the sequencer address range. The next attempt would be k-induction with strengthening invariants that relate the loop counters to the descriptor geometry.
