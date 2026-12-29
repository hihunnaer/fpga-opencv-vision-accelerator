# v4.0 G2 (RTL): huff_opt table generator == libjpeg-turbo jpeg_gen_optimal_table()

Verilator `rtl/huff_opt.sv`, 12000 distributions (4 per generation run), oracle = the C function via ctypes: **0 mismatches** in BITS / HUFFVAL / code RAM; 2892 distributions need the Annex K.2 adjustment (unadjusted length > 16). Error flag for lengths > 32: OK (6 runs).

Generation cycles for 4 random tables: min 2174, median 55067, max 200222.

Overall: **PASS** (23.4 s)
