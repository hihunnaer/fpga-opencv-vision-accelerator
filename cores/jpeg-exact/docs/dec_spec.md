# jpeg-exact decoder (v3.0) specification

## 1. Top level: `jpeg_dec_top` (rtl/dec/jpeg_dec_top.sv)

Single clock `clk`, synchronous active-high reset `rst` (hold >= 4 cycles).

| Port | Dir | Width | Meaning |
|---|---|---|---|
| `s_axil_*` | slave | 8-bit addr, 32-bit data | AXI4-Lite, same channel names as the encoder (awaddr awvalid awready wdata wstrb wvalid wready bresp bvalid bready araddr arvalid arready rdata rresp rvalid rready) |
| `s_axis_tdata` | in | 8 | one byte of a JFIF file per beat |
| `s_axis_tlast` | in | 1 | **required** on the last byte of every file; it delimits files |
| `s_axis_tvalid/tready` | in/out | 1 | handshake |
| `m_axis_tdata` | out | 24 | pixel. RGB (UG934): G=[7:0], B=[15:8], R=[23:16]. Gray: Y in [7:0], upper bits 0. CTRL.OUTFMT=1: the three decoded components unconverted, c0=[7:0], c1=[15:8], c2=[23:16] (Y, Cb, Cr for a YCbCr file) |
| `m_axis_tuser` | out | 1 | SOF on the first pixel of each decoded frame |
| `m_axis_tlast` | out | 1 | EOL on the last pixel of each line |
| `m_axis_tvalid/tready` | out/in | 1 | handshake; payload stable while TVALID && !TREADY |

## 2. Register map

| Addr | Name | Access | Description |
|---|---|---|---|
| 0x00 | ID | RO | 0x4A504744 ("JPGD") |
| 0x04 | VERSION | RO | 0x00030000 |
| 0x08 | CTRL | RW | bit0 enable, bit1 soft_reset (see 6), bit2 OUTFMT (0 RGB, 1 components unconverted) |
| 0x0C | WIDTH | RO | width of the frame being / last decoded (latched when its scan starts) |
| 0x10 | HEIGHT | RO | height of the frame being / last decoded (latched when its scan starts) |
| 0x14 | FORMAT | RO | [1:0] mode of the last frame (0 gray, 1 4:4:4, 2 4:2:0, 3 4:2:2) |
| 0x20 | STATUS | RO/W1C | bit0 busy (or soft reset pending); sticky W1C: bit8 unsupported, bit9 syntax, bit10 bad Huffman table, bit11 truncated, bit12 reserved, bit13 **warning**: a Huffman code matched nothing and was decoded as symbol 0, as libjpeg does (not an error) |
| 0x24 | ERRCODE | RO | detail code of the last error (see 4) |
| 0x28 | SYMBOLS | RO | Huffman symbols decoded in the last frame |
| 0x2C | CYCLES | RO | cycles of the last frame, from the file's first byte (SOI) to its last output pixel |
| 0x30 | FRAMES | RO | frames output (including error-terminated ones) |
| 0x34 | ERRORS | RO | files with any error |
| 0x38 | SCAN_CYCLES | RO | cycles the entropy decoder spent in the scan of the last frame |

## 3. Supported streams

