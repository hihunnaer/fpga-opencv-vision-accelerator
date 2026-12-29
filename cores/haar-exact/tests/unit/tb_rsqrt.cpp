// Self-checking unit testbench for haar_rsqrt (Verilator).
//
// Usage: Vtb_rsqrt [seed] [n_random] [summary_out]
//
// Stimulus: the five exception nf values (several times, back to back and isolated),
// boundaries (variance-gate minimum, maximum 22x22 nf, 2^24+1, 2^32-1, powers of four and
// their neighbours = exponent / rounding-overflow edges), then n_random (default 200000)
// uniform nf in [23425601, 3808124100], with random in_valid gaps (garbage on in_nf / in_sb
// while in_valid is low).
// Expected value: the integer algorithm of scripts/vnf_exhaustive.c (floor(2^82/nf) by
// restoring division, integer square root, round to nearest) plus the exception table of
// golden/haarexact/hwmodel.py; it is cross-checked against (float)(1.0/sqrt((double)nf))
// (what OpenCV computes), which must agree for every value.  Checks out_vnf, out_sb, the
// output order and a constant latency.
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <cstring>
#include <deque>
#include <random>
#include <vector>
#include "Vhaar_rsqrt.h"
#include "verilated.h"
#if VM_COVERAGE
#include "verilated_cov.h"
#endif

typedef unsigned __int128 u128;
static const uint32_t NF_LO = 23425601u, NF_HI = 3808124100u;

static uint64_t isqrt64(uint64_t t) {
  uint64_t r = (uint64_t)sqrtl((long double)t);
  while ((u128)r * r > t) r--;
  while ((u128)(r + 1) * (r + 1) <= t) r++;
  return r;
}

static int vnf_exception(uint32_t nf) {
  switch (nf) {
    case 274349613u: return +1;
    case 1097398452u: return +1;
    case 1433373338u: return +1;
    case 1715443077u: return -1;
    case 3288334385u: return -1;
    default: return 0;
  }
}

// correctly rounded float32 bits of nf^-1/2 (integer only), plus the exception table
static uint32_t hw_vnf_bits(uint32_t nf) {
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
  uint32_t b = ((uint32_t)E << 23) | (uint32_t)(M & 0x7fffff);
  return b + (uint32_t)vnf_exception(nf);
}

static uint32_t ref_vnf_bits(uint32_t nf) {
  float f = (float)(1.0 / sqrt((double)nf));
  uint32_t b;
  memcpy(&b, &f, 4);
  return b;
}

static Vhaar_rsqrt *top;
static uint64_t cyc = 0;

static void tick() {
  top->clk = 1;
  top->eval();
  top->clk = 0;
  top->eval();
  cyc++;
}

