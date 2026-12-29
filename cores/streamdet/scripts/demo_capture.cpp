// Minimal capture driver for the demo (scripts/make_demo.py). NOT part of the regression:
// the verification harness is tb/verilator/tb_top.cpp. This driver only *records* what the
// RTL emits so the demo GIF is drawn from real m_axis_det packets.
//
//   Vstreamdet_top --beats beats.bin --out out.bin --F 4 --w 128 --h 128 --thresh -135 [--in periodic|always]
//
// beats.bin: uint16 per input beat (pixel | sof<<8 | eol<<9), same format as tb/verilator.
//            -DSD_PCB (PCB top, docs/pcb.md): uint32 per beat (pixel16 | sof<<16 | eol<<17).
// out.bin:   per m_axis handshake three uint64: tdata, tlast, clock.
// stdout:    one JSON line with cycles / beats / input stall clocks.
#include <verilated.h>
#include "Vstreamdet_top.h"

#include <cinttypes>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <memory>
#include <string>
#include <vector>

#ifdef SD_PCB
typedef uint32_t beat_t;
static const int BEAT_SHIFT = 16;
#else
typedef uint16_t beat_t;
static const int BEAT_SHIFT = 8;
#endif

int main(int argc, char** argv) {
    auto ctx = std::make_unique<VerilatedContext>();
    ctx->commandArgs(argc, argv);
    std::string beats_path, out_path, in_mode = "periodic";
    int F = 4, W = 128, H = 128, thresh = 0;
    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        auto nx = [&]() { return std::string(argv[++i]); };
        if (a == "--beats") beats_path = nx();
        else if (a == "--out") out_path = nx();
        else if (a == "--F") F = std::stoi(nx());
        else if (a == "--w") W = std::stoi(nx());
        else if (a == "--h") H = std::stoi(nx());
        else if (a == "--thresh") thresh = std::stoi(nx());
        else if (a == "--in") in_mode = nx();
    }
    std::vector<beat_t> beats;
    {
        std::ifstream f(beats_path, std::ios::binary);
        if (!f) { fprintf(stderr, "cannot open %s\n", beats_path.c_str()); return 2; }
        std::vector<char> b((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
        beats.resize(b.size() / sizeof(beat_t));
        memcpy(beats.data(), b.data(), b.size());
    }
    size_t n_sof = 0;
    for (auto b : beats) n_sof += (b >> BEAT_SHIFT) & 1;

    auto top = std::make_unique<Vstreamdet_top>(ctx.get());
    uint64_t cyc = 0;
    auto tick = [&]() { top->clk = 0; top->eval(); top->clk = 1; top->eval(); cyc++; };
    top->m_axis_tready = 1;
    top->s_axis_tvalid = 0;
    top->s_axil_awvalid = top->s_axil_wvalid = top->s_axil_arvalid = 0;
    top->s_axil_bready = top->s_axil_rready = 1;
    top->s_axil_wstrb = 0xF;
    top->rst_n = 0;
    for (int i = 0; i < 16; i++) tick();
    top->rst_n = 1;
    for (int i = 0; i < 4; i++) tick();

    auto csr_write = [&](uint8_t a, uint32_t v) {
        top->s_axil_awaddr = a; top->s_axil_wdata = v;
        top->s_axil_awvalid = 1; top->s_axil_wvalid = 1;
        bool awd = false, wd = false;
        for (int i = 0; i < 1000; i++) {
            top->clk = 0; top->eval();
            bool aw_hs = top->s_axil_awvalid && top->s_axil_awready;
            bool w_hs = top->s_axil_wvalid && top->s_axil_wready;
            bool b_hs = top->s_axil_bvalid && top->s_axil_bready;
            top->clk = 1; top->eval(); cyc++;
            if (aw_hs) { awd = true; top->s_axil_awvalid = 0; }
            if (w_hs) { wd = true; top->s_axil_wvalid = 0; }
            if (b_hs && awd && wd) return;
        }
        fprintf(stderr, "CSR write timeout\n"); exit(3);
    };
    auto csr_read = [&](uint8_t a) -> uint32_t {
        top->s_axil_araddr = a; top->s_axil_arvalid = 1;
        for (int i = 0; i < 1000; i++) {
            top->clk = 0; top->eval();
            bool ar_hs = top->s_axil_arvalid && top->s_axil_arready;
            bool r_hs = top->s_axil_rvalid && top->s_axil_rready;
            uint32_t d = top->s_axil_rdata;
            top->clk = 1; top->eval(); cyc++;
            if (ar_hs) top->s_axil_arvalid = 0;
            if (r_hs) return d;
        }
        fprintf(stderr, "CSR read timeout\n"); exit(3);
    };
    csr_write(0x08, W);
    csr_write(0x0C, H);
    csr_write(0x10, (uint32_t)thresh & 0xFFFF);

    std::vector<uint64_t> out;
    size_t pos = 0, footers = 0;
    uint64_t sched = cyc, stall = 0, idle_since = 0;
    bool valid = false;
    while (true) {
        if (!valid && pos < beats.size() && (in_mode == "always" || cyc >= sched)) valid = true;
        top->s_axis_tvalid = valid;
        if (valid) {
            beat_t b = beats[pos];
            top->s_axis_tdata = b & ((1u << BEAT_SHIFT) - 1); top->s_axis_tuser = (b >> BEAT_SHIFT) & 1;
            top->s_axis_tlast = (b >> (BEAT_SHIFT + 1)) & 1;
        }
        top->clk = 0; top->eval();
        if (valid && !top->s_axis_tready) stall++;
        if (valid && top->s_axis_tready) { pos++; valid = false; sched += F; }
        if (top->m_axis_tvalid && top->m_axis_tready) {
            out.push_back(top->m_axis_tdata); out.push_back(top->m_axis_tlast); out.push_back(cyc);
            if (top->m_axis_tlast) footers++;
            idle_since = cyc;
        }
        top->clk = 1; top->eval(); cyc++;
        if (pos == beats.size() && footers >= n_sof && cyc - idle_since > 2000) break;
        if (cyc > 4000000000ULL) { fprintf(stderr, "timeout\n"); return 4; }
    }
    uint32_t stall_csr = csr_read(0x30), frames = csr_read(0x18), dets = csr_read(0x1C);
    top->final();
    FILE* f = fopen(out_path.c_str(), "wb");
    fwrite(out.data(), 8, out.size(), f);
    fclose(f);
    printf("{\"cycles\": %" PRIu64 ", \"in_beats\": %zu, \"out_beats\": %zu, \"footers\": %zu, "
           "\"in_stall\": %" PRIu64 ", \"in_stall_csr\": %u, \"frame_cnt\": %u, \"det_cnt\": %u}\n",
           cyc, beats.size(), out.size() / 3, footers, stall, stall_csr, frames, dets);
    return 0;
}
