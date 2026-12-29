# mutation/ — mutation-testing campaign for cca_core + eof_scanner

Measures how many injected netlist faults each verification method detects. Results live in
`reports/kill_matrix.csv`, `reports/kill_matrix.png` and `reports/mutation.md`. Mutant netlists and every
build/run log are in `build/mutation/` (not in the repo).

## How to run

```sh
. .venv/bin/activate
python mutation/run_mutants.py --all --jobs 3            # everything, end to end (what `make all` calls)
python mutation/run_mutants.py --all --jobs 3 --formal   # + formal/equivalence stage on survivors (memory-heavy)
```

`--all` runs: `gen_mutants.py` (only when rtl/ changed) -> mutant 0 sanity -> mutants 1..80 (3 in parallel) ->
`pyuvm_mutants.py` on the survivors (+ m0 sanity) -> [`--formal`: `formal_mutants.py`, `equiv_check.py`] ->
`report.py`. Pieces can also be run alone: `run_mutants.py --ids 3,10-12 [--force]`, `pyuvm_mutants.py --ids 0,17`,
`report.py`.

Runtime on the shared 4-CPU box (3 jobs, load from concurrent pyuvm/formal runs): about 1.5-3 min per mutant for
the simulation columns (dominated by the three Verilator builds), so about 60-75 min for 80 mutants, plus about
15 min for the pyuvm column on 8 survivors. A resumed run with nothing changed only rebuilds the report (plus
pyuvm/formal results that are missing).

## Files

| file | role |
|---|---|
| `gen_mutants.py` | Yosys 0.33: `read_verilog -sv rtl/sdp_ram.sv rtl/eof_scanner.sv rtl/cca_core.sv; chparam MAX_W=64 MAX_LABELS=256; prep -top cca_core` (hierarchical, no flatten, no purge, so the internal names that the SVA bind uses survive). Renames the `$paramod` modules (`rename` + `chtype -map`) and runs `mutate -list 3000 -seed 7 cca_core eof_scanner`, which leaves sdp_ram out. Picks 80 mutants stratified over module (65/35) and mode (inv/const0/const1/cnot0/cnot1), preferring distinct source locations, and writes them to `mutants.txt`. Each netlist is `read_rtlil prepped.il; mutate ...; write_verilog -noattr`, with `#(parameter ...)` added back to the `cca_core`/`eof_scanner` headers so `ccl_top` and the SVA `bind` still elaborate. |
| `mutants.txt` | The mutation list. Mutant id = line number (comment lines excluded). |
| `run_mutants.py` | Per mutant it builds `core` (cca_core + tb/core/core_tb.cpp), `top` (ccl_top harness) and `top_sva` (`--assert` plus the checked-in tb/sva/ccl_sva.sv, verbatim). It then runs the four mandatory columns (below) and writes `m<id>/result.json`. |
| `run_core_mut.py` | Same stimulus and checks as `tb/core/run_core.py` (200 frames; exact blob order, labels_used, overflow, frame_id, STALL_CYCLES) on a given executable. |
| `formal_mutants.py` | Formal column, run only on survivors. Re-applies the mutation to the `-DFORMAL` build at 6/16, matching the cell by type + src attribute; if the bit does not exist at the narrower width, the result is `not-run`. Runs the formal/ property sets (p3, p4 BMC as in their .sby; p1, p2 as bounded BMC) with `formal/ccl_formal.sv`. |
| `pyuvm_mutants.py` | pyuvm column on the survivors. Runs tb/pyuvm `DirectedTest` + `RandomTest` (seed 1, Icarus) with the mutant netlist in VERILOG_SOURCES, from a copy of the tb under `build/mutation/pyuvm_root` so the project's coverage runs are not touched. |
| `equiv_check.py` | (`--formal`) Gold/mutant miter on the 6/16 build in the formal/ environment: PDR prove, else BMC; m0 = gold vs gold sanity. |
| `equivalence.json` | Manual equivalence verdicts plus arguments for survivors, keyed by the mutate line (stable while the RTL is unchanged; after an RTL change, survivors show up as unanalysed). |
| `mutation_notes.md` | Survivor analysis and findings, appended to `reports/mutation.md`. |
| `report.py` | Builds the CSV, the heatmap and `reports/mutation.md`. Merges `equivalence.json` (survivor verdicts) and `mutation_notes.md` (survivor analysis text). |

## Kill columns

| column | run | killed when |
|---|---|---|
| directed | `run_core_mut.py`: cca_core alone, 200 frames, seed 1, random valid gaps / r_ready | any mismatch vs golden model incl. STALL_CYCLES; TB idle watchdog = killed-timeout |
| exhaustive4x4 | `harness --exhaustive 4 4` (65,536 frames back-to-back vs BFS) | mismatch/error; harness watchdog or wall timeout (90 s) = killed-timeout |
| vl_random | `harness --random 2000` seed 1 (gap 0.2, bp 0.3, malformed 0.1) and seed 2 (`--stream`, gap 0.1, bp 0.5, malformed 0.05) | either run fails |
| sva | the three harness runs above on the `--assert` build | an assertion fires (assertion labels recorded); a hang = killed-timeout. Scoreboard-only failures of this build are recorded in `sva_build_scoreboard_mismatch`, not counted as SVA kills |
| pyuvm | `pyuvm_mutants.py` (survivors of the 4 columns only) | either test fails; a hang (wall timeout) = killed-timeout |
| formal | `formal_mutants.py` (survivors only, `--formal`) | any BMC assertion failure; `not-run` when there is no 6/16 analogue or without `--formal` |

The `--assert` build strips `// synopsys parallel_case` from the netlist copy it compiles. Verilator would otherwise
turn the pragma into its own assertion, which is not an SVA kill (m1 was scored that way before). Only `a_*` labels
of tb/sva count.

Mutant 0 (the unmutated netlist) must pass every column. `run_mutants.py` aborts if it does not.

## Re-runnability / staleness

`python mutation/run_mutants.py --all` is the single entry point (used by `make all`). It hashes the inputs:
* rtl/ + harness/core TB/golden model/generator changed since the last campaign -> all `m<id>` dirs are dropped and
  the mutants are regenerated from the current RTL (ids are not stable across RTL edits), mutant-0 sanity re-run;
* only `tb/sva/ccl_sva.sv` changed -> only the SVA column (assert build + 3 runs) is redone per mutant;
* nothing changed -> resumes (finished mutants are skipped).
`build/mutation/campaign_meta.json` records hashes, survivors and per-stage runtimes.

The SVA column uses the checked-in `tb/sva/ccl_sva.sv` verbatim. (History: an earlier version of that file had
`a_scan_live < 6*MAX_LABELS+16`, which fired on the *unmutated* RTL with `--random 2000 --seed 2 --stream --bp 0.5`
at MAX_LABELS=256 -- an emitting label costs CHK+DEC+5 beats = 7 cycles -- found by the mutant-0 sanity check;
the checked-in file now uses 8*MAX_LABELS+16.)
