# Verification plan (DV testplan: requirement -> check -> method -> status)

Status legend: PLANNED / IN PROGRESS / PASS (with the measured number) / WAIVED (with argument).
This file is updated as the campaign runs; final numbers are in reports/verification_closure.md.

| ID | Requirement (spec ref) | Check | Method(s) | Status |
|---|---|---|---|---|
| R1 | Blob list equals cv2.connectedComponentsWithStats(8) (area, bbox, sum_x, sum_y) | multiset compare | model gate, Verilator volume, pyuvm scoreboard | PASS (10,365 volume frames, 825,483 blobs, 0 mismatches; cv2 front end independent) |
| R2 | Reference model (a) independent of RTL bugs | model == OpenCV on 300 images | golden/gate_model.py | PASS (300 images, 44,691 blobs, 0 mismatches) |
| R3 | Independent oracle (c) | BFS == OpenCV on 1,000 frames | scripts/gate_bfs.py | PASS (1,000 frames, 34,179 blobs) |
| R4 | 3x3 opening equals cv2 MORPH_OPEN incl. borders | 500 masks | golden/gate_model.py, cocotb test_morph | PASS (model: 500/500) |
| R5 | Every small frame correct, no state leak between frames | all 4x4 + 5x4 (+5x5/6x4) frames back-to-back, no reset, vs BFS | Verilator exhaustive | PASS (71.3 M frames: 3x3..5x5, 6x4, 8x3, 7x3, 1x20, 20x1; 0 mismatches) |
| R6 | Exact label allocation / blob order / labels_used | ordered compare vs model | tb/core unit, pyuvm scoreboard | PASS (core unit 1,200 frames; pyuvm 2,376 frames) |
| R7 | STALL_CYCLES equals model prediction | per-frame compare | tb/core unit, Verilator volume | PASS (10,350/10,350 volume frames equal) |
| R8 | Overflow marks frame invalid, never silent; next frame correct | 1024x64 spacing-2 lattice | Verilator volume, pyuvm, SVA cover, formal ovf8/two4 | PASS (16,384-label lattice + exact 4,095/4,096 capacity) |
| R9 | Framing errors: early/late EOL, mid-frame SOF, stray beats; exactly one marker per accepted frame | malformed-frame injection | cocotb frame_guard, Verilator random, SVA a_marker_le_start/a_one_in_flight | PASS (cocotb 8 tests; 340+ aborted frames in random) |
| R10 | AXI4-Stream stability on both streams | concurrent SVA | a_s_stable, a_m_stable, a_rec_stable | PASS (0 failures) |
| R11 | MT[l] <= l on every MT write; FT writes only to roots; window registers are roots | SVA + formal | a_mt_le, a_ft_root, a_window_roots; formal P1/P2 | PASS in simulation; formal BMC PASS (depth 108/116), PDR inconclusive (see formal.md) |
| R12 | No record emitted twice per frame | SVA + formal | a_emit_once | PASS |
| R13 | Area conservation (MIN_AREA=0) | formal aux counter | formal P3 | BMC PASS (ovf8/two4); see formal.md |
| R14 | Liveness: bounded stall bursts, scan terminates, input eventually accepted | aux counters | a_stall_bounded, a_scan_live, a_in_live | PASS (bounds corrected after review: find depth unbounded) |
| R15 | Functional coverage closure on MAX_LABELS=256 build | cocotb-coverage bins | pyuvm, >=3 seeded tests | PASS (73/73 bins, 6 runs) |
| R16 | MIN_AREA filter, POLARITY/THRESH/MASK_MODE/MORPH_EN config paths | directed + random | pyuvm, Verilator volume | PASS |
| R17 | AXI4-Lite register map, W1C STATUS, VERSION | directed | pyuvm AXI agent, harness --regtest | PASS |
| R18 | Test-suite strength | >=95% of non-equivalent mutants killed | mutation kill matrix | PASS (80 mutants, 72/72 non-equivalent killed) |
| R19 | Code coverage | line >=98%, toggle >=90% | Verilator coverage build | PASS (line 98.23 %, toggle 92.58 %) |
| R20 | Implementation | DP16KD 35+-5, LUT4 < 6k, 75 MHz on 5 seeds, no latches, lint clean | yosys, nextpnr-ecp5 | PASS (34 DP16KD, 2,853 LUT4, 79.7-85.5 MHz x5 seeds; 100 MHz not met) |
| R21 | Stretch: PCB AOI back end (no RTL change) | RTL boxes == cv2 flow; defect recall/classification vs injected ground truth | apps/pcb_aoi/pcb_aoi.py on the Verilator product build | PASS (100 boards, 535 defects, 7 types, 0 false alarms) |
| R22 | rc: live labels <= floor((3W+1)/4) for every image of width W (docs/spec_rc.md 4) | lemma + exact maximisation (DP W<=1024, certificate all W); per-row lemma in the model; SVA a_rc_live_bound; exhaustive with LABEL_CAP = bound; formal R3 | scripts/live_bound_proof.py, golden/gate_model_rc.py, SVA, exhaustive, formal | PASS (DP 1..1024 + certificate; 5,592,970 row checks; 0 overflow at exact capacity; bound reached in RTL: 768) |
| R23 | rc: blob list == cv2 (multiset), record ORDER == completion order of the model, peak, ALLOCS, STALL_CYCLES exact | model gate vs OpenCV, Verilator volume vs OpenCV + model | gate_model_rc.py, scripts/volume_rc.py | PASS (320 images; 10,368 volume frames, 1,839,973 blobs, 0 mismatches; STALL 10,358/10,358) |
| R24 | rc: blob count per frame not limited by label memory (frames up to MAX_W x MAX_W: at most 262,144 blobs at 1024x1024; H <= MAX_W required, SVA a_rc_height), no overflow | 16,384 / 76,800 / 262,144-blob frames | volume_rc, model gate | PASS (0 overflow; marker saturates at 0xFFFF, BLOB_COUNT exact) |
| R25 | rc: every small frame correct, back to back, no reset, incl. exact capacity | exhaustive vs BFS | scripts/exhaustive.py --report reports/exhaustive_rc | PASS (3x3..5x5, 1x20, 20x1; 4x4 cap3, 5x4 cap4, 6x4 cap4; undersized cap2 flagged) |
| R26 | rc: free-list invariants (no alloc while live, live+free==cap, release only unreachable labels, each blob emitted once), stream stability, bounded stalls | concurrent SVA (shadow life cycle) + covers | tb/sva/ccl_sva_rc.sv | PASS (0 failures in all rc runs; covers: reports/coverage_rc) |
| R27 | rc: formal on a small build incl. a complete frame with label reuse | BMC + covers | formal/rc (abc bmc3) | PASS (BMC <=1x3 depth 66 incl. reuse frame, <=2x3 depth 100, <=3x3 depth 110 > step 103 = marker of the longest 3x3 frame; restricted to valid input every cycle, no back-pressure, no aborts); W=4 (the only width where LABEL_CAP=3 is tight) and back-pressure / free environments: UNKNOWN with depth |
| R28 | rc: test-suite strength | >=40 mutants, >=95 % of non-equivalent killed | mutation/run_mutants_rc.py | PASS (54 mutants, 47 killed, 7 argued equivalent: 100 % of non-equivalent; only-killer: directed 4, exh_tight 1, exh_under 2) |
| R29 | rc + iCE40: code coverage of new modules | line >=98 %, toggle >=90 % | scripts/code_coverage_rc_run.sh | line PASS (98.89 %), all 20 rc covers hit; toggle NOT MET (87.42 %; 459 of 584 unhit points are bits of over-wide status counters) |
| R30 | iCE40 UP5K VGA60: P&R at 25.125 MHz, overlay == previous frame's boxes, real-time analysis | nextpnr 5 seeds (no allow-fail) + icetime; Verilator VGA sim | scripts/ice40_build.sh, scripts/ice40_sim.py | PASS (29.11-29.95 MHz; 300-period moving-shapes run: 301 frames, every fed frame has its marker, overlay 300/300 exact, 0 drops, line stall max 70, steady-state FIFO peak 45 of 4,096 (start-up transient 510 in period 0 reported separately); stress patterns flagged) |
