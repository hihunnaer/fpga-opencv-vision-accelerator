// Self-checking Verilator harness for ae_fbuf + 3 x ae_tracer (tb_tracer_top).
// usage: Vtb_tracer_top <seed> <images.bin> <expect.bin> [max_cycles]
#include "Vtb_tracer_top.h"
#include "verilated.h"
#include <cstdio>
#include <cstdint>
#include <cstdlib>
#include <vector>
#include <random>
#include <algorithm>

struct Frame { int w, h; std::vector<uint8_t> px; };
struct Contour { std::vector<int32_t> xy; };
struct PlaneExp { int ovf; std::vector<Contour> cs; };

static int32_t rd32(FILE* f) {
    int32_t v;
    if (fread(&v, 4, 1, f) != 1) { fprintf(stderr, "read error\n"); exit(2); }
    return v;
}

int main(int argc, char** argv) {
    if (argc < 4) { fprintf(stderr, "usage: %s seed images.bin expect.bin [max_cycles]\n", argv[0]); return 2; }
    unsigned seed = (unsigned)atoi(argv[1]);
    uint64_t max_cycles = (argc > 4 && argv[4][0] != '+') ? strtoull(argv[4], 0, 0) : 400000000ull;
    FILE* fi = fopen(argv[2], "rb");
    FILE* fe = fopen(argv[3], "rb");
    if (!fi || !fe) { fprintf(stderr, "cannot open inputs\n"); return 2; }
    int nf = rd32(fi);
    std::vector<Frame> frames(nf);
    for (auto& fr : frames) {
        fr.w = rd32(fi); fr.h = rd32(fi);
        fr.px.resize((size_t)fr.w * fr.h);
        if (fread(fr.px.data(), 1, fr.px.size(), fi) != fr.px.size()) { fprintf(stderr, "short image\n"); return 2; }
    }
    if (rd32(fe) != nf) { fprintf(stderr, "frame count mismatch\n"); return 2; }
    std::vector<PlaneExp> exp((size_t)nf * 3);
    uint64_t exp_c = 0, exp_p = 0;
    for (int f = 0; f < nf; f++)
        for (int p = 0; p < 3; p++) {
            PlaneExp& pe = exp[f * 3 + p];
            int nc = rd32(fe);
            pe.ovf = rd32(fe);
            pe.cs.resize(nc);
            for (auto& c : pe.cs) {
                int n = rd32(fe);
                c.xy.resize(2 * n);
                for (int i = 0; i < 2 * n; i++) c.xy[i] = rd32(fe);
                exp_c++; exp_p += n;
            }
        }
    fclose(fi); fclose(fe);

    std::mt19937_64 rng(seed * 7919ull + 17);
    std::uniform_real_distribution<double> U(0.0, 1.0);
    // per-seed traffic profile; seed 1 = no gaps, no back-pressure
    double pv = (seed == 1) ? 1.0 : 0.3 + 0.7 * U(rng);
    double pr[3];
    for (int p = 0; p < 3; p++) pr[p] = (seed == 1) ? 1.0 : 0.15 + 0.85 * U(rng);

    Verilated::commandArgs(argc, argv);
    Vtb_tracer_top* top = new Vtb_tracer_top;
    top->clk = 0; top->rst_n = 0; top->w_valid = 0; top->p_ready = 0;
    for (int i = 0; i < 4; i++) { top->clk = 1; top->eval(); top->clk = 0; top->eval(); }
    top->rst_n = 1; top->eval();

    // writer state
    int wf = 0; size_t wpix = 0;
    // checker state
    int cf[3] = {0, 0, 0}; size_t ci[3] = {0, 0, 0}; size_t pi[3] = {0, 0, 0};
    uint64_t t_start[3] = {0, 0, 0};
    bool started[3] = {false, false, false};
    uint64_t mism = 0, got_c = 0, got_p = 0, cyc = 0;
    uint64_t sum_tc = 0, max_tc = 0; int max_tc_f = -1;
    std::vector<uint64_t> frame_cyc((size_t)nf * 3, 0);
    auto report = [&](int p, const char* what) {
        if (mism < 20)
            fprintf(stderr, "MISMATCH plane %d frame %d contour %zu point %zu: %s\n", p, cf[p], ci[p], pi[p], what);
        mism++;
    };

    while (cf[0] < nf || cf[1] < nf || cf[2] < nf) {
        if (cyc >= max_cycles) { fprintf(stderr, "TIMEOUT at cycle %llu (frames done %d %d %d)\n",
                                         (unsigned long long)cyc, cf[0], cf[1], cf[2]); mism++; break; }
        // ---- drive inputs (clk low)
        bool have = wf < nf;
        bool v = have && (U(rng) < pv);
        top->w_valid = v;
        if (have) {
            const Frame& fr = frames[wf];
            int x = (int)(wpix % fr.w), y = (int)(wpix / fr.w);
            top->w_x = x; top->w_y = y;
            top->w_bits = fr.px[wpix] & 7;
            top->w_sof = (wpix == 0);
            top->w_eof = (wpix + 1 == fr.px.size());
        } else {
            top->w_x = 0; top->w_y = 0; top->w_bits = 0; top->w_sof = 0; top->w_eof = 0;
        }
        uint8_t rdy = 0;
        for (int p = 0; p < 3; p++) if (U(rng) < pr[p]) rdy |= 1 << p;
        top->p_ready = rdy;
        top->eval();
        // ---- sample handshakes before the edge
        if (v && top->w_ready) {
            wpix++;
            if (wpix == frames[wf].px.size()) { wf++; wpix = 0; }
        }
        if (top->trace_start)
            for (int p = 0; p < 3; p++) { t_start[p] = cyc; started[p] = true; }
        for (int p = 0; p < 3; p++) {
            if ((top->p_valid >> p) & 1 && (rdy >> p) & 1) {
                got_p++;
                if (cf[p] >= nf) { report(p, "point after last frame"); continue; }
                const PlaneExp& pe = exp[cf[p] * 3 + p];
                int x = (int)((top->p_x >> (16 * p)) & 0xffff);
                int y = (int)((top->p_y >> (16 * p)) & 0xffff);
                bool last = (top->p_last >> p) & 1;
                if (ci[p] >= pe.cs.size()) { report(p, "extra contour"); continue; }
                const Contour& c = pe.cs[ci[p]];
                size_t n = c.xy.size() / 2;
                char buf[160];
                if (pi[p] >= n) { report(p, "extra point"); }
                else {
                    if (c.xy[2 * pi[p]] != x || c.xy[2 * pi[p] + 1] != y) {
                        snprintf(buf, sizeof buf, "got (%d,%d) exp (%d,%d)", x, y, c.xy[2 * pi[p]], c.xy[2 * pi[p] + 1]);
                        report(p, buf);
                    }
                    if (last != (pi[p] + 1 == n)) {
                        snprintf(buf, sizeof buf, "p_last=%d, contour has %zu points", (int)last, n);
                        report(p, buf);
                    }
                }
                pi[p]++;
                if (last) { ci[p]++; pi[p] = 0; got_c++; }
            }
            if ((top->f_done >> p) & 1) {
                if (cf[p] >= nf) { report(p, "f_done after last frame"); continue; }
                const PlaneExp& pe = exp[cf[p] * 3 + p];
                int cnt = (int)((top->f_count >> (16 * p)) & 0xffff);
                int ovf = (top->ovf_contours >> p) & 1;
                char buf[160];
                if (ci[p] != pe.cs.size() || pi[p] != 0 || cnt != (int)pe.cs.size() || ovf != pe.ovf) {
                    snprintf(buf, sizeof buf, "frame end: contours got %zu cnt %d exp %zu, ovf %d exp %d",
                             ci[p], cnt, pe.cs.size(), ovf, pe.ovf);
                    report(p, buf);
                }
                uint64_t tc = started[p] ? cyc - t_start[p] : 0;
                frame_cyc[cf[p] * 3 + p] = tc;
                sum_tc += tc;
                if (tc > max_tc) { max_tc = tc; max_tc_f = cf[p]; }
                cf[p]++; ci[p] = 0; pi[p] = 0; started[p] = false;
            }
        }
        // ---- clock edge
        top->clk = 1; top->eval();
        top->clk = 0; top->eval();
        cyc++;
    }

    printf("seed %u (pv=%.2f pr=%.2f/%.2f/%.2f): frames %d images %d contours %llu/%llu points %llu/%llu "
           "mismatches %llu cycles %llu\n",
           seed, pv, pr[0], pr[1], pr[2], nf, nf * 3, (unsigned long long)got_c, (unsigned long long)exp_c,
           (unsigned long long)got_p, (unsigned long long)exp_p, (unsigned long long)mism,
           (unsigned long long)cyc);
    printf("  tracer cycles/plane-frame: avg %.0f max %llu (frame %d); total sim cycles/frame %.0f\n",
           (double)sum_tc / (3.0 * nf), (unsigned long long)max_tc, max_tc_f, (double)cyc / nf);
    if (getenv("TB_FRAME_CYCLES")) {
        for (int f = 0; f < nf; f++) {
            const Frame& fr = frames[f];
            printf("  frame %3d %3dx%-3d", f, fr.w, fr.h);
            for (int p = 0; p < 3; p++) {
                const PlaneExp& pe = exp[f * 3 + p];
                size_t np = 0;
                for (auto& c : pe.cs) np += c.xy.size() / 2;
                printf("  p%d: c=%zu pts=%zu cyc=%llu", p, pe.cs.size(), np, (unsigned long long)frame_cyc[f * 3 + p]);
            }
            printf("\n");
        }
    }
    if (got_c != exp_c || got_p != exp_p) mism += (mism == 0);
    printf("%s\n", mism ? "TRACER TEST FAILED" : "TRACER TEST PASSED");
    delete top;
    return mism ? 1 : 0;
}
