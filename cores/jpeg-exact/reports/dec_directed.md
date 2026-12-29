# Decoder directed tests

64/64 pass

| test | order | ERRCODE (exp) | frames (exp) | next file | golden | Pillow | result |
|---|---|---|---|---|---|---|---|
| dc_table_overfull | idle between | 7 (7) | 0 (0) | exact | Corrupt: bad Huffman table (code space) | error: broken data stream when reading image file | PASS |
| dc_table_overfull | back-to-back | 7 (7) | 0 (0) | exact | Corrupt: bad Huffman table (code space) | error: broken data stream when reading image file | PASS |
| ac_table_overfull | idle between | 7 (7) | 0 (0) | exact | Corrupt: bad Huffman table (code space) | error: broken data stream when reading image file | PASS |
| ac_table_overfull | back-to-back | 7 (7) | 0 (0) | exact | Corrupt: bad Huffman table (code space) | error: broken data stream when reading image file | PASS |
| dc_table_symbol_16 | idle between | 7 (7) | 0 (0) | exact | Corrupt: bad Huffman table (DC symbol > 15) | error: broken data stream when reading image file | PASS |
| dc_table_symbol_16 | back-to-back | 7 (7) | 0 (0) | exact | Corrupt: bad Huffman table (DC symbol > 15) | error: broken data stream when reading image file | PASS |
| unused_bad_table_ok | idle between | 0 (0) | 1 (1) | exact | ok | ok | PASS |
| unused_bad_table_ok | back-to-back | 0 (0) | 1 (1) | exact | ok | ok | PASS |
| gray_sampling_0x19 | idle between | 3 (3) | 0 (0) | exact | Corrupt: bad sampling factors [(1, 9)] | error: broken data stream when reading image file | PASS |
| gray_sampling_0x19 | back-to-back | 3 (3) | 0 (0) | exact | Corrupt: bad sampling factors [(1, 9)] | error: broken data stream when reading image file | PASS |
| gray_sampling_0x50 | idle between | 3 (3) | 0 (0) | exact | Corrupt: bad sampling factors [(5, 0)] | error: broken data stream when reading image file | PASS |
| gray_sampling_0x50 | back-to-back | 3 (3) | 0 (0) | exact | Corrupt: bad sampling factors [(5, 0)] | error: broken data stream when reading image file | PASS |
| gray_sampling_0x22_ok | idle between | 0 (0) | 1 (1) | exact | ok | ok | PASS |
| gray_sampling_0x22_ok | back-to-back | 0 (0) | 1 (1) | exact | ok | ok | PASS |
| dc_symbol_12_runs_out | idle between | 5 (5) | 1 (1) | exact | Corrupt: truncated | ok | PASS |
| dc_symbol_12_runs_out | back-to-back | 5 (5) | 1 (1) | exact | Corrupt: truncated | ok | PASS |
| sof_precision_12 | idle between | 2 (2) | 0 (0) | exact | Unsupported: precision | error: cannot identify image file <_io.BytesIO object at 0x7f596219 | PASS |
| sof_precision_12 | back-to-back | 2 (2) | 0 (0) | exact | Unsupported: precision | error: cannot identify image file <_io.BytesIO object at 0x7f596219 | PASS |
| sof2_progressive | idle between | 2 (2) | 0 (0) | exact | Unsupported: SOF2 | error: broken data stream when reading image file | PASS |
| sof2_progressive | back-to-back | 2 (2) | 0 (0) | exact | Unsupported: SOF2 | error: broken data stream when reading image file | PASS |
| sof9_arithmetic | idle between | 2 (2) | 0 (0) | exact | Unsupported: SOF9 | ok | PASS |
| sof9_arithmetic | back-to-back | 2 (2) | 0 (0) | exact | Unsupported: SOF9 | ok | PASS |
| dri_ok_420 | idle between | 0 (0) | 1 (1) | exact | ok | ok | PASS |
| dri_ok_420 | back-to-back | 0 (0) | 1 (1) | exact | ok | ok | PASS |
| dri_wrong_rst_index | idle between | 5 (5) | 1 (1) | exact | Corrupt: restart marker | ok | PASS |
| dri_wrong_rst_index | back-to-back | 5 (5) | 1 (1) | exact | Corrupt: restart marker | ok | PASS |
| dri_missing_rst | idle between | 5 (5) | 1 (1) | exact | Corrupt: restart marker | ok | PASS |
| dri_missing_rst | back-to-back | 5 (5) | 1 (1) | exact | Corrupt: restart marker | ok | PASS |
| dri_without_rst_markers | idle between | 5 (5) | 1 (1) | exact | Corrupt: restart marker | ok | PASS |
| dri_without_rst_markers | back-to-back | 5 (5) | 1 (1) | exact | Corrupt: restart marker | ok | PASS |
| dqt_16bit | idle between | 2 (2) | 0 (0) | exact | Unsupported: 16-bit DQT | error: cannot identify image file <_io.BytesIO object at 0x7f597134 | PASS |
| dqt_16bit | back-to-back | 2 (2) | 0 (0) | exact | Unsupported: 16-bit DQT | error: cannot identify image file <_io.BytesIO object at 0x7f596219 | PASS |
| cmyk_4_components | idle between | 2 (2) | 0 (0) | exact | Unsupported: components/sampling [(1, 1), (1, 1), (1, 1), (1, 1)] | ok | PASS |
| cmyk_4_components | back-to-back | 2 (2) | 0 (0) | exact | Unsupported: components/sampling [(1, 1), (1, 1), (1, 1), (1, 1)] | ok | PASS |
| ycc_422_ok | idle between | 0 (0) | 1 (1) | exact | ok | ok | PASS |
| ycc_422_ok | back-to-back | 0 (0) | 1 (1) | exact | ok | ok | PASS |
| pillow_progressive | idle between | 2 (2) | 0 (0) | exact | Unsupported: SOF2 | ok | PASS |
| pillow_progressive | back-to-back | 2 (2) | 0 (0) | exact | Unsupported: SOF2 | ok | PASS |
| height_65501 | idle between | 2 (2) | 0 (0) | exact | Unsupported: dimension > 65500 | error: broken data stream when reading image file | PASS |
| height_65501 | back-to-back | 2 (2) | 0 (0) | exact | Unsupported: dimension > 65500 | error: broken data stream when reading image file | PASS |
| height_65535 | idle between | 2 (2) | 0 (0) | exact | Unsupported: dimension > 65500 | error: broken data stream when reading image file | PASS |
| height_65535 | back-to-back | 2 (2) | 0 (0) | exact | Unsupported: dimension > 65500 | error: broken data stream when reading image file | PASS |
| width_2049 | idle between | 2 (2) | 0 (0) | exact | ok | ok | PASS |
| width_2049 | back-to-back | 2 (2) | 0 (0) | exact | ok | ok | PASS |
| no_soi | idle between | 1 (1) | 0 (0) | exact | Corrupt: no SOI | error: cannot identify image file <_io.BytesIO object at 0x7f59620a | PASS |
| no_soi | back-to-back | 1 (1) | 0 (0) | exact | Corrupt: no SOI | error: cannot identify image file <_io.BytesIO object at 0x7f59620a | PASS |
| eoi_in_header | idle between | 3 (3) | 0 (0) | exact | Corrupt: truncated header | error: cannot load this image | PASS |
| eoi_in_header | back-to-back | 3 (3) | 0 (0) | exact | Corrupt: truncated header | error: cannot load this image | PASS |
| scan_truncated | idle between | 5 (5) | 1 (1) | exact | Corrupt: truncated | error: image file is truncated (6 bytes not processed) | PASS |
| scan_truncated | back-to-back | 5 (5) | 1 (1) | exact | Corrupt: truncated | error: image file is truncated (6 bytes not processed) | PASS |
| good_444 | idle between | 0 (0) | 1 (1) | exact | ok | ok | PASS |
| good_444 | back-to-back | 0 (0) | 1 (1) | exact | ok | ok | PASS |
| good_420 | idle between | 0 (0) | 1 (1) | exact | ok | ok | PASS |
| good_420 | back-to-back | 0 (0) | 1 (1) | exact | ok | ok | PASS |
| fill_bytes_ok | idle between | 0 (0) | 1 (1) | exact | ok | ok | PASS |
| fill_bytes_ok | back-to-back | 0 (0) | 1 (1) | exact | ok | ok | PASS |
| zero_length_app_ok | idle between | 0 (0) | 1 (1) | exact | ok | ok | PASS |
| zero_length_app_ok | back-to-back | 0 (0) | 1 (1) | exact | ok | ok | PASS |
| empty_dht_table_ok | idle between | 0 (0) | 1 (1) | exact | ok | ok | PASS |
| empty_dht_table_ok | back-to-back | 0 (0) | 1 (1) | exact | ok | ok | PASS |
| soft_reset_queued | TREADY 100 | None (0) | 3 (3) | exact | - | ok | PASS |
| soft_reset_queued | TREADY bursty | None (0) | 3 (3) | exact | - | ok | PASS |
| soft_reset_queued | TREADY 10 | None (0) | 3 (3) | exact | - | ok | PASS |
| soft_reset_clears_status | - | 0 (0) | 1 (1) | exact | - | ok | PASS |
