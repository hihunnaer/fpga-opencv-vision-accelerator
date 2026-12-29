// Unit-level Verilator test bench for cca_core_rc alone (no front end), sibling of tb/core/core_tb.cpp.
// Input:  per frame "W H MIN_AREA ABORT_AT" then W*H chars 0/1 ; ABORT_AT=-1 for none (else an abort beat
//         replaces pixel ABORT_AT). Frames are streamed back to back on one instance (no reset between frames).
// Output: per frame "F fid blob_count peak_live ovf abort stall nbeats allocs blobcount32" + blob lines
//         "B xmin ymin w h area sx sy" in emission order, plus "E k" = number of record beats seen before the
//         core accepted the frame's last pixel (records emitted mid-frame).
#include "Vcca_core_rc.h"
#include "verilated.h"
#ifdef CORE_TRACE
#include "verilated_vcd_c.h"
#endif
#include <cstdio>
#include <cstdlib>
#include <vector>
#include <random>
int main(int argc, char** argv) {
    Verilated::commandArgs(argc, argv);
    if (argc < 4) { fprintf(stderr, "usage: core_rc_tb in out seed [gap] [bp]\n"); return 2; }
    FILE* fi = fopen(argv[1], "r"); FILE* fo = fopen(argv[2], "w");
    if (!fi || !fo) { perror("open"); return 2; }
    std::mt19937 rng(atoi(argv[3]));
    double gap = argc > 4 ? atof(argv[4]) : 0.2, bp = argc > 5 ? atof(argv[5]) : 0.3;
    std::uniform_real_distribution<double> U(0, 1);
    Vcca_core_rc* t = new Vcca_core_rc;
    vluint64_t simt = 0;
#ifdef CORE_TRACE
    Verilated::traceEverOn(true);
    VerilatedVcdC* vcd = new VerilatedVcdC;
    t->trace(vcd, 3);
    vcd->open(getenv("VCD") ? getenv("VCD") : "core_rc.vcd");
#define DUMP() vcd->dump(simt++)
#else
#define DUMP() (void)simt
#endif
    t->clk = 0; t->rst = 1; t->i_valid = 0; t->r_ready = 0;
    auto tick = [&]() { t->clk = 0; t->eval(); DUMP(); t->clk = 1; t->eval(); DUMP(); };
    for (int i = 0; i < 4; i++) tick();
    t->rst = 0;
    long cyc = 0;
    int W, H, MA, AB;
    while (fscanf(fi, "%d %d %d %d", &W, &H, &MA, &AB) == 4) {
        std::vector<int> px(W * H);
        for (int i = 0; i < W * H; i++) { int c; do c = fgetc(fi); while (c != '0' && c != '1'); px[i] = c - '0'; }
        t->cfg_w = W; t->cfg_min_area = MA;
        int idx = 0; int npix = (AB >= 0) ? AB : W * H; bool sent_abort = AB < 0;
        std::vector<uint32_t> beats; bool got_last = false; long idle = 0; long early = 0;
        while (!got_last) {
            bool v = false;
            if (idx < npix || !sent_abort) v = U(rng) >= gap;
            t->i_valid = v;
            if (idx < npix) {
                int x = idx % W;
                t->i_bit = px[idx]; t->i_eol = (x == W - 1); t->i_eof = (idx == W * H - 1); t->i_abort = 0;
            } else { t->i_bit = 0; t->i_eol = 0; t->i_eof = 0; t->i_abort = 1; }
            t->r_ready = U(rng) >= bp;
            t->clk = 0; t->eval(); DUMP();
            bool acc = t->i_valid && t->i_ready;
            bool rec = t->r_valid && t->r_ready;
            uint32_t rd = t->r_data; bool rl = t->r_last;
            t->clk = 1; t->eval(); DUMP(); cyc++;
            if (rec) { beats.push_back(rd); if (rl) got_last = true; if (idx < npix || !sent_abort) early++; }
            if (acc) { if (idx < npix) idx++; else sent_abort = true; }
            if (++idle > 20000000) { fprintf(stderr, "TIMEOUT\n"); return 3; }
        }
        t->i_valid = 0;
        for (int i = 0; i < 3; i++) tick();
        size_t nb = beats.size();
        uint32_t m0 = beats[nb - 2], m1 = beats[nb - 1];
        fprintf(fo, "F %u %u %u %u %u %u %zu %u %u\n", (m0 >> 16) & 0xff, m0 & 0xffff, m1 >> 16, m1 & 1, (m1 >> 1) & 1,
                (unsigned)t->st_stall_cycles, nb, (unsigned)t->st_allocs, (unsigned)t->st_blob_count);
        fprintf(fo, "E %ld\n", early);
        for (size_t b = 0; b + 2 < nb; b += 5)
            fprintf(fo, "B %u %u %u %u %u %u %u\n", beats[b] & 0xffff, beats[b] >> 16, beats[b + 1] & 0xffff,
                    beats[b + 1] >> 16, beats[b + 2], beats[b + 3], beats[b + 4]);
    }
    fprintf(stderr, "cycles=%ld\n", cyc);
#ifdef CORE_TRACE
    vcd->close();
#endif
    fclose(fo); delete t; return 0;
}
