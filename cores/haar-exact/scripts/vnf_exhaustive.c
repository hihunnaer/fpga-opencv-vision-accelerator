/* Exhaustive check of the hardware vnf algorithm.
 *
 * For every integer nf in [NF_MIN, NF_MAX] compare
 *   ref = (float)(1.0 / sqrt((double)nf))          -- what OpenCV computes
 *   hw  = RN_float32(nf^-1/2) computed with integers only:
 *           t = floor(2^82 / nf); r = isqrt(t); L = bitlen(r)
 *           r25 = r >> (L-25); M = (r25+1)>>1; E = L + 85 (+1 if M == 2^24)
 * and report every nf where they differ.  Also checks that hw is the correctly
 * rounded value by an exact midpoint test with 128-bit integers.
 * NF_MIN = 23425601 (first nf that passes the variance gate),
 * NF_MAX = 484*31472100 - 0 = 3808124100 (max 484*sqsum - sum^2 for 22x22 8-bit).
 */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>

typedef unsigned __int128 u128;

static uint64_t isqrt64(uint64_t t) {
    uint64_t r = (uint64_t)sqrtl((long double)t);
    while ((u128)r * r > t) r--;
    while ((u128)(r + 1) * (r + 1) <= t) r++;
    return r;
}

static uint32_t hw_vnf_bits(uint32_t nf) {
    /* restoring division of 2^82 by nf, as the RTL does it */
    uint64_t rem = 1ull << 24, q = 0;
    for (int j = 57; j >= 0; j--) {
        rem <<= 1;
        q <<= 1;
        if (rem >= nf) { rem -= nf; q |= 1; }
    }
    uint64_t r = isqrt64(q);
    int L = 64 - __builtin_clzll(r);
    uint64_t r25 = r >> (L - 25);
    uint64_t M = (r25 + 1) >> 1;
    int E = L + 85;
    if (M == (1ull << 24)) { M >>= 1; E++; }
    return ((uint32_t)E << 23) | (uint32_t)(M & 0x7fffff);
}

int main(int argc, char **argv) {
    uint32_t lo = 23425601u, hi = 3808124100u;
    if (argc > 2) { lo = strtoul(argv[1], 0, 10); hi = strtoul(argv[2], 0, 10); }
    uint64_t ndiff = 0, nchk = 0, badround = 0;
    for (uint64_t n = lo; n <= hi; n++) {
        uint32_t nf = (uint32_t)n;
        float ref = (float)(1.0 / sqrt((double)nf));
        uint32_t rb; memcpy(&rb, &ref, 4);
        uint32_t hb = hw_vnf_bits(nf);
        nchk++;
        if (rb != hb) {
            ndiff++;
            printf("DIFF nf=%u ref=0x%08x hw=0x%08x (ref-hw=%d ulp)\n", nf, rb, hb, (int)(rb - hb));
        }
        if ((n & 0xfffff) == 0) {
            /* exact midpoint check of hw on a sample: (2M-1)^2 nf < 2^(2k) < (2M+1)^2 nf */
            int E = (hb >> 23) & 0xff; uint64_t M = (hb & 0x7fffff) | 0x800000;
            /* vnf = M * 2^(E-150); midpoint test: nf*(M +- 1/2)^2 vs 2^(2*(150-E)) */
            int k = 150 - E; /* vnf = M / 2^k */
            u128 a = (u128)(2 * M + 1) * (2 * M + 1) * nf;   /* compare vs 2^(2k+2) */
            u128 b = (u128)(2 * M - 1) * (2 * M - 1) * nf;
            u128 p = (u128)1 << (2 * k + 2);
            if (!(b < p && a > p)) badround++;
        }
    }
    printf("checked %llu nf values in [%u,%u]; hw != (float)(1/sqrt(double)) at %llu values; sampled rounding failures %llu\n",
           (unsigned long long)nchk, lo, hi, (unsigned long long)ndiff, (unsigned long long)badround);
    return 0;
}
