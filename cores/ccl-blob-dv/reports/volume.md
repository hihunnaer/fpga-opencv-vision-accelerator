# Volume & robustness regression (product build, SVA on, random TVALID/TREADY)

| set | frames | blobs | mismatching frames |
|---|---|---|---|
| after_malformed | 20 | 78 | 0 |
| after_overflow | 1 | 11 | 0 |
| capacity_4095 | 1 | 4095 | 0 |
| capacity_4096_overflow | 1 | 0 | 0 |
| deep_chain_k100 | 1 | 1 | 0 |
| deep_chain_k20 | 1 | 1 | 0 |
| deep_chain_k300 | 1 | 1 | 0 |
| gray64 | 1000 | 10024 | 0 |
| malformed1 | 5 | 0 | 0 |
| malformed2 | 5 | 0 | 0 |
| malformed3 | 5 | 0 | 0 |
| malformed4 | 5 | 116 | 0 |
| overflow_lattice | 1 | 0 | 0 |
| pcb | 100 | 429 | 0 |
| rand64 | 9000 | 800966 | 0 |
| skimage:cell:minarea20 | 1 | 1 | 0 |
| skimage:cell:morph0 | 1 | 1 | 0 |
| skimage:cell:morph1 | 1 | 1 | 0 |
| skimage:coins:minarea20 | 1 | 33 | 0 |
| skimage:coins:morph0 | 1 | 96 | 0 |
| skimage:coins:morph1 | 1 | 35 | 0 |
| skimage:hubble_deep_field:minarea20 | 1 | 198 | 0 |
| skimage:hubble_deep_field:morph0 | 1 | 1531 | 0 |
| skimage:hubble_deep_field:morph1 | 1 | 359 | 0 |
| skimage:microaneurysms:minarea20 | 1 | 6 | 0 |
| skimage:microaneurysms:morph0 | 1 | 14 | 0 |
| skimage:microaneurysms:morph1 | 1 | 7 | 0 |
| skimage:page:minarea20 | 1 | 34 | 0 |
| skimage:page:morph0 | 1 | 230 | 0 |
| skimage:page:morph1 | 1 | 88 | 0 |
| skimage:text:minarea20 | 1 | 59 | 0 |
| skimage:text:morph0 | 1 | 143 | 0 |
| skimage:text:morph1 | 1 | 103 | 0 |
| vga | 200 | 6822 | 0 |

Total frames 10365, markers 10370, blobs 825483; mismatches vs OpenCV 0, vs model 0; STALL_CYCLES mismatches 0 of 10350 frames; SVA/harness failures 0; overflow frame ok True, next frame ok True; malformed ok 20/20. Runtime 32.8 s.
