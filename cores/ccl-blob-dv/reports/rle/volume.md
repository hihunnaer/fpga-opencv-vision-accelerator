# RLE 2 px/clk volume regression and throughput (rle_top product build, SVA on)

Pass: **PASS**. Runtime 3538.0 s.

## Pass 1: functional (random TVALID gaps / TREADY back-pressure per chunk)

10674 frames, 10679 markers, 917404 blobs; mismatches vs OpenCV 0, vs model (exact order, labels_used, overflow) 0; STALL_CYCLES (labeller work cycles) mismatches 0 of 10659 compared; overflow frames 56 (lattice ok True, next frame ok True, run-capacity frames ok 6/6); malformed ok 20/20; uncompared 0, extra markers 0, unreadable result files 0, harness failures 0.

| set | frames | blobs | bad |
|---|---|---|---|
| after_malformed | 20 | 78 | 0 |
| after_overflow | 1 | 11 | 0 |
| after_runcap | 3 | 41 | 0 |
| capacity_4095 | 1 | 4095 | 0 |
| capacity_4096_overflow | 1 | 0 | 0 |
| deep_chain_k100 | 1 | 1 | 0 |
| deep_chain_k20 | 1 | 1 | 0 |
| deep_chain_k300 | 1 | 1 | 0 |
| gray64 | 1000 | 17371 | 0 |
| malformed1 | 5 | 0 | 0 |
| malformed2 | 5 | 0 | 0 |
| malformed3 | 5 | 0 | 0 |
| malformed4 | 5 | 116 | 0 |
| odd_width | 300 | 72600 | 0 |
| overflow_lattice | 1 | 0 | 0 |
| pcb | 100 | 429 | 0 |
| rand64 | 9000 | 800966 | 0 |
| runcap_4095_L1 | 1 | 4095 | 0 |
| runcap_4095_L2 | 1 | 4095 | 0 |
| runcap_4095_L3 | 1 | 4095 | 0 |
| runcap_4096_L1_overflow | 1 | 0 | 0 |
| runcap_4096_L2_overflow | 1 | 0 | 0 |
| runcap_4096_L3_overflow | 1 | 0 | 0 |
| skimage:cell:minarea20 | 1 | 1 | 0 |
| skimage:cell:morph0 | 1 | 1 | 0 |
| skimage:cell:morph1 | 1 | 1 | 0 |
| skimage:coins:minarea20 | 1 | 26 | 0 |
| skimage:coins:morph0 | 1 | 96 | 0 |
| skimage:coins:morph1 | 1 | 96 | 0 |
| skimage:hubble_deep_field:minarea20 | 1 | 239 | 0 |
| skimage:hubble_deep_field:morph0 | 1 | 1531 | 0 |
| skimage:hubble_deep_field:morph1 | 1 | 1531 | 0 |
| skimage:microaneurysms:minarea20 | 1 | 4 | 0 |
| skimage:microaneurysms:morph0 | 1 | 14 | 0 |
| skimage:microaneurysms:morph1 | 1 | 14 | 0 |
| skimage:page:minarea20 | 1 | 116 | 0 |
| skimage:page:morph0 | 1 | 230 | 0 |
| skimage:page:morph1 | 1 | 230 | 0 |
| skimage:text:minarea20 | 1 | 38 | 0 |
| skimage:text:morph0 | 1 | 143 | 0 |
| skimage:text:morph1 | 1 | 143 | 0 |
| vga | 200 | 4955 | 0 |

## Pass 2: throughput (TVALID = 1, TREADY = 1; every well-formed frame)

10654/10654 frames compared with the cycle model: input stall cycles mismatches 0, accept-span mismatches 0.
Frames accepted at 2 px/clk without a single stall cycle: **6102 / 10654**. Overall 115,080,978 pixels in 144,341,081 accept cycles (first to last beat of each frame) = **0.7973 px/clk**; input stall cycles 86,787,786. (Odd widths carry one padding pixel per row, so their stall-free rate is W/ceil(W/2)/... < 2 px/clk; frame-to-frame gaps for the EOF scan are not included.)

| set | frames | stall-free frames | px/clk (accept span) | max stall cycles in a frame |
|---|---|---|---|---|
| after_malformed | 20 | 20 | 2.0 | 0 |
| after_overflow | 1 | 1 | 2.0 | 0 |
| after_runcap | 3 | 3 | 1.998 | 0 |
| capacity_4095 | 1 | 0 | 1.45 | 3107 |
| capacity_4096_overflow | 1 | 0 | 1.45 | 3107 |
| deep_chain_k100 | 1 | 0 | 0.552 | 40880 |
| deep_chain_k20 | 1 | 1 | 1.9688 | 0 |
| deep_chain_k300 | 1 | 0 | 0.4999 | 410320 |
| gray64 | 1000 | 1000 | 2.0 | 0 |
| odd_width | 300 | 147 | 0.6452 | 301954 |
| overflow_lattice | 1 | 0 | 1.3573 | 15515 |
| pcb | 100 | 100 | 1.9921 | 0 |
| rand64 | 9000 | 4689 | 1.017 | 16076 |
| runcap_4095_L1 | 1 | 0 | 1.45 | 3107 |
| runcap_4095_L2 | 1 | 1 | 2.0 | 0 |
| runcap_4095_L3 | 1 | 1 | 2.0 | 0 |
| runcap_4096_L1_overflow | 1 | 0 | 1.45 | 3107 |
| runcap_4096_L2_overflow | 1 | 1 | 2.0 | 0 |
| runcap_4096_L3_overflow | 1 | 1 | 2.0 | 0 |
| skimage:cell:minarea20 | 1 | 1 | 2.0 | 0 |
| skimage:cell:morph0 | 1 | 1 | 2.0 | 0 |
| skimage:cell:morph1 | 1 | 1 | 2.0 | 0 |
| skimage:coins:minarea20 | 1 | 1 | 2.0 | 0 |
| skimage:coins:morph0 | 1 | 1 | 2.0 | 0 |
| skimage:coins:morph1 | 1 | 1 | 2.0 | 0 |
| skimage:hubble_deep_field:minarea20 | 1 | 1 | 2.0 | 0 |
| skimage:hubble_deep_field:morph0 | 1 | 1 | 2.0 | 0 |
| skimage:hubble_deep_field:morph1 | 1 | 1 | 2.0 | 0 |
| skimage:microaneurysms:minarea20 | 1 | 1 | 2.0 | 0 |
| skimage:microaneurysms:morph0 | 1 | 1 | 2.0 | 0 |
| skimage:microaneurysms:morph1 | 1 | 1 | 2.0 | 0 |
| skimage:page:minarea20 | 1 | 0 | 1.8617 | 2725 |
| skimage:page:morph0 | 1 | 0 | 1.8617 | 2725 |
| skimage:page:morph1 | 1 | 0 | 1.8617 | 2725 |
| skimage:text:minarea20 | 1 | 1 | 2.0 | 0 |
| skimage:text:morph0 | 1 | 1 | 2.0 | 0 |
| skimage:text:morph1 | 1 | 1 | 2.0 | 0 |
| vga | 200 | 122 | 0.6581 | 1678616 |
