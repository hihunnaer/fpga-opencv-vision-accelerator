# aruco-exact — project specification (as given)

A streaming ArUco fiducial-marker detector whose FPGA front-end (adaptive threshold → border
following → polygon fit → quad filter) produces exactly the candidate quads that OpenCV 5.1.0
(opencv-python-headless 5.1.0.95) produces, so that detected IDs, corners and rejected candidates
equal `cv2.aruco.ArucoDetector(dictionary, DetectorParameters()).detectMarkers(img)` bit-for-bit.

* Hardware: 8-bit gray AXI4-Stream video in (TUSER[0]=SOF on first pixel, TLAST=EOL, raster),
  3 adaptive-threshold windows (3, 13, 23 by default), border following identical to
  cv2.findContours as used by aruco, Douglas–Peucker identical to cv2.approxPolyDP, quad filter;
  output m_axis_cand: one beat per candidate (4 integer corners, window index, contour point
  count); last beat of each frame has TLAST; a count footer is sent even with no candidates.
* Runtime W,H up to MAX_W/MAX_H (default 640x480, reduced to 320x240 with justification if memory does not fit).
* Frame buffer stores per-pixel tracing state (e.g. 2 bits). Rejected (too small / too big)
  contours must still be traced and marked. Per-frame contour and point limits (parameters); overflow
  sets an error flag with a defined degradation behaviour.
* AXI4-Lite CSR: W, H, three window sizes, C, perimeter limits, polygon accuracy, corner distance,
  border distance, window enables; status: frame count, contours, candidates, overflow, stall cycles.
  All configuration takes effect only at SOF (shadowed).
* Driver (Python): grouping, too-close filtering, corner ordering, bit sampling (Otsu), border check,
  dictionary match; outputs (corners, ids, rejected) identical to detectMarkers.
* Acceptance: G1 each golden stage vs OpenCV 0 mismatch (athresh ≥500 images incl. 1x1/1xN/Nx1 and
  fractional C; findContours ≥500 binary images; approxPolyDP ≥10,000 contours; full golden ≥500
  scenes). G2 RTL end-to-end ≥100 frames, random back-pressure on input and output, ≥5 seeds, RTL+driver
  == detectMarkers. G3 stress patterns (spiral, nested, comb, checkerboard, all black/white, 1-px frames,
  markers at edges / close / occluded, overflow). G5 formal: ping-pong never reads the bank being
  written; tracer addresses in range; AXI4-Stream stability of m_axis_cand. G6 verilator -Wall clean,
  yosys check, no latches, line coverage ≥95%. G7 ECP5-85F P&R ≥50 MHz without --timing-allow-fail, ≥3 seeds.
* Toolchain: Yosys 0.33, Icarus 12, Verilator 5.020 subset.
