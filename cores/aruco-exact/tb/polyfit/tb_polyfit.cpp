// Self-checking Verilator harness for ae_polyfit.
// usage: Vtb_polyfit STIM_FILE [SEED]
// Feeds the frames of gen_polyfit.py with random input gaps and random output back-pressure,
// frames back-to-back (sometimes without waiting for frame_done), and checks
//   * every candidate (all fields) in order against the golden accepted list,
//   * per-contour result reason / seq (r_valid) against golden (rejects produce nothing),
//   * frame_done: once per frame, after all its contours, frame_contours, frame_ovf_points.
// The expected reason becomes 4 (overflow) when n > MAX_PTS and the size test passed.
#include "Vae_polyfit.h"
#include "verilated.h"
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <vector>
#include <deque>
#include <random>
#include <map>

#ifndef MAX_PTS
#define MAX_PTS 2048
#endif

struct Cont { int n, reason; int q[8]; int nb; std::vector<uint16_t> pts; int seq; };
struct Frame { int w, h; uint32_t mn, mx; uint64_t acc, corner; int border; std::vector<Cont> cs; bool ovf; };
struct Exp { int frame, seq, reason, n; const Cont* c; };

int main(int argc, char** argv) {
    const char* fn = argc > 1 ? argv[1] : "build/polyfit/pf_stim.txt";
    int seed = argc > 2 ? atoi(argv[2]) : 1;
    FILE* f = fopen(fn, "r");
    if (!f) { fprintf(stderr, "cannot open %s\n", fn); return 2; }
    std::vector<Frame> frames;
    char tag[4];
    while (fscanf(f, "%3s", tag) == 1) {
        Frame fr; unsigned long long a, c; int nc;
        if (fscanf(f, "%d %d %u %u %llx %llx %d %d", &fr.w, &fr.h, &fr.mn, &fr.mx, &a, &c, &fr.border, &nc) != 8) return 2;
        fr.acc = a; fr.corner = c; fr.ovf = false;
        for (int i = 0; i < nc; i++) {
            Cont ct;
            if (fscanf(f, "%3s %d %d", tag, &ct.n, &ct.reason) != 3) return 2;
            for (int k = 0; k < 8; k++) if (fscanf(f, "%d", &ct.q[k]) != 1) return 2;
            if (fscanf(f, "%d %3s", &ct.nb, tag) != 2) return 2;
            ct.pts.resize(2 * ct.n);
            for (int k = 0; k < 2 * ct.n; k++) { int v; if (fscanf(f, "%d", &v) != 1) return 2; ct.pts[k] = v; }
            ct.seq = i;
            if (ct.reason != 1 && ct.n > MAX_PTS) ct.reason = 4;
            if (ct.n > MAX_PTS && ct.reason != 1) fr.ovf = true;   // size-rejected contours do not flag
            fr.cs.push_back(ct);
        }
        frames.push_back(fr);
    }
    fclose(f);

    std::mt19937 rng(seed);
    auto rnd = [&](double p) { return std::uniform_real_distribution<double>(0, 1)(rng) < p; };
    // per-seed stall profile
    double p_in = 0.3 + 0.7 * ((seed * 37) % 10) / 10.0;    // probability input valid
    double p_out = 0.2 + 0.8 * ((seed * 53) % 10) / 10.0;   // probability c_ready

    Vae_polyfit* t = new Vae_polyfit;
    uint64_t cyc = 0;
    std::deque<Exp> exp_r, exp_c;           // expected results / candidates (global order)
    std::deque<int> exp_fd;                 // frame index awaiting frame_done
    long errors = 0, ncand = 0, nres = 0, nfd = 0;
    std::map<int, long> rcount;
    // cycles statistics for reason 0 (accepted) and 2 (poly): sum over n
    double sx[5] = {0}, sy[5] = {0}, sxx[5] = {0}, sxy[5] = {0}; long sn[5] = {0};
    long maxcyc = 0; int maxcyc_n = 0;

    auto check_outputs = [&]() {
        if (t->r_valid) {
            nres++;
            if (exp_r.empty()) { printf("ERR unexpected result seq=%d\n", t->r_seq); errors++; }
            else {
                Exp e = exp_r.front(); exp_r.pop_front();
                rcount[e.reason]++;
                if (t->r_reason != e.reason || t->r_seq != (e.seq & 0xffff)) {
                    if (errors < 20) printf("ERR result frame %d seq %d n %d: rtl reason %d seq %d, gold reason %d\n",
                                            e.frame, e.seq, e.n, t->r_reason, t->r_seq, e.reason);
                    errors++;
                }
                if (e.reason == 0 || e.reason == 2 || e.reason == 3) {
                    int r = e.reason; double x = e.n, y = t->r_cycles;
                    sx[r] += x; sy[r] += y; sxx[r] += x * x; sxy[r] += x * y; sn[r]++;
                    if ((long)t->r_cycles > maxcyc) { maxcyc = t->r_cycles; maxcyc_n = e.n; }
                }
            }
        }
        if (t->c_valid && t->c_ready) {
            ncand++;
            if (exp_c.empty()) { printf("ERR unexpected candidate seq=%d\n", t->c_seq); errors++; }
            else {
                Exp e = exp_c.front(); exp_c.pop_front();
                const Cont& c = *e.c;
                int got[8] = {t->c_x0, t->c_y0, t->c_x1, t->c_y1, t->c_x2, t->c_y2, t->c_x3, t->c_y3};
                bool ok = t->c_seq == (e.seq & 0xffff) && t->c_npts == c.n && t->c_near_border == c.nb && t->c_win == 1;
                for (int k = 0; k < 8; k++) ok = ok && got[k] == c.q[k];
                if (!ok) {
                    if (errors < 20) {
                        printf("ERR cand frame %d seq %d: rtl seq %d n %d nb %d q", e.frame, e.seq, t->c_seq, t->c_npts, t->c_near_border);
                        for (int k = 0; k < 8; k++) printf(" %d", got[k]);
                        printf(" | gold n %d nb %d q", c.n, c.nb);
                        for (int k = 0; k < 8; k++) printf(" %d", c.q[k]);
                        printf("\n");
                    }
                    errors++;
                }
            }
        }
        if (t->frame_done) {
            nfd++;
            if (exp_fd.empty()) { printf("ERR unexpected frame_done\n"); errors++; }
            else {
                int fi = exp_fd.front(); exp_fd.pop_front();
                const Frame& fr = frames[fi];
                bool pend = false;
                for (auto& e : exp_r) if (e.frame == fi) pend = true;
                for (auto& e : exp_c) if (e.frame == fi) pend = true;
                if (pend || t->frame_contours != (fr.cs.size() & 0xffff) || t->frame_ovf_points != fr.ovf) {
                    printf("ERR frame_done frame %d: pending %d contours %d/%zu ovf %d/%d\n", fi, pend,
                           t->frame_contours, fr.cs.size(), t->frame_ovf_points, fr.ovf);
                    errors++;
                }
            }
        }
    };
    auto tick = [&]() {
        t->c_ready = rnd(p_out);
        t->clk = 0; t->eval();
        check_outputs();       // sample handshakes at the rising edge
        t->clk = 1; t->eval();
        cyc++;
    };

    t->rst_n = 0; t->frame_start = 0; t->frame_end = 0; t->p_valid = 0; t->c_ready = 0;
    for (int i = 0; i < 5; i++) tick();
    t->rst_n = 1; tick();
    long total_pts = 0, total_c = 0;
    for (size_t fi = 0; fi < frames.size(); fi++) {
        const Frame& fr = frames[fi];
        // sometimes wait for the previous frame to finish completely
        if (rnd(0.3)) {
            long g = 0;
            while (t->busy && g < 5000000) { tick(); g++; }
            if (t->busy) { printf("ERR design stays busy (deadlock) before frame %zu\nPOLYFIT FAIL\n", fi); return 1; }
        }
        t->frame_start = 1; t->cfg_w = fr.w; t->cfg_h = fr.h; t->cfg_min_pix = fr.mn; t->cfg_max_pix = fr.mx;
        t->cfg_acc_rate = fr.acc; t->cfg_corner_rate = fr.corner; t->cfg_border = fr.border;
        tick();
        t->frame_start = 0;
        // scramble config inputs: they must only be sampled at frame_start
        t->cfg_w = rng(); t->cfg_h = rng(); t->cfg_min_pix = rng(); t->cfg_max_pix = rng();
        t->cfg_acc_rate = ((uint64_t)rng() << 32) | rng(); t->cfg_corner_rate = rng(); t->cfg_border = rng();
        for (size_t ci = 0; ci < fr.cs.size(); ci++) {
            const Cont& c = fr.cs[ci];
            Exp e{(int)fi, c.seq, c.reason, c.n, &c};
            exp_r.push_back(e);
            if (c.reason == 0) exp_c.push_back(e);
            for (int k = 0; k < c.n; k++) {
                while (!rnd(p_in)) { t->p_valid = 0; t->p_x = rng(); tick(); }
                t->p_valid = 1; t->p_x = c.pts[2 * k]; t->p_y = c.pts[2 * k + 1]; t->p_last = (k == c.n - 1);
                long g = 0;
                for (;;) {
                    t->clk = 0; t->eval();
                    bool fire = t->p_ready;
                    tick();
                    if (fire) break;
                    if (++g > 50000000) { printf("ERR input stuck\n"); return 1; }
                }
                t->p_valid = 0; t->p_last = 0;
            }
            total_pts += c.n; total_c++;
        }
        if (rnd(0.5)) for (int i = rng() % 20; i > 0; i--) tick();
        t->frame_end = 1; exp_fd.push_back(fi); tick(); t->frame_end = 0;
    }
    long g = 0;
    while ((t->busy || !exp_fd.empty()) && g < 100000000) { tick(); g++; }
    for (int i = 0; i < 20; i++) tick();
    if (!exp_r.empty() || !exp_c.empty() || !exp_fd.empty()) {
        printf("ERR missing outputs: results %zu candidates %zu frame_done %zu\n", exp_r.size(), exp_c.size(), exp_fd.size());
        errors++;
    }
    printf("polyfit seed %d (p_in %.2f p_out %.2f, MAX_PTS %d): %zu frames, %ld contours, %ld points, %lu cycles\n",
           seed, p_in, p_out, MAX_PTS, frames.size(), total_c, total_pts, (unsigned long)cyc);
    printf("  results %ld (ok %ld size %ld poly %ld corner %ld ovf %ld), candidates %ld, frame_done %ld, mismatches %ld\n",
           nres, rcount[0], rcount[1], rcount[2], rcount[3], rcount[4], ncand, nfd, errors);
    const char* nm[5] = {"ok", "size", "poly", "corner", "ovf"};
    for (int r = 0; r < 4; r++) if (sn[r] > 1) {
        double b = (sn[r] * sxy[r] - sx[r] * sy[r]) / (sn[r] * sxx[r] - sx[r] * sx[r]);
        double a = (sy[r] - b * sx[r]) / sn[r];
        printf("  analyser cycles (%s, %ld contours): mean n %.1f, mean cycles %.1f, fit cycles = %.2f*n + %.1f\n",
               nm[r], sn[r], sx[r] / sn[r], sy[r] / sn[r], b, a);
    }
    printf("  max analyser cycles %ld (n=%d)\n", maxcyc, maxcyc_n);
    printf("%s\n", errors ? "POLYFIT FAIL" : "POLYFIT PASS");
    delete t;
    return errors ? 1 : 0;
}
