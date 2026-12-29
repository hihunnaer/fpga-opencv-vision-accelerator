# Unit tests (tests/unit/run_unit.sh)

Vectors: engine vectors: 4000 windows -> build/unit/engine_vectors.txt

```
  real candidates: 578438, full exit histogram [328496, 122372, 57074, 34497, 14683, 8576, 4827, 3047, 1484, 1199, 522, 362, 450, 162, 75, 88, 53, 36, 50, 30, 15, 12, 5, 9, 14, 300]
engine vectors: 4000 windows -> build/unit/engine_vectors.txt
  by category/result: [(('flat', 'pass'), 6), (('flat', 'rej'), 877), (('noise', 'pass'), 13), (('noise', 'rej'), 1310), (('real', 'pass'), 379), (('real', 'rej'), 1415)]
  exit histogram: [1450, 473, 473, 211, 188, 101, 87, 68, 68, 62, 60, 60, 61, 62, 60, 52, 50, 33, 46, 29, 16, 13, 8, 12, 17, 240]
  max_stages < 25: 747
```

| run | result | summary |
|---|---|---|
| engine_c1_lat1 | PASS | tb_engine NCOPY=1 seed=11 rom_lat_max=1: windows 4000, done 3765 (pass 370), s0 3869, killed 235 (kill requested 459, killed after s0 104, kill same cycle as done 87), mismatches 0, errors 0, cycles 10026365, rom grants 1533972 (latency hist 1:1533972 2:0 3:0), stalls 1891112 |
| engine_c1_lat3 | PASS | tb_engine NCOPY=1 seed=12 rom_lat_max=3: windows 4000, done 3561 (pass 342), s0 3740, killed 439 (kill requested 800, killed after s0 179, kill same cycle as done 161), mismatches 0, errors 0, cycles 9602617, rom grants 1424687 (latency hist 1:461253 2:479984 3:483450), stalls 1788620 |
| engine_c2_lat1 | PASS | tb_engine NCOPY=2 seed=21 rom_lat_max=1: windows 4000, done 3744 (pass 355), s0 3854, killed 256 (kill requested 480, killed after s0 110, kill same cycle as done 108), mismatches 0, errors 0, cycles 6597446, rom grants 1479087 (latency hist 1:1479087 2:0 3:0), stalls 1181517 |
| engine_c2_lat3 | PASS | tb_engine NCOPY=2 seed=22 rom_lat_max=3: windows 4000, done 3564 (pass 348), s0 3742, killed 436 (kill requested 819, killed after s0 178, kill same cycle as done 165), mismatches 0, errors 0, cycles 6966281, rom grants 1438808 (latency hist 1:421559 2:519585 3:497664), stalls 1241124 |
| rsqrt | PASS | tb_rsqrt seed=1: inputs 200078 (exception values 20, boundary 78, random 200000), outputs 200078, mismatches 0, latency 45 cycles, model vs double->float disagreements in range 0 (outside verified range 0), cycles 316834 |

engine runs: lat1 = ROM response exactly one cycle after the grant (haar_rom_arb contract);
lat3 = in-order response latency 1..3 cycles (stress: exercises the response drop after a flush).
Coverage data: build/cov/unit_*.dat

Unreachable by construction: haar_engine FIFO push+pop with fcnt==2 (the else arm of
`if (fcnt == 2'd1)` in case 2'b11).  rom_req requires fcnt+inflight < 2, so fcnt+inflight <= 2
always (flush/start only lower fcnt); a push needs inflight >= 1, hence fcnt <= 1 at a push,
and a pop needs fcnt != 0.  The response-drop path (drop_cnt decrement) is unreachable with
the 1-cycle haar_rom_arb latency (no request is granted in the flush cycle, so nothing is in
flight after it); it is covered by the lat3 runs only.
