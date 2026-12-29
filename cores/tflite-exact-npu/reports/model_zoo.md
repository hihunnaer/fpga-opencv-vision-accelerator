# Random-architecture model zoo: RTL (array Variant B) vs TFLite BUILTIN_REF

Random untrained CNNs inside the frozen op set, converted with the same TFLite settings as the
trained nets, 200 random full-range images each (golden/model_zoo.py, scripts/zoo_rtl.py).

| model | architecture | classes | logits | int_ref vs REF | intermediates (mismatch) | RTL vs REF | readback layers | PERF == model | rs range | max abs bias | cycles |
|---|---|---|---|---|---|---|---|---|---|---|---|
| zoo_102 | `in 16x9 conv19s pool conv21s fc8` | 8 | 1600 | 0 | 800 (0) | 0 | 30 (0 bad) | yes | [9, 10] | 195,941 | 4880 |
| zoo_103 | `in 18x13 conv8v fc6 tiny-w` | 6 | 1200 | 0 | 400 (0) | 0 | 10 (0 bad) | yes | [11, 15] | 8,411,623 | 1835 |
| zoo_104 | `in 22x25 conv23v pool conv6s fc13` | 13 | 2600 | 0 | 800 (0) | 0 | 30 (0 bad) | yes | [9, 11] | 156,150 | 9038 |
| zoo_105 | `in 12x20 conv32v pool conv9s conv7s pool fc15r fc10` | 10 | 2000 | 0 | 1400 (0) | 0 | 50 (0 bad) | yes | [7, 10] | 167,021 | 6817 |
| zoo_106 | `in 18x28 conv2v pool conv8s pool fc8r fc12 tiny-w` | 12 | 2400 | 0 | 1200 (0) | 0 | 40 (0 bad) | yes | [9, 12] | 915,796 | 2684 |
| zoo_107 | `in 8x20 conv16s conv14s pool conv3s pool fc6 tiny-w` | 6 | 1200 | 0 | 1200 (0) | 0 | 50 (0 bad) | yes | [8, 14] | 18,143,334 | 7807 |
| zoo_108 | `in 6x25 conv21v pool conv27s pool conv3s fc12` | 12 | 2400 | 0 | 1200 (0) | 0 | 50 (0 bad) | yes | [9, 10] | 222,748 | 4025 |
| zoo_110 | `in 19x27 conv17s pool conv8v pool fc15 tiny-w` | 15 | 3000 | 0 | 1000 (0) | 0 | 40 (0 bad) | yes | [9, 15] | 13,281,390 | 7097 |
| zoo_111 | `in 16x9 conv6s pool conv23s conv4s pool fc17r fc7` | 7 | 1400 | 0 | 1400 (0) | 0 | 50 (0 bad) | yes | [7, 10] | 200,445 | 2733 |
| zoo_112 | `in 10x8 conv28s pool conv4s conv16s pool fc3` | 3 | 600 | 0 | 1200 (0) | 0 | 50 (0 bad) | yes | [8, 9] | 231,192 | 2457 |
| zoo_113 | `in 12x7 conv5v pool conv1s pool conv32s fc6` | 6 | 1200 | 0 | 1200 (0) | 0 | 50 (0 bad) | yes | [8, 9] | 159,120 | 850 |
| zoo_114 | `in 9x22 conv5s conv12s pool conv21s fc14r fc4 tiny-w` | 4 | 800 | 0 | 1200 (0) | 0 | 40 (0 bad) | yes | [8, 15] | 12,597,426 | 9156 |
| zoo_116 | `in 11x9 conv29s conv4s pool fc10` | 10 | 2000 | 0 | 800 (0) | 0 | 30 (0 bad) | yes | [9, 10] | 170,949 | 5021 |
| zoo_117 | `in 9x26 conv6s pool fc3` | 3 | 600 | 0 | 600 (0) | 0 | 20 (0 bad) | yes | [9, 11] | 67,419 | 1175 |
| zoo_118 | `in 14x27 conv31v pool conv2s pool fc2` | 2 | 400 | 0 | 1000 (0) | 0 | 40 (0 bad) | yes | [9, 10] | 225,404 | 6603 |
| zoo_119 | `in 15x27 conv24s pool conv8s pool fc4r fc11` | 11 | 2200 | 0 | 1200 (0) | 0 | 40 (0 bad) | yes | [8, 10] | 167,045 | 6481 |
| zoo_120 | `in 13x25 conv2v pool fc7` | 7 | 1400 | 0 | 600 (0) | 0 | 20 (0 bad) | yes | [8, 10] | 53,107 | 1249 |
| zoo_121 | `in 12x20 conv10s pool conv29s pool fc13 tiny-w` | 13 | 2600 | 0 | 1000 (0) | 0 | 40 (0 bad) | yes | [10, 14] | 11,220,297 | 7270 |
| zoo_122 | `in 25x24 conv6s pool fc4` | 4 | 800 | 0 | 600 (0) | 0 | 20 (0 bad) | yes | [8, 10] | 139,055 | 3011 |
| zoo_123 | `in 6x21 conv2v pool conv12s fc27r fc13` | 13 | 2600 | 0 | 1000 (0) | 0 | 30 (0 bad) | yes | [8, 9] | 128,455 | 2079 |

Refused by the compiler (by design, reported not hidden): 3

* zoo_101 `in 13x27 conv12s pool conv12v conv30s fc27r fc14`: WSRAM overflow: 6528 > 4096 words
* zoo_109 `in 18x18 conv27s pool fc2 tiny-w`: descriptor field range (H, W <= 255, Cin <= 2047, Cout <= 255)
* zoo_115 `in 20x22 conv20s fc4r fc3`: WSRAM overflow: 10608 > 4096 words
