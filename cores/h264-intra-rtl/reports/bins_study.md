# v2.1 study: 2 bins per clock for the residual?

Golden CABAC bins per MB, 2 photos 320x240 all-intra (I4 on), the perf content.

| QP | bins/MB | residual decision | other decision | bypass | terminate | cycles saved/MB, 2 bypass bins/clk | cycles saved/MB, 2 bins/clk for all residual bins |
|---|---|---|---|---|---|---|---|
| 16 | 1078 | 853 | 52 | 172 | 1.0 | <= 86 | <= 513 |
| 28 | 370 | 266 | 45 | 58 | 1.1 | <= 29 | <= 162 |
| 40 | 106 | 63 | 30 | 12 | 1.3 | <= 6 | <= 37 |
