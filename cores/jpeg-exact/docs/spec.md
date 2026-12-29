# jpeg-exact specification

## 1. Top level: `jpeg_enc_top` (rtl/jpeg_enc_top.sv)

Single clock `clk`, synchronous active-high reset `rst`.

| Port | Dir | Width | Meaning |
|---|---|---|---|
| `s_axil_*` | slave | 8-bit addr, 32-bit data | AXI4-Lite register bank (aw/w/b/ar/r channels, standard names: awaddr awvalid awready wdata wstrb wvalid wready bresp bvalid bready araddr arvalid arready rdata rresp rvalid rready) |
| `s_axis_tdata` | in | 24 | pixel. Gray: sample in [7:0]. RGB (UG934): G=[7:0], B=[15:8], R=[23:16] |
| `s_axis_tuser` | in | 1 | SOF, on the first pixel of each frame |
| `s_axis_tlast` | in | 1 | EOL, on the last pixel of each line |
| `s_axis_tvalid/tready` | in/out | 1 | handshake |
| `m_axis_tdata` | out | 8 | bytes of the complete .jpg file (SOI ... EOI) |
| `m_axis_tlast` | out | 1 | asserted on the final 0xD9 of each file, nowhere else |
| `m_axis_tvalid/tready` | out/in | 1 | handshake; payload held stable while TVALID && !TREADY |

## 2. Register map (32-bit, byte addresses)

Writes are full-word; `WSTRB` is ignored. Unmapped addresses read 0.

