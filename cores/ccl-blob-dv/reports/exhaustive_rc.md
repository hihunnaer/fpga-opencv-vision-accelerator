# Exhaustive frame sweep (Verilator, ccl_top vs C++ BFS oracle)

Every binary WxH frame (MASK_MODE=1, pixel p = bit p of the frame index, raster order, LSB first),
streamed back-to-back without reset; each EOF marker is checked for blob multiset == BFS oracle,
labels_used/overflow == allocation count, blob_count == #records, frame_id mod 256;
FRAME_COUNT/BLOB_COUNT/LABELS_USED/STATUS registers are checked at the end of each process.

| size | frames | mismatches | errors | blobs | cycles | cycles/frame | wall s | frames/s | procs | build | status |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 3x3 | 512 | 0 | 0 | 656 | 41,172 | 80.4 | 0.0 | 41,463 | 4 | build/vl_rc_sva | PASS |
| 4x4 | 65,536 | 0 | 0 | 103,696 | 7,024,926 | 107.2 | 1.2 | 53,415 | 4 | build/vl_rc_sva | PASS |
| 4x4 cap2 undersized | 65,536 | 0 | 0 | 101,368 | 7,005,492 | 106.9 | 0.7 | 93,692 | 4 | build/vl_rc_u4 | PASS |
| 4x4 cap3 | 65,536 | 0 | 0 | 103,696 | 7,020,978 | 107.1 | 0.7 | 92,199 | 4 | build/vl_rc_t4 | PASS |
| 4x4 gap0.3 bp0.3 | 65,536 | 0 | 0 | 103,696 | 7,088,571 | 108.2 | 1.1 | 61,940 | 4 | build/vl_rc_sva | PASS |
| 1x20 | 1,048,576 | 0 | 0 | 5,505,024 | 278,138,956 | 265.3 | 35.8 | 29,256 | 4 | build/vl_rc_sva | PASS |
| 20x1 | 1,048,576 | 0 | 0 | 5,505,024 | 133,697,612 | 127.5 | 20.4 | 51,513 | 4 | build/vl_rc_sva | PASS |
| 5x4 | 1,048,576 | 0 | 0 | 1,809,744 | 128,841,591 | 122.9 | 18.4 | 56,934 | 4 | build/vl_rc_sva | PASS |
| 5x4 cap4 | 1,048,576 | 0 | 0 | 1,809,744 | 128,846,916 | 122.9 | 10.4 | 100,746 | 4 | build/vl_rc_t8 | PASS |
| 6x4 cap4 | 16,777,216 | 0 | 0 | 31,375,888 | 2,325,939,782 | 138.6 | 155.5 | 107,920 | 4 | build/vl_rc_t8 | PASS |
| 5x5 | 33,554,432 | 0 | 0 | 62,299,552 | 4,996,760,927 | 148.9 | 630.6 | 53,208 | 4 | build/vl_rc_sva | PASS |
