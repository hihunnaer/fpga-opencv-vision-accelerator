// Self-checking Verilator harness for ae_athresh.
// usage: Vae_athresh <vectors.bin> <seed> [--vcd file]
//   seed 0 : s_tvalid = 1 and m_ready = 1 always (throughput run, checks the cycles/frame
//            formula documented in rtl/ae_athresh.v)
//   seed >0: per-frame random s_tvalid / m_ready probabilities (incl. long stalls),
//            random gaps between frames.
// All frames of the vector file are sent back-to-back; cfg_* carries the frame's config only
// while its SOF beat is presented and random garbage at every other cycle (SOF shadowing).
// Every output beat is compared (bits, x, y, sof, eof); outputs must stay stable while
// m_valid & !m_ready. Short frames (nsend < W*H) send only nsend pixels followed by the next
// SOF; TLAST is driven from the vector file (possibly wrong). err_short_frame / err_tlast
// pulses are counted and compared with the expected totals.
// Exit code 0 only if there are no mismatches/protocol errors.
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <cstring>
#include <memory>
#include <vector>
#include <random>
#include "Vae_athresh.h"
#include "verilated.h"
#if VM_TRACE
#include "verilated_vcd_c.h"
#endif

struct Frame {
    int w, h, k[3], idelta, nsend, e_short, e_tlast;
    std::vector<uint8_t> src, exp, tlast;
};

static std::vector<Frame> load(const char* path) {
    FILE* f = fopen(path, "rb");
    if (!f) { perror(path); exit(2); }
    int32_t hdr[2];
    if (fread(hdr, 4, 2, f) != 2 || hdr[0] != 0x32485441) { fprintf(stderr, "bad file\n"); exit(2); }
    std::vector<Frame> v(hdr[1]);
    for (auto& fr : v) {
        int32_t p[9];
        if (fread(p, 4, 9, f) != 9) { fprintf(stderr, "short file\n"); exit(2); }
        fr.w = p[0]; fr.h = p[1]; fr.k[0] = p[2]; fr.k[1] = p[3]; fr.k[2] = p[4]; fr.idelta = p[5];
        fr.nsend = p[6]; fr.e_short = p[7]; fr.e_tlast = p[8];
        size_t n = (size_t)fr.w * fr.h, ns = (size_t)fr.nsend;
        fr.src.resize(n); fr.exp.resize(n); fr.tlast.resize(ns);
        if (fread(fr.src.data(), 1, n, f) != n || fread(fr.exp.data(), 1, n, f) != n ||
            fread(fr.tlast.data(), 1, ns, f) != ns) {
            fprintf(stderr, "short file\n"); exit(2);
        }
    }
    fclose(f);
    return v;
}

