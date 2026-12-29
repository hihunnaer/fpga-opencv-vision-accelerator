// Verilator C++ harness for h264_enc_top.
// usage: Vh264_enc_top <stim.txt> <out_prefix> <seed> <p_valid%> <p_bs_ready%> <p_rec_ready%> [max_cycles]
// stim.txt lines:  B <hex word>   AXIS beat: bits[15:0]=tdata, bit16=tuser, bit17=tlast
//                  W <addr> <data> AXI-Lite write (hex)
//                  R <addr>        AXI-Lite read, value logged to <out_prefix>.csr
//                  I               wait until encoder idle (STATUS.busy==0 and outputs drained)
// outputs: <prefix>.264b  (u16 per byte: data | tlast<<8)
//          <prefix>.rec   (u64 per word: data | tuser<<32 | tlast<<33)
//          stdout: one JSON line with cycle statistics
#include "Vh264_enc_top.h"
#include "verilated.h"
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <string>
#include <vector>

struct Op { char k; uint32_t a, b; };
static uint64_t rng_s;
static inline uint32_t rnd() { rng_s ^= rng_s << 13; rng_s ^= rng_s >> 7; rng_s ^= rng_s << 17; return (uint32_t)(rng_s >> 11); }
static inline bool chance(int pct) { return (int)(rnd() % 100) < pct; }

