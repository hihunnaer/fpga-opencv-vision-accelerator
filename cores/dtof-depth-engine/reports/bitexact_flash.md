# Flash-array mode: dtof_flash_top, FLASH_P lanes (stretch 4)

Result: **PASS** — 612/612 runs, 665,832 depth words, 0 mismatches, 2,578,080 debug-hist words, 0 mismatches, raster check 0 mismatches, 0 violations (wall 54 s).

Stimulus: every scenario case of build/data split column-interleaved into P lanes (scripts/gen_flash_cases.py); golden = golden/dtof_ref.py per lane. Harness: tb/verilator/flash_harness.cpp (seed 0 full speed; seeds > 0 independent random TVALID gaps per lane, random stalls of the P-wide depth TREADY and of each lane's hist TREADY, random AXI-Lite timing); dtof_chk bound into every lane; per-lane AXI-Lite read-back of CNT_FRAMES / CNT_PHOTONS / CNT_PIXELS / ERR_FLAGS / W through the lane select ARADDR[8+].

| P | sets | seeds | cases | runs pass | depth words | mismatches | hist words | mismatches | raster mismatches | violations | read-back ok |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 4 | all | 0 | 145 | 145/145 | 261,032 | 0 | 599,168 | 0 | 0 | 0 | 145/145 |
| 4 | bulk,crlb,emerge,multiframe,pileup | 1 | 85 | 85/85 | 76,712 | 0 | 353,408 | 0 | 0 | 0 | 85/85 |
| 2 | all | 0 | 85 | 85/85 | 76,712 | 0 | 176,704 | 0 | 0 | 0 | 85/85 |
| 8 | all | 0 | 84 | 84/84 | 76,528 | 0 | 698,368 | 0 | 0 | 0 | 84/84 |
| 1 | all | 0 | 86 | 86/86 | 76,904 | 0 | 90,400 | 0 | 0 | 0 | 86/86 |
| 8 | bulk,multiframe,pileup | 2 | 63 | 63/63 | 48,880 | 0 | 526,336 | 0 | 0 | 0 | 63/63 |
| 2 | bulk,multiframe,pileup | 1 | 64 | 64/64 | 49,064 | 0 | 133,696 | 0 | 0 | 0 | 64/64 |

Skipped cases (not splittable): m02 (W=12 not divisible by P=8); m03 (W=1 not divisible by P=2); m03 (W=1 not divisible by P=4); m03 (W=1 not divisible by P=8)