int main(int argc, char** argv) {
    if (argc < 3) { fprintf(stderr, "usage: %s vectors.bin seed [--vcd file]\n", argv[0]); return 2; }
    std::vector<Frame> frames = load(argv[1]);
    const unsigned seed = (unsigned)atoi(argv[2]);
    const char* vcd = nullptr;
    for (int i = 3; i + 1 < argc; i++) if (!strcmp(argv[i], "--vcd")) vcd = argv[i + 1];

    auto ctx = std::make_unique<VerilatedContext>();
    auto top = std::make_unique<Vae_athresh>(ctx.get());
#if VM_TRACE
    std::unique_ptr<VerilatedVcdC> tr;
    if (vcd) { ctx->traceEverOn(true); tr.reset(new VerilatedVcdC); top->trace(tr.get(), 99); tr->open(vcd); }
#else
    (void)vcd;
#endif
    std::mt19937_64 rng(seed * 0x9E3779B97F4A7C15ull + 12345);
    auto U = [&]() { return std::uniform_real_distribution<double>(0.0, 1.0)(rng); };
    const bool full_rate = (seed == 0);

    // expected output sequence
    size_t total = 0;
    long exp_short = 0, exp_tlast = 0, got_short = 0, got_tlast = 0;
    for (auto& f : frames) { total += f.src.size(); exp_short += f.e_short; exp_tlast += f.e_tlast; }

    // stimulus state
    size_t fi = 0, pi = 0;           // frame / pixel being offered
    bool offered = false;            // current beat presented (must hold until accepted)
    double p_valid = 1.0, p_ready = 1.0;
    int gap = 0;                     // idle cycles before the next frame's SOF
    // checker state
    size_t of = 0, op = 0;           // expected output frame / pixel
    uint64_t mism = 0, proto = 0, compared = 0;
    bool prev_stall = false;
    uint32_t prev_data = 0;
    // throughput bookkeeping (seed 0)
    std::vector<uint64_t> sof_cycle(frames.size() + 1, 0);
    uint64_t last_out_cycle = 0;

    auto pick_rates = [&]() {
        if (full_rate) { p_valid = p_ready = 1.0; gap = 0; return; }
        double r = U();
        p_valid = r < 0.2 ? 1.0 : (r < 0.3 ? 0.05 + 0.1 * U() : 0.3 + 0.7 * U());
        r = U();
        p_ready = r < 0.2 ? 1.0 : (r < 0.3 ? 0.05 + 0.1 * U() : 0.3 + 0.7 * U());
        gap = U() < 0.5 ? 0 : (int)(U() * 40);
    };
    pick_rates();

    top->clk = 0; top->rst_n = 0;
    top->s_tvalid = 0; top->m_ready = 0;
    for (int i = 0; i < 5; i++) { top->clk = 0; top->eval(); top->clk = 1; top->eval(); }
    top->rst_n = 1;

    const uint64_t max_cycles = 200ull * total + 2000000ull;
    uint64_t cyc = 0;
    int tail = 0;
    while (cyc < max_cycles) {
        // ---- drive inputs (before the rising edge)
        bool have = fi < frames.size();
        if (have && !offered) {
            if (pi == 0 && gap > 0) gap--;
            else if (full_rate || U() < p_valid) offered = true;
        }
        if (offered) {
            const Frame& F = frames[fi];
            top->s_tvalid = 1;
            top->s_tdata = F.src[pi];
            top->s_tuser = (pi == 0);
            top->s_tlast = F.tlast[pi];
        } else {
            top->s_tvalid = 0;
            top->s_tdata = rng() & 0xff;
            top->s_tuser = rng() & 1;
            top->s_tlast = rng() & 1;
        }
        if (offered && pi == 0) {
            const Frame& F = frames[fi];
            top->cfg_w = F.w; top->cfg_h = F.h;
            top->cfg_k0 = F.k[0]; top->cfg_k1 = F.k[1]; top->cfg_k2 = F.k[2];
            top->cfg_idelta = F.idelta & 0x1ff;
        } else {  // garbage: the block must use its shadow copy
            top->cfg_w = rng() & 0xffff; top->cfg_h = rng() & 0xffff;
            top->cfg_k0 = rng() & 31; top->cfg_k1 = rng() & 31; top->cfg_k2 = rng() & 31;
            top->cfg_idelta = rng() & 0x1ff;
        }
        top->m_ready = (full_rate || U() < p_ready) ? 1 : 0;
        top->clk = 0;
        top->eval();
#if VM_TRACE
        if (tr) tr->dump(2 * cyc);
#endif

        // ---- sample handshakes
        const bool s_fire = top->s_tvalid && top->s_tready;
        got_short += top->err_short_frame;
        got_tlast += top->err_tlast;
        const bool m_fire = top->m_valid && top->m_ready;
        uint32_t data = ((uint32_t)top->m_bits << 0) | ((uint32_t)top->m_sof << 3) |
                        ((uint32_t)top->m_eof << 4) | ((uint32_t)top->m_x << 5);
        uint32_t ydata = top->m_y;
        if (prev_stall) {
            if (!top->m_valid || ((data ^ prev_data) != 0)) {
                if (proto < 10) fprintf(stderr, "PROTOCOL: output changed while stalled at cycle %llu\n",
                                        (unsigned long long)cyc);
                proto++;
            }
        }
        prev_stall = top->m_valid && !top->m_ready;
        prev_data = data;
        if (m_fire) {
            if (of >= frames.size()) {
                if (proto < 10) fprintf(stderr, "PROTOCOL: extra output beat at cycle %llu\n",
                                        (unsigned long long)cyc);
                proto++;
            } else {
                const Frame& F = frames[of];
                int ex = op % F.w, ey = op / F.w;
                unsigned eb = F.exp[op];
                bool esof = (op == 0), eeof = (op == F.src.size() - 1);
                bool bad = top->m_bits != eb || top->m_x != ex || ydata != (uint32_t)ey ||
                           top->m_sof != esof || top->m_eof != eeof;
                compared++;
                if (bad) {
                    if (mism < 20)
                        fprintf(stderr, "MISMATCH frame %zu (W=%d H=%d k=%d/%d/%d id=%d) px %zu: "
                                "got bits=%u x=%u y=%u sof=%u eof=%u, exp bits=%u x=%d y=%d sof=%d eof=%d\n",
                                of, F.w, F.h, F.k[0], F.k[1], F.k[2], F.idelta, op, top->m_bits, top->m_x,
                                ydata, top->m_sof, top->m_eof, eb, ex, ey, esof, eeof);
                    mism++;
                }
                last_out_cycle = cyc;
                if (++op == F.src.size()) { op = 0; of++; }
            }
        }
        if (s_fire) {
            if (pi == 0) sof_cycle[fi] = cyc;
            offered = false;
            if (++pi == (size_t)frames[fi].nsend) {
                pi = 0; fi++;
                pick_rates();
            }
        }

        // ---- rising edge
        top->clk = 1;
        top->eval();
#if VM_TRACE
        if (tr) tr->dump(2 * cyc + 1);
#endif
        cyc++;
        if (fi >= frames.size() && of >= frames.size()) {
            if (++tail > 2000) break;   // keep running a while to catch extra beats
        }
    }
#if VM_TRACE
    if (tr) tr->close();
#endif
    top->final();

    bool timeout = of < frames.size();
    if (timeout) fprintf(stderr, "TIMEOUT: received %zu/%zu frames (in frame %zu px %zu)\n",
                         of, frames.size(), fi, pi);

    if (full_rate) {
        // frame period from SOF accept to next SOF accept vs. documented formula
        int bad_cyc = 0;
        for (size_t f = 0; f + 1 < frames.size(); f++) {
            const Frame& F = frames[f];
            int km = std::max(F.k[0], std::max(F.k[1], F.k[2]));
            long R = (km - 1) / 2;
            long form = R * std::max(F.w, 3) + (long)F.h * std::max(F.w + R, 3L) + 10;
            long meas = (long)(sof_cycle[f + 1] - sof_cycle[f]);
            if (meas != form) {
                if (bad_cyc < 5) fprintf(stderr, "cycles frame %zu W=%d H=%d R=%ld: measured %ld formula %ld\n",
                                         f, F.w, F.h, R, meas, form);
                bad_cyc++;
            }
            if (F.w == 320 && F.h == 240 && R == 11 && f < frames.size())
                printf("  cycles/frame 320x240 R=11: %ld (%.3f cyc/px)\n", meas, meas / 76800.0);
        }
        printf("  cycles/frame formula R*max(W,3)+H*max(W+R,3)+10: %s (%d deviations)\n",
               bad_cyc ? "MISMATCH" : "exact for all back-to-back frames", bad_cyc);
        if (bad_cyc) proto++;
    }

    const bool err_ok = (got_short == exp_short) && (got_tlast == exp_tlast);
    if (!err_ok) proto++;
    printf("seed %u: frames %zu, pixels compared %llu / %zu, mismatches %llu, protocol errors %llu, "
           "err_short_frame %ld/%ld, err_tlast %ld/%ld (got/exp), cycles %llu%s\n", seed, frames.size(),
           (unsigned long long)compared, total, (unsigned long long)mism, (unsigned long long)proto,
           got_short, exp_short, got_tlast, exp_tlast, (unsigned long long)cyc, timeout ? " TIMEOUT" : "");
    return (mism || proto || timeout || compared != total) ? 1 : 0;
}
