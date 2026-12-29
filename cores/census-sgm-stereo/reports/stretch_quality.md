# Stretch features: quality on RTL output (Motorcycle, finite GT & x >= 64)

`_all` = invalid pixels counted bad (identical mask); `_valid` = on the method's own valid pixels.

| Method | invalid % | bad-2 all | bad-2 valid | bad-1 valid | bad-0.5 valid | RMS valid |
|---|---:|---:|---:|---:|---:|---:|
| MVP (no LR, integer) | 0.0 | 10.3 | 10.3 | 14.79 | 31.95 | 6.07 |
| OpenCV StereoSGBM (5,200,800), its own LR/uniqueness defaults | 3.45 | 10.49 | 7.29 | 9.52 | 17.31 | 5.01 |
| RTL lr1 | 7.3 | 12.52 | 5.63 | 9.57 | 27.49 | 4.24 |
| RTL u10 | 4.2 | 11.77 | 7.9 | 12.06 | 29.56 | 5.17 |
| RTL lr1_u10 | 8.89 | 13.43 | 4.98 | 8.7 | 26.64 | 3.91 |
| RTL lr1_med | 7.3 | 12.34 | 5.43 | 8.08 | 23.2 | 4.14 |
| RTL subpix | 0.0 | 10.18 | 10.18 | 13.79 | 23.73 | 6.07 |
| RTL subpix_med | 0.0 | 9.53 | 9.53 | 12.22 | 18.62 | 5.73 |
| RTL subpix_lr1 | 7.3 | 12.44 | 5.55 | 8.57 | 18.69 | 4.23 |

RTL == golden (pixel mismatches per case): {'lr1': 0, 'u10': 0, 'lr1_u10': 0, 'lr1_med': 0, 'subpix': 0, 'subpix_med': 0, 'subpix_lr1': 0}
