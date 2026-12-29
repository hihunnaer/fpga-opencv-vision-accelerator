# Decoder corruption campaign

1000 seeds (first 1); base files w*h <= 1023; watchdog 200000 cycles. Each corrupted file is followed by a good file of the same mode.

- passed: **1000/1000**, hangs 0, timeouts 0, good file pixel-exact 1000/1000
- spec consistency notes: 0 seeds; no-error-but-pixels-differ-from-golden: 0

### By error code

| key | count |
|---|---|
| bad_huffman_table | 9 |
| no_soi | 4 |
| none | 160 |
| syntax | 686 |
| truncated | 61 |
| unsupported | 80 |

### By outcome

| key | count |
|---|---|
| frame:none | 160 |
| frame:truncated | 61 |
| no_frame:bad_huffman_table | 9 |
| no_frame:no_soi | 4 |
| no_frame:syntax | 686 |
| no_frame:unsupported | 80 |

### By corruption kind and outcome

| key | count |
|---|---|
| flip frame:none | 160 |
| flip frame:truncated | 29 |
| flip no_frame:bad_huffman_table | 9 |
| flip no_frame:syntax | 225 |
| flip no_frame:unsupported | 71 |
| trunc frame:truncated | 29 |
| trunc no_frame:no_soi | 4 |
| trunc no_frame:syntax | 367 |
| trunc+flip frame:truncated | 3 |
| trunc+flip no_frame:syntax | 94 |
| trunc+flip no_frame:unsupported | 9 |

### Golden model vs DUT

| key | count |
|---|---|
| golden Corrupt / dut error | 575 |
| golden IndexError / dut error | 143 |
| golden Unsupported / dut error | 86 |
| golden ok / dut error | 29 |
| golden ok / dut no error | 160 |
| golden skipped / dut error | 7 |

