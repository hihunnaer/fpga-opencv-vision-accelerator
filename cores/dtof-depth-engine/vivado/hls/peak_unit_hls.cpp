// =============================================================================
//  NOT RUN — 尚未執行。Vitis HLS 2024.1 version of the peak unit only, for a
//  hand-RTL vs HLS comparison on a machine with Vivado. Never synthesized in the build container.
//  Contract: docs/spec.md §4 steps 3-10 (bit-exact with golden/dtof_ref.py).
// =============================================================================
#include <ap_int.h>
#include <hls_stream.h>

struct cfg_t {
    ap_uint<4>  L;          // log2 bins
    ap_uint<8>  h0, h1, h2, h3;
    ap_uint<32> t_det;
    ap_uint<16> mm;         // Q8.8
    ap_int<16>  off;
    ap_uint<5>  cs;
    ap_uint<20> pc;         // photon count
};

// One pixel: B bins in, one 32-bit depth word out.
void peak_unit_hls(hls::stream<ap_uint<16> > &hist, cfg_t cfg, ap_uint<32> &word) {
#pragma HLS INTERFACE axis port=hist
#pragma HLS INTERFACE s_axilite port=cfg
#pragma HLS INTERFACE s_axilite port=word
#pragma HLS INTERFACE s_axilite port=return
    const int B = 1 << cfg.L;
    ap_uint<16> win[7] = {0, 0, 0, 0, 0, 0, 0};   // win[6] newest
#pragma HLS ARRAY_PARTITION variable=win complete
    ap_int<29> ymax = -1, y0 = 0, ym1 = 0, yp1 = 0, yprev = 0;
    ap_uint<11> k = 0;
    bool grab_next = false;
SCAN:
    for (int i = 0; i < 1024 + 3; i++) {
#pragma HLS PIPELINE II=1
        if (i >= B + 3) break;
        ap_uint<16> x = (i < B) ? hist.read() : ap_uint<16>(0);
        for (int j = 0; j < 6; j++) win[j] = win[j + 1];
        win[6] = x;
        if (i >= 3) {           // centre bin c = i-3
            int c = i - 3;
            ap_uint<27> y = cfg.h0 * win[3] + cfg.h1 * (win[2] + win[4]) +
                            cfg.h2 * (win[1] + win[5]) + cfg.h3 * (win[0] + win[6]);
            if (grab_next) { yp1 = y; grab_next = false; }
            if ((ap_int<29>)y > ymax) {
                ymax = y; y0 = y; ym1 = (c == 0) ? ap_int<29>(0) : yprev; k = c;
                yp1 = 0; grab_next = (c < B - 1);
            }
            yprev = y;
        }
    }
    ap_uint<12> sumh = cfg.h0 + 2 * (cfg.h1 + cfg.h2 + cfg.h3);
    ap_int<29> bg = (ap_int<29>)((cfg.pc >> cfg.L) * sumh);
    ap_int<30> diff = y0 - bg;
    bool valid = diff > 0 && (ap_uint<32>)diff > cfg.t_det;
    ap_int<37> num = (ap_int<37>)(ym1 - yp1) * 256;
    ap_int<33> den = (ap_int<33>)(ym1 - 2 * y0 + yp1) * 2;
    ap_int<10> frac = 0;
    if (den != 0) {
        ap_uint<37> an = num < 0 ? (ap_uint<37>)(-num) : (ap_uint<37>)num;
        ap_uint<33> ad = den < 0 ? (ap_uint<33>)(-den) : (ap_uint<33>)den;
        ap_uint<37> q = an / ad;
        if (q > 128) q = 128;
        frac = ((num < 0) != (den < 0) && num != 0) ? -(ap_int<10>)q : (ap_int<10>)q;
    }
    ap_int<40> P = ((ap_int<40>)k * 256 + frac) * cfg.mm;
    ap_int<24> D = (ap_int<24>)(P >> 16) + cfg.off;
    ap_uint<16> depth = D < 0 ? 0 : (D > 65535 ? 65535 : (int)D);
    ap_uint<8> conf = 0;
    if (diff > 0) { ap_int<30> s = diff >> cfg.cs; conf = s > 255 ? 255 : (int)s; }
    word = ((ap_uint<32>)valid << 31) | ((ap_uint<32>)conf << 16) | depth;
}
