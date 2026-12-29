# RTL conventions and module interfaces (integration contract)

This file is the contract between the RTL blocks. The golden model
`golden/h264_golden.py` is the bit-exact reference for every arithmetic
result; when this file and the golden disagree, the golden wins.

## Coding rules (all RTL must pass Yosys 0.33, Icarus 12, Verilator 5.020)
- SystemVerilog files `rtl/*.sv`, one module per file, file name = module name.
- NO multi-dimensional packed arrays (`logic [3:0][7:0]`): use flat vectors
  with `[i*W +: W]` slicing.
- NO `return` in functions (assign to the function name), NO `import pkg::*`,
  NO packages at all, NO unpacked-array ports, NO interfaces, NO concurrent SVA
  in synthesizable files (immediate asserts inside `ifndef SYNTHESIS` only).
- Unpacked arrays for memories inside a module are fine (`logic [31:0] mem [0:N-1]`).
- Clock `clk`, reset `rst_n` = synchronous, active-low.
- `always_ff @(posedge clk)`, `always_comb`, `logic`. Use `localparam`.
- Must be `verilator --lint-only -Wall` clean (no waivers in the RTL unless
  unavoidable; if needed use `/* verilator lint_off X */` locally with a comment).
- Signed arithmetic: be explicit (`$signed`, sign extension) and test it.
- Memories must infer ECP5 DP16KD: simple dual-port (1 write port, 1 or 2 read
  ports with registered read data). Never two write ports on one array.
- Shared generated tables go to `rtl/*.svh` produced by a script in `tools/`.

## Flat vector conventions
- A 4x4 block in raster order: element `i = 4*row + col` at `[i*W +: W]`.
- "4 samples per word": pixel with lowest x at bits [7:0].

## Leaf arithmetic modules (owner: agent C) -- all purely combinational unless noted
| module | ports | function (golden reference) |
|---|---|---|
| `h264_fwd4x4` | in `res[16*9-1:0]` (signed 9b), out `coef[16*16-1:0]` (signed 16b) | `fwd4x4` |
| `h264_hadamard4x4 #(IW,OW)` | in `x[16*IW-1:0]` signed, out `y[16*OW-1:0]` signed | `hadamard4x4` (no shift) |
| `h264_quant` (pipelined, LAT=2) | in `in_valid, w[17:0] signed, qp[5:0], cls[1:0], is_dc`; out `out_valid, level[15:0] signed (saturated to +-32767), big` (big = abs(level)>2063) | `quant(...)` with `qbits=15+qp/6`, `f=(1<<qbits)//3`; `is_dc` -> MF class 0, `qbits+1`, `2f` |
| `h264_dequant_ac` | in `level[15:0] signed, qp[5:0], cls[1:0]`; out `d[15:0] signed` (low 16 bits) | `dequant_ac` (`(c*V)<<(qp/6)`) |
| `h264_luma_dc_dequant` | in `lev[16*16-1:0]` signed (spatial raster), `qp[5:0]`; out `dc[16*16-1:0]` signed (low 16 bits) | inverse Hadamard + `dcY` formula in `encode_mb` |
| `h264_chroma_dc_dequant` | in `lev[4*16-1:0]` (c0..c3), `qpc[5:0]`; out `dc[4*16-1:0]` | `fc2`/`dcC` in `encode_mb` |
| `h264_idct4x4` | in `d[16*16-1:0]` signed; out `r[16*12-1:0]` signed = `(h+32)>>6` | `idct4x4` |
| `h264_plane16_setup` | in `top[16*8-1:0]` (x=0 at [7:0]), `left[16*8-1:0]` (y=0 at [7:0]), `tl[7:0]`; out `a[14:0]` (unsigned), `b[11:0]`, `c[11:0]` signed | Plane setup of `pred_luma16` |
| `h264_plane8_setup` | same for 8 samples; out `a[13:0]`, `b[11:0]`, `c[11:0]` | Plane setup of `pred_chroma8` |
| `h264_chroma_qp` | in `qp[5:0]`; out `qpc[5:0]` | `chroma_qp` |
| `h264_qp_divmod` | in `qp[5:0]`; out `div6[3:0]`, `mod6[2:0]` | `qp//6`, `qp%6` |
`cls` = `POS_CLASS[i]` (0: both even, 1: both odd, 2: other).

## CAVLC / bitstream modules (owner: agent A)
### `h264_cavlc_blk`
- `start` (1-cycle pulse, only when `!busy`), `coefs[16*16-1:0]` signed16 **in
  scan order** (lane k = k-th coefficient of the block's coefficient list,
  e.g. for an AC block lane 0 = zigzag position 1); lanes >= max_num ignored.
  `max_num[4:0]` in {4,15,16}; `nc[5:0]` signed, -1 = chroma DC, else 0..16.
  Inputs are sampled at `start`.
- Code output: `code_valid, code_ready, code_len[5:0] (1..32), code_bits[31:0]`
  (right-aligned, MSB-first emission).
- `busy`, `done` (1-cycle pulse after the last code was accepted),
  `total_coeff[4:0]` valid from `done` until next `start`.
