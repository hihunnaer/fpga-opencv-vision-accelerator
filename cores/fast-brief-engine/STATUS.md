# FAST and BRIEF feature engine v3.0

The v3.0 pipeline combines the multiscale keypoint detector and steered descriptors with a [Hamming-distance matcher](docs/spec_v3.md).

## Archived v3.0 results

The original regression passed 58 of 58 checks. The two-level, four-lane pipeline produced 84,116 match records over 245 frames with zero differences from the reference model or OpenCV BFMatcher.

The integrated ECP5 design reached 79.05, 96.91 and 75.87 MHz on speed grade −8. Grade −6 reached 56.66, 74.37 and 52.80 MHz. **All three −6 runs missed the original 75 MHz target.** The release subsequently used 50 MHz for that configuration. The 16-lane timing figures in the [design overview](README.md) apply to the standalone matcher.

## Suite adaptation

To resolve width warnings during host lint, [the round-robin arbiter](rtl/fbe_top_v2.sv) now explicitly zero-extends 2-bit indices to 32 bits for arithmetic and comparisons. This makes the existing unsigned conversion explicit. The timing and regression numbers above predate this change.
