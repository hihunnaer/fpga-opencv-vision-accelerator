// G1: rtl/csi2_ecc.sv on random headers with every 1-bit and 2-bit error pattern.
//   argv: <n_headers> <seed>
// For each header h: ECC from the C++ equations (same P0..P5 as the spec /
// golden/csi2.py); received word = {ecc, h} with 0, 1 or 2 of its 30 bits
// flipped (all 30 single and all 435 double patterns):
//   0 errors -> status 0, hc == h;  1 error -> status 1, hc == h;  2 errors -> status 2.
#include <verilated.h>
#include "Vcsi2_ecc.h"
#include <cstdio>
#include <cstdint>
#include <cstdlib>
#include <random>

static const int EQ[6][14] = {
    {0,1,2,4,5,7,10,11,13,16,20,21,22,23}, {0,1,3,4,6,8,10,12,14,17,20,21,22,23},
    {0,2,3,5,6,9,11,12,15,18,20,21,22,-1}, {1,2,3,7,8,9,13,14,15,19,20,21,23,-1},
    {4,5,6,7,8,9,16,17,18,19,20,22,23,-1}, {10,11,12,13,14,15,16,17,18,19,21,22,23,-1}};

static uint32_t ecc6(uint32_t h) {
    uint32_t e = 0;
    for (int p = 0; p < 6; p++) {
        int x = 0;
        for (int k = 0; k < 14; k++) if (EQ[p][k] >= 0) x ^= (h >> EQ[p][k]) & 1;
        e |= x << p;
    }
    return e;
}

int main(int argc, char** argv) {
    long nh = atol(argv[1]);
    std::mt19937 rng(atol(argv[2]));
    VerilatedContext ctx;
    Vcsi2_ecc* t = new Vcsi2_ecc(&ctx);
    long bad0 = 0, bad1 = 0, bad2 = 0, n1 = 0, n2 = 0;
    t->vcx_en = 0;
    for (long i = 0; i < nh; i++) {
        t->vx = (i * 7 + (i >> 5)) & 3;          // default mode: ECC byte bits [7:6] must not matter
        uint32_t h = rng() & 0xFFFFFF;
        uint32_t w = h | (ecc6(h) << 24);
        t->h = h; t->e = ecc6(h); t->eval();
        if (t->status != 0 || t->hc != h || t->ecc_calc != ecc6(h)) bad0++;
        for (int a = 0; a < 30; a++) {
            uint32_t x = w ^ (1u << a);
            t->h = x & 0xFFFFFF; t->e = (x >> 24) & 0x3F; t->eval();
            n1++;
            if (t->status != 1 || t->hc != h) { if (bad1 < 3) fprintf(stderr, "1-bit h=%06x bit %d: st %d\n", h, a, t->status); bad1++; }
            for (int b = a + 1; b < 30; b++) {
                uint32_t y = x ^ (1u << b);
                t->h = y & 0xFFFFFF; t->e = (y >> 24) & 0x3F; t->eval();
                n2++;
                if (t->status != 2) { if (bad2 < 3) fprintf(stderr, "2-bit h=%06x bits %d,%d: st %d\n", h, a, b, t->status); bad2++; }
            }
        }
    }
    // v2.6 VCX mode: 32 header bits {vx, e, h}.  D24 = 0x3D, D25 = 0x3E are INFERRED (UNVERIFIED).
    long vb0 = 0, vb1 = 0, vb2 = 0, vn1 = 0, vn2 = 0, vswap = 0;
    t->vcx_en = 1;
    auto put = [&](uint32_t w) { t->h = w & 0xFFFFFF; t->e = (w >> 24) & 0x3F; t->vx = w >> 30; t->eval(); };
    for (long i = 0; i < nh; i++) {
        uint32_t h = rng() & 0xFFFFFF, x = i & 3;
        uint32_t e = ecc6(h) ^ ((x & 1) ? 0x3D : 0) ^ ((x & 2) ? 0x3E : 0);
        uint32_t w = h | (e << 24) | (x << 30);
        put(w);
        if (t->status != 0 || t->hc != h || t->vxc != x || t->ecc_calc != e) vb0++;
        for (int a = 0; a < 32; a++) {
            uint32_t y = w ^ (1u << a);
            put(y); vn1++;
            if (t->status != 1 || t->hc != h || t->vxc != x) vb1++;
            for (int b = a + 1; b < 32; b++) { put(y ^ (1u << b)); vn2++; if (t->status != 2) vb2++; }
        }
        // a sender with the two columns swapped: VCX 0 / 3 accepted, VCX 1 / 2 uncorrectable
        uint32_t es = ecc6(h) ^ ((x & 1) ? 0x3E : 0) ^ ((x & 2) ? 0x3D : 0);
        put(h | (es << 24) | (x << 30));
        bool same = (x == 0 || x == 3);
        if (same ? (t->status != 0 || t->hc != h || t->vxc != x) : (t->status != 2)) vswap++;
    }
    printf("RESULT headers=%ld single=%ld double=%ld bad_clean=%ld bad_single=%ld bad_double=%ld "
           "vcx_single=%ld vcx_double=%ld vcx_bad_clean=%ld vcx_bad_single=%ld vcx_bad_double=%ld vcx_bad_swap=%ld\n",
           nh, n1, n2, bad0, bad1, bad2, vn1, vn2, vb0, vb1, vb2, vswap);
    delete t;
    return 0;
}
