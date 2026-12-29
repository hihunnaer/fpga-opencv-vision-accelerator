// Full-system Verilator harness for aruco_frontend.
// usage: tb_system <vecdir> <beats_out> <seed> [stats_out]
//  - reads <vecdir>/list.txt (see tests/sysvec.py), streams each frame on s_axis_video
//    with random TVALID gaps, random TREADY back-pressure on m_axis_cand (seed>0),
//  - programs the CSR over AXI4-Lite before each frame's SOF (while the previous
//    frame is still in flight -> exercises shadowing),
//  - writes every received beat (192-bit hex + tlast) to <beats_out>,
//  - checks AXI4-Stream stability on m_axis_cand (valid held, data stable while stalled).
#include "Varuco_frontend.h"
#include "verilated.h"
#if VM_COVERAGE
#include "verilated_cov.h"
#endif
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cstdint>
#include <string>
#include <vector>
#include <random>

static Varuco_frontend* top;
static uint64_t cyc = 0;
static std::mt19937_64 rng;
static double p_in = 1.0, p_out = 1.0;
static FILE* fbeats;
static long nbeats = 0, footers = 0, proto_err = 0;
static std::vector<uint64_t> footer_cycle;
static bool prev_stall = false;
static uint32_t prev_data[6];
static int prev_last;

static bool coin(double p) { return std::uniform_real_distribution<double>(0, 1)(rng) < p; }

static void tick() {
    // values presented now are sampled at this rising edge
    bool fire = top->m_axis_cand_tvalid && top->m_axis_cand_tready;
    if (top->m_axis_cand_tvalid) {
        if (prev_stall) {
            for (int i = 0; i < 6; i++)
                if (prev_data[i] != top->m_axis_cand_tdata[i]) proto_err++;
            if (prev_last != top->m_axis_cand_tlast) proto_err++;
        }
    } else if (prev_stall) proto_err++;
    if (fire) {
        for (int i = 5; i >= 0; i--) fprintf(fbeats, "%08x", top->m_axis_cand_tdata[i]);
        fprintf(fbeats, " %d\n", (int)top->m_axis_cand_tlast);
        nbeats++;
        if (top->m_axis_cand_tlast) { footers++; footer_cycle.push_back(cyc); }
    }
    prev_stall = top->m_axis_cand_tvalid && !top->m_axis_cand_tready;
    for (int i = 0; i < 6; i++) prev_data[i] = top->m_axis_cand_tdata[i];
    prev_last = top->m_axis_cand_tlast;
    top->clk = 1; top->eval();
    top->clk = 0;
    top->m_axis_cand_tready = coin(p_out);
    top->eval();
    cyc++;
}

static void axil_write(uint8_t addr, uint32_t data) {
    top->s_axil_awaddr = addr; top->s_axil_awvalid = 1;
    top->s_axil_wdata = data; top->s_axil_wstrb = 0xF; top->s_axil_wvalid = 1;
    top->s_axil_bready = 1;
    bool aw = false, w = false;
    for (int t = 0; t < 100; t++) {
        top->eval();
        bool awf = top->s_axil_awvalid && top->s_axil_awready;
        bool wf = top->s_axil_wvalid && top->s_axil_wready;
        tick();
        if (awf) { aw = true; top->s_axil_awvalid = 0; }
        if (wf) { w = true; top->s_axil_wvalid = 0; }
        top->eval();
        if (aw && w && top->s_axil_bvalid) { tick(); top->s_axil_bready = 0; return; }
    }
    fprintf(stderr, "AXI write timeout\n"); exit(2);
}

static uint32_t axil_read(uint8_t addr) {
    top->s_axil_araddr = addr; top->s_axil_arvalid = 1; top->s_axil_rready = 1;
    for (int t = 0; t < 100; t++) {
        top->eval();
        bool af = top->s_axil_arvalid && top->s_axil_arready;
        tick();
        if (af) top->s_axil_arvalid = 0;
        top->eval();
        if (top->s_axil_rvalid) { uint32_t d = top->s_axil_rdata; tick(); top->s_axil_rready = 0; return d; }
    }
    fprintf(stderr, "AXI read timeout\n"); exit(2);
}

