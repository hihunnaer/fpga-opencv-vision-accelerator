# Stretch 5: census 7x7 and D = 128 (RTL output, Motorcycle, P1/P2 = 4/24, 4 paths)

7x7 uses cost = popcount48 >> 1 (0..24), so every datapath width of the 5x5 design is unchanged. bad-2 counts invalid pixels as bad. `x>=64` is the main mask (a D=128 build invalidates x < 128, so 9.5 % of the mask is lost); `x>=128` compares the same pixels.

| build | RTL==golden | bad-2 % (x>=64) | invalid % (x>=64) | bad-2 % (x>=128) |
|---|---|---:|---:|---:|
| 5x5, D=64 | 0 mismatch | 10.3 | 0.0 | 9.82 |
| 7x7 (cost>>1), D=64 | 0 mismatch | 10.14 | 0.0 | 9.61 |
| 5x5, D=128 | 0 mismatch | 18.58 | 9.55 | 9.98 |
| 7x7 (cost>>1), D=128 | 0 mismatch | 18.37 | 9.55 | 9.75 |