int main(int argc, char **argv) {
  Verilated::commandArgs(argc, argv);
  uint64_t seed = argc > 1 ? strtoull(argv[1], 0, 0) : 1;
  long n_random = argc > 2 ? atol(argv[2]) : 200000;
  const char *summ = argc > 3 ? argv[3] : nullptr;
  std::mt19937_64 rng(seed);
  int errors = 0;

  // ---- stimulus list
  std::vector<uint32_t> in;
  const uint32_t exc[5] = {274349613u, 1097398452u, 1433373338u, 1715443077u, 3288334385u};
  for (int rep = 0; rep < 3; rep++)
    for (uint32_t e : exc) { in.push_back(e); in.push_back(e - 1); in.push_back(e + 1); }
  for (uint32_t e : exc) in.push_back(e);            // back to back
  std::vector<uint32_t> bnd = {NF_LO, NF_LO + 1, NF_HI - 1, NF_HI, (1u << 24) + 1, 0xffffffffu, 0xfffffffeu};
  for (int k = 25; k <= 31; k++) {
    uint32_t p = 1u << k;
    bnd.push_back(p - 1); bnd.push_back(p); bnd.push_back(p + 1);
  }
  for (uint32_t b : bnd) in.push_back(b);
  int n_boundary = (int)in.size();
  for (long i = 0; i < n_random; i++) in.push_back(NF_LO + (uint32_t)(rng() % ((uint64_t)NF_HI - NF_LO + 1)));

  // ---- expected values, cross-checked against the double-then-float reference
  std::vector<uint32_t> exp(in.size());
  long xdis = 0, xdis_out = 0, n_exc = 0;
  for (size_t i = 0; i < in.size(); i++) {
    exp[i] = hw_vnf_bits(in[i]);
    if (vnf_exception(in[i])) n_exc++;
    if (exp[i] != ref_vnf_bits(in[i])) {
      if (in[i] >= NF_LO && in[i] <= NF_HI) {
        xdis++;
        if (xdis < 10) fprintf(stderr, "ERROR: model vs (float)(1/sqrt(double)) at nf=%u: 0x%08x vs 0x%08x\n",
                               in[i], exp[i], ref_vnf_bits(in[i]));
      } else {
        xdis_out++;
        fprintf(stderr, "note: outside the verified range nf=%u: model 0x%08x, double->float 0x%08x\n",
                in[i], exp[i], ref_vnf_bits(in[i]));
      }
    }
  }
  errors += (int)xdis;

  // ---- simulation
  top = new Vhaar_rsqrt;
  top->clk = 0;
  top->rst = 1;
  top->in_valid = 0;
  for (int i = 0; i < 5; i++) tick();
  top->rst = 0;
  struct Pend { size_t idx; uint64_t t; uint8_t sb; };
  std::deque<Pend> pend;
  size_t next = 0, nout = 0;
  long mism = 0, latency = -1, lat_bad = 0;
  int phase_pct = 100;
  uint64_t idle_guard = 0;
  while ((next < in.size() || !pend.empty()) && idle_guard < 1000) {
    if ((cyc & 1023) == 0) {
      static const int pp[5] = {100, 95, 70, 30, 5};
      phase_pct = pp[rng() % 5];
    }
    bool v = next < in.size() && (int)(rng() % 100) < phase_pct;
    if (next >= 45 && next < 50) v = true;   // the five back-to-back exception values
    top->in_valid = v;
    uint8_t sb = (uint8_t)rng();
    top->in_nf = v ? in[next] : (uint32_t)rng();
    top->in_sb = sb;
    top->eval();
    if (top->out_valid) {
      if (pend.empty()) {
        fprintf(stderr, "ERROR cycle %llu: unexpected out_valid\n", (unsigned long long)cyc);
        errors++;
      } else {
        Pend p = pend.front();
        pend.pop_front();
        long lat = (long)(cyc - p.t);
        if (latency < 0) latency = lat;
        else if (lat != latency) lat_bad++;
        if (top->out_vnf != exp[p.idx] || top->out_sb != p.sb) {
          mism++;
          if (mism < 20)
            fprintf(stderr, "ERROR cycle %llu: nf=%u vnf 0x%08x expected 0x%08x, sb %u expected %u\n",
                    (unsigned long long)cyc, in[p.idx], top->out_vnf, exp[p.idx], top->out_sb, p.sb);
        }
        nout++;
      }
    }
    if (v) { pend.push_back(Pend{next, cyc, sb}); next++; }
    if (next >= in.size()) idle_guard++;
    tick();
  }
  for (int i = 0; i < 60; i++) {
    top->in_valid = 0;
    top->eval();
    if (top->out_valid) { fprintf(stderr, "ERROR: out_valid after the last input\n"); errors++; }
    tick();
  }
  if (!pend.empty()) { fprintf(stderr, "ERROR: %zu results missing\n", pend.size()); errors++; }
  if (lat_bad) { fprintf(stderr, "ERROR: latency not constant (%ld)\n", lat_bad); errors++; }
  errors += (int)mism;
  char buf[512];
  snprintf(buf, sizeof buf,
           "tb_rsqrt seed=%llu: inputs %zu (exception values %ld, boundary %d, random %ld), outputs %zu, "
           "mismatches %ld, latency %ld cycles, model vs double->float disagreements in range %ld "
           "(outside verified range %ld), cycles %llu",
           (unsigned long long)seed, in.size(), n_exc, n_boundary, n_random, nout, mism, latency, xdis, xdis_out,
           (unsigned long long)cyc);
  printf("%s\n%s\n", buf, errors ? "FAIL" : "PASS");
  if (summ) {
    FILE *f = fopen(summ, "w");
    if (f) {
      fprintf(f, "inputs=%zu outputs=%zu exceptions=%ld mismatches=%ld xcheck_disagree=%ld latency=%ld errors=%d\n",
              in.size(), nout, n_exc, mism, xdis, latency, errors);
      fclose(f);
    }
  }
#if VM_COVERAGE
  if (getenv("COV_FILE")) VerilatedCov::write(getenv("COV_FILE"));
#endif
  top->final();
  delete top;
  return errors ? 1 : 0;
}
