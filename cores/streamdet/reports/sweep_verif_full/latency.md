# Detection latency (gate d)

Measured in the Verilator full-system run `stream128` (32 real test frames 128x128 back-to-back,
input offered exactly 1 pixel every F clocks, `m_axis_tready = 1`, trained model, THRESH from
`model/streamdet_int.json`).

* **lines** = index of the input row being accepted when the detection beat leaves `m_axis`
  minus the cell's last input row `8*cell_y+7` (global row count across back-to-back frames).
  Detections of the last frame are emitted after the input has ended; for those only the
  time-based value is defined.
* **lines (time)** = (emission clock - acceptance clock of the EOL beat of row `8*cell_y+7`) / (W*F).
* **vs centre row** (informational, review round 2 N10): the same two measures taken from the
  cell's centre row `8*cell_y+4` instead of its last row (= +3 lines; from the upper centre row
  `8*cell_y+3` it would be +4). The requirement does not name the reference row; the gate uses
  the last input row of the cell (the earliest point at which the cell's pixels are all known),
  the centre-row columns show how much margin a stricter reading leaves.

| F | detections | lines min / mean / max | lines (time) min / mean / max | vs centre row max (rows / time) | cycles max | gate (< 40 lines) |
|---|---|---|---|---|---|---|
| 2 | 88 | 25 / 28.53 / 32 | 25.00 / 28.26 / 31.50 | 35 / 34.50 | 8063 | PASS |
| 8 | 88 | 25 / 28.53 / 32 | 24.70 / 27.97 / 31.20 | 35 / 34.20 | 31951 | PASS |

## Small widths (informational, not part of the gate)

The requirement "< 40 lines" is specified and gated at 128x128 (table above). Latency in
*input lines* grows as W shrinks: L4/L5 need 64*F clocks per grid pixel whatever W is,
which is 64F/(W*F) = 64/W lines per grid pixel (4 lines at W=16, 0.5 at W=128). Measured
here with the same method, runs `lat16` (16x256) and `lat24` (24x256, not a power of two),
3 random frames each, input exactly 1 px / F clocks, tready = 1, THRESH = -32768 (every
local maximum is a detection, so every grid row is sampled). Margin = 40 - max, in lines
and in clocks (1 line = W*F clocks).

| W x H | F | detections | lines (time) min / mean / max | margin to 40 lines | margin [clocks] | < 40 | vs centre row max | < 40 from centre row |
|---|---|---|---|---|---|---|---|---|
| 16 x 256 | 2 | 31 | 34.41 / 41.79 / 42.06 | -2.06 | -66 | **no** | 45.06 | **no** |
| 16 x 256 | 8 | 31 | 31.73 / 39.38 / 39.64 | 0.36 | 46 | yes | 42.64 | **no** |
| 24 x 256 | 2 | 34 | 30.21 / 36.92 / 38.04 | 1.96 | 94 | yes | 41.04 | **no** |
| 24 x 256 | 8 | 34 | 28.47 / 35.32 / 36.43 | 3.57 | 686 | yes | 39.43 | yes |

At W = 16, F = 4 the margin is only a few clocks (table): a few more pipeline clocks anywhere
between the input and m_axis would cross 40 lines there. This is reported, not gated: the
requirement is stated for 128x128. Measured from the cell centre row (column "vs centre row"),
these configurations exceed 40 lines: 16x256 F=2 (45.06), 16x256 F=8 (42.64), 24x256 F=2 (41.04); at such narrow frames the requirement holds only with the last-row reference.
The input register slice added in review round 1 (finding 8) costs 1 clock of latency.

Latency by cell row (time-based lines, mean over detections, 128x128):

| cell_y | F=2 | F=8 |
|---|---|---|
| 0 | - | - |
| 1 | 30.33 (n=3) | 30.04 (n=3) |
| 2 | 27.41 (n=6) | 27.12 (n=6) |
| 3 | 28.68 (n=8) | 28.39 (n=8) |
| 4 | 28.75 (n=10) | 28.45 (n=10) |
| 5 | 27.43 (n=8) | 27.14 (n=8) |
| 6 | 30.66 (n=6) | 30.37 (n=6) |
| 7 | 27.33 (n=6) | 27.04 (n=6) |
| 8 | 27.75 (n=8) | 27.45 (n=8) |
| 9 | 27.90 (n=5) | 27.60 (n=5) |
| 10 | 31.00 (n=2) | 30.70 (n=2) |
| 11 | 27.25 (n=6) | 26.95 (n=6) |
| 12 | 27.16 (n=6) | 26.87 (n=6) |
| 13 | 28.27 (n=9) | 27.98 (n=9) |
| 14 | 28.60 (n=5) | 28.30 (n=5) |
| 15 | - | - |

Data-dependency floor: the peak unit decides cell row r only when head row r+1 is known
(3x3 NMS). Head row r+1 = L4 output row r+1 needs L4 input (pool3) row r+2 -> L3 output rows
<= 2r+5 -> L3 input (pool2) row 2r+6 -> L2 output <= 4r+13 -> L2 input (pool1) row 4r+14 ->
L1 output <= 8r+29 -> input row 8r+30, i.e. **23 lines** after the cell's last row 8r+7. The
measured 25-32 lines add each conv's compute lag (a conv at 100 % utilisation finishes an output
pixel ~one of its own pixel times after its last input arrives) and the peak/formatter pipeline.
The bottom grid row is flushed at frame end without waiting for the next frame.

![latency](latency.png)
