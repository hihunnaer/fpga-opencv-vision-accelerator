# Inspection transport interface

These adapters define a byte packet for one grayscale frame and a result packet
for [inspection_top](../pipelines/inspection/inspection_top.sv). The integrator
provides the DMA engine, AXI4-Lite transport, memory allocation, cache
synchronization, clocks and reset. This directory performs no device I/O.

```text
TX DMA (8 bits) --> dma_to_video --> inspection_top --> RX DMA (32 bits)
                    TLAST per row    Sobel + CCL        TLAST per result
```

1. Set the same width and height on both RTL blocks. Use
   [vision.hpp](vision.hpp) to program the CCL registers through a caller-supplied
   `write(address, value)` function. Keep dimensions and configuration stable
   until the result packet has drained. Both dimensions must be 3–1024.
2. Arm the receive channel first. The CCL engine can emit records before the
   input packet ends. Provision space for up to
   `4 * (5 * ceil(width/2) * ceil(height/2) + 2)` bytes, or drain incrementally.
3. [pack_gray](dma.py) copies a 2D unsigned-byte image in row-major order,
   omitting stride padding. Send exactly `width * height` bytes with TLAST on
   the final byte. [dma_to_video](dma_to_video.sv) asserts TUSER on the first
   pixel and TLAST on the last pixel of **each row**. It holds one beat and
   propagates READY combinationally. Use a register slice for timing isolation.
   Wider transmit buses need an upstream byte unpacker respecting TKEEP.
4. Receive through the 32-bit TLAST word. Pass just the actual received bytes
   in little-endian order to `decode_components(packet, expected_id=frame_id)`.
   The [CCL format](../cores/ccl-blob-dv/docs/spec_rc.md) uses five words per
   component followed by two footer words. The frame ID wraps every 256 frames.
   The 16-bit footer count saturates, so the decoder derives the full count
   from packet length. Each component gives the top-left corner, size, area
   and coordinate sums. Divide the sums by area to obtain its centroid.

Monitor both `packet_error` and the inspection core's `framing_error`. An early
or missing TLAST at the expected byte, or a beat with invalid dimensions,
latches `packet_error`, suppresses that beat and stops ingress. Discard the
partial result, abort the transaction and synchronously reset both RTL blocks
before restarting. Set a transport timeout for a source that stops sending
before the final byte. The adapter cannot distinguish that from a long pause.

## Verification

Run `bash verification/test_dma.sh` for randomized Icarus Verilog checks of
data order, SOF, EOL, back-pressure, errors and reset recovery. Run
`python3 -m pytest -q tests/test_dma.py` for host packet tests, including a
65,536-component result. These checks exercise the adapter and packet format
in isolation. A physical DMA controller and board remain untested.
