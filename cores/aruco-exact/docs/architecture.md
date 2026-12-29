# aruco-exact — hardware architecture & interface contract

This file is the contract between RTL blocks. Golden models live in `golden/aexact/`
(Python, bit-exact vs OpenCV 5.1.0). Every RTL block is verified against them.

```
 s_axis_video (8b gray, TUSER[0]=SOF, TLAST=EOL)
      |
 [ae_athresh]  3 adaptive-threshold windows (k0,k1,k2 runtime, odd 3..23), BORDER_REPLICATE
      |  1 pixel/clk raster, 3 bits (one per window)
 [ae_fbuf]     ping-pong frame store, 2-bit pixel state per window
      |  (side A written by athresh while side B is traced)
 [ae_tracer] x3   TRUCO/Suzuki border follower (one per window plane)
      |  contour point stream
 [ae_polyfit] x3  point ping-pong RAM -> perimeter test -> Douglas-Peucker (approxPolyDP)
      |           -> clean-up -> 4 pts? convex? min corner dist?   (uses ae_fp64mul)
 [ae_candmux]  merges the 3 candidate streams, emits per-frame footer
      |
 m_axis_cand (192 bit beats, TLAST on footer)
 [ae_csr] AXI4-Lite, shadow registers latched at SOF and carried with the frame
```

## Global RTL rules (all blocks)
* Verilog-2005 / small SystemVerilog subset that **Yosys 0.33, Icarus 12 and Verilator 5.020** all accept:
  no multi-dimensional packed arrays, no `return` in functions, no `import pkg::*`,
  no unpacked-array ports, no concurrent SVA in synthesizable files (immediate asserts only, guarded by
  `` `ifdef FORMAL `` / `` `ifndef SYNTHESIS ``). Flat vectors + `[i*W +: W]`.
* Single clock `clk`, synchronous active-low reset `rst_n`.
* `verilator --lint-only -Wall` must be clean (no waivers unless justified in a comment).
* No latches. Memories written as `reg [W-1:0] mem [0:D-1]` with one synchronous write port and
  synchronous read ports so Yosys infers ECP5 DP16KD (simple dual port; never two write ports).
* File names `rtl/ae_*.v`. Module name = file name.
* Coordinates are unsigned, 16-bit fields in interfaces (`X_W`/`Y_W` = 16 in ports).

## Pixel state encoding (ae_fbuf / ae_tracer), 2 bits
| code | meaning | OpenCV TRUCO value |
|------|---------|--------------------|
| 2'b00 | background | 0 |
| 2'b11 | foreground, unvisited | 255 |
| 2'b01 | visited, outer-right | 100 |
| 2'b10 | visited | 200 |
athresh writes 00/11 only. "nonzero" == code != 00. "> 100" == code[1].

## ae_athresh
Ports:
```
clk, rst_n
cfg_w[15:0], cfg_h[15:0], cfg_k0[4:0], cfg_k1[4:0], cfg_k2[4:0], cfg_idelta (signed [8:0])
   (cfg_* sampled internally at the first pixel of a frame (SOF beat))
s_tdata[7:0], s_tvalid, s_tready, s_tuser (SOF), s_tlast (EOL)
m_valid, m_ready, m_bits[2:0]  (bit i = 1 <=> window i output 255), m_x[15:0], m_y[15:0],
m_sof (first pixel), m_eof (last pixel of frame)
```
Behaviour: m stream is the raster-order binary images of `cv2.adaptiveThreshold(src,255,MEAN_C,
THRESH_BINARY_INV,k,C)` for the three k, with `idelta=floor(C)`: bit = (src - mean <= -idelta),
mean = (S + (k*k-1)/2) div (k*k), S = k x k box sum with clamp-to-edge. Reference:
`golden/aexact/athresh.py`. Runtime k: odd 3..23 (MAX_K=23); reciprocal constants from a small ROM, exact for all S <= 255*k*k.
Bottom/right borders need data the stream does not deliver -> the block generates the replicated
rows/cols itself (input is stalled while it flushes). W>=1, H>=1 (1x1 .. MAX_W x MAX_H).
Input framing: SOF on the first pixel; rows are exactly cfg_w pixels with TLAST on the last.
Framing errors (defined degradation): an SOF beat arriving before W*H pixels were received is held;
the current frame is completed with zero pixels (`err_short_frame` pulse, CSR 0x64 counter) and the
held SOF starts the next frame, which is unaffected. TLAST never affects framing; each beat whose TLAST
differs from (x == W-1) pulses `err_tlast` (CSR 0x68). Extra beats after W*H pixels are dropped.

