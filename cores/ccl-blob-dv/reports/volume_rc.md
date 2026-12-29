# Volume regression, label-recycling top (ccl_top_rc, MAX_W=1024, MAX_LABELS=1024, SVA on, random TVALID/TREADY)

| set | frames | blobs | mismatching frames |
|---|---|---|---|
| after_lattice | 1 | 11 | 0 |
| after_malformed | 20 | 78 | 0 |
| bound_witness_1024 | 1 | 259 | 0 |
| bound_witness_640 | 1 | 169 | 0 |
| deep_chain_k100 | 1 | 1 | 0 |
| deep_chain_k20 | 1 | 1 | 0 |
| deep_chain_k300 | 1 | 1 | 0 |
| gray64 | 1000 | 10024 | 0 |
| lattice_1024x1024_262144 | 1 | 262144 | 0 |
| lattice_1024x64_16384 | 1 | 16384 | 0 |
| lattice_640x480_76800 | 1 | 76800 | 0 |
| malformed1 | 5 | 0 | 0 |
| malformed2 | 5 | 0 | 0 |
| malformed3 | 5 | 110 | 0 |
| malformed4 | 5 | 116 | 0 |
| pcb | 100 | 429 | 0 |
| rand64 | 9000 | 800966 | 0 |
| salt_1024x1024 | 1 | 65464 | 0 |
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
| vga | 200 | 604077 | 0 |

## Many-blob frames

| frame | blobs | marker blob_count (16 bit, saturating) | BLOB_COUNT reg | peak live | bound | ALLOCS | overflow | ok |
|---|---|---|---|---|---|---|---|---|
| lattice_1024x64_16384 | 16384 | 16384 | 16384 | 512 | 768 | 16384 | 0 | True |
| lattice_640x480_76800 | 76800 | 65535 | 76800 | 320 | 480 | 76800 | 0 | True |
| after_lattice | 11 | 11 | 11 | 5 | 768 | 28 | 0 | True |
| lattice_1024x1024_262144 | 262144 | 65535 | 262144 | 512 | 768 | 262144 | 0 | True |
| salt_1024x1024 | 65464 | 65464 | 65464 | 300 | 768 | 83218 | 0 | True |
| bound_witness_1024 | 259 | 259 | 259 | 768 | 768 | 1283 | 0 | True |
| bound_witness_640 | 169 | 169 | 169 | 480 | 480 | 1769 | 0 | True |

Total frames 10368, markers 10373, blobs 1839973; mismatches vs OpenCV 0, vs model (order, peak, allocs, counts) 0; STALL_CYCLES mismatches 0 of 10358 frames (expected 10358 = all frames minus 10 aborted malformed frames); uncompared frames 0, unreadable result files 0, unexpected markers 0; overflow frames 0; SVA/harness failures 0; malformed ok 20/20; max peak live 768 (max peak/bound 1.000); recycled allocations 1881573; records streamed before the frame's last pixel 1789758. Seeds [2000, 2001, 2002, 2003, 2004, 2005, 2006, 2007, 2008, 2009, 2010, 2011, 2012, 2013, 2014, 2015, 2016, 2017, 2018, 2019, 2020, 2021, 2022, 2023, 2024, 2025, 2026, 2027, 2028, 2029, 2030, 2031, 2032, 2033, 2034, 2035, 2036, 2037, 2038, 2039, 2040, 2041, 2042, 2043, 2044, 2045, 2046, 2047, 2048, 2049, 2050, 2051, 2052, 2053, 2054, 2055, 2056, 2057, 2058, 2059, 2060, 2061, 2062, 2063, 2064, 2065, 2066, 2067, 2068, 2069, 2070, 2071, 2072]. Runtime 55.6 s.
