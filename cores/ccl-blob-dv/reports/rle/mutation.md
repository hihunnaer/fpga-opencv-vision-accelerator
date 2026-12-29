# Mutation campaign, 2 px/clk run-length RTL (rtl/rle/*.sv, source-level mutants)

80 mutants, 76 killed, 4 argued equivalent (mutation/equivalent_rle.md), score 100.0 % of non-equivalent; surviving non-equivalent: none; not run: none. Reference (m0) passes every column: True. Kill columns: docstring of mutation/run_mutants_rle.py.

| method | killed | only killer of |
|---|---|---|
| exhaustive | 61 | - |
| vl_random | 68 | [50, 74, 75, 77] |
| model | 68 | [3, 16, 17, 52, 79] |
| sva | 43 | [23, 24, 73] |

| # | file | area | mutation | exhaustive | vl_random | model | sva | SVA assertions | equivalent |
|---|---|---|---|---|---|---|---|---|---|
| 1 | cca_rle_core.sv | OVL | head counted as left of the run when it ends exactly at s-1 (diagonal neighbour lost) | killed | killed | killed | survived |  |  |
| 2 | cca_rle_core.sv | OVL | head starting at e+1 not counted as overlapping | killed | killed | killed | survived |  |  |
| 3 | cca_rle_core.sv | OVL | head kept also when it ends exactly at e | survived | survived | killed | survived |  |  |
| 4 | cca_rle_core.sv | OVL | head never kept for the next run | killed | killed | killed | survived |  |  |
| 5 | cca_rle_core.sv | OVL | left test without the +1 (4-connectivity on the left) | killed | killed | killed | survived |  |  |
| 6 | cca_rle_core.sv | OVL | overlap test without the +1 (4-connectivity on the right) | killed | killed | killed | survived |  |  |
| 7 | cca_rle_core.sv | OVL | lo / hi swapped (union by larger root) | killed | killed | killed | killed | a_union |  |
| 8 | cca_rle_core.sv | UF | head label used without a find | killed | killed | killed | survived |  |  |
| 9 | cca_rle_core.sv | UF | union also when the head root equals the run label | killed | killed | killed | killed | a_union |  |
| 10 | cca_rle_core.sv | UF | first overlap takes the raw head label instead of its root | killed | killed | killed | killed | a_L_root |  |
| 11 | cca_rle_core.sv | UF | cached head root not updated to lo after a union | killed | killed | killed | killed | a_hroot |  |
| 12 | cca_rle_core.sv | UF | run label becomes hi after a union | killed | killed | killed | killed | a_L_root |  |
| 13 | cca_rle_core.sv | UF | after a union the head is always advanced | killed | killed | killed | survived |  |  |
| 14 | cca_rle_core.sv | UF | find chase captures f_cur instead of MT[f_cur] (every find ends at once) | killed | killed | killed | killed | a_hroot |  |
| 15 | cca_rle_core.sv | UF | first-hop compression also after one hop | survived | survived | survived | survived |  | yes |
| 16 | cca_rle_core.sv | UF | no path compression | survived | survived | killed | survived |  |  |
| 17 | cca_rle_core.sv | UF | find depth counter wraps instead of saturating | survived | survived | killed | survived |  |  |
| 18 | cca_rle_core.sv | UF | find returns the start label instead of the root | killed | killed | killed | killed | a_hroot |  |
| 19 | cca_rle_core.sv | UF | union writes MT[lo] = hi | killed | killed | killed | killed | a_mt_le |  |
| 20 | cca_rle_core.sv | UF | union result written to FT[hi] | killed | killed | killed | killed | a_ft_root |  |
| 21 | cca_rle_core.sv | UF | FT[hi] not captured in the union | killed | killed | killed | killed | a_merge_nz_un |  |
| 22 | cca_rle_core.sv | UF | after a union the run is always finalised | killed | killed | killed | survived |  |  |
| 23 | cca_rle_core.sv | ALLOC | MT written on an allocation attempt while full | survived | survived | survived | killed | a_mt_le |  |
| 24 | cca_rle_core.sv | ALLOC | run table written for a dropped run | survived | survived | survived | killed | a_pr_order |  |
| 25 | cca_rle_core.sv | ALLOC | full flag one allocation late | killed | killed | killed | killed | a_label_cap |  |
| 26 | cca_rle_core.sv | ALLOC | overflow flag never set | killed | killed | killed | survived |  |  |
| 27 | cca_rle_core.sv | ALLOC | every run is flushed (no allocation) | killed | killed | killed | killed | a_pr_order |  |
| 28 | cca_rle_core.sv | FT | flush overwrites FT[L] with the run | killed | killed | killed | survived |  |  |
| 29 | cca_rle_core.sv | FT | flush merges a stale register instead of FT[L] | killed | killed | killed | killed | a_merge_nz_fl |  |
| 30 | cca_rle_core.sv | FT | run feature word: xmin / xmax swapped | killed | killed | killed | survived |  |  |
| 31 | cca_rle_core.sv | FT | run area without the +1 | killed | killed | killed | killed | a_merge_nz_fl |  |
| 32 | cca_rle_core.sv | FT | merge: xmin takes the larger value | killed | killed | killed | survived |  |  |
| 33 | cca_rle_core.sv | FT | merge: ymax takes the smaller value | killed | killed | killed | survived |  |  |
| 34 | cca_rle_core.sv | FT | merge: empty-first-operand shortcut removed | survived | survived | survived | survived |  | yes |
| 35 | cca_rle_core.sv | FT | extra end-of-row pixel placed at W-2 | killed | killed | killed | killed | a_pr_order |  |
| 36 | cca_rle_core.sv | ROW | head index not advanced | killed-timeout | killed-timeout | killed-timeout | killed | a_hroot |  |
| 37 | cca_rle_core.sv | ROW | head valid also at j == n_prev | killed | killed | killed | killed | a_head_idx |  |
| 38 | cca_rle_core.sv | ROW | cached root kept when the head advances | killed | killed | killed | survived |  |  |
| 39 | cca_rle_core.sv | ROW | first head of a row always valid | killed | killed | killed | killed | a_head_idx |  |
| 40 | cca_rle_core.sv | ROW | run count of the row not reset at the row end | killed | killed | killed | killed | a_hroot |  |
| 41 | cca_rle_core.sv | ROW | head index not reset at the row end | killed | killed | killed | killed | a_head_idx |  |
| 42 | cca_rle_core.sv | ROW | row counter not advanced | killed | killed | killed | killed | a_entry_run |  |
| 43 | cca_rle_core.sv | ROW | run-table bank not swapped | killed | killed | killed | killed | a_hroot |  |
| 44 | cca_rle_core.sv | ROW | first head of a row read from the old bank | killed | killed | killed | killed | a_hroot |  |
| 45 | cca_rle_core.sv | ROW | flushed run not counted in the row | killed | killed | killed | survived |  |  |
| 46 | cca_rle_core.sv | ROW | flushed run not written to the run table | killed | killed | killed | killed | a_hroot |  |
| 47 | cca_rle_core.sv | ROW | extra end-of-row run ignored | killed | killed | killed | survived |  |  |
| 48 | cca_rle_core.sv | ROW | entry without a run treated as a run | killed | killed | killed | survived |  |  |
| 49 | cca_rle_core.sv | ROW | row end of a run entry ignored | killed-timeout | killed-timeout | killed-timeout | killed | a_entry_run |  |
| 50 | cca_rle_core.sv | ROW | aborted flag not set on an abort entry | survived | killed | survived | survived |  |  |
| 51 | cca_rle_core.sv | ROW | head valid not cleared at the frame end | killed | killed | killed | killed | a_head_idx |  |
| 52 | cca_rle_core.sv | CNT | STALL_CYCLES also counts the scan | survived | survived | killed | survived |  |  |
| 53 | cca_rle_core.sv | CNT | labels_used reports next_label | killed | killed | killed | survived |  |  |
| 54 | rle_runs.sv | RUN | open run ends on the high pixel instead of the low one | killed | killed | killed | survived |  |  |
| 55 | rle_runs.sv | RUN | run through b ends on every beat | killed | killed | killed | killed | a_pr_order |  |
| 56 | rle_runs.sv | RUN | second run of a beat dropped | killed | killed | killed | survived |  |  |
| 57 | rle_runs.sv | RUN | sum_x of the run through a adds x+1 | killed | killed | killed | killed | a_entry_run |  |
| 58 | rle_runs.sv | RUN | sum_y misses the pixel x+1 | killed | killed | killed | killed | a_entry_run |  |
| 59 | rle_runs.sv | RUN | closed run ends at x instead of x-1 | killed | killed | killed | killed | a_entry_run |  |
| 60 | rle_runs.sv | RUN | no entry for an end of row without a completed run | killed-timeout | killed-timeout | killed-timeout | killed | a_entry_run |  |
| 61 | rle_runs.sv | RUN | open run carried across the row end | killed | killed | killed | killed | a_entry_run |  |
| 62 | rle_runs.sv | RUN | row counter not reset at the frame end | killed | killed | killed | killed | a_entry_run |  |
| 63 | rle_runs.sv | RUN | open run not cleared on an abort | survived | killed | survived | killed | a_entry_run |  |
| 64 | rle_runs.sv | RUN | run through b starting at a takes start x | killed | killed | killed | killed | a_entry_run |  |
| 65 | rle_runs.sv | RUN | eof bit not masked on abort entries | survived | survived | survived | survived |  | yes |
| 66 | rle_guard.sv | GRD | odd width: padding pixel not masked | killed | killed | killed | killed | a_odd_pad |  |
| 67 | rle_guard.sv | GRD | beats per row = W/2 + 1 for even W | killed | killed | killed | killed-timeout |  |  |
| 68 | rle_guard.sv | GRD | odd-width flag never set | killed | killed | killed | killed | a_entry_run |  |
| 69 | rle_guard.sv | GRD | high pixel threshold >= | survived | killed | killed | survived |  |  |
| 70 | rle_guard.sv | GRD | high pixel mask bit taken from TDATA[9] | killed | killed | killed | survived |  |  |
| 71 | rle_guard.sv | GRD | low pixel thresholded from the high byte | survived | killed | killed | survived |  |  |
| 72 | rle_guard.sv | GRD | last row one row late | killed-timeout | killed-timeout | killed-timeout | killed-timeout |  |  |
| 73 | rle_guard.sv | GRD | SOF accepted while a frame is in flight | survived | survived | survived | killed | a_one_in_flight |  |
| 74 | rle_guard.sv | GRD | stray beats in DROP also flag a framing error | survived | killed | survived | survived |  |  |
| 75 | rle_guard.sv | GRD | WIDTH not clamped to MAX_W | survived | killed | survived | survived |  |  |
| 76 | rle_top.sv | TOP | VERSION override on the wrong address | killed | killed | killed | survived |  |  |
| 77 | rle_top.sv | TOP | MORPH_EN read override missing | survived | killed | survived | survived |  |  |
| 78 | rle_top.sv | TOP | pixels swapped in the skid buffer | killed | killed | killed | killed | a_entry_run |  |
| 79 | rle_top.sv | TOP | run FIFO 2 entries instead of 2^RUN_AW (timing only) | survived | survived | killed | survived |  |  |
| 80 | rle_top.sv | TOP | read overrides not reset (VERSION after reset) | survived | survived | survived | survived |  | yes |