int main(int argc, char** argv) {
    if (argc < 7) { fprintf(stderr, "usage\n"); return 2; }
    Verilated::commandArgs(1, argv);
    Verilated::randReset(2);                       // uninitialised state starts random (with --x-initial unique)
    Verilated::randSeed((int)strtol(argv[3], 0, 0));
    std::vector<Op> ops;
    {
        FILE* f = fopen(argv[1], "r");
        if (!f) { perror("stim"); return 2; }
        char k; 
        while (fscanf(f, " %c", &k) == 1) {
            Op o{k, 0, 0};
            if (k == 'B' || k == 'R') { if (fscanf(f, "%x", &o.a) != 1) return 2; }
            else if (k == 'W') { if (fscanf(f, "%x %x", &o.a, &o.b) != 2) return 2; }
            ops.push_back(o);
        }
        fclose(f);
    }
    std::string pre = argv[2];
    rng_s = 0x9E3779B97F4A7C15ull ^ (uint64_t)strtoull(argv[3], 0, 0) * 0x100000001B3ull;
    if (!rng_s) rng_s = 1;
    int p_valid = atoi(argv[4]), p_bs = atoi(argv[5]), p_rec = atoi(argv[6]);
    uint64_t max_cycles = argc > 7 ? strtoull(argv[7], 0, 0) : 2000000000ull;
    FILE* fbs = fopen((pre + ".264b").c_str(), "wb");
    FILE* frec = fopen((pre + ".rec").c_str(), "wb");
    FILE* fcsr = fopen((pre + ".csr").c_str(), "w");

    Vh264_enc_top* t = new Vh264_enc_top;
    uint64_t cyc = 0, nbytes = 0, nrec = 0, nframes = 0, in_beats = 0, last_out_cyc = 0;
    t->clk = 0; t->rst_n = 0;
    auto tick = [&]() { t->clk = 0; t->eval(); t->clk = 1; t->eval(); cyc++; };
    // reset
    t->s_axis_video_tvalid = 0; t->m_axis_bs_tready = 0; t->m_axis_rec_tready = 0;
    t->s_axil_awvalid = 0; t->s_axil_wvalid = 0; t->s_axil_bready = 0; t->s_axil_arvalid = 0; t->s_axil_rready = 0;
    for (int i = 0; i < 8; i++) tick();
    t->rst_n = 1;

    size_t pc = 0;
    // AXI-Lite transaction state
    int axl = 0;   // 0 idle, 1 write in progress, 2 read in progress
    bool aw_done = false, w_done = false;
    int idle_cnt = 0;
    bool in_valid = false;
    while (cyc < max_cycles) {
        // ---------------- drive inputs for this cycle (before rising edge)
        // output ready back-pressure
        t->m_axis_bs_tready = chance(p_bs);
        t->m_axis_rec_tready = chance(p_rec);
        // stimulus
        bool done = pc >= ops.size();
        if (!done) {
            Op& o = ops[pc];
            if (o.k == 'B') {
                if (!in_valid && chance(p_valid)) in_valid = true;
                t->s_axis_video_tvalid = in_valid;
                t->s_axis_video_tdata = o.a & 0xFFFF;
                t->s_axis_video_tuser = (o.a >> 16) & 1;
                t->s_axis_video_tlast = (o.a >> 17) & 1;
            } else {
                t->s_axis_video_tvalid = 0;
                if (o.k == 'W' && axl == 0) { axl = 1; aw_done = w_done = false; }
                if (o.k == 'R' && axl == 0) { axl = 2; }
                if (axl == 1) {
                    t->s_axil_awaddr = o.a; t->s_axil_wdata = o.b; t->s_axil_wstrb = 0xF;
                    t->s_axil_awvalid = !aw_done; t->s_axil_wvalid = !w_done; t->s_axil_bready = 1;
                } else if (axl == 2) {
                    t->s_axil_araddr = o.a; t->s_axil_arvalid = 1; t->s_axil_rready = 1;
                }
            }
        } else {
            t->s_axis_video_tvalid = 0;
        }
        t->clk = 0; t->eval();
        // sample handshakes (values before the edge)
        bool in_hs = t->s_axis_video_tvalid && t->s_axis_video_tready;
        bool bs_hs = t->m_axis_bs_tvalid && t->m_axis_bs_tready;
        bool rec_hs = t->m_axis_rec_tvalid && t->m_axis_rec_tready;
        bool aw_hs = t->s_axil_awvalid && t->s_axil_awready;
        bool w_hs = t->s_axil_wvalid && t->s_axil_wready;
        bool b_hs = t->s_axil_bvalid && t->s_axil_bready;
        bool ar_hs = t->s_axil_arvalid && t->s_axil_arready;
        bool r_hs = t->s_axil_rvalid && t->s_axil_rready;
        uint32_t rdata = t->s_axil_rdata;
        if (bs_hs) {
            uint16_t v = t->m_axis_bs_tdata | (t->m_axis_bs_tlast ? 0x100 : 0);
            fwrite(&v, 2, 1, fbs); nbytes++; last_out_cyc = cyc;
            if (t->m_axis_bs_tlast) nframes++;
        }
        if (rec_hs) {
            uint64_t v = (uint64_t)t->m_axis_rec_tdata | ((uint64_t)t->m_axis_rec_tuser << 32) | ((uint64_t)t->m_axis_rec_tlast << 33);
            fwrite(&v, 8, 1, frec); nrec++;
        }
        t->clk = 1; t->eval(); cyc++;
        // ---------------- post-edge bookkeeping
        if (!done) {
            Op& o = ops[pc];
            if (o.k == 'B') {
                if (in_hs) { in_valid = false; pc++; in_beats++; }
            } else if (o.k == 'W') {
                if (aw_hs) aw_done = true;
                if (w_hs) w_done = true;
                if (aw_done && w_done) { t->s_axil_awvalid = 0; t->s_axil_wvalid = 0; }
                if (b_hs) { axl = 0; t->s_axil_bready = 0; pc++; }
            } else if (o.k == 'R') {
                if (ar_hs) t->s_axil_arvalid = 0;
                if (r_hs) { fprintf(fcsr, "%02x %08x\n", o.a, rdata); axl = 0; t->s_axil_rready = 0; t->s_axil_arvalid = 0; pc++; }
            } else if (o.k == 'I') {
                // idle when nothing moved on the outputs for a while and the stimulus is consumed up to here
                if (!t->m_axis_bs_tvalid && !t->m_axis_rec_tvalid) idle_cnt++; else idle_cnt = 0;
                if (idle_cnt > 20000) { idle_cnt = 0; pc++; }
            } else pc++;
        } else {
            // drain: stop when no output activity for a while
            if (!t->m_axis_bs_tvalid && !t->m_axis_rec_tvalid && cyc - last_out_cyc > 50000) break;
        }
    }
    t->final();
    printf("{\"cycles\": %llu, \"in_beats\": %llu, \"out_bytes\": %llu, \"rec_words\": %llu, \"frames\": %llu, \"last_out_cycle\": %llu, \"timeout\": %s}\n",
           (unsigned long long)cyc, (unsigned long long)in_beats, (unsigned long long)nbytes, (unsigned long long)nrec,
           (unsigned long long)nframes, (unsigned long long)last_out_cyc, cyc >= max_cycles ? "true" : "false");
    fclose(fbs); fclose(frec); fclose(fcsr);
    delete t;
    return 0;
}
