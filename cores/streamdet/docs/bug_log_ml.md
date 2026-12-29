# ML bug log

| # | what | how found | fix |
|---|---|---|---|
| 1 | `global OUT_DIR` declared after `OUT_DIR` was already used as an argparse default in `data.main` → SyntaxError | first import | declare `global` at top of `main` |
| 2 | ONNX graphs built with output `value_info` without a shape were rejected by `onnx.checker` ("Field 'shape' of 'type' is required") | first run of `onnx_check` on a random model | symbolic dims (`[1, C, "H", "W"]`) |
| 3 | activation-scale EMA observer was also active in float mode **during evaluation** (`training or not calibrated`), so every validation pass would have shifted the calibrated scales | code review before the first full training run | observe only when `training and not calibrated` |
| 4 | float32 fake-quant vs integer model: only 88 % of int16 head values bit-identical (max 29 LSB) although detections agreed 99.8 % | `evaluate.py` agreement section | root cause float32 accumulation + `s_in·s_w/s_out` vs `M0/2^s`; added an evaluation-only float64 mode using the exported multipliers → 100 % bit-identical. Both numbers are reported. |
| 5 | `predict_int` cast inputs to float32 while the model had been converted to float64 → dtype error in conv | crash in the new float64 evaluation | cast inputs to the model parameter dtype |
| 6 | training wall time inflated (epoch 42 s → up to 350 s) by concurrent RTL simulations on the same 4 vCPUs | per-epoch timing in the training log, `uptime` load 5–6.5 | not a code bug; documented in ml_notes.md, budget still met (32.6 min) |
