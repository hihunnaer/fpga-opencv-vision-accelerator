# Exhaustive frame sweep (Verilator, ccl_top vs C++ BFS oracle)

Every binary WxH frame (MASK_MODE=1, pixel p = bit p of the frame index, raster order, LSB first),
streamed back-to-back without reset; each EOF marker is checked for blob multiset == BFS oracle,
labels_used/overflow == allocation count, blob_count == #records, frame_id mod 256;
FRAME_COUNT/BLOB_COUNT/LABELS_USED/STATUS registers are checked at the end of each process.

| size | frames | mismatches | errors | blobs | cycles | cycles/frame | wall s | frames/s | procs | build | status |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 3x3 | 512 | 0 | 0 | 656 | 25,836 | 50.5 | 0.0 | 115,493 | 4 | build/vl_product_sva | PASS |
| 4x4 | 65,536 | 0 | 0 | 103,696 | 4,997,420 | 76.3 | 0.2 | 257,783 | 4 | build/vl_product_sva | PASS |
| 1x20 | 1,048,576 | 0 | 0 | 5,505,024 | 208,928,988 | 199.3 | 11.2 | 93,995 | 4 | build/vl_product_sva | PASS |
| 20x1 | 1,048,576 | 0 | 0 | 5,505,024 | 84,410,588 | 80.5 | 4.3 | 241,119 | 4 | build/vl_product_sva | PASS |
| 5x4 | 1,048,576 | 0 | 0 | 1,809,744 | 92,096,140 | 87.8 | 4.8 | 218,647 | 4 | build/vl_product_sva | PASS |
| 7x3 | 2,097,152 | 0 | 0 | 4,033,808 | 179,075,244 | 85.4 | 9.6 | 217,958 | 4 | build/vl_product_sva | PASS |
| 6x4 | 16,777,216 | 0 | 0 | 31,375,888 | 1,667,706,988 | 99.4 | 107.1 | 156,688 | 4 | build/vl_product_sva | PASS |
| 8x3 | 16,777,216 | 0 | 0 | 34,966,800 | 1,580,946,028 | 94.2 | 90.0 | 186,514 | 4 | build/vl_product_sva | PASS |
| 5x5 | 33,554,432 | 0 | 0 | 62,299,552 | 3,622,921,692 | 108.0 | 214.2 | 156,688 | 4 | build/vl_product_sva | PASS |
