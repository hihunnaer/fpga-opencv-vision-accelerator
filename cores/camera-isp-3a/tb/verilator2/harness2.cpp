// Verilator harness for isp2_top (2 px/clk stripe wrapper, stretch goal).
// Usage: Visp2_top <vector_dir>   (reads <dir>/cmds.txt)
// Commands:
//   CFG <seed> <tvalid_pct> <tready_profile 0 always|1 p90|2 p50|3 p10|4 bursty>
//   W <lane> <addr_hex> <val_hex>          AXI4-Lite write to lane 0/1
//   R <lane> <addr_hex> <exp_hex> <name>   AXI4-Lite read + compare
//   S <file>    queue input pixels   (u32: data | sof<<16 | eol<<17), paired into 2-px beats
//   E <file>    queue expected pixels (u32: tdata24 | sof<<24 | eol<<25), compared per beat
//   SYNC <n>    wait until both queues are empty, then n idle cycles
// Prints "RESULT pass=<0|1> mismatches=<n> cycles=<n> beats=<n>".
#include "Visp2_top.h"
#include "verilated.h"
#include <cstdio>
#include <cstdint>
#include <cstdlib>
#include <deque>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>
#include <random>

static Visp2_top* top;
static uint64_t cyc = 0;
static std::mt19937 rng(1);
static int tv_pct = 100, prof = 0, burst = 0;
static std::deque<uint32_t> inq, expq;
static bool in_hold = false;          // a beat is being offered (must stay until accepted)
static long mism = 0, beats = 0, errors_shown = 0;
static const uint64_t LIMIT = 4000000000ULL;

static bool chance(int pct) { return (int)(rng() % 100) < pct; }

static bool tready_now() {
    switch (prof) {
        case 1: return chance(90);
        case 2: return chance(50);
        case 3: return chance(10);
        case 4: if (burst > 0) { burst--; return false; }
                if (chance(2)) { burst = 64; return false; } return true;
        default: return true;
    }
}

static void report(const char* what, uint64_t got, uint64_t exp) {
    mism++;
    if (errors_shown++ < 20) fprintf(stderr, "MISMATCH %s @beat %ld cyc %lu: got %012lx exp %012lx\n",
                                     what, beats, (unsigned long)cyc, (unsigned long)got, (unsigned long)exp);
}

// one clock cycle: drive the streams, check output beats
static void tick() {
    top->clk = 0;
    if (!in_hold && inq.size() >= 2 && chance(tv_pct)) in_hold = true;
    if (in_hold) {
        uint32_t a = inq[0], b = inq[1];
        top->s_axis_tdata = (a & 0xFFFF) | ((b & 0xFFFF) << 16);
        top->s_axis_tuser = (a >> 16) & 1;
        top->s_axis_tlast = (b >> 17) & 1;
    }
    top->s_axis_tvalid = in_hold;
    top->m_axis_tready = tready_now();
    top->eval();
    bool in_hs = top->s_axis_tvalid && top->s_axis_tready;
    if (top->m_axis_tvalid && top->m_axis_tready) {
        uint64_t d = top->m_axis_tdata;
        if (expq.size() < 2) {
            report("unexpected beat", d, 0);
        } else {
            uint32_t e0 = expq[0], e1 = expq[1];
            expq.pop_front(); expq.pop_front();
            uint64_t exp = (uint64_t)(e0 & 0xFFFFFF) | ((uint64_t)(e1 & 0xFFFFFF) << 24);
            if (d != exp) report("tdata", d, exp);
            if (top->m_axis_tuser != ((e0 >> 24) & 1)) report("tuser", top->m_axis_tuser, (e0 >> 24) & 1);
            if (top->m_axis_tlast != ((e1 >> 25) & 1)) report("tlast", top->m_axis_tlast, (e1 >> 25) & 1);
        }
        beats++;
    }
    top->clk = 1;
    top->eval();
    cyc++;
    if (in_hs) { inq.pop_front(); inq.pop_front(); in_hold = false; }
    if (cyc > LIMIT) { fprintf(stderr, "TIMEOUT\n"); exit(2); }
}

