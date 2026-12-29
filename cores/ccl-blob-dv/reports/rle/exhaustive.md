# Exhaustive frame sweep (Verilator, ccl_top vs C++ BFS oracle)

Every binary WxH frame (MASK_MODE=1, pixel p = bit p of the frame index, raster order, LSB first),
streamed back-to-back without reset; each EOF marker is checked for blob multiset == BFS oracle,
labels_used/overflow == allocation count, blob_count == #records, frame_id mod 256;
FRAME_COUNT/BLOB_COUNT/LABELS_USED/STATUS registers are checked at the end of each process.

| size | frames | mismatches | errors | blobs | cycles | cycles/frame | wall s | frames/s | procs | build | status |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 3x3 | 512 | 0 | 0 | 656 | 24,652 | 48.1 | 0.0 | 91,398 | 4 | build/vl_rle_sva | PASS |
| 3x5 | 32,768 | 0 | 0 | 52,496 | 2,440,684 | 74.5 | 0.2 | 187,465 | 4 | build/vl_rle_sva | PASS |
| 4x4 | 65,536 | 0 | 0 | 103,696 | 4,676,124 | 71.4 | 0.3 | 193,323 | 4 | build/vl_rle_sva | PASS |
| 4x4 ML4 undersized | 65,536 | 0 | 0 | 97,748 | 4,640,234 | 70.8 | 0.2 | 271,791 | 4 | build/vl_rle_u4 | PASS |
| 4x4 fifo4 gap0.2 bp0.5 | 65,536 | 0 | 0 | 103,696 | 4,689,387 | 71.6 | 0.4 | 155,328 | 4 | build/vl_rle_t8 | PASS |
| 4x4 gap0.3 bp0.3 | 65,536 | 0 | 0 | 103,696 | 4,701,153 | 71.7 | 0.3 | 187,791 | 4 | build/vl_rle_sva | PASS |
| 1x20 | 1,048,576 | 0 | 0 | 5,505,024 | 175,636,700 | 167.5 | 12.7 | 82,817 | 4 | build/vl_rle_sva | PASS |
| 20x1 | 1,048,576 | 0 | 0 | 5,505,024 | 66,988,096 | 63.9 | 5.5 | 189,987 | 4 | build/vl_rle_sva | PASS |
| 5x4 | 1,048,576 | 0 | 0 | 1,809,744 | 88,067,932 | 84.0 | 8.1 | 129,940 | 4 | build/vl_rle_sva | PASS |
| 5x4 fifo4 | 1,048,576 | 0 | 0 | 1,809,744 | 88,067,932 | 84.0 | 5.5 | 190,232 | 4 | build/vl_rle_t8 | PASS |
| 7x3 | 2,097,152 | 0 | 0 | 4,033,808 | 171,173,710 | 81.6 | 12.3 | 170,556 | 4 | build/vl_rle_sva | PASS |
| 6x4 | 16,777,216 | 0 | 0 | 31,375,888 | 1,583,014,996 | 94.4 | 112.4 | 149,243 | 4 | build/vl_rle_sva | PASS |
| 6x4 fifo4 gap0.1 bp0.3 | 16,777,216 | 0 | 0 | 31,375,888 | 1,585,175,627 | 94.5 | 82.8 | 202,613 | 4 | build/vl_rle_t8 | PASS |
| 8x3 | 16,777,216 | 0 | 0 | 34,966,800 | 1,497,969,136 | 89.3 | 106.0 | 158,246 | 4 | build/vl_rle_sva | PASS |
| 5x5 | 33,554,432 | 0 | 0 | 62,299,552 | 3,465,181,644 | 103.3 | 239.9 | 139,852 | 4 | build/vl_rle_sva | PASS |
