# Design decisions

## 1. Read the oracle's source, then prove it black-box
OpenCV 5.1.0 source is on public GitHub (tag `5.1.0`), so every rule was taken from
`aruco_detector.cpp`, `contours_truco.cpp`, `approx.cpp`, `convhull.cpp` and then confirmed
black-box against the pip wheel (`tests/g1_oracle.py`). Two things only the source revealed:

* **aruco does not run classic Suzuki–Abe.** `findContours(img, contours, RETR_LIST, CHAIN_APPROX_NONE)`
  *without* a hierarchy output takes the new parallel "TRUCO" fast path. Its pixel states
  are exactly four values (0, 255, 100, 200) → 2 bits/pixel, which became the frame-buffer format.
  The Python binding always asks for a hierarchy and so runs the classic tracer; G1 shows both give
  identical sequences and order on 600 images / 111k contours, and the E2E test confirms
  the TRUCO semantics against `detectMarkers` itself.
* **minDistanceToBorder is applied after grouping**, only to the group leader. A hardware filter on
  border distance would remove candidates that still participate in grouping and change the result,
  so the hardware only *flags* `near_border`; the driver applies the rule. (The spec asked for a border
  filter in HW; this is the one deliberate deviation, see STATUS.md.)

## 2. Doubles without an FPU
approxPolyDP works on integer points; every intermediate (dot/cross products, squared distances
times segment length, < 2^42) is an exact integer held in a double. Only `eps` is a real double.
All three eps comparisons have the form `int ≤ fl(E·L)`. The RTL keeps them exact with a small
sequential binary64 multiplier (RNE, positive normals + zero) and an int→double converter, and
compares the *bit patterns* (positive doubles order like unsigned integers). fp64.py is the integer
model of exactly that datapath; 394,985 operations vs numpy float64, 0 mismatch.

## 3. Early exit in Douglas–Peucker
The clean-up pass advances its index by 2 per removed point, so at most ceil(n/2) points are removed
and n ≥ 10 vertices can never become a quad (n = 9 *can*: removals at i = 0,2,4,6,8). The DP engine
aborts once `written + stacked > 9`; stack depth ≤ 10. (The first version used 8 — an off-by-one in the
argument found by the adversarial review, bug_log #12; no failing input was ever found, but the bound
is now provably safe.) This bounds
the slice stack to registers instead of an n-deep RAM. Proven by argument, checked in G1 (decision
identical to the full algorithm on 36,837 contours).

## 4. Reciprocal multiply for the box mean
`round(S/A)` with A odd = `(S + (A−1)/2) div A`. The common `((S+d)*m)>>16` form is wrong for
k=5..21; per-k constants are searched and verified exhaustively for every S ∈ [0, 255·A]
(scripts/gen_athresh_magic.py); worst multiplier 18 bits → one MULT18X18D per window.

## 5. Memory budget → 320x240 default
State planes: 3 windows × 2 bits × 2 ping-pong sides. At 640x480 that is 3.7 Mbit ≈ the whole
ECP5-85F (208 × 18 kbit). Default MAX_W×MAX_H = 320x240 (72 EBR for the planes); 640x480 is a
parameter change for a larger device or a single-buffer variant (half the frame rate).

## 6. 3×3 neighbourhood in one access
Each plane-side is split into 6 banks: (y mod 3) × (word parity), word = 8 pixels. Rows y−1,y,y+1
hit different row-banks, and words w and w±1 hit different parity banks, so one cycle delivers the
whole Moore neighbourhood. Background/foreground runs are skipped a word at a time during the scan.

## 7. Order is part of the answer
OpenCV's candidate order matters: contours are reversed discovery order, windows are concatenated,
then a *stable* sort by perimeter. The hardware streams per-window discovery order with a sequence
number; the driver reverses. Getting the order wrong changes grouping ties and hence results.

## 8. Back end serialised per frame
ae_polyfit and ae_candmux hold one frame at a time (`backend_busy` gates the ping-pong swap).
This costs the polyfit tail per frame but removes multi-frame bookkeeping and makes the footer
trivially correct. Measured cost is in STATUS.md (frame period vs latency).

## 9. Overflow is a contract, not an accident
MAX_CONTOURS: tracer stops scanning that plane, footer flag set, earlier candidates valid.
MAX_PTS: longer contours rejected (they could never be markers unless max perimeter > MAX_PTS);
the flag is set only when such a contour would have passed the perimeter filter, so a flag means
"a real candidate may be missing" (the first version also flagged long size-rejected contours, which
made ordinary frames look degraded and silently skipped their E2E check — review #2, bug_log #20).
MAX_CONTOURS: flag=1 means "may be incomplete" (exactly MAX_CONTOURS also sets it), flag=0 means exact.
For a 640×480 build MAX_PTS must be ≥ 4·max(W,H)·maxMarkerPerimeterRate/4 = 2560 at the default rate. Both are modelled in the golden front-end and checked by a small-parameter RTL build (G3).
The first default (4095) was too small for real scenes — found by the G2 E2E check (bug_log #4).

## 10. Config shadowing
CSR writes land any time; each frame's config is captured at its SOF beat into a 4-deep FIFO and
popped at that frame's trace start (and a separate pointer for the write side). Two bugs in this
small block were found by the system tests (bug_log #2, #3): timing of "which frame owns which
config" is exactly the kind of thing unit tests miss.

Limits (software contract, review #2): updates are not atomic across registers — the 64-bit rates are two
32-bit writes, so software must finish programming a frame's configuration before that frame's SOF
(a commit bit would remove this; not implemented). Window sizes above MAX_K=23 are clamped to 23
(OpenCV would use them); the driver must not program them.