Baseline sequential (SOF0), 8-bit precision, Huffman, 1 component (any legal H/V), or 3 components
with sampling 4:4:4 (all 0x11), 4:2:0 (Y 0x22, Cb/Cr 0x11) or 4:2:2 (Y 0x21, Cb/Cr 0x11; stretch 2), one interleaved scan with all
components in SOF order, DHT tables Th 0..1 used by the scan (tables Th 2..3 are parsed and
ignored; slots a scan uses but the file never defines get the Annex K tables, as libjpeg-turbo's
std_huff_tables does for Motion-JPEG), 8-bit DQT (Tq 0..3), WIDTH 1..2048, HEIGHT 1..65500
(libjpeg's JPEG_MAX_DIMENSION), restart intervals (DRI + RST0..7 in the scan, any interval). APPn, COM and DNL segments are skipped, as are
RST0..7 markers between segments (libjpeg traces them). APP0 "JFIF" and APP14 "Adobe" are read
for the colour space.

Output pixels equal Pillow 13.0.0 / libjpeg-turbo 3.2.0 decoding with default settings:
- **colour space** (jdapimin.c): a JFIF APP0 means YCbCr; otherwise an Adobe APP14 with transform 0 means RGB (no conversion), with transform 1 YCbCr; otherwise component IDs 'R','G','B' mean RGB, anything else YCbCr;
- **entropy decoding** as jdhuff.c: DC / AC sizes up to 15 are decoded; a run that passes coefficient 63 writes position 63 and ends the block; a ZRL that reaches 64 ends the block; a code that matches no length consumes 17 bits and is symbol 0 (STATUS bit13);
- **islow IDCT as libjpeg-turbo's AVX2 code computes it**, which is what Pillow runs on x86-64. For every block a quantising encoder can produce it equals jidctint.c; beyond that the two differ, and the decoder follows the SIMD code (section 4.2);
- **upsampling:** fancy h2v2 (4:2:0) / h2v1 (4:2:2: even (3c + prev + 1) >> 2, odd (3c + next + 2) >> 2) upsampling, or replication when the chroma width is <= 2;
- **colour conversion:** jdcolor's fixed-point YCbCr->RGB.

## 4. Errors (behaviour is defined; pixels after an error are not required to match libjpeg)

| ERRCODE | condition | STATUS bit | frame output |
|---|---|---|---|
| 1 | no SOI | 9 | none |
| 2 | unsupported SOFn (progressive, extended, lossless, arithmetic), 12-bit, 16-bit DQT, Tc > 1, Th > 3, a scan using table 2/3, sampling or component count not supported, WIDTH > 2048, HEIGHT > 65500, size 0, non-interleaved or partial scan, scan components not in SOF order | 8 | none |
| 3 | syntax: marker expected, EOI/TLAST inside the headers, quantisation table missing for a component, DHT with > 256 values, DRI length != 4, sampling factor outside 1..4 | 9 | none |
| 5 | scan data ended (marker, EOI or TLAST) before all MCUs were decoded, or a restart interval did not end at RST n mod 8 (libjpeg resynchronises with a warning) | 11 | completed with zero coefficients |
| 7 | a scan uses a bad Huffman table (code space over-full: next code >= 2^L after length L; DC symbol > 15), as libjpeg `jpeg_make_d_derived_tbl` | 10 | none |

After any error the decoder discards input bytes up to and including the next TLAST, so the next
file always starts clean. For a scan error (5) the remaining blocks of the frame are produced with
all-zero coefficients (mid-grey before colour conversion) so the frame is always completed with the
right number of pixels, SOF on the first and EOL on every line. The decoder never waits for data
that the stream cannot deliver: the only external wait is for input bytes before TLAST and for
output TREADY.

### 4.1 Where the decoder differs from libjpeg

One scan condition only: **the scan ends before the last MCU (5)**. libjpeg warns and pads with zero bits; Pillow then returns an image or raises "image file is truncated". This decoder reports error 5 and fills the rest of the frame with zero-coefficient blocks.

A code that matches nothing is decoded exactly like libjpeg (symbol 0 after 17 bits). libjpeg's fast path, used while at least 512 bytes per MCU block remain buffered, does this without a warning (B37); the decoder sets the sticky STATUS bit13 as information. Garbage bytes between segments are a warning in libjpeg and a syntax error (3) here.

Pixel identity is claimed for every supported stream that libjpeg-turbo decodes without a warning. The golden model (`golden/jpeg_dec_ref.py`) applies the same rules.

### 4.2 IDCT arithmetic (which libjpeg-turbo?)

libjpeg-turbo has a C islow IDCT (jidctint.c: 32-bit sums, a range-limit table that wraps modulo
1024) and SIMD versions. On this x86-64 machine Pillow runs the AVX2 one, whose arithmetic is
different:
- the dequantised coefficient keeps the low 16 bits (vpmullw);
- in0 ± in4 and the odd pre-sums in7 + in3, in5 + in1 wrap in 16-bit lanes;
- products are exact and sums wrap at 32 bits;
- the column pass saturates to 16 bits;
- the output saturates to -128..127 and then has 128 added;
- a block whose coefficients in rows 1..7 are all zero takes a shortcut, in0 << 2 in 16-bit lanes, which wraps.

The decoder and the golden model implement exactly this. It was found by fuzzing crafted
extreme-coefficient files against Pillow (B34) and checked on more than 3,000 random blocks plus the crafted
group in the case matrix. For any block an encoder of 8-bit samples produces, the C and SIMD
results are identical. Beyond that range, a Pillow built without SIMD (or on another CPU family)
can return different pixels for the same crafted file.

## 5. One file in flight

A new SOI is accepted only after the previous frame's last pixel has left `m_axis` and the
previous file's TLAST has been consumed.

## 6. Soft reset

CTRL.soft_reset is applied between files. While it is requested or pending:
- a file that is being parsed or output runs to its end;
- the first byte of the next file is not accepted (`s_axis_tready` low);
- the reset resets the datapath and clears the counters, STATUS sticky bits and ERRCODE, and then input resumes.

STATUS.busy reads 1 while the reset is pending. A stuck downstream (TREADY held low) can only be
cleared with the hard reset `rst`.

## 7. Restart intervals (DRI / RSTn)

A DRI segment sets Ri (MCUs per interval; 0 = none). After every Ri MCUs except the last, the
entropy decoder does what libjpeg-turbo's `process_restart` does:
- it drops the remaining bits of the interval;
- it requires the next marker to be RST(n mod 8);
- it resets the DC predictors.

Meanwhile the parser pauses at the RSTn (`scan_rst`) until `rst_ack`. A missing or out-of-order
RSTn is error 5, where libjpeg resynchronises with a warning. Checked against Pillow
(`restart_marker_blocks` / `restart_marker_rows`) on 12 case-matrix files in all modes and on 120
random restart files (`build/dri_sweep`), plus directed tests for a wrong index, a missing RST and
DRI without markers.
