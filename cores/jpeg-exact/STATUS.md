# JPEG codec v4.2

Version 4.2 adds DRI and restart markers to the baseline and optimized Huffman encoders. The progressive encoder and baseline decoder remain available.

## Archived v4.2 results

The original release passed all 29 build and verification steps. The [gate summary](reports/summary.md) identifies Pillow 13.0.0 with libjpeg-turbo 3.2.0 as the reference.

- The [restart-interval regression](reports/dri_sim.md) matched the reference on all 120 encoded frames. The RTL decoder also passed all 120 frames and five directed cases passed.
- [ECP5 place and route](reports/ppa.md) measured 75.23, 67.46 and 61.45 MHz for the encoder wrapper. All three seeds met 50 MHz. Only one reached 74.25 MHz.

These figures come from the v4.2 archive. The wrapper uses synthetic inputs and folded outputs. Its timing does not establish end-to-end throughput on a board.
