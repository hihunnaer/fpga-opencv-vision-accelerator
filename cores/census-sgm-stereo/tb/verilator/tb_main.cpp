// Verilator C++ harness for sgm_top.
//
// usage: Vsgm_top <job.bin> <out.bin> [coverage.dat]
// The job file (written by scripts/run_rtl.py) contains the stream beats, AXI-Lite
// accesses and the back-pressure profile; the harness drives them cycle by cycle with
// seeded TVALID gaps and TREADY profiles, checks AXI4-Stream master rules on m_axis,
// and dumps every output beat. Bit-exactness is checked in Python against the golden.
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <random>
#include <string>
#include <vector>

#ifdef TB_STEREO_TOP
#include "Vstereo_top.h"          // v2.0: rectification + SGM (or RECT_ONLY)
using Vtop = Vstereo_top;
#else
#include "Vsgm_top.h"
using Vtop = Vsgm_top;
#endif
#include "verilated.h"
#if VM_COVERAGE
#include "verilated_cov.h"
#endif

struct Op {
    uint8_t code;
    uint32_t a = 0, b = 0;
    uint64_t k = 0;
    std::vector<uint16_t> data;
    std::vector<uint8_t> flags;
};

static uint32_t rd32(FILE* f) { uint32_t v; if (fread(&v, 4, 1, f) != 1) { fprintf(stderr, "short job\n"); exit(2);} return v; }
static uint64_t rd64(FILE* f) { uint64_t v; if (fread(&v, 8, 1, f) != 1) { fprintf(stderr, "short job\n"); exit(2);} return v; }

