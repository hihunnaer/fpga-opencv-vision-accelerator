// =============================================================================
//  NOT RUN - to be executed on a Vivado host (Vivado 2024.1); not executed in this project
//  (Vitis HLS synthesis/cosim not executed here; the C++ itself is checked with g++,
//   see run_hls.tcl header.)
// =============================================================================
// dct_quant: 8x8 forward DCT (libjpeg jfdctint "islow", CONST_BITS 13, PASS1_BITS 2) followed
// by the divider-free reciprocal quantizer (libjpeg-turbo compute_reciprocal scheme), i.e. the
// same arithmetic as rtl/dct1d.sv + rtl/dct2d.sv + rtl/quantizer.sv and golden/jpeg_ref.py
// (fdct_1d, quantize) / golden/quant_recip.py. Intended for an HLS-vs-RTL PPA comparison.
//
// Interface: one block per call.
//   in  : 64 level-shifted samples (-128..127), natural (row-major) order
//   qt  : 64 quantizer values Q (1..255), natural order
//   out : 64 quantized coefficients, natural order (|q| <= 2047)
// Plain C++ integer types (no ap_int) so the same file builds with g++ for the C testbench.
#include <stdint.h>

#include "dct_quant.h"

static const int CONST_BITS = 13;
static const int PASS1_BITS = 2;

static inline int32_t descale(int32_t x, int n) { return (x + (1 << (n - 1))) >> n; }

// one 1-D islow pass on d[0..7] (stride 1)
static void fdct_1d(const int32_t d[8], int32_t o[8], bool pass1) {
#pragma HLS INLINE
  const int32_t tmp0 = d[0] + d[7], tmp7 = d[0] - d[7];
  const int32_t tmp1 = d[1] + d[6], tmp6 = d[1] - d[6];
  const int32_t tmp2 = d[2] + d[5], tmp5 = d[2] - d[5];
  const int32_t tmp3 = d[3] + d[4], tmp4 = d[3] - d[4];
  const int32_t tmp10 = tmp0 + tmp3, tmp13 = tmp0 - tmp3;
  const int32_t tmp11 = tmp1 + tmp2, tmp12 = tmp1 - tmp2;
  const int sh = pass1 ? CONST_BITS - PASS1_BITS : CONST_BITS + PASS1_BITS;
  if (pass1) {
    o[0] = (tmp10 + tmp11) * (1 << PASS1_BITS);
    o[4] = (tmp10 - tmp11) * (1 << PASS1_BITS);
  } else {
    o[0] = descale(tmp10 + tmp11, PASS1_BITS);
    o[4] = descale(tmp10 - tmp11, PASS1_BITS);
  }
  const int32_t z1e = (tmp12 + tmp13) * 4433;                  // FIX_0_541196100
  o[2] = descale(z1e + tmp13 * 6270, sh);                      // FIX_0_765366865
  o[6] = descale(z1e - tmp12 * 15137, sh);                     // FIX_1_847759065
  const int32_t z1 = tmp4 + tmp7, z2 = tmp5 + tmp6, z3 = tmp4 + tmp6, z4 = tmp5 + tmp7;
  const int32_t z5 = (z3 + z4) * 9633;                         // FIX_1_175875602
  const int32_t t4 = tmp4 * 2446, t5 = tmp5 * 16819;           // FIX_0_298631336, FIX_2_053119869
  const int32_t t6 = tmp6 * 25172, t7 = tmp7 * 12299;          // FIX_3_072711026, FIX_1_501321110
  const int32_t m1 = -z1 * 7373, m2 = -z2 * 20995;             // FIX_0_899976223, FIX_2_562915447
  const int32_t m3 = -z3 * 16069 + z5, m4 = -z4 * 3196 + z5;   // FIX_1_961570560, FIX_0_390180644
  o[7] = descale(t4 + m1 + m3, sh);
  o[5] = descale(t5 + m2 + m4, sh);
  o[3] = descale(t6 + m2 + m3, sh);
  o[1] = descale(t7 + m1 + m4, sh);
}

// compute_reciprocal(): d = 8Q -> (fq, c, r) with |q| = ((|x| + c) * fq) >> r
static void reciprocal(uint32_t q, uint32_t &fq, uint32_t &c, uint32_t &r) {
#pragma HLS INLINE
  const uint32_t d = 8 * q;
  uint32_t b = 0;
  for (int i = 0; i < 12; ++i)
    if (d >> i) b = i;                                         // floor(log2 d)
  r = 16 + b;
  const uint64_t num = (uint64_t)1 << r;
  fq = (uint32_t)(num / d);
  const uint32_t fr = (uint32_t)(num % d);
  c = d / 2;
  if (fr == 0) {
    fq >>= 1;
    r -= 1;
  } else if (fr <= c) {
    c += 1;
  } else {
    fq += 1;
  }
}

// In hardware the reciprocal table is a 256-entry ROM indexed by Q (rtl/gen/recip_rom.svh);
// here it is built once per call from qt so the HLS tool sees the same divider-free datapath.
void dct_quant(const int16_t in[64], const uint8_t qt[64], int16_t out[64]) {
#pragma HLS INTERFACE mode=ap_memory port=in
#pragma HLS INTERFACE mode=ap_memory port=qt
#pragma HLS INTERFACE mode=ap_memory port=out
#pragma HLS INTERFACE mode=ap_ctrl_hs port=return
  int32_t rows[64];
#pragma HLS ARRAY_PARTITION variable=rows type=complete dim=1
  int32_t cols[64];
#pragma HLS ARRAY_PARTITION variable=cols type=complete dim=1

row_pass:
  for (int y = 0; y < 8; ++y) {
#pragma HLS PIPELINE II=1
    int32_t d[8], o[8];
    for (int x = 0; x < 8; ++x) d[x] = in[8 * y + x];
    fdct_1d(d, o, true);
    for (int x = 0; x < 8; ++x) rows[8 * y + x] = o[x];
  }
col_pass:
  for (int x = 0; x < 8; ++x) {
#pragma HLS PIPELINE II=1
    int32_t d[8], o[8];
    for (int y = 0; y < 8; ++y) d[y] = rows[8 * y + x];
    fdct_1d(d, o, false);
    for (int y = 0; y < 8; ++y) cols[8 * y + x] = o[y];
  }
quant:
  for (int i = 0; i < 64; ++i) {
#pragma HLS PIPELINE II=1
    uint32_t fq, c, r;
    reciprocal(qt[i], fq, c, r);
    const int32_t v = cols[i];
    const uint32_t a = (uint32_t)(v < 0 ? -v : v);
    const uint32_t m = (uint32_t)(((uint64_t)(a + c) * fq) >> r);
    out[i] = (int16_t)(v < 0 ? -(int32_t)m : (int32_t)m);
  }
}
