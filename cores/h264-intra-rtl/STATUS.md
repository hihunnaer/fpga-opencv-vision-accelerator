# H.264 encoder v2.1

The encoder supports CAVLC and CABAC, I and P pictures, and slices aligned to whole rows of macroblocks.

## Archived v2.1 results

The [system regression](reports/summary.md) compared RTL, the reference encoder and FFmpeg across 73 scenarios and 521 pictures, with zero failures. The [ECP5 implementation](reports/synth_ecp5.md) met 50 MHz on three routing seeds at 54.45, 52.89 and 53.56 MHz.

## Suite verification

FFmpeg 7.1.5 successfully decoded all five [sample streams](samples/), 23 frames in total. The JM reference decoder was not run.

P pictures use integer-pixel motion estimation and one reference frame. The default on-chip reference store supports P pictures up to 176×144. Larger pictures use all-IDR coding. Physical FPGA and Vivado implementation checks remain outstanding.
