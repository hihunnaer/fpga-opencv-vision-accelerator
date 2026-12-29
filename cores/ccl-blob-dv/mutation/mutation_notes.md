## Survivor analysis

Eight mutants survive all four mandatory columns (directed, exhaustive4x4, vl_random, sva). They also survive the
pyuvm column, which runs only on those eight. Each one has an equivalence argument. The per-mutant text is in
`mutation/equivalence.json` and in the `note` column of `reports/kill_matrix.csv`.

| kind | mutants | why it cannot be observed |
|---|---|---|
| no-op mutation | m18 | `const0` on a bit that is already constant 0 (`x17 + 17'd2`, bit 0) |
| bit is already in the same OR | m49, m50 | `cnot1` puts `bit7` into `rawN[3]` (or `Lpre[1]`) inside a `!= 0` reduction that already ORs bit 7 |
| dead logic | m77 | `eof_scanner.busy` has no consumer |
| dead register value | m31 | the `f_tgtB` value written on the no-find row-prep path is always overwritten before S_FCHK reads it |
| unused read | m27 | the extra LB reads past the row end land in `lbr` only when `rawN` masks it out (`x+2 >= W`) |
| redundant MT clear | m17 | the scanner clears `MT[l & ~64]`, an already-scanned label. MT[L] is rewritten at allocation before any read |
| self-cancelling toggle | m51 | `u_hiq[51] ^= u_hiq[11]` through the register's own hold path flips once in S_UN3 and back in S_UN4, the only cycle that consumes it. Confirmed with a `$display` probe |

So **0 of the 72 non-equivalent mutants survive**: score 100% (gate >= 95%). No new test was needed.

m51 was first a test-gap candidate. The hypothesis was "a union whose hi component's xmax/sum fields only reach the
record through the merge". I wrote a directed frame family for exactly that case: a tall right block that a bottom
bar joins to a left column, with the bar stopping short of the block. It did not kill m51. The probe then showed the
double flip. The frames were removed again, so the directed column is the stimulus of `tb/core/run_core.py`.

The m17 argument has a design-level corollary. **The eof_scanner's MT/FT clear is functionally redundant**: MT[L]=L
and FT[L]=0 are written whenever L is allocated. No black-box test can observe the clear, so mutations that change
the clear address only towards already-scanned labels (const0 on an address bit) are equivalent. Mutations that send
the clear to a not-yet-scanned label (inv/const1) are killed. That clear is either removable area or a defensive
measure, and it should be documented as such.

## Findings

1. **STALL_CYCLES is only checked by the directed unit test.** Five mutants (m4, m7, m39, m44, m52) are killed
   *only* by `directed`, and every one of them only through a STALL_CYCLES mismatch. They corrupt the stall
   counter or its read-out (`stall_cnt` bit flips, `st_stall_cycles` register bit, the `started && !pixdone`
   counting enable, the `rawC != rawB` prep-find condition, which changes cycle count but not labels). The
   Verilator harness (exhaustive and random) compares blobs, counts and registers against the BFS oracle, but it
   does not compare STALL_CYCLES with `golden/ccl_model.py`. In mutation terms the ccl_top-level environment is
   blind to the performance counter. Suggested fix: let the harness read STALL_CYCLES after each frame in `--file`
   mode, or after each segment, and compare it with the model's `stall_cycles`, at least for frames without
   front-end morphology. The pyuvm scoreboard would benefit from the same check.
2. **Two mutants are caught only by SVA** (m11, m30). m11 corrupts `next_label + 1 == MAXL` (`a_label_cap`).
   m30 corrupts the first-hop compression write (`a_mt_le`). Neither is visible in 200 directed frames or 4,000
   random frames, which shows the value of the invariant assertions. Neither is caught by exhaustive 4x4: a 4x4 frame
   never allocates enough labels for the cap, and never builds a find chain of depth >= 2 for the compression.
3. **Exhaustive 4x4 has no unique kills.** Every one of its 48 kills is also a kill of the random run. It is first
   killer once: m37, a `cnot0` on the `st_blob_count` register path (`sc_blobs` bit 5). The directed unit test
   misses m37 because `core_tb.cpp` checks the marker beats and `st_stall_cycles`, but never the
   `st_blob_count`/`st_labels_used`/`st_overflow` status outputs. The harness catches it through the BLOB_COUNT
   register read. Small gap in the unit TB: compare `st_blob_count`/`st_labels_used` with the marker in
   `core_tb.cpp`. Exhaustive 4x4 cannot reach mutants involving label bits >= 3, overflow, deep find chains or
   wide frames (8 labels max, find depth <= 1).
4. **The SVA kill count is honest only after two fixes to the flow:**
   * The mutant-0 sanity check found that the original `a_scan_live` bound (6*MAX_LABELS+16) fires on the
     **unmutated** RTL under `--random 2000 --seed 2 --stream --bp 0.5`. The checked-in SVA has since been fixed
     (8*MAX_LABELS+16) and is used verbatim.
   * Yosys writes `$pmux` as `casez ... // synopsys parallel_case`, and Verilator `--assert` turns that pragma into
     an assertion of its own. m1, which breaks one-hotness, was first scored as an SVA kill by this
     non-SVA check. The `--assert` build now strips the pragma (no simulation change), and only `tb/sva` labels
     (`a_*`) count. The netlist simulates a non-one-hot `$pmux` as a priority case.
5. **Verilator UNOPTFLAT on cnot mutants.** 13 mutants whose `cnot` control bit lies in the same vector produce a
   false combinational loop warning. Re-running the directed column with `/*verilator split_var*/` on all
   multi-bit wires gave the same kill/survive verdict for all 13.
6. **Formal column:** not run in the final campaign (`--formal` is opt-in). The tool flow works:
   `formal_mutants.py` re-applies a mutant to the 6/16 `-DFORMAL` build by cell type and src, and
   `equiv_check.py` builds a gold/mutant miter for PDR or BMC. But smtbmc on `p1_order` at depth 30 was OOM-killed
   (z3 above 6 GB) next to the concurrent `formal/` runs, so even the mutant-0 sanity check could not complete.
   4 of the 8 survivors (m17, m49, m50, m51) have no 6/16 analogue anyway: the mutated bit does not exist at
   LW=4/FW=37.
