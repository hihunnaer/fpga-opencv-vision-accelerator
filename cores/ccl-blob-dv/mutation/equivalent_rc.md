# Equivalent mutants of rtl/cca_core_rc.sv (mutation/mutants_rc.py)

A mutant is listed here only if it survived every column AND an argument shows that no input sequence can make its
outputs (record stream, marker, status ports, i_ready / r_valid timing) differ from the original. The lines
`- m<id>: ...` are read by mutation/run_mutants_rc.py into reports/kill_matrix_rc.csv (`equivalent`, `note`).

- m6: `fl_wd = re_mt` instead of `re_c` in S_RE3. The write is enabled only when `complete`, and `complete` requires `re_mt == re_c`, so the written data is identical in every cycle in which a write happens.
- m12: S_RE3 does not clear `fl_empty` when a completed root is pushed back. No allocation can happen between S_RE3 and S_REND (the row-end pass has no pixel accept), and S_REND recomputes `fl_empty <= (rp == new fp)` from the pointers (which already include the push-back), so the flag seen by the next allocation is identical.
- m24: the `vrow ||` override removed from `complete`. In the virtual row the candidates are roots of runs of the last row H-1, so their FT `ymax` is H-1 (mod 2^XB), while `y_fin` = H (mod 2^XB); the two differ for every XB >= 1, so `ymax != y_fin` is already true for every candidate of the virtual row.
- m28: CQ read always enabled in S_RE1. The extra read at slot `ri+1` after the last candidate only changes the CQ output register, which is next consumed in S_RE1 of a later row-end pass, always after a fresh read in S_RE0 (`cq_re = (cq_n != 0)`, and S_RE1 is reached only if `cq_n != 0`); CQ is never written in S_RE1, so there is no read/write collision either.
- m44: `peak` updated with `>=` instead of `>`: the equal case rewrites the same value.
- m45: `peak <= 0` instead of `peak <= n_live` in S_M1. At S_M1 every label is free: after a complete frame the virtual row's S_REND released all pending labels (`fp <= wp`) and every root was completed, after an abort S_INIT/S_INIT2 reset `rp = 0, fp = LABEL_CAP`; so `n_live == 0` in that cycle (asserted every cycle by the SVA `a_rc_live_count` / `a_rc_frame_end`).
- m54: `!eol` removed from `find_next`. On the EOL pixel x = W-1, so `x + 2 < cfg_w` is false and `rawN` is forced to 0, which already makes `find_next` false.