| Addr | Name | Access | Description |
|---|---|---|---|
| 0x00 | ID | RO | 0x4A504758 ("JPGX") |
| 0x04 | VERSION | RO | 0x00010000 |
| 0x08 | CTRL | RW | bit0 enable, bit1 soft_reset (write 1; deferred, see below; reads 0), bits[3:2] MODE (0 = gray, 1 = 4:4:4, 2 = 4:2:0, 3 = reserved: frames are refused with bit12), bit4 OPTIMIZE (v4.0, default 0: optimized Huffman tables, two passes per file, §7), bit5 PROGRESSIVE (v4.1, default 0: progressive file, one pass in, coefficient buffer, §8; overrides OPTIMIZE) |
| 0x0C | WIDTH | RW | 16 bits; frames start only if 1 <= WIDTH <= 2048 |
| 0x10 | HEIGHT | RW | 16 bits; frames start only if 1 <= HEIGHT <= 65500 (libjpeg's JPEG_MAX_DIMENSION) |
| 0x14 | QTAB_SEL | RW | bit0: table 0 (Y) or 1 (Cb/Cr) |
| 0x18 | QTAB_ADDR | RW | 0..63, natural (row-major) order; auto-increments on each QTAB_DATA write |
| 0x1C | QTAB_DATA | WO | bits[7:0] = Q (1..255) written to table QTAB_SEL at QTAB_ADDR |
| 0x20 | STATUS | RO/W1C | bit0 busy (frame in flight or soft reset pending); sticky W1C: bit8 early-EOL (short line), bit9 late-EOL (long line), bit10 missing-SOF, bit11 mid-frame-SOF, bit12 WIDTH/HEIGHT out of range, bit13 OPTIMIZE pass 2 met a symbol without a code (the two copies differed, §7) |
| 0x24 | BYTES_OUT | RO | bytes of the last completed file (SOI..EOI) |
| 0x28 | STALL_CYCLES | RO | cycles of the last frame with s_axis TVALID=1 and TREADY=0 |
| 0x2C | CYCLES | RO | cycles of the last frame, from SOF acceptance to the TLAST beat (OPTIMIZE: from pass 1's SOF) |
| 0x30 | FRAMES | RO | completed files (including error-terminated ones) |
| 0x34 | ERRORS | RO | number of framing/configuration errors detected |
| 0x38 | OPT_CYCLES | RO | v4.0: clocks of the last Huffman table generation (OPTIMIZE) |
| 0x3C | RESTART | RW | v4.2: bits[15:0] restart interval in MCUs (0 = none, reset value). Non-zero: DRI segment and RSTn markers (§9). Latched at frame start; ignored while PROGRESSIVE is set |

* MODE, WIDTH and HEIGHT are shadowed when the SOF pixel is accepted; later writes affect the next frame only.
* Quantization tables are read live by the quantizer and the header emitter, so they must only be written
  between frames. `busy = 0` means no frame is in flight, but an SOF arriving at the input can start one on
  the next cycle; a host that rewrites tables while video may arrive clears `enable` first. Both tables reset
  to all-ones (Q=1); the host must program them.
* `enable = 0`: an SOF pixel is held (TREADY = 0) until `enable` is set; stray non-SOF pixels are dropped
  and flagged as missing-SOF.
* **Soft reset** (CTRL bit1): takes effect only when no frame is in flight (frame guard idle and the last
  file's TLAST accepted); while it is pending, new frames are held off and `busy` reads 1. It resets the whole
  pipeline, the counters (BYTES_OUT, STALL_CYCLES, CYCLES, FRAMES, ERRORS) and the sticky STATUS bits.
  CTRL, WIDTH, HEIGHT, RESTART, QTAB_* and the tables are kept. A soft reset therefore never truncates an output packet.
  The reset also clears the guard's "discard after error" state, so tail pixels of an aborted or refused frame
  that arrive *after* the reset are counted as missing-SOF (bit10).
* **Hard reset** (`rst`): synchronous, must be held for at least 4 clock cycles (the DCT valid pipeline has no
  reset and is flushed by its zero input during reset).

## 3. Frame protocol and errors

* Only one frame is in flight. After the last pixel of a frame is accepted, TREADY stays low for an SOF
  pixel until the file's EOI has been accepted on m_axis.
* **missing SOF**: a pixel arrives while idle without TUSER. It is dropped (TREADY = 1), STATUS bit10 is set
  and ERRORS increments once per run of dropped pixels. Pixels dropped after an error abort do not set it.
* **mid-frame SOF**: TUSER on any pixel other than (0,0) of the current frame (typically: the previous frame
  was cut short and the next one begins). The SOF pixel is **not consumed**: the current frame is aborted
  (bit11) and, after the abort completes, that SOF pixel starts the next frame normally.
* **early EOL**: TLAST on a pixel with x != WIDTH-1 (bit8). **late EOL**: no TLAST on the pixel with
  x == WIDTH-1 (bit9). The offending pixel is dropped.
* **WIDTH/HEIGHT out of range** at SOF (WIDTH = 0 or > 2048, HEIGHT = 0 or > 65500): the frame is refused (no output),
  bit12 is set, ERRORS increments and the frame's pixels are dropped.
* Abort: the frame guard *fills* the remainder of the frame with synthetic zero samples so the whole pipeline
  (strip buffer, DCT, entropy coder, packer) drains and flushes naturally; the file ends with the padded final
  byte and EOI (TLAST). During the fill, non-SOF input pixels are accepted and discarded; an SOF pixel is held
  until the fill and the EOI complete. The error-terminated file is a complete, decodable JPEG; the next good
  frame is byte-identical to Pillow (verified by `scripts/run_protocol.py`).

## 4. Encoding contract

See README / Architecture: libjpeg islow FDCT, rounded division by 8Q (reciprocal
multiply), Annex-K Huffman tables, 0xFF stuffing, 1-padding, Pillow marker layout,
libjpeg edge replication. Colour modes: 4:4:4 (sampling 0x11 for all components) and 4:2:0 (Y 0x22, Cb/Cr 0x11; Pillow's default
RGB save), both
Y uses table 0 and Cb/Cr use table 1 for both quantization and Huffman.

## 5. Throughput

1 sample/clk: gray 1 px/clk, 4:4:4 1 px / 3 clk, 4:2:0 2.25 clk/px (Y blocks 1 read/sample; Cb and Cr
averaged from the same 4 reads in one pass, Cr replayed from a 64-entry buffer). The output is 1 byte/clk, so
any image whose coded rate exceeds 8 bit/sample back-pressures the input.

## 6. 4:2:0 details (libjpeg-turbo behaviour reproduced)

* MCU = 16x16 pixels: Y00, Y01, Y10, Y11, Cb, Cr. Strips are 16 lines in 4:2:0 and 8 lines otherwise.
* Chroma: full-resolution columns are replicated to 2 x 8 x ceil(ceil(W/2)/8); full-resolution rows only to an
  even count; the 2x2 average is (a+b+c+d+bias)>>2 with bias 1 for even and 2 for odd chroma columns; the
  *downsampled* rows are then replicated to the 16-line iMCU (`jcprepct.c`).
* Y blocks beyond ceil(W/8) columns or ceil(H/8) rows inside the last MCU column/row are dummy blocks:
  all-zero AC and the DC of the previous Y block, i.e. coded as DC difference 0 + EOB (`jccoefct.c`).
* Header: the 4:4:4 layout with SOF0 Y sampling 0x22.

## 7. Optimized Huffman tables (v4.0, CTRL.OPTIMIZE)

Output = Pillow `save(..., optimize=True)` / libjpeg-turbo `optimize_coding` byte for byte (gray,
4:4:4, 4:2:0). With OPTIMIZE = 0 nothing changes (same bytes as v3.1).

* **Two passes over the same frame.** The source sends every frame twice (a VDMA re-reads its
  buffer). Pass 1 (first SOF with OPTIMIZE set): the pipeline runs up to `symbol_gen`, every
  Huffman symbol increments its counter, nothing is output. After the frame's last symbol the
  table generator (`rtl/huff_opt.sv`) builds the tables (OPT_CYCLES clocks, ~3k..13k for photos,
  see `reports/opt_perf.md`). Pass 2 (the next SOF): the header carries one generated DHT segment
  per table (DC0, AC0, DC1, AC1; gray: DC0, AC0), and the scan uses the generated codes. A frame
  whose MODE / WIDTH / HEIGHT / RESTART (v4.2) differ from pass 1 starts a new pass 1 instead.
* While a pass is pending, STATUS.busy reads 0 between pass 1 and pass 2 (the encoder waits for
  the second copy). FRAMES counts output files (one per two passes). CYCLES spans both passes.
* If pass 2 meets a symbol pass 1 never counted (the copies differ), STATUS bit13 is set and the
  symbol is coded with length 0: the file is not decodable. The encoder never hangs.
* Counters: 4 tables x 256 symbols x 30 bits (saturating) in one 1024-word RAM. libjpeg's
  algorithm requires each table's total count < 10^9; a frame of at most 2048 x 65535 has
  < 2^29 symbols per table.
* After a hard or soft reset the counters are cleared in 1024 clocks; an OPTIMIZE frame waits for
  that, a normal frame does not.

## 8. Progressive (v4.1, CTRL.PROGRESSIVE)

CTRL bit5 = 1: the file equals Pillow `save(..., progressive=True)` (libjpeg-turbo
`jpeg_simple_progression`, every scan with its own optimized Huffman tables) byte for byte, for
gray, 4:4:4 and 4:2:0 without restart intervals (RESTART is ignored, §9). OPTIMIZE is ignored while PROGRESSIVE is set.

* The frame is sent once. Its quantized coefficients go into an on-chip buffer
  (`rtl/prog_store.sv`, 1800 blocks x 64 x 12 bit, ~87 DP16KD): up to 320x240 4:2:0,
  e.g. 384x288 gray (1728 blocks) or 160x120 4:4:4 (900 blocks).
  A frame needing more blocks (MCUs x blocks per MCU > 1800, e.g. 4:4:4 above 600 MCUs) is
  refused like a bad WIDTH/HEIGHT (STATUS bit12, ERRORS +1) and its pixels are dropped.
* After the last block the engine (`rtl/prog_engine.sv`) runs the scan script: gray 6 scans,
  YCbCr 10 (DC 0..0 Al1; Y 1..5 Al2; Cr, Cb 1..63 Al1; Y 6..63 Al2; Y 1..63 refine; DC refine;
  Cr, Cb, Y 1..63 refine Al0). Each scan: counting pass -> table generation (huff_opt) ->
  DHT segments + SOS (out_mux) -> emit pass (prog_huff -> packer -> stuffer -> FIFO). DC
  refinement scans have no tables. File layout: SOI, APP0, DQT, SOF2, then per scan [DHT...]
  SOS data, then EOI.
* EOBRUN up to 0x7FFF; refinement correction bits are buffered (1024 x 1) and EOBRUN is sent
  early when more than 937 are pending (libjpeg MAX_CORR_BITS - 64 + 1).
* Throughput: about 14 clocks per pixel for 320x240 (both passes of all scans, plus the frame
  input); `reports/prog_sim.md`.

## 9. Restart intervals (v4.2, RESTART register 0x3C)

RESTART = N (1..65535) gives the file of Pillow `save(..., restart_marker_blocks=N)` (libjpeg
`restart_interval = N` MCUs) byte for byte, for baseline and OPTIMIZE, gray / 4:4:4 / 4:2:0.

* Header: DRI (`FF DD 00 04 Nh Nl`) after the DHT segments, immediately before SOS (the same
  place as libjpeg's `write_scan_header`). out_mux inserts it between the header template's DHTs
  and SOS (or between the generated DHTs and SOS with OPTIMIZE).
* Scan: before every MCU whose index is a non-zero multiple of N, symbol_gen resets the DC
  predictors of all components and sends one restart token down the symbol path (huff_enc marks
  it as a 31-length field). bit_packer pads the open byte with 1-bits, then emits `FF` and
  `D0+m` (m = 0..7, cyclic) flagged raw, so byte_stuffer does not stuff the `FF`. No marker
  after the last MCU.
* OPTIMIZE: restart tokens are not counted in the symbol statistics (libjpeg counts none). The
  interval is part of the pass-1 / pass-2 match (§7): changing RESTART after pass 1 makes the
  next frame a new pass 1, because the predictor resets change the DC statistics.
* PROGRESSIVE ignores RESTART (the file has no DRI and no RSTn); the register still reads back
  what was written.
* Cost: 2 bytes per marker plus the padding; the packer holds its input for the pad and the two
  marker bytes (a few clocks per marker), 6 header bytes for DRI.
  Verified by `make dri_sim` (`reports/dri_sim.md`): 120 random frames against Pillow, every file
  read back by the decoder RTL, plus directed sequences.