## ae_fbuf
Two sides x three planes. Plane = 2 bits/pixel, MAX_W x MAX_H. Each plane-side is split into
6 banks: bank = (y mod 3)*2 + (word mod 2), where word = x>>3; a bank word holds 8 pixels
(16 bits; pixel x&7 at bits [2*(x&7)+1 : 2*(x&7)]). Bank address = (y/3)*(MAX_W/16) + (word>>1).
Reading the 2 words {word, word +/- 1} of rows y-1,y,y+1 (6 different banks) gives the whole
3x3 neighbourhood in one access.
* Writer port (athresh side): pixel stream -> packs 8 pixels -> writes the 3 planes of side `wside`.
* Tracer port t (t=0..2): 6 read addresses / 6 read data, 1 word write (bank, addr, data) on side `~wside`.
* Swap: when the writer finished a frame AND all three tracers are idle (done with the previous frame).
  A formal property proves the tracer side never equals the writer side while both are active.

## ae_tracer (one per window)
Port of `golden/aexact/contours.py` (`_scan` + `_trace`), i.e. OpenCV 5.1 contours_truco.cpp single strip.
Image coordinates, out-of-frame neighbours read as background (this is the 1-pixel zero padding).
Output: point stream `p_valid/p_ready, p_x, p_y, p_last` (p_last on the last point of a contour, after the
duplicate-closing point has been removed) — exactly the contour sequences of `trace_all()` in discovery order,
and `f_done` pulse when the frame plane is finished, with contour count.
MAX_CONTOURS (param): when the contour counter of this window reaches MAX_CONTOURS, the tracer stops
scanning the frame (sets ovf_contours); contours already emitted stand. Contract: ovf_contours=0 guarantees
no contour was lost; =1 means the result *may* be incomplete (a window with exactly MAX_CONTOURS contours
also sets it — detecting a further start would need a scan-only pass).

## ae_polyfit (one per window)
Receives the point stream; stores up to MAX_PTS points in a ping-pong point RAM; on p_last runs
`golden/aexact/approx.py: quad_from_contour()` (early_exit=True) and outputs a candidate:
4 corners in approxPolyDP order, npts, seq (contour index in discovery order).
If npts > MAX_PTS the contour is rejected (points not stored); ovf_points is set only if the contour
would have passed the perimeter filter (min_pix ≤ npts ≤ max_pix) — otherwise OpenCV rejects it anyway and
nothing was lost, so ovf_points=1 ⇔ a real candidate may be missing (bug_log #20).
Double arithmetic: `ae_fp64mul` (sequential, RNE, positive normals + zero; results outside the normal
range saturate to min-normal / max-finite, which orders like IEEE against integers unless the IEEE product
is exactly 0 — rates with products in [2^-1074, 2^1024) are exact) and int->double; positive
doubles are compared as unsigned 64-bit integers. Reference: `golden/aexact/fp64.py`.

## m_axis_cand beat (192 bits)
Candidate (tdata[146]=0):
```
[15:0] x0 [31:16] y0 [47:32] x1 [63:48] y1 [79:64] x2 [95:80] y2 [111:96] x3 [127:112] y3
[143:128] npts  [145:144] window index  [146] 0  [147] near_border  [163:148] seq  rest 0
```
Footer (tdata[146]=1, TLAST=1, one per frame, also when there are no candidates):
```
[15:0] candidates in frame  [31:16] contours w0 [47:32] contours w1 [63:48] contours w2
[66:64] ovf_contours[2:0]  [69:67] ovf_points[2:0]  [146] 1  [191:160] frame number
```
Per window, candidates appear in contour discovery order; windows may interleave.
The driver reverses each window's list (OpenCV returns contours in reverse discovery order).
