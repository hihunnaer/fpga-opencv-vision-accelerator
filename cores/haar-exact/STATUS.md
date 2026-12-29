# Haar cascade detector v1.0

This release targets OpenCV's default frontal-face Haar cascade. The detector returns raw accepted windows and the driver groups them into final boxes.

## Archived v1.0 results

- The [end-to-end regression](docs/results/g2_summary.md) covered 302 frames, 12,008 raw windows and 634 grouped boxes. All windows, boxes and statistics matched OpenCV. No stream protocol failures occurred.
- The [gate summary](docs/results/summary.md) reports 98.7% line coverage. The two-engine, two-band-copy configuration reached 56.67–58.69 MHz over three ECP5 routing seeds. At 50 MHz, the measured mean of 4.72 million cycles per frame corresponds to 10.6 frames per second.

The four-engine, two-band-copy configuration did not route on the LFE5U-85F. [Other cascades](docs/stretch_cascades.md) were evaluated only in software. These results come from simulation and open-source implementation tools. Vivado and physical board tests remain outstanding.
