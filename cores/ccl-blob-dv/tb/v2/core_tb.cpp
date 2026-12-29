// Core-level Verilator testbench for cca_link_core (v2.0): drives per-pixel {obst, ll, lu, lw, cls, px, py, pz}
// directly (no front end) from a file, with random i_valid gaps and random o_ready / d_ready, frames back to back
// without reset; dumps every output beat and the cycles each frame took (first presentation -> footer TLAST).
// Input  (uint32 LE): "LKCT" 1 n_frames rings cols dbg_en n_min, then per frame rings*cols x 3 words:
//        w0 = obst | ll<<1 | lu<<2 | lw<<3 | cls<<4, w1 = px[15:0] | py[15:0]<<16, w2 = pz[15:0]
// Output (uint32 LE): "LKCO" 1, records (kind, data, flags): 1 obj beat (flags bit0 last, bit1 user), 2 dbg beat
//        (flags bit0 last), 4 frame cycles (data = cycles, flags = frame index)
// Usage: core_tb --in F --out F [--seed S] [--gap P] [--bp P] [--watchdog N]
#include <cinttypes>
#include <cstdio>
#include <cstdlib>
#include <random>
#include <string>
#include <vector>

#include "Vcca_link_core.h"
#include "verilated.h"

int main(int argc, char** argv) {
    std::string in_file, out_file;
    uint64_t seed = 1, watchdog = 100000;
    double gap = 0, bp = 0;
    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        if (a == "--in") in_file = argv[++i];
        else if (a == "--out") out_file = argv[++i];
        else if (a == "--seed") seed = strtoull(argv[++i], nullptr, 0);
        else if (a == "--gap") gap = atof(argv[++i]);
        else if (a == "--bp") bp = atof(argv[++i]);
        else if (a == "--watchdog") watchdog = strtoull(argv[++i], nullptr, 0);
    }
    FILE* fi = fopen(in_file.c_str(), "rb");
    if (!fi) return 2;
    uint32_t h[7];
    if (fread(h, 4, 7, fi) != 7 || h[0] != 0x54434B4Cu) { fprintf(stderr, "bad header\n"); return 2; }
    uint32_t nf = h[2], rings = h[3], cols = h[4], dbg_en = h[5], n_min = h[6];
    std::vector<uint32_t> px((size_t)nf * rings * cols * 3);
    if (fread(px.data(), 4, px.size(), fi) != px.size()) { fprintf(stderr, "truncated\n"); return 2; }
    fclose(fi);
    FILE* fo = fopen(out_file.c_str(), "wb");
    uint32_t oh[2] = {0x4F434B4Cu, 1};
    fwrite(oh, 4, 2, fo);
    auto emit = [&](uint32_t k, uint32_t d, uint32_t f) { uint32_t r[3] = {k, d, f}; fwrite(r, 4, 3, fo); };

    VerilatedContext* ctx = new VerilatedContext;
    ctx->commandArgs(argc, argv);
    Vcca_link_core* t = new Vcca_link_core{ctx};
    std::mt19937_64 rng(seed);
    std::uniform_real_distribution<double> U(0, 1);
    auto edge = [&]() { t->clk = 0; t->eval(); ctx->timeInc(1); t->clk = 1; t->eval(); ctx->timeInc(1); };
    t->rst = 1; t->i_valid = 0; t->o_ready = 0; t->d_ready = 0; t->cfg_n_min = n_min; t->cfg_dbg_en = dbg_en;
    for (int i = 0; i < 3; i++) edge();
    t->rst = 0;
    size_t total = (size_t)nf * rings * cols, pos = 0;
    uint64_t cyc = 0, last = 0, footers = 0, fstart = 0;
    bool vld = false, started = false;
    while (footers < nf) {
        if (!vld && pos < total && U(rng) >= gap) vld = true;
        if (vld) {
            const uint32_t* p = &px[pos * 3];
            t->i_obst = p[0] & 1; t->i_ll = (p[0] >> 1) & 1; t->i_lu = (p[0] >> 2) & 1; t->i_lw = (p[0] >> 3) & 1;
            t->i_cls = (p[0] >> 4) & 3; t->i_px = p[1] & 0xFFFF; t->i_py = p[1] >> 16; t->i_pz = p[2] & 0xFFFF;
            if (!started) { started = true; fstart = cyc; }
        }
        t->i_valid = vld;
        t->o_ready = U(rng) >= bp;
        t->d_ready = U(rng) >= bp;
        t->clk = 0; t->eval();
        bool ifire = t->i_valid && t->i_ready, ofire = t->o_valid && t->o_ready, dfire = t->d_valid && t->d_ready;
        if (ofire) {
            emit(1, t->o_data, (t->o_last ? 1u : 0u) | (t->o_user ? 2u : 0u));
            if (t->o_last && t->o_user) { emit(4, (uint32_t)(cyc - fstart + 1), (uint32_t)footers); footers++; started = false; }
        }
        if (dfire) emit(2, t->d_data, t->d_last ? 1u : 0u);
        ctx->timeInc(1); t->clk = 1; t->eval(); ctx->timeInc(1);
        cyc++;
        if (ifire) { vld = false; pos++; }
        if (ifire || ofire || dfire) last = cyc;
        else if (cyc - last > watchdog) { printf("FATAL watchdog at frame %" PRIu64 "\n", footers); fclose(fo); return 3; }
        if (ctx->gotFinish()) { printf("FATAL $stop\n"); fclose(fo); return 3; }
    }
    for (int i = 0; i < 8; i++) {   // trailing debug beats
        t->d_ready = 1; t->clk = 0; t->eval();
        if (t->d_valid) emit(2, t->d_data, t->d_last ? 1u : 0u);
        ctx->timeInc(1); t->clk = 1; t->eval(); ctx->timeInc(1);
    }
    fclose(fo);
    t->final();
    printf("RESULT frames=%u cycles=%" PRIu64 "\n", nf, cyc);
    return 0;
}