- Precondition: all |coef| <= 2063 (the encoder sends I_PCM otherwise).
- Produces exactly the codeword sequence of `cavlc_block()` (codewords may be
  merged/split differently, the *bit sequence* must be identical).

### `h264_bit_packer`
- Command in: `in_valid, in_ready, in_len[5:0] (0..32), in_bits[31:0], in_align, in_ep, in_last`.
  Appends `in_len` bits (MSB first of `in_bits[in_len-1:0]`), then if `in_align`
  pads zeros up to the next byte boundary. Every byte completed while executing a
  command carries that command's `in_ep`. The final byte completed by a command
  with `in_last=1` (which always has `in_align=1`) carries `out_last=1`.
- Byte out: `out_valid, out_ready, out_data[7:0], out_ep, out_last`.

### `h264_ep_insert`
- In: `in_valid, in_ready, in_data[7:0], in_ep, in_last`; out: `out_valid, out_ready, out_data[7:0], out_last`.
- For bytes with `in_ep=1`: if two preceding ep-bytes were 0x00 and data <= 3,
  emit 0x03 first (golden `emulation_prevention`). A byte with `in_ep=0`
  resets the zero counter. `out_last` stays on the original byte.

### `h264_expgolomb`
- comb: in `code_num[16:0]`; out `len[5:0]`, `bits[31:0]` for ue(v).

## Front-end / CSR (owner: agent B)
### `h264_axis_in` + `h264_mb_rowbuf` (may be one module `h264_frontend`)
- AXI4-Stream video in (UG934 4:2:2): `s_tdata[15:0]` ([7:0]=Y, [15:8]=Cb/Cr
  alternating starting with Cb at even x), `s_tuser` (SOF), `s_tlast` (EOL),
  `s_tvalid`, `s_tready`.
- Config inputs `cfg_width[11:0]`, `cfg_height[11:0]`, `cfg_qp[5:0]` sampled when a
  SOF beat is accepted (frame-consistent).
- 2 banks, each one MB row: 16 luma lines and 8 chroma (4:2:0) lines per
  component. Chroma 4:2:0 = `(a+b+1)>>1` of 4:2:2 lines 2j and 2j+1 (golden
  `chroma422_to_420`).
- Row handoff to the core: `row_valid` (bank `row_bank` holds a complete MB
  row), `row_first`, `row_last`, `row_w_mbs[7:0]`, `row_h_mbs[7:0]`, `row_qp[5:0]`,
  `row_mby[7:0]`; core pulses `row_release` when it no longer needs the bank.
- Read ports (registered, 1-cycle latency, the core owns them):
  luma `ly_bank, ly_y[3:0], ly_xw[8:0]` -> `ly_data[31:0]` (pixels 4*xw..4*xw+3);
  chroma `c_bank, c_comp (0=Cb,1=Cr), c_y[2:0], c_xw[7:0]` -> `c_data[31:0]`.
- Protocol errors (sticky flags out, also a 1-cycle pulse each): early EOL
  (TLAST before x=W-1), missing EOL (no TLAST at x=W-1), SOF in the middle of a
  frame, data beat while waiting for SOF. On any of the first three the rest
  of the frame (from x=0 of the offending line to the last line) is filled
  with Y=Cb=Cr=128 (generated internally, the input is stalled meanwhile), so
  the encoder still emits a legal picture; then the block waits for the next
  SOF, discarding non-SOF beats. A SOF beat that caused the error is not
  consumed during the fill and starts the next frame.

### `h264_axil_csr`
AXI4-Lite slave (32-bit). Register map:
| off | name | access |
|---|---|---|
| 0x00 | CTRL (bit0 enable, bit1 debug-recon port enable: 0 = recon words are discarded so an unconnected port never stalls the encoder; bit2 in-loop deblocking (`disable_deblocking_filter_idc` 0/1); bit3 Intra4x4 (I_NxN) mode decision; bit4 frame-level rate control; bit5 P pictures; bits 2-5 are sampled at SOF like QP/size) | RW, reset 7 |
| 0x04 | QP[5:0] | RW, reset 28, writes >51 clamp to 51 |
| 0x08 | WIDTH (pixels, 1..2048; not a multiple of 16 → padded + SPS frame cropping) | RW, reset 64 |
| 0x0C | HEIGHT (1..2048) | RW, reset 48 |
| 0x10 | FRAME_CNT | RO |
| 0x14 | BYTE_CNT | RO |
| 0x18 | ERR sticky: b0 early EOL, b1 missing EOL, b2 SOF mid-frame, b3 data before SOF, b4 bad config (W or H = 0 or > 2048) | W1C |
| 0x1C | ERR_FRAMES (frames that were filled) | RO |
| 0x20 | STATUS (b0 busy) | RO |
| 0x24 | ID = 0x48323634 ("H264") | RO |
| 0x28 | RC_TARGET: bytes per picture | RW, reset 16384 |
| 0x2C | RC_QP_RANGE: [5:0] QP_MIN, [13:8] QP_MAX (values > 51 clamp) | RW, reset 51<<8 \| 10 |
| 0x30 | RC_QP: rate-control QP state | RO |
| 0x34 | GOP: IDR period when P pictures are enabled (0/1 = all IDR) | RW, reset 8 |