// AXI4-Lite master helpers (sequential; the streams keep running)
static void axi_write(int lane, uint32_t addr, uint32_t val) {
    auto set = [&](int aw, int w, int b) {
        if (lane) { top->s1_axil_awaddr = addr; top->s1_axil_awvalid = aw; top->s1_axil_wdata = val;
                    top->s1_axil_wstrb = 0xF; top->s1_axil_wvalid = w; top->s1_axil_bready = b; }
        else      { top->s0_axil_awaddr = addr; top->s0_axil_awvalid = aw; top->s0_axil_wdata = val;
                    top->s0_axil_wstrb = 0xF; top->s0_axil_wvalid = w; top->s0_axil_bready = b; }
    };
    bool aw = true, w = true;
    set(1, 1, 0);
    for (int n = 0; aw || w; n++) {
        top->clk = 0; top->eval();
        bool awr = lane ? top->s1_axil_awready : top->s0_axil_awready;
        bool wr  = lane ? top->s1_axil_wready : top->s0_axil_wready;
        tick();
        if (aw && awr) aw = false;
        if (w && wr) w = false;
        set(aw, w, 0);
        if (n > 1000) { fprintf(stderr, "AXI write hang\n"); exit(2); }
    }
    set(0, 0, 1);
    for (int n = 0;; n++) {
        top->clk = 0; top->eval();
        bool bv = lane ? top->s1_axil_bvalid : top->s0_axil_bvalid;
        tick();
        if (bv) break;
        if (n > 1000) { fprintf(stderr, "AXI B hang\n"); exit(2); }
    }
    set(0, 0, 0);
}

static uint32_t axi_read(int lane, uint32_t addr) {
    auto set = [&](int ar, int r) {
        if (lane) { top->s1_axil_araddr = addr; top->s1_axil_arvalid = ar; top->s1_axil_rready = r; }
        else      { top->s0_axil_araddr = addr; top->s0_axil_arvalid = ar; top->s0_axil_rready = r; }
    };
    set(1, 0);
    for (int n = 0;; n++) {
        top->clk = 0; top->eval();
        bool arr = lane ? top->s1_axil_arready : top->s0_axil_arready;
        tick();
        if (arr) break;
        if (n > 1000) { fprintf(stderr, "AXI AR hang\n"); exit(2); }
    }
    set(0, 1);
    uint32_t d = 0;
    for (int n = 0;; n++) {
        top->clk = 0; top->eval();
        bool rv = lane ? top->s1_axil_rvalid : top->s0_axil_rvalid;
        d = lane ? top->s1_axil_rdata : top->s0_axil_rdata;
        tick();
        if (rv) break;
        if (n > 1000) { fprintf(stderr, "AXI R hang\n"); exit(2); }
    }
    set(0, 0);
    return d;
}

static void load(const std::string& f, std::deque<uint32_t>& q) {
    std::ifstream in(f, std::ios::binary);
    if (!in) { fprintf(stderr, "cannot open %s\n", f.c_str()); exit(2); }
    uint32_t v;
    while (in.read((char*)&v, 4)) q.push_back(v);
}

int main(int argc, char** argv) {
    if (argc < 2) { fprintf(stderr, "usage: %s <dir>\n", argv[0]); return 2; }
    std::string dir = argv[1];
    Verilated::commandArgs(argc, argv);
    top = new Visp2_top;
    top->rst = 1;
    for (int i = 0; i < 16; i++) tick();
    top->rst = 0;
    for (int i = 0; i < 40; i++) tick();
    std::ifstream cf(dir + "/cmds.txt");
    std::string line;
    long reg_mism = 0;
    while (std::getline(cf, line)) {
        std::istringstream ss(line);
        std::string op; ss >> op;
        if (op == "CFG") { unsigned seed; ss >> seed >> tv_pct >> prof; rng.seed(seed); }
        else if (op == "W") { int l; std::string a, v; ss >> l >> a >> v;
                              axi_write(l, strtoul(a.c_str(), 0, 16), strtoul(v.c_str(), 0, 16)); }
        else if (op == "R") { int l; std::string a, e, name; ss >> l >> a >> e >> name;
                              uint32_t got = axi_read(l, strtoul(a.c_str(), 0, 16)), exp = strtoul(e.c_str(), 0, 16);
                              if (got != exp) { reg_mism++;
                                  fprintf(stderr, "REG lane%d %s: got 0x%08x exp 0x%08x\n", l, name.c_str(), got, exp); } }
        else if (op == "S") { std::string f; ss >> f; load(dir + "/" + f, inq); }
        else if (op == "E") { std::string f; ss >> f; load(dir + "/" + f, expq); }
        else if (op == "SYNC") { int n; ss >> n;
                                 while (!inq.empty() || !expq.empty()) tick();
                                 for (int i = 0; i < n; i++) tick(); }
    }
    for (int i = 0; i < 2000; i++) tick();       // no stray beats
    bool pass = mism == 0 && reg_mism == 0 && expq.empty() && inq.empty();
    printf("RESULT pass=%d mismatches=%ld reg_mismatches=%ld cycles=%lu beats=%ld\n", pass ? 1 : 0, mism, reg_mism,
           (unsigned long)cyc, beats);
    delete top;
    return pass ? 0 : 1;
}
