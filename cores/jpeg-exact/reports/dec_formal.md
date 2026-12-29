# Formal: Huffman table builder + lookup == Annex C decoder

SymbiYosys (`abc bmc3`), tables of up to 256 symbols (8-bit BITS counts; any lengths 1..16, any distribution the parser accepts), every 16-bit window, every table select.

* **A** `formal/fv_huff_build.sv` (BMC depth 37: 16 BITS writes, h_build, 16-cycle build): the table `rtl/dec/dec_huff_lut.sv` hands to the lookup == the Annex C formulas (`formal/fv_huff_spec.svh`).
* **B** `formal/fv_huff_cmp.sv` (combinational): `rtl/dec/dec_huff_cmp.sv` on those tables == the Annex C decoder (codes of length L are first(L) .. first(L)+BITS[L]-1 with HUFFVAL indices cum[L-1] ..): same found / length / index, and at most one length matches.

A's conclusion is B's assumption, so builder + lookup == Annex C decoder. The one-piece BMC (`formal/fv_huff_lut.sv`, per-symbol reference) did not finish in hours; that harness is kept as a Verilator simulation cross-check (`-DSIM`, random tables x windows).

| proof | design | expected | result | seconds |
|---|---|---|---|---|
| A | real RTL | PASS | PASS | 152 |
| B | real RTL | PASS | PASS | 24 |
| A | mutant: builder: valptr - mincode off by one | FAIL | FAIL | 21 |
| A | mutant: builder: maxcode one too large | FAIL | FAIL | 8 |
| B | mutant: lookup: longest instead of shortest match | FAIL | FAIL | 9 |
| B | mutant: lookup: prefix < maxcode instead of <= | FAIL | FAIL | 7 |
| B | mutant: lookup: HUFFVAL index off by one | FAIL | FAIL | 27 |

Overall: **PASS**. Inputs are constants and BMC covers the whole write + build sequence, so the check is exhaustive within the stated contract.
