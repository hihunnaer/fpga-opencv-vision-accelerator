# Decoder line coverage (Verilator)

**98.06%** (960/979 annotated line points in rtl/dec + skid_buf) over 1500 runs: quick pixel campaign, directed error / unsupported tests, 500 corruption seeds.

| file | covered | uncovered | % |
|---|---|---|---|
| dec_huff.sv | 141 | 0 | 100.0 |
| dec_huff_cmp.sv | 14 | 0 | 100.0 |
| dec_huff_lut.sv | 31 | 0 | 100.0 |
| dec_idct.sv | 114 | 0 | 100.0 |
| dec_out.sv | 196 | 1 | 99.5 |
| dec_parser.sv | 312 | 9 | 97.2 |
| idct1d.sv | 52 | 6 | 89.7 |
| jpeg_dec_top.sv | 85 | 3 | 96.6 |
| skid_buf.sv | 15 | 0 | 100.0 |

Include files of ROM / helper functions (not counted): std_huff.svh 26/397 (ROM case items: only the slots a DHT-less test file needs are read); zigzag.svh 66/134 (the encoder's zz_of_nat is never called by the decoder)

A point is uncovered when its count is 0; such lines are marked `%000000` in `annotated/`.