struct Frame { std::string raw; int W, H, k0, k1, k2, idelta, minp, maxp, border, en; uint64_t acc, cor; long npix; };

int main(int argc, char** argv) {
    if (argc < 4) { fprintf(stderr, "usage\n"); return 2; }
    Verilated::commandArgs(argc, argv);
    std::string dir = argv[1];
    int seed = atoi(argv[3]);
    rng.seed(seed * 7919 + 1);
    if (seed > 0) { p_in = 0.5 + 0.5 * coin(0.5) * 0.9; p_out = 0.3 + 0.6 * coin(0.5); }
    fbeats = fopen(argv[2], "w");
    std::vector<Frame> fr;
    FILE* fl = fopen((dir + "/list.txt").c_str(), "r");
    char raw[256]; Frame f;
    unsigned long long acc, cor;
    char line[1024];
    while (fgets(line, sizeof line, fl)) {
        f.npix = -1;
        int n = sscanf(line, "%255s %d %d %d %d %d %d %d %d %llx %llx %d %d %ld", raw, &f.W, &f.H, &f.k0, &f.k1, &f.k2,
                  &f.idelta, &f.minp, &f.maxp, &acc, &cor, &f.border, &f.en, &f.npix);
        if (n < 13) continue;
        f.raw = raw; f.acc = acc; f.cor = cor; fr.push_back(f);
    }
    fclose(fl);
    top = new Varuco_frontend;
    top->clk = 0; top->rst_n = 0;
    top->s_axis_video_tvalid = 0; top->m_axis_cand_tready = 1;
    top->s_axil_awvalid = 0; top->s_axil_wvalid = 0; top->s_axil_arvalid = 0;
    top->s_axil_bready = 0; top->s_axil_rready = 0;
    for (int i = 0; i < 10; i++) tick();
    top->rst_n = 1;
    for (int i = 0; i < 5; i++) tick();
    if (axil_read(0x60) != 0x41455831) { fprintf(stderr, "bad ID register\n"); return 1; }

    std::vector<uint64_t> sof_cycle;
    long stall_in = 0;
    for (size_t i = 0; i < fr.size(); i++) {
        const Frame& F = fr[i];
        std::vector<uint8_t> px((size_t)F.W * F.H);
        FILE* fp = fopen((dir + "/" + F.raw).c_str(), "rb");
        if (!fp || fread(px.data(), 1, px.size(), fp) != px.size()) { fprintf(stderr, "read %s\n", F.raw.c_str()); return 2; }
        fclose(fp);
        // program configuration for this frame (previous frame may still be in flight)
        axil_write(0x00, F.en); axil_write(0x04, F.W); axil_write(0x08, F.H);
        axil_write(0x0C, F.k0); axil_write(0x10, F.k1); axil_write(0x14, F.k2);
        axil_write(0x18, (uint32_t)F.idelta & 0x1FF);
        axil_write(0x1C, F.minp); axil_write(0x20, F.maxp);
        axil_write(0x24, (uint32_t)F.acc); axil_write(0x28, (uint32_t)(F.acc >> 32));
        axil_write(0x2C, (uint32_t)F.cor); axil_write(0x30, (uint32_t)(F.cor >> 32));
        axil_write(0x34, F.border);
        size_t n = (F.npix >= 0 && (size_t)F.npix < px.size()) ? (size_t)F.npix : px.size(), k = 0;
        bool pend = false;   // AXI4-Stream source rule: once TVALID is high it stays high until accepted
        while (k < n) {
            bool v = pend || coin(p_in);
            top->s_axis_video_tvalid = v;
            top->s_axis_video_tdata = px[k];
            top->s_axis_video_tuser = (k == 0);
            top->s_axis_video_tlast = ((k % F.W) == (size_t)F.W - 1);
            top->eval();
            bool acc_ = v && top->s_axis_video_tready;
            if (v && !top->s_axis_video_tready) stall_in++;
            if (acc_ && k == 0) sof_cycle.push_back(cyc);
            tick();
            pend = v && !acc_;
            if (acc_) k++;
            if (acc_ && (seed & 1) && k == n / 2) {
                // shadowing check: scribble every config register in the middle of the frame;
                // the frame in flight must not be affected (next frame reprograms them)
                top->s_axis_video_tvalid = 0;
                for (int a = 0x00; a <= 0x34; a += 4) axil_write((uint8_t)a, (uint32_t)rng());
            }
            if (cyc > 4000000000ULL) { fprintf(stderr, "timeout\n"); return 3; }
        }
        top->s_axis_video_tvalid = 0;
        // random inter-frame gap
        int gap = seed > 0 ? (int)(rng() % 2000) : 0;
        for (int g = 0; g < gap; g++) tick();
    }
    uint64_t t0 = cyc;
    while (footers < (long)fr.size() && cyc - t0 < 200000000ULL) tick();
    for (int i = 0; i < 50; i++) tick();
    uint32_t frames = axil_read(0x40), stalls = axil_read(0x58), lastcyc = axil_read(0x5C);
    uint32_t err_short = axil_read(0x64), err_tlast = axil_read(0x68);
    long exp_short = 0;
    for (auto& F : fr) if (F.npix >= 0 && F.npix < (long)F.W * F.H) exp_short++;
    printf("err_short %u (expected %ld) err_tlast %u (expected 0)\n", err_short, exp_short, err_tlast);
    if ((long)err_short != exp_short || err_tlast != 0) { fprintf(stderr, "error counters wrong\n"); return 1; }
    // read back every register (config readback + status) and poke a read-only/unused address
    printf("csr:");
    for (int a = 0; a <= 0x68; a += 4) printf(" %x", axil_read((uint8_t)a));
    printf("\n");
    axil_write(0x40, 0xdeadbeef);   // RO: must be ignored
    if (axil_read(0x40) != frames) { fprintf(stderr, "RO register was written\n"); return 1; }
    fclose(fbeats);
    if (argc > 4) {
        FILE* fs = fopen(argv[4], "w");
        fprintf(fs, "{\"seed\": %d, \"p_in\": %.3f, \"p_out\": %.3f, \"frames\": %zu, \"footers\": %ld, \"beats\": %ld, "
                    "\"proto_err\": %ld, \"csr_frames\": %u, \"csr_stalls\": %u, \"tb_stalls\": %ld, \"csr_lastcyc\": %u, \"cycles\": %llu, "
                    "\"sof_cycle\": [", seed, p_in, p_out, fr.size(), footers, nbeats, proto_err, frames, stalls,
                stall_in, lastcyc, (unsigned long long)cyc);
        for (size_t i = 0; i < sof_cycle.size(); i++) fprintf(fs, "%s%llu", i ? "," : "", (unsigned long long)sof_cycle[i]);
        fprintf(fs, "], \"footer_cycle\": [");
        for (size_t i = 0; i < footer_cycle.size(); i++) fprintf(fs, "%s%llu", i ? "," : "", (unsigned long long)footer_cycle[i]);
        fprintf(fs, "]}\n");
        fclose(fs);
    }
    printf("seed %d: frames %zu footers %ld beats %ld proto_err %ld cycles %llu csr_frames %u\n", seed, fr.size(),
           footers, nbeats, proto_err, (unsigned long long)cyc, frames);
#if VM_COVERAGE
    if (getenv("AE_COV")) VerilatedCov::write(getenv("AE_COV"));
#endif
    top->final();
    delete top;
    return (footers == (long)fr.size() && proto_err == 0 && frames == fr.size()) ? 0 : 1;
}