int main(int argc, char** argv) {
    if (argc < 3) { fprintf(stderr, "usage: %s job.bin out.bin [cov.dat]\n", argv[0]); return 2; }
    FILE* jf = fopen(argv[1], "rb");
    if (!jf) { perror("job"); return 2; }
    char magic[4];
    if (fread(magic, 1, 4, jf) != 4 || memcmp(magic, "SGMJ", 4)) { fprintf(stderr, "bad magic\n"); return 2; }
    uint32_t seed = rd32(jf), valid_pct = rd32(jf), ready_mode = rd32(jf), ready_pct = rd32(jf);
    uint64_t expect_out = rd64(jf);
    std::vector<Op> ops;
    for (;;) {
        uint8_t c;
        if (fread(&c, 1, 1, jf) != 1) break;
        Op op; op.code = c;
        if (c == 0) break;
        if (c == 1) { op.a = rd32(jf); op.b = rd32(jf); }
        else if (c == 2) { op.a = rd32(jf); }
        else if (c == 3) {
            uint32_t n = rd32(jf);
            op.data.resize(n); op.flags.resize(n);
            for (uint32_t i = 0; i < n; i++) {
                uint16_t d; uint8_t fl;
                if (fread(&d, 2, 1, jf) != 1 || fread(&fl, 1, 1, jf) != 1) { fprintf(stderr, "short beats\n"); return 2; }
                op.data[i] = d; op.flags[i] = fl;
            }
        } else if (c == 4) { op.k = rd64(jf); }
        else if (c == 5) { op.a = rd32(jf); }
        else { fprintf(stderr, "bad op %d\n", c); return 2; }
        ops.push_back(std::move(op));
    }
    fclose(jf);

    auto ctx = std::make_unique<VerilatedContext>();
    ctx->commandArgs(argc, argv);
    auto top = std::make_unique<Vtop>(ctx.get());
    std::mt19937_64 rng(seed);
    auto pct = [&](uint32_t p) { return (rng() % 100) < p; };

    std::vector<uint8_t> out;
    out.reserve(expect_out * 3 + 16);
    uint64_t cycle = 0, out_beats = 0, in_beats = 0, proto_err = 0, ready_cycles = 0, valid_cycles = 0;
    uint64_t stall_cycles = 0;
    // bursty TREADY state
    int burst_left = 0; bool burst_on = true;
    bool prev_mv = false, prev_mr = false; uint32_t prev_md = 0;
    std::vector<std::string> reads;

    auto drive_ready = [&]() -> bool {
        if (ready_mode == 2) return true;
        if (ready_mode == 0) return pct(ready_pct);
        // bursty: alternating on/off bursts of 1..64 cycles, on-probability ready_pct
        if (burst_left <= 0) {
            burst_on = pct(ready_pct);
            burst_left = 1 + (int)(rng() % 64);
        }
        burst_left--;
        return burst_on;
    };

    // idle defaults
    top->rst = 1; top->clk = 0;
    top->s_axis_tvalid = 0; top->s_axis_tdata = 0; top->s_axis_tuser = 0; top->s_axis_tlast = 0;
    top->m_axis_tready = 0;
    top->s_axil_awvalid = 0; top->s_axil_wvalid = 0; top->s_axil_bready = 0;
    top->s_axil_arvalid = 0; top->s_axil_rready = 0; top->s_axil_wstrb = 0xF;
    for (int i = 0; i < 8; i++) { top->clk = 0; top->eval(); top->clk = 1; top->eval(); }
    top->rst = 0;

    // one clock: set inputs on the low phase, sample handshakes, rising edge
    auto tick = [&](auto&& set_inputs, auto&& on_edge) {
        top->clk = 0;
        set_inputs();
        top->m_axis_tready = drive_ready();
        top->eval();
        bool mv = top->m_axis_tvalid, mr = top->m_axis_tready;
        uint32_t md = ((uint32_t)top->m_axis_tuser << 17) | ((uint32_t)top->m_axis_tlast << 16) | (uint32_t)top->m_axis_tdata;
        if (prev_mv && !prev_mr) {   // AXI4-Stream: once valid, hold valid and data until ready
            if (!mv || md != prev_md) {
                proto_err++;
                if (proto_err < 5) fprintf(stderr, "AXIS violation at cycle %lu\n", (unsigned long)cycle);
            }
        }
        if (mr) ready_cycles++;
        if (top->s_axis_tvalid) valid_cycles++;
        if (top->s_axis_tvalid && !top->s_axis_tready) stall_cycles++;
        bool sfire = top->s_axis_tvalid && top->s_axis_tready;
        if (mv && mr) {
            out.push_back((uint8_t)(top->m_axis_tdata & 0xFF));         // data, little endian (8 or 16 b)
            out.push_back((uint8_t)((top->m_axis_tdata >> 8) & 0xFF));
            out.push_back((uint8_t)((top->m_axis_tuser & 1) | ((top->m_axis_tlast & 1) << 1)));
            out_beats++;
        }
        prev_mv = mv; prev_mr = mr; prev_md = md;
        on_edge(sfire);
        top->clk = 1; top->eval();
        cycle++;
    };
    auto nothing = []() {};
    auto noedge = [](bool) {};

    const uint64_t max_cycles = getenv("TB_MAX_CYCLES") ? strtoull(getenv("TB_MAX_CYCLES"), nullptr, 10) : 200000000ull;
    for (auto& op : ops) {
        if (op.code == 1) {           // AXI-Lite write
            bool done = false, aw = false;
            while (!done && cycle < max_cycles) {
                bool got_aw = false, got_b = false;
                tick([&]() {
                        top->s_axil_awaddr = op.a; top->s_axil_wdata = op.b;
                        top->s_axil_awvalid = !aw; top->s_axil_wvalid = !aw; top->s_axil_bready = aw;
                     },
                     [&](bool) {
                        if (!aw && top->s_axil_awready && top->s_axil_wready) got_aw = true;
                        if (aw && top->s_axil_bvalid) got_b = true;
                     });
                if (got_aw) aw = true;
                if (got_b) done = true;
            }
            top->s_axil_awvalid = 0; top->s_axil_wvalid = 0; top->s_axil_bready = 0;
        } else if (op.code == 2) {    // AXI-Lite read
            bool done = false, ar = false; uint32_t val = 0;
            while (!done && cycle < max_cycles) {
                bool got_ar = false, got_r = false;
                tick([&]() { top->s_axil_araddr = op.a; top->s_axil_arvalid = !ar; top->s_axil_rready = ar; },
                     [&](bool) {
                        if (!ar && top->s_axil_arready) got_ar = true;
                        if (ar && top->s_axil_rvalid) { got_r = true; val = top->s_axil_rdata; }
                     });
                if (got_ar) ar = true;
                if (got_r) done = true;
            }
            top->s_axil_arvalid = 0; top->s_axil_rready = 0;
            char buf[64]; snprintf(buf, sizeof buf, "R 0x%02x 0x%08x", op.a, val);
            reads.push_back(buf);
        } else if (op.code == 3) {    // stream beats with seeded TVALID gaps
            size_t i = 0; bool presenting = false;
            while (i < op.data.size() && cycle < max_cycles) {
                tick([&]() {
                        if (!presenting) presenting = pct(valid_pct);
                        top->s_axis_tvalid = presenting;
                        top->s_axis_tdata = op.data[i];
                        top->s_axis_tuser = op.flags[i] & 1;
                        top->s_axis_tlast = (op.flags[i] >> 1) & 1;
                     },
                     [&](bool sfire) { if (sfire) { i++; in_beats++; presenting = false; } });
            }
            top->s_axis_tvalid = 0;
        } else if (op.code == 5) {    // reset for a clocks; output beats seen so far are discarded
            top->s_axis_tvalid = 0;
            top->rst = 1;
            for (uint32_t i = 0; i < op.a; i++) { top->clk = 0; top->eval(); top->clk = 1; top->eval(); }
            top->rst = 0; prev_mv = false; out.clear(); out_beats = 0;
        } else if (op.code == 4) {    // wait until k output beats seen
            while (out_beats < op.k && cycle < max_cycles) tick(nothing, noedge);
        }
    }
    // drain: wait for the expected outputs, then 4000 more cycles to catch extras
    while (out_beats < expect_out && cycle < max_cycles) tick(nothing, noedge);
    for (int i = 0; i < 4000; i++) tick(nothing, noedge);

    FILE* of = fopen(argv[2], "wb");
    fwrite(out.data(), 1, out.size(), of);
    fclose(of);
    printf("RESULT cycles=%lu in_beats=%lu out_beats=%lu expect_out=%lu axis_violations=%lu "
           "ready_cycles=%lu valid_cycles=%lu in_stall_cycles=%lu seed=%u valid_pct=%u ready_mode=%u ready_pct=%u\n",
           (unsigned long)cycle, (unsigned long)in_beats, (unsigned long)out_beats, (unsigned long)expect_out,
           (unsigned long)proto_err, (unsigned long)ready_cycles, (unsigned long)valid_cycles,
           (unsigned long)stall_cycles, seed, valid_pct, ready_mode, ready_pct);
    for (auto& r : reads) printf("%s\n", r.c_str());
    top->final();
#if VM_COVERAGE
    if (argc > 3) ctx->coveragep()->write(argv[3]);
#endif
    return (proto_err == 0 && out_beats == expect_out && cycle < max_cycles) ? 0 : 1;
}
