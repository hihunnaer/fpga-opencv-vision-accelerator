# Rounding ablation (logits vs TFLite BUILTIN_REF, all test images)

| program | variant | mismatching logits | argmax changes |
|---|---|---|---|
| Net-M | contract: CONV double, FC single, float64 scale | 0 / 20000 | 0 |
| Net-M | CONV single rounding | 578 / 20000 | 0 |
| Net-M | FC double rounding | 11 / 20000 | 0 |
| Net-M | both swapped | 582 / 20000 | 0 |
| Net-M | float32 effective scale | 0 / 20000 | 0 |
| Net-W | contract: CONV double, FC single, float64 scale | 0 / 18000 | 0 |
| Net-W | CONV single rounding | 77 / 18000 | 0 |
| Net-W | FC double rounding | 1 / 18000 | 0 |
| Net-W | both swapped | 76 / 18000 | 0 |
| Net-W | float32 effective scale | 0 / 18000 | 0 |
