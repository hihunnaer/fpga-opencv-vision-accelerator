# v4.0 golden: optimized Huffman tables (libjpeg optimize_coding)

| check | files | byte-exact | modes | with DRI |
|---|---|---|---|---|
| pillow_opt | 1200 | 1200/1200 | 420 300, 422 300, 444 300, gray 300 | 851 |
| opencv_opt | 400 | 400/400 | 420 100, 422 100, 444 100, gray 100 | 288 |
| pillow_std | 200 | 200/200 | 420 50, 422 50, 444 50, gray 50 | 153 |

Optimized vs standard tables over the Pillow optimize set: 1305757 vs 1899960 bytes (31.3 % smaller).

G2 (golden table generator vs libjpeg-turbo C `jpeg_gen_optimal_table`): 12000 distributions, 0 mismatches; 2866 need the Annex K.2 adjustment (unadjusted length > 16, longest 32); 322 drawn distributions skipped because libjpeg rejects lengths > 32. Domain: every table total < 10^9 (huff_opt.py).

Overall: **PASS** (40.5 s)
