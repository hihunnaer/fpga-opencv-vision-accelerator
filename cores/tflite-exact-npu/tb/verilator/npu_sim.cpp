// Verilator harness for npu_top (either array variant; see --variant).
//
//   npu_sim --prog DIR [--prog2 DIR2] [--prog3 DIR3] [--seed S] [--readback N] [--max-images N]
//           [--dump-pe FILE] [--dump-layer L] [--oneshot-tests DIR] [--coverage FILE]
//           [--gap-pct P] [--stall-pct P] [--burst-stall N] [--variant TAG] [--quiet]
//
// --burst-stall N : hold m_axis_res TREADY low for 1..N cycles at a time (instead of the per-cycle
//                   --stall-pct coin) while the next image is offered back to back; any image beat
//                   accepted while the core is stalled (ce = 0) is a failure (stall_violations).
// --variant TAG   : RTL variant recorded as "rtl_variant" in the result JSON (default: the
//                   compile-time string NPU_SIM_VARIANT, else "unspecified").
// Every invocation runs REGTEST first: register map, busy-window errors (write and read
// separately), the spec section 6 image framing rules (framing_tests) and the SOFT_RESET
// corners of spec section 7 (soft_reset_tests).
//
// Driver layers: clock tick -> AXI4-Lite master tasks (axil_write / axil_read) ->
// memory window helpers -> program loader -> inference / readback / one-shot flows.
#include <verilated.h>
#if VM_COVERAGE
#include <verilated_cov.h>
#endif
#include "Vnpu_top.h"

#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <map>
#include <memory>
#include <random>
#include <sstream>
#include <string>
#include <vector>
#include <dirent.h>
#include <algorithm>

// ------------------------------------------------------------------ tiny JSON
struct JVal {
    enum T { NUL, NUM, STR, ARR, OBJ, BOOL } t = NUL;
    double num = 0;
    std::string str;
    std::vector<JVal> arr;
    std::map<std::string, JVal> obj;
    const JVal& operator[](const std::string& k) const {
        static JVal nul;
        auto it = obj.find(k);
        return it == obj.end() ? nul : it->second;
    }
    long i(long def = 0) const { return t == NUM ? (long)num : (t == BOOL ? (long)num : def); }
    bool has(const std::string& k) const { return obj.count(k) != 0; }
};
struct JParser {
    const std::string& s;
    size_t p = 0;
    explicit JParser(const std::string& str) : s(str) {}
    void ws() { while (p < s.size() && isspace((unsigned char)s[p])) p++; }
    JVal parse() {
        ws();
        JVal v;
        if (p >= s.size()) return v;
        char c = s[p];
        if (c == '{') {
            v.t = JVal::OBJ; p++; ws();
            if (s[p] == '}') { p++; return v; }
            while (true) {
                ws(); JVal k = parse(); ws(); p++;  // ':'
                v.obj[k.str] = parse(); ws();
                if (s[p] == ',') { p++; continue; }
                p++; break;
            }
        } else if (c == '[') {
            v.t = JVal::ARR; p++; ws();
            if (s[p] == ']') { p++; return v; }
            while (true) {
                v.arr.push_back(parse()); ws();
                if (s[p] == ',') { p++; continue; }
                p++; break;
            }
        } else if (c == '"') {
            v.t = JVal::STR; p++;
            while (s[p] != '"') { if (s[p] == '\\') p++; v.str += s[p++]; }
            p++;
        } else if (s.compare(p, 4, "null") == 0) { p += 4;
        } else if (s.compare(p, 4, "true") == 0) { p += 4; v.t = JVal::BOOL; v.num = 1;
        } else if (s.compare(p, 5, "false") == 0) { p += 5; v.t = JVal::BOOL; v.num = 0;
        } else {
            v.t = JVal::NUM; size_t q = p;
            while (q < s.size() && (isdigit((unsigned char)s[q]) || strchr("+-.eE", s[q]))) q++;
            v.num = atof(s.substr(p, q - p).c_str()); p = q;
        }
        return v;
    }
};
static std::string slurp(const std::string& path) {
    std::ifstream f(path, std::ios::binary);
    if (!f) { fprintf(stderr, "cannot open %s\n", path.c_str()); exit(2); }
    std::stringstream ss; ss << f.rdbuf(); return ss.str();
}
static bool exists(const std::string& path) { std::ifstream f(path); return (bool)f; }
static JVal load_json(const std::string& path) { std::string s = slurp(path); JParser jp(s); return jp.parse(); }

// COLS (design-space sweep; must match -DNPU_COLS of the RTL build): WSRAM words are COLS bytes,
// written through the AXI window as WS_LIMBS 32-bit limbs (COLS 4/8: 2 limbs as before, 16: 4).
#ifndef NPU_SIM_COLS
#define NPU_SIM_COLS 8
#endif
static const int WS_LIMBS = NPU_SIM_COLS > 8 ? 4 : 2;

// hex lines -> vector of little-endian 32-bit limbs (8 limbs = 256 bits max: v2.0 descriptors)
struct Word { uint32_t w[8] = {0, 0, 0, 0, 0, 0, 0, 0}; };
static std::vector<Word> load_hex(const std::string& path) {
    std::vector<Word> out;
    std::ifstream f(path);
    if (!f) { fprintf(stderr, "cannot open %s\n", path.c_str()); exit(2); }
    std::string line;
    while (std::getline(f, line)) {
        while (!line.empty() && isspace((unsigned char)line.back())) line.pop_back();
        if (line.empty()) continue;
        Word w;
        int nb = 0;
        for (int k = (int)line.size() - 1; k >= 0; k--, nb++) {
            char c = line[k];
            uint32_t v = isdigit((unsigned char)c) ? c - '0' : (tolower(c) - 'a' + 10);
            w.w[nb / 8] |= v << (4 * (nb % 8));
        }
        out.push_back(w);
    }
    return out;
}
static std::vector<uint8_t> load_bin(const std::string& path) {
    std::string s = slurp(path);
    return std::vector<uint8_t>(s.begin(), s.end());
}

// ------------------------------------------------------------------ v2.1 DRAM model (AXI4 slave)
// One read and one write burst at a time. Fixed mode: first R beat `lat` cycles after the AR handshake, then one
// beat every `ival` cycles (bandwidth 8/ival bytes/cycle); W beats accepted from the cycle after the AW handshake,
// one every `ival` cycles; B response `lat` cycles after the last W beat (compiler/mbv2_compile.py mirrors this).
// Random mode (G2): +[0, rnd_lat] extra latency per burst and B response, and with probability gap_pct an extra
// 1..4-cycle gap before an R / W beat.
struct Dram {
    std::vector<uint64_t> mem;
    int lat = 20, ival = 1, rnd_lat = 0, gap_pct = 0;
    std::mt19937_64 rng{12345};
    bool rd_act = false; uint64_t rd_addr = 0; int rd_left = 0; uint64_t rd_next = 0;
    bool wr_act = false; uint64_t wr_addr = 0; int wr_left = 0; uint64_t w_next = 0;
    bool b_pend = false; uint64_t b_time = 0;
    long rd_beats = 0, wr_beats = 0, rd_bursts = 0, wr_bursts = 0, errors = 0;
    uint64_t extra() { return rnd_lat ? rng() % (uint64_t)(rnd_lat + 1) : 0; }
    uint64_t gap() { return (gap_pct && (int)(rng() % 100) < gap_pct) ? 1 + rng() % 4 : 0; }
    uint64_t rd(uint64_t a) { if (a >= mem.size()) { errors++; return 0; } return mem[a]; }
    void wr(uint64_t a, uint64_t v) { if (a >= mem.size()) { errors++; return; } mem[a] = v; }
};

// ------------------------------------------------------------------ DUT wrapper
struct Sim {
    Dram dram;
    std::unique_ptr<VerilatedContext> ctx;
    std::unique_ptr<Vnpu_top> top;
    uint64_t cycle = 0;
    std::mt19937_64 rng;
    // stream drivers (active during run_cycles)
    const uint8_t* img_px = nullptr;
    int img_H = 0, img_W = 0;
    long img_n = 0, img_pos = 0;      // pixels of the current image stream / sent
    std::vector<std::vector<uint8_t>> img_queue;  // pending images (pixel vectors)
    size_t img_qi = 0;
    bool img_hold = false;             // harness holds off the next image
    int gap_pct = 30, stall_pct = 30;
    // --burst-stall N: instead of per-cycle random TREADY, hold m_axis_res TREADY low for
    // 1..N cycles at a time (started on a valid result beat), while the next image is offered
    int burst_stall = 0;
    long stall_left = 0;
    long stall_viol = 0;       // image beat accepted while ce = 0 (must never happen)
    long stall_overlap = 0;    // cycles with result stalled AND next-image TVALID high
    long stall_bursts = 0;
    std::vector<int32_t> res_beats;    // current result packet
    // passive port monitor (soft-reset tests): every handshake / raw flag, sampled before the edge
    struct MonEv { uint64_t cyc; bool rv, rr, rl, iv, ir; int32_t rd; };
    bool mon = false;
    std::vector<MonEv> mon_ev;
    std::vector<std::vector<int32_t>> results;
    // PE dump
    FILE* pe_dump = nullptr;
    int dump_layer = -1;
    bool dump_done = false, dump_active = false;
    uint64_t tag_hist = 0;   // bit k = tagged issue k cycles ago
    long dump_first = -1, dump_last = -1;
    std::vector<std::pair<long, uint64_t>> dump_rows;

    explicit Sim(uint64_t seed) : rng(seed) {
        ctx.reset(new VerilatedContext);
        top.reset(new Vnpu_top(ctx.get()));
        top->clk = 0; top->rst = 1;
        top->s_axil_awvalid = 0; top->s_axil_wvalid = 0; top->s_axil_bready = 0;
        top->s_axil_arvalid = 0; top->s_axil_rready = 0; top->s_axil_wstrb = 0xF;
        top->s_axis_img_tvalid = 0; top->m_axis_res_tready = 1;
        top->eval();
        for (int k = 0; k < 4; k++) tick();
        top->rst = 0;
        tick();
    }
    bool coin(int pct) { return (int)(rng() % 100) < pct; }

    // one clock: inputs are set by the caller (clk low), posedge, then evaluate low phase
    void tick() {
        // v2.1 DRAM slave: drive, sample the handshakes of this cycle, update after the edge
        Dram& d = dram;
        top->m_axi_arready = !d.rd_act;
        top->m_axi_rvalid = d.rd_act && cycle >= d.rd_next;
        top->m_axi_rdata = d.rd_act ? d.rd(d.rd_addr) : 0;
        top->m_axi_awready = !d.wr_act && !d.b_pend;
        top->m_axi_wready = d.wr_act && cycle >= d.w_next;
        top->m_axi_bvalid = d.b_pend && cycle >= d.b_time;
        top->eval();
        bool ar = top->m_axi_arvalid && top->m_axi_arready, r = top->m_axi_rvalid && top->m_axi_rready;
        bool aw = top->m_axi_awvalid && top->m_axi_awready, w = top->m_axi_wvalid && top->m_axi_wready;
        bool b = top->m_axi_bvalid && top->m_axi_bready;
        uint64_t araddr = top->m_axi_araddr, awaddr = top->m_axi_awaddr, wdata = top->m_axi_wdata;
        int arlen = top->m_axi_arlen, awlen = top->m_axi_awlen;
        bool wlast = top->m_axi_wlast;
        if (mon) mon_ev.push_back({cycle, (bool)top->m_axis_res_tvalid, (bool)top->m_axis_res_tready,
                                   (bool)top->m_axis_res_tlast, (bool)top->s_axis_img_tvalid,
                                   (bool)top->s_axis_img_tready, (int32_t)top->m_axis_res_tdata});
        if (pe_dump && !dump_done) pe_sample();
        top->clk = 1; top->eval();
        top->clk = 0; top->eval();
        if (r) {
            d.rd_addr++; d.rd_beats++;
            if (--d.rd_left == 0) d.rd_act = false;
            d.rd_next = cycle + d.ival + d.gap();
        }
        if (ar) {
            if (araddr & 7) d.errors++;
            d.rd_act = true; d.rd_addr = araddr >> 3; d.rd_left = arlen + 1; d.rd_next = cycle + d.lat + d.extra();
            d.rd_bursts++;
        }
        if (w) {
            if (wlast != (d.wr_left == 1)) d.errors++;
            d.wr(d.wr_addr++, wdata); d.wr_beats++;
            d.w_next = cycle + d.ival + d.gap();
            if (--d.wr_left == 0) { d.wr_act = false; d.b_pend = true; d.b_time = cycle + d.lat + d.extra(); }
        }
        if (aw) {
            if (awaddr & 7) d.errors++;
            d.wr_act = true; d.wr_addr = awaddr >> 3; d.wr_left = awlen + 1; d.w_next = cycle + 1 + d.gap();
            d.wr_bursts++;
        }
        if (b) d.b_pend = false;
        cycle++;
        ctx->timeInc(1);
    }

    // PE-activity dump: sampled every clock, before the edge
    void pe_sample() {
        {
            bool tag = top->dbg_tile0_issue && (int)top->dbg_layer == dump_layer;
            tag_hist = (tag_hist << 1) | (tag ? 1 : 0);
            if (tag && dump_first < 0) dump_first = (long)cycle;
            if (tag) dump_last = (long)cycle;
            if (dump_first >= 0 && (long)cycle >= dump_first - 6) {
                bool tagged_prod = (tag_hist >> 3) & 1;   // stage-I issue -> product register = 3 cycles
                uint64_t bm = tagged_prod ? (uint64_t)top->dbg_pe_active : 0;
                dump_rows.push_back({(long)cycle - dump_first, bm});
            }
            if (dump_last >= 0 && !tag && (long)cycle > dump_last + 10) {
                for (auto& r : dump_rows) fprintf(pe_dump, "%ld %016llx\n", r.first, (unsigned long long)r.second);
                fclose(pe_dump); pe_dump = nullptr; dump_done = true;
            }
        }
    }

    // drive the streams for one cycle (called with clk low, before tick)
    void stream_cycle() {
        // ---- image input
        if (!img_hold && img_px == nullptr && img_qi < img_queue.size()) {
            img_px = img_queue[img_qi].data(); img_n = (long)img_queue[img_qi].size(); img_pos = 0;
        }
        bool tv = img_px != nullptr && !coin(gap_pct);
        top->s_axis_img_tvalid = tv;
        if (tv) {
            top->s_axis_img_tdata = img_px[img_pos];
            top->s_axis_img_tuser = (img_pos == 0);
            top->s_axis_img_tlast = ((img_pos % img_W) == img_W - 1);
        }
        bool rr;
        if (burst_stall > 0) {
            if (stall_left > 0) { stall_left--; rr = false; }
            else if (top->m_axis_res_tvalid && coin(25)) {
                stall_left = (long)(rng() % (uint64_t)burst_stall); rr = false; stall_bursts++;
            } else rr = true;
        } else rr = !coin(stall_pct);
        top->m_axis_res_tready = rr;
        top->eval();
        bool img_fire = tv && top->s_axis_img_tready;
        bool res_fire = top->m_axis_res_tvalid && top->m_axis_res_tready;
        if (top->m_axis_res_tvalid && !rr) {
            if (top->s_axis_img_tready) stall_viol++;
            if (tv) stall_overlap++;
        }
        int32_t rdat = (int32_t)top->m_axis_res_tdata;
        bool rlast = top->m_axis_res_tlast;
        tick();
        if (img_fire) {
            img_pos++;
            if (img_pos == img_n) { img_px = nullptr; img_qi++; }
        }
        if (res_fire) {
            res_beats.push_back(rdat);
            if (rlast) { results.push_back(res_beats); res_beats.clear(); }
        }
        top->s_axis_img_tvalid = 0;
    }

    // ------------------------------------------------------------ AXI4-Lite master
    void axil_write(uint32_t addr, uint32_t data) {
        top->s_axil_awaddr = addr; top->s_axil_awvalid = 1;
        top->s_axil_wdata = data; top->s_axil_wvalid = 1; top->s_axil_wstrb = 0xF;
        top->s_axil_bready = 0;
        for (int guard = 0;; guard++) {
            top->eval();
            bool ok = top->s_axil_awready && top->s_axil_wready;
            tick();
            if (ok) break;
            if (guard > 1000) { fprintf(stderr, "AXI write timeout @%x\n", addr); exit(3); }
        }
        top->s_axil_awvalid = 0; top->s_axil_wvalid = 0;
        top->s_axil_bready = 1;
        for (int guard = 0;; guard++) {
            top->eval();
            bool ok = top->s_axil_bvalid;
            tick();
            if (ok) break;
            if (guard > 1000) { fprintf(stderr, "AXI B timeout\n"); exit(3); }
        }
        top->s_axil_bready = 0;
    }
    uint32_t axil_read(uint32_t addr) {
        top->s_axil_araddr = addr; top->s_axil_arvalid = 1; top->s_axil_rready = 0;
        for (int guard = 0;; guard++) {
            top->eval();
            bool ok = top->s_axil_arready;
            tick();
            if (ok) break;
            if (guard > 1000) { fprintf(stderr, "AXI AR timeout @%x\n", addr); exit(3); }
        }
        top->s_axil_arvalid = 0; top->s_axil_rready = 1;
        uint32_t d = 0;
        for (int guard = 0;; guard++) {
            top->eval();
            bool ok = top->s_axil_rvalid;
            d = top->s_axil_rdata;
            tick();
            if (ok) break;
            if (guard > 1000) { fprintf(stderr, "AXI R timeout\n"); exit(3); }
        }
        top->s_axil_rready = 0;
        return d;
    }

    // ------------------------------------------------------------ register helpers
    enum { CTRL = 0x00, STATUS = 0x04, NUM_LAYERS = 0x0C, MEM_SEL = 0x10, MEM_ADDR = 0x14,
           WD0 = 0x18, WD1 = 0x1C, WD2 = 0x20, WD3 = 0x24, RD0 = 0x28, RD1 = 0x2C,
           PERF_TOTAL = 0x40, PERF_MAC = 0x44, PERF_WLOAD = 0x48, PERF_PPU = 0x4C, PERF_POOL = 0x50,
           IMG_COUNT = 0x54, PERF_LAYER = 0x80 };
    void mem_write(int sel, uint32_t addr, const std::vector<Word>& words, int limbs) {
        axil_write(MEM_SEL, sel);
        axil_write(MEM_ADDR, addr);
        for (auto& w : words) {
            for (int k = limbs - 1; k >= 1; k--) axil_write(WD0 + 4 * k, w.w[k]);
            axil_write(WD0, w.w[0]);
        }
    }
    std::vector<uint64_t> mem_read64(int sel, uint32_t addr, int n) {
        axil_write(MEM_SEL, sel);
        axil_write(MEM_ADDR, addr);
        std::vector<uint64_t> out;
        for (int k = 0; k < n; k++) {
            uint64_t lo = axil_read(RD0);
            uint64_t hi = axil_read(RD1);
            out.push_back(lo | (hi << 32));
        }
        return out;
    }
    void idle_cycles(int n) { for (int k = 0; k < n; k++) stream_cycle(); }
    void wait_status_bit(int bit, bool val, long timeout) {
        for (long t = 0; t < timeout; t++) {
            if ((((axil_read(STATUS) >> bit) & 1) != 0) == val) return;
            idle_cycles(16);
        }
        fprintf(stderr, "timeout waiting for STATUS bit %d=%d\n", bit, (int)val);
        exit(4);
    }
};

// ------------------------------------------------------------------ program
struct Program {
    std::string dir, name;
    JVal meta;
    std::vector<Word> ws, ps, desc, lut, expt, aconst;
    std::vector<uint8_t> images, expected;
    int L = 0, H = 0, W = 0, ncls = 0, nimg = 0;
    bool v2 = false;    // v2.0 graph program: 256-bit descriptors, VPU tables, constant ASRAM words
    void load(const std::string& d) {
        dir = d;
        std::string t = d;
        while (!t.empty() && t.back() == '/') t.pop_back();
        name = t.substr(t.find_last_of('/') + 1);
        meta = load_json(d + "/meta.json");
        ws = load_hex(d + "/wsram.hex");
        ps = load_hex(d + "/psram.hex");
        desc = load_hex(d + "/desc.hex");
        v2 = meta["desc_bits"].i(128) == 256;
        if (v2) {
            lut = load_hex(d + "/lut.hex");
            expt = load_hex(d + "/exp.hex");
            aconst = load_hex(d + "/aconst.hex");
        }
        L = (int)meta["num_layers"].i();
        H = (int)meta["H"].i(); W = (int)meta["W"].i();
        ncls = (int)meta["n_classes"].i(); nimg = (int)meta["n_images"].i();
        // images.bin and expected.bin are mandatory and must cover n_images
        if (L < 1 || L > (v2 ? 128 : 16) || H < 1 || W < 1 || ncls < 1 || nimg < 1) {
            fprintf(stderr, "%s/meta.json: bad num_layers/H/W/n_classes/n_images (%d/%d/%d/%d/%d)\n",
                    d.c_str(), L, H, W, ncls, nimg);
            exit(2);
        }
        if ((int)meta["layers"].arr.size() != L) {
            fprintf(stderr, "%s/meta.json: %zu layer entries, num_layers %d\n", d.c_str(), meta["layers"].arr.size(), L);
            exit(2);
        }
        images = load_bin(d + "/images.bin");      // exits with a message if missing
        expected = load_bin(d + "/expected.bin");
        if (images.size() < (size_t)nimg * H * W) {
            fprintf(stderr, "%s/images.bin: %zu bytes, need n_images*H*W = %zu\n", d.c_str(), images.size(),
                    (size_t)nimg * H * W);
            exit(2);
        }
        if (expected.size() < (size_t)nimg * (1 + ncls)) {
            fprintf(stderr, "%s/expected.bin: %zu bytes, need n_images*(1+n_classes) = %zu\n", d.c_str(),
                    expected.size(), (size_t)nimg * (1 + ncls));
            exit(2);
        }
    }
    // model cycles of layer l, or -1 if meta.json has none (null / missing): a perf FAILURE
    long layer_cycles(int l) const {
        const JVal& c = meta["layers"].arr[l]["cycles"];
        return c.t == JVal::OBJ ? c["total"].i(-1) : -1;
    }
};

static void program_memories(Sim& s, const Program& p) {
    s.mem_write(0, 0, p.ws, WS_LIMBS);
    s.mem_write(1, 0, p.ps, 3);
    s.mem_write(2, 0, p.desc, 4);
    if (p.v2) {
        // v2.0: descriptor high halves (MEM_SEL 5), LUT bytes / EXP words (MEM_SEL 7), constant ASRAM words
        std::vector<Word> hi;
        for (auto& w : p.desc) { Word h; for (int k = 0; k < 4; k++) h.w[k] = w.w[k + 4]; hi.push_back(h); }
        s.mem_write(5, 0, hi, 4);
        s.mem_write(7, 0, p.lut, 1);
        s.mem_write(7, 8192, p.expt, 1);
        for (size_t k = 0; k + 1 < p.aconst.size(); k += 2) {
            uint32_t a = p.aconst[k].w[0];
            s.mem_write((a >> 12) ? 4 : 3, a & 0x7FF, {p.aconst[k + 1]}, 2);
        }
    }
    s.axil_write(Sim::NUM_LAYERS, p.L);
}

// per-layer cycle count: PERF_LAYER[0..15] registers, or (v2.0, any layer) the perf RAM window (MEM_SEL 6,
// readable while busy; MEM_ADDR does not advance then, so it is set per layer)
static long read_perf_layer(Sim& s, const Program& p, int l) {
    if (!p.v2) return s.axil_read(Sim::PERF_LAYER + 4 * l);
    s.axil_write(Sim::MEM_SEL, 6);
    s.axil_write(Sim::MEM_ADDR, l);
    return s.axil_read(Sim::RD0);
}

struct RunStats {
    long n = 0, class_mm = 0, logit_mm = 0, perf_checks = 0, perf_mm = 0, perf_total_mm = 0;
    long rb_layers = 0, rb_mm = 0, rb_missing = 0, perf_compared = 0, perf_missing = 0;
    long stall_violations = 0;   // image beats accepted while the result stream stalls the core
    long rb_bytes[128] = {0}, rb_bad[128] = {0}, rb_n[128] = {0};
    std::vector<long> perf_layer_last;
    long perf_total = 0, perf_mac = 0, perf_wload = 0, perf_ppu = 0, perf_pool = 0;
    uint64_t cycles = 0;
    double secs = 0;
};

static bool check_perf(Sim& s, const Program& p, RunStats& st, bool verbose) {
    bool ok = true;
    long sum = 0;
    st.perf_layer_last.clear();
    for (int l = 0; l < p.L; l++) {
        long v = read_perf_layer(s, p, l);
        if (p.v2 && l < 16 && v != (long)s.axil_read(Sim::PERF_LAYER + 4 * l)) {   // RAM == registers
            ok = false;
            if (verbose) fprintf(stderr, "perf RAM[%d] = %ld != PERF_LAYER register\n", l, v);
        }
        st.perf_layer_last.push_back(v);
        sum += v;
        long e = p.layer_cycles(l);
        if (e < 0) {   // no model value: never a silent skip
            ok = false; st.perf_missing++;
            if (verbose) fprintf(stderr, "PERF_LAYER[%d] = %ld, model cycles MISSING in meta.json\n", l, v);
        } else if (e != v) {
            ok = false;
            if (verbose) fprintf(stderr, "PERF_LAYER[%d] = %ld, model %ld\n", l, v, e);
        } else {
            st.perf_compared++;
        }
    }
    st.perf_total = s.axil_read(Sim::PERF_TOTAL);
    st.perf_mac = s.axil_read(Sim::PERF_MAC);
    st.perf_wload = s.axil_read(Sim::PERF_WLOAD);
    st.perf_ppu = s.axil_read(Sim::PERF_PPU);
    st.perf_pool = s.axil_read(Sim::PERF_POOL);
    if (st.perf_total != sum) { st.perf_total_mm++; ok = false; }
    st.perf_checks++;
    if (!ok) st.perf_mm++;
    return ok;
}

// Run all images of a program in RUN mode, back to back.
static void run_program(Sim& s, const Program& p, RunStats& st, long max_images, bool quiet) {
    long n = p.nimg;
    if (max_images >= 0 && max_images < n) n = max_images;
    size_t px = (size_t)p.H * p.W;
    s.img_queue.clear(); s.img_qi = 0; s.results.clear(); s.res_beats.clear(); s.img_px = nullptr;
    for (long i = 0; i < n; i++)
        s.img_queue.emplace_back(p.images.begin() + i * px, p.images.begin() + (i + 1) * px);
    s.img_W = p.W; s.img_H = p.H;
    s.axil_write(Sim::NUM_LAYERS, p.L);
    s.axil_write(Sim::CTRL, 1);
    auto t0 = std::chrono::steady_clock::now();
    uint64_t c0 = s.cycle;
    std::vector<int8_t> out;
    size_t checked = 0;
    while ((long)s.results.size() < n) {
        // after every 100th result (and the last one) the perf counters of that inference are
        // read. AXI tasks do not drive the image stream (TVALID stays 0 while they run), so the
        // next image cannot complete loading - and reset the counters - during the reads; only
        // the 4 idle_cycles before them stream pixels, which is safe for images > 4 pixels.
        s.stream_cycle();
        if (s.cycle - c0 > (uint64_t)n * 2000000ULL) { fprintf(stderr, "run timeout\n"); exit(5); }
        while (checked < s.results.size()) {
            const auto& r = s.results[checked];
            const int8_t* e = (const int8_t*)&p.expected[checked * (1 + p.ncls)];
            bool cm = (int)r.size() != 1 + p.ncls || r[0] != e[0];
            bool lm = false;
            for (int k = 1; k < (int)r.size() && k <= p.ncls; k++) lm |= (r[k] != e[k]);
            if ((int)r.size() != 1 + p.ncls) lm = true;
            st.class_mm += cm; st.logit_mm += lm;
            if ((cm || lm) && st.class_mm + st.logit_mm < 10) {
                fprintf(stderr, "image %zu mismatch: got", checked);
                for (auto v : r) fprintf(stderr, " %d", v);
                fprintf(stderr, " exp");
                for (int k = 0; k <= p.ncls; k++) fprintf(stderr, " %d", e[k]);
                fprintf(stderr, "\n");
            }
            for (int k = 0; k <= p.ncls; k++) out.push_back(k < (int)r.size() ? (int8_t)r[k] : 0);
            checked++;
            if ((long)checked % 100 == 0 || (long)checked == n) {
                // the next image is held back, the core is waiting: counters hold their values
                if ((size_t)p.H * p.W > 4) s.idle_cycles(4);
                check_perf(s, p, st, st.perf_mm < 3);
            }
        }
    }
    st.n += n;
    st.stall_violations += s.stall_viol; s.stall_viol = 0;
    st.cycles += s.cycle - c0;
    st.secs += std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    s.axil_write(Sim::CTRL, 0);
    s.wait_status_bit(0, false, 100000);
    uint32_t ic = s.axil_read(Sim::IMG_COUNT);
    if (!quiet) fprintf(stderr, "[%s] IMG_COUNT=%u\n", p.name.c_str(), ic);
    std::string parent = p.dir.substr(0, p.dir.find_last_of('/', p.dir.size() - 2));
    if (st.n == p.nimg) {  // only full-set runs publish outputs (partial/coverage runs must not overwrite them)
        std::ofstream f(parent + "/" + p.name + "_rtl_out.bin", std::ios::binary);
        f.write((const char*)out.data(), out.size());
    }
}

// Readback: per CONV/POOL layer, stop after that layer and read the dst bank.
static void run_readback(Sim& s, const Program& p, RunStats& st, int nrb) {
    size_t px = (size_t)p.H * p.W;
    s.img_W = p.W; s.img_H = p.H;
    for (int i = 0; i < nrb && i < p.nimg; i++) {
        for (int l = 0; l < p.L; l++) {
            const JVal& Ld = p.meta["layers"].arr[l];
            std::string op = Ld["op"].str, dst = Ld["dst"].str;
            if (op == "FC" || dst == "RESULT") continue;
            if (Ld.has("rb") && Ld["rb"].i() == 0) continue;   // v2.0: only the last writer of a tensor
            std::string ef = p.dir + "/inter/img" + std::to_string(i) + "_l" + std::to_string(l) + ".bin";
            std::string mf = p.dir + "/inter/mask_l" + std::to_string(l) + ".bin";
            if (!exists(ef) || !exists(mf)) {   // a missing expected file is a failure, not a skip
                st.rb_missing++;
                if (st.rb_missing < 5) fprintf(stderr, "readback img %d layer %d: missing %s\n", i, l,
                                               exists(ef) ? mf.c_str() : ef.c_str());
                continue;
            }
            s.axil_write(Sim::CTRL, 0);
            s.wait_status_bit(0, false, 100000);
            s.axil_write(Sim::NUM_LAYERS, l + 1);
            s.axil_write(Sim::STATUS, 2);  // clear DONE
            s.img_queue.clear(); s.img_qi = 0; s.img_px = nullptr; s.img_hold = false;
            s.img_queue.emplace_back(p.images.begin() + i * px, p.images.begin() + (i + 1) * px);
            s.axil_write(Sim::CTRL, 1);
            for (long t = 0; s.img_qi < 1; t++) { s.stream_cycle(); if (t > 1000000) { fprintf(stderr, "rb img timeout\n"); exit(6); } }
            s.wait_status_bit(1, true, 1000000);
            s.axil_write(Sim::CTRL, 0);
            s.wait_status_bit(0, false, 100000);
            std::vector<uint8_t> e = load_bin(ef), m = load_bin(mf);
            if (e.size() != m.size() || e.empty() || e.size() % 8) {
                fprintf(stderr, "readback img %d layer %d: expected/mask size %zu/%zu\n", i, l, e.size(), m.size());
                exit(2);
            }
            int nw = (int)(e.size() / 8);
            auto got = s.mem_read64(dst == "A" ? 3 : 4, (uint32_t)Ld["dst_off"].i(0), nw);   // v1.4 dst offset
            long bad = 0;
            for (int w = 0; w < nw; w++)
                for (int b = 0; b < 8; b++)
                    if (m[w * 8 + b] && (uint8_t)(got[w] >> (8 * b)) != e[w * 8 + b]) bad++;
            st.rb_layers++;
            for (int w = 0; w < nw * 8; w++) st.rb_bytes[l] += m[w] ? 1 : 0;
            st.rb_bad[l] += bad; st.rb_n[l]++;
            if (bad) {
                st.rb_mm++;
                if (st.rb_mm < 5) fprintf(stderr, "readback img %d layer %d: %ld bad bytes\n", i, l, bad);
            }
        }
    }
    s.axil_write(Sim::CTRL, 0);
    s.wait_status_bit(0, false, 100000);
    s.axil_write(Sim::NUM_LAYERS, p.L);
    s.axil_write(Sim::STATUS, 6);
}

// One-shot single-layer tests (no reset between tests).
struct OneshotStats { long n = 0, fail = 0, perf_fail = 0, invalid = 0, perf_missing = 0; };
static void run_oneshot(Sim& s, const std::string& dir, OneshotStats& os) {
    std::vector<std::string> tests;
    DIR* dp = opendir(dir.c_str());
    if (!dp) { fprintf(stderr, "cannot open %s\n", dir.c_str()); exit(2); }
    while (auto* de = readdir(dp)) {
        std::string n = de->d_name;
        if (n.rfind("test_", 0) == 0) tests.push_back(n);
    }
    closedir(dp);
    std::sort(tests.begin(), tests.end());
    for (auto& t : tests) {
        std::string d = dir + "/" + t;
        JVal meta = load_json(d + "/meta.json");
        int src_bank = (int)meta["src_bank"].i();
        int dst_bank = (int)meta["dst_bank"].i();
        auto wsv = load_hex(d + "/wsram.hex"), psv = load_hex(d + "/psram.hex"), srcv = load_hex(d + "/src.hex");
        if (wsv.size() > 4096 || psv.size() > 128 || srcv.size() > 2048) {
            os.invalid++;
            fprintf(stderr, "%s: INVALID program (wsram %zu/4096, psram %zu/128, src %zu/2048 words) - skipped\n",
                    t.c_str(), wsv.size(), psv.size(), srcv.size());
            continue;
        }
        s.mem_write(0, 0, wsv, WS_LIMBS);
        s.mem_write(1, 0, psv, 3);
        s.mem_write(2, 0, load_hex(d + "/desc.hex"), 4);
        std::vector<uint8_t> e = load_bin(d + "/dst_expected.bin"), m = load_bin(d + "/dst_mask.bin");
        if (e.size() != m.size() || e.empty() || e.size() % 8 || e.size() / 8 > 2048) {
            fprintf(stderr, "%s: dst_expected/dst_mask size %zu/%zu\n", t.c_str(), e.size(), m.size());
            exit(2);
        }
        int nw = (int)(e.size() / 8);
        // poison the compared dst words (before the sources are written: v1.4 tests may place a
        // source in the dst bank at a disjoint offset) so a missing write cannot match stale data
        {
            Word pz; pz.w[0] = 0xA5A5A5A5u; pz.w[1] = 0xA5A5A5A5u;
            s.mem_write(dst_bank ? 4 : 3, 0, std::vector<Word>((size_t)nw, pz), 2);
        }
        s.mem_write(src_bank ? 4 : 3, 0, srcv, 2);
        if (exists(d + "/src2.hex")) {   // v1.4 ADD: second operand (any bank / offset)
            auto s2 = load_hex(d + "/src2.hex");
            int b2 = (int)meta["src2_bank"].i();
            if (s2.size() + meta["src2_off"].i() > 2048) { fprintf(stderr, "%s: src2 too large\n", t.c_str()); exit(2); }
            s.mem_write(b2 ? 4 : 3, (uint32_t)meta["src2_off"].i(), s2, 2);
        }
        s.axil_write(Sim::NUM_LAYERS, 1);
        s.axil_write(Sim::STATUS, 6);
        s.axil_write(Sim::CTRL, 8);  // ONESHOT
        s.wait_status_bit(1, true, 1000000);
        s.wait_status_bit(0, false, 100000);
        auto got = s.mem_read64(dst_bank ? 4 : 3, 0, nw);
        long bad = 0;
        for (int w = 0; w < nw; w++)
            for (int b = 0; b < 8; b++)
                if (m[w * 8 + b] && (uint8_t)(got[w] >> (8 * b)) != e[w * 8 + b]) bad++;
        long pc = s.axil_read(Sim::PERF_LAYER);
        const JVal& c = meta["layers"].arr[0]["cycles"];
        long ec = c.t == JVal::OBJ ? c["total"].i(-1) : -1;
        bool pf = (ec < 0 || ec != pc);   // missing / null model cycles is a perf FAILURE
        if (ec < 0) os.perf_missing++;
        os.n++;
        if (bad) os.fail++;
        if (pf) os.perf_fail++;
        if ((bad || pf) && os.fail + os.perf_fail < 10)
            fprintf(stderr, "%s: %ld bad bytes, perf %ld vs model %ld (%s H%ld W%ld Cin%ld Cout%ld pad%ld)\n",
                    t.c_str(), bad, pc, ec, meta["op"].str.c_str(), meta["shape"]["H"].i(), meta["shape"]["W"].i(),
                    meta["shape"]["Cin"].i(), meta["shape"]["Cout"].i(), meta["shape"]["pad"].i());
    }
}

// v2.0 one-shot tests (tb/gen_vit_oneshot.py): 1-2 layers (WCOPY + MAC for BATCH_MATMUL) with 256-bit
// descriptors, VPU tables and source words at random banks / offsets; dst region compared under its mask,
// every layer's cycle count (perf RAM) against the model.
static void run_vit_oneshot(Sim& s, const std::string& dir, OneshotStats& os, std::map<std::string, long>& per_kind) {
    std::vector<std::string> tests;
    DIR* dp = opendir(dir.c_str());
    if (!dp) { fprintf(stderr, "cannot open %s\n", dir.c_str()); exit(2); }
    while (auto* de = readdir(dp)) {
        std::string n = de->d_name;
        if (n.rfind("test_", 0) == 0) tests.push_back(n);
    }
    closedir(dp);
    std::sort(tests.begin(), tests.end());
    for (auto& t : tests) {
        std::string d = dir + "/" + t;
        JVal meta = load_json(d + "/meta.json");
        int L = (int)meta["num_layers"].i();
        int dst_bank = (int)meta["dst_bank"].i(), dst_off = (int)meta["dst_off"].i();
        std::vector<uint8_t> e = load_bin(d + "/dst_expected.bin"), m = load_bin(d + "/dst_mask.bin");
        int nw = (int)(e.size() / 8);
        {   // poison the dst region first (sources may share the bank at disjoint offsets)
            Word pz; pz.w[0] = 0xA5A5A5A5u; pz.w[1] = 0xA5A5A5A5u;
            s.mem_write(dst_bank ? 4 : 3, dst_off, std::vector<Word>((size_t)nw, pz), 2);
        }
        auto av = load_hex(d + "/asram.hex");
        for (size_t k = 0; k + 1 < av.size(); k += 2)
            s.mem_write((av[k].w[0] >> 12) ? 4 : 3, av[k].w[0] & 0x7FF, {av[k + 1]}, 2);
        s.mem_write(0, 0, load_hex(d + "/wsram.hex"), WS_LIMBS);
        s.mem_write(1, 0, load_hex(d + "/psram.hex"), 3);
        auto desc = load_hex(d + "/desc.hex");
        s.mem_write(2, 0, desc, 4);
        std::vector<Word> hi;
        for (auto& w : desc) { Word h; for (int k = 0; k < 4; k++) h.w[k] = w.w[k + 4]; hi.push_back(h); }
        s.mem_write(5, 0, hi, 4);
        if (meta["n_lut"].i() > 0) s.mem_write(7, 0, load_hex(d + "/lut.hex"), 1);
        if (meta["n_exp"].i() > 0) s.mem_write(7, 8192, load_hex(d + "/exp.hex"), 1);
        s.axil_write(Sim::NUM_LAYERS, L);
        s.axil_write(Sim::STATUS, 6);
        s.axil_write(Sim::CTRL, 8);  // ONESHOT
        s.wait_status_bit(1, true, 1000000);
        s.wait_status_bit(0, false, 100000);
        auto got = s.mem_read64(dst_bank ? 4 : 3, dst_off, nw);
        long bad = 0;
        for (int w = 0; w < nw; w++)
            for (int b = 0; b < 8; b++)
                if (m[w * 8 + b] && (uint8_t)(got[w] >> (8 * b)) != e[w * 8 + b]) bad++;
        bool pf = false;
        for (int l = 0; l < L; l++) {
            s.axil_write(Sim::MEM_SEL, 6); s.axil_write(Sim::MEM_ADDR, l);
            long pc = s.axil_read(Sim::RD0);
            const JVal& c = meta["layers"].arr[l]["cycles"];
            long ec = c.t == JVal::OBJ ? c["total"].i(-1) : -1;
            if (ec < 0) os.perf_missing++;
            if (ec < 0 || ec != pc) {
                pf = true;
                if (os.perf_fail < 10) fprintf(stderr, "%s layer %d: perf %ld vs model %ld\n", t.c_str(), l, pc, ec);
            }
        }
        os.n++;
        per_kind[meta["kind"].str]++;
        if (bad) os.fail++;
        if (pf) os.perf_fail++;
        if (bad && os.fail < 10) fprintf(stderr, "%s (%s): %ld bad bytes\n", t.c_str(), meta["kind"].str.c_str(), bad);
    }
}

// ------------------------------------------------------------------ v2.1 MobileNetV2 program (DRAM + DMA)
// compiler/build_mbv2.py output. Per image: the host writes the input tensor (HWC8 words) into DRAM, starts a
// ONESHOT inference and receives the logits on m_axis_res (random TREADY stalls). Every activation tensor stays
// in DRAM, so after each inference every layer's output is compared: a 64-bit position-keyed hash of its valid
// bytes for every image, and byte by byte for the first `readback` images. PERF_LAYER of every descriptor (perf
// RAM) is compared with the cycle model on every 100th image and the last one (fixed-latency DRAM only).
static uint64_t splitmix(uint64_t x) {
    uint64_t z = x + 0x9E3779B97F4A7C15ULL;
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31);
}
struct MbStats {
    long n = 0, class_mm = 0, logit_mm = 0, tensors = 0, hash_mm = 0, rb_tensors = 0, rb_bytes = 0, rb_mm = 0;
    long perf_checks = 0, perf_mm = 0, perf_compared = 0, perf_total_mm = 0, timeouts = 0;
    long total_cycles = 0, model_total = 0;
    uint64_t sim_cycles = 0; double secs = 0;
    std::vector<long> perf_last;
    std::vector<int8_t> out;
};
static void run_mbv2(Sim& s, const std::string& dir, MbStats& st, long max_images, int readback, bool check_perf) {
    JVal meta = load_json(dir + "/meta.json");
    int L = (int)meta["num_layers"].i(), nimg = (int)meta["n_images"].i(), ncls = (int)meta["n_classes"].i();
    int H = (int)meta["H"].i(), W = (int)meta["W"].i(), C = (int)meta["C"].i();
    uint64_t in_dram = (uint64_t)meta["input_dram"].i();
    long dram_words = meta["dram_words"].i();
    auto desc = load_hex(dir + "/desc.hex");
    auto images = load_bin(dir + "/images.bin"), expected = load_bin(dir + "/expected.bin");
    auto hashes_b = load_bin(dir + "/hashes.bin"), dinit = load_bin(dir + "/dram_init.bin");
    const auto& tl = meta["tensors"].arr;
    int NT = (int)tl.size();
    if ((int)desc.size() != L || L > 1024 || images.size() < (size_t)nimg * H * W * C ||
        hashes_b.size() < (size_t)nimg * NT * 8 || expected.size() < (size_t)nimg * (1 + ncls)) {
        fprintf(stderr, "%s: inconsistent program files\n", dir.c_str()); exit(2);
    }
    // descriptors (lo + hi halves) over AXI, DRAM image (weights / parameters) preloaded by the host
    s.axil_write(Sim::CTRL, 0);
    s.wait_status_bit(0, false, 100000);
    s.mem_write(2, 0, desc, 4);
    std::vector<Word> hi;
    for (auto& w : desc) { Word h; for (int k = 0; k < 4; k++) h.w[k] = w.w[k + 4]; hi.push_back(h); }
    s.mem_write(5, 0, hi, 4);
    if (meta["n_lut"].i(0) > 0) s.mem_write(7, 0, load_hex(dir + "/lut.hex"), 1);   // v2.2 table image
    s.axil_write(Sim::NUM_LAYERS, L);
    s.dram.mem.assign((size_t)dram_words, 0x5A5A5A5A5A5A5A5AULL);   // poison: unwritten tensors never match
    for (size_t p = 0; p + 8 <= dinit.size();) {
        uint32_t a, n; memcpy(&a, &dinit[p], 4); memcpy(&n, &dinit[p + 4], 4); p += 8;
        for (uint32_t k = 0; k < n; k++) { uint64_t v; memcpy(&v, &dinit[p], 8); p += 8; s.dram.mem[a + k] = v; }
    }
    long n = nimg;
    if (max_images >= 0 && max_images < n) n = max_images;
    // the per-layer cycle model in meta.json is for one DRAM configuration: comparing it against another one
    // is a configuration error, not a hardware mismatch (bug log M2)
    if (check_perf && (meta["dram_lat"].i() != s.dram.lat || meta["dram_ival"].i() != s.dram.ival)) {
        fprintf(stderr, "%s: program timed for DRAM lat %ld ival %ld, harness runs lat %d ival %d\n", dir.c_str(),
                meta["dram_lat"].i(), meta["dram_ival"].i(), s.dram.lat, s.dram.ival);
        exit(2);
    }
    auto t0 = std::chrono::steady_clock::now();
    uint64_t c0 = s.cycle;
    for (long i = 0; i < n; i++) {
        // input tensor: HWC uint8 -> HWC8 words (lanes >= C are 0)
        for (int px = 0; px < H * W; px++) {
            uint64_t v = 0;
            for (int c = 0; c < C; c++) v |= (uint64_t)images[(size_t)i * H * W * C + (size_t)px * C + c] << (8 * c);
            s.dram.mem[in_dram + px] = v;
        }
        size_t nres = s.results.size();
        s.axil_write(Sim::STATUS, 6);
        s.axil_write(Sim::CTRL, 8);   // ONESHOT
        long t = 0;
        while (s.results.size() == nres) {
            s.stream_cycle();
            if (++t > 50000000L) { st.timeouts++; fprintf(stderr, "mbv2 image %ld timeout\n", i); return; }
        }
        s.wait_status_bit(0, false, 100000);
        const auto& r = s.results.back();
        const int8_t* e = (const int8_t*)&expected[(size_t)i * (1 + ncls)];
        bool cm = (int)r.size() != 1 + ncls || r[0] != e[0], lm = (int)r.size() != 1 + ncls;
        for (int k = 1; k < (int)r.size() && k <= ncls; k++) lm |= (r[k] != e[k]);
        st.class_mm += cm; st.logit_mm += lm;
        if ((cm || lm) && st.class_mm + st.logit_mm < 10) {
            fprintf(stderr, "mbv2 image %ld: got", i);
            for (auto v : r) fprintf(stderr, " %d", v);
            fprintf(stderr, " exp");
            for (int k = 0; k <= ncls; k++) fprintf(stderr, " %d", e[k]);
            fprintf(stderr, "\n");
        }
        // every activation tensor in DRAM
        for (int k = 0; k < NT; k++) {
            uint64_t a = (uint64_t)tl[k]["dram"].i(), words = (uint64_t)tl[k]["words"].i();
            int Ct = (int)tl[k]["C"].i(), CG = (Ct + 7) / 8;
            uint64_t h = 0;
            for (uint64_t w = 0; w < words; w++) {
                uint64_t v = s.dram.mem[a + w];
                int cg0 = (int)(w % (uint64_t)CG) * 8;
                for (int b = 0; b < 8; b++)
                    if (cg0 + b < Ct) h += (((v >> (8 * b)) & 0xFF) + 1) * splitmix(w * 8 + b);
            }
            uint64_t eh; memcpy(&eh, &hashes_b[((size_t)i * NT + k) * 8], 8);
            st.tensors++;
            if (h != eh) {
                st.hash_mm++;
                if (st.hash_mm < 6) fprintf(stderr, "mbv2 image %ld tensor %d (layer %ld %s): hash mismatch\n", i, k,
                                            tl[k]["layer"].i(), tl[k]["op"].str.c_str());
            }
            if (i < readback) {
                std::string ef = dir + "/inter/img" + std::to_string(i) + "_t" + std::to_string(k) + ".bin";
                std::string mf = dir + "/inter/mask_t" + std::to_string(k) + ".bin";
                auto eb = load_bin(ef), mb = load_bin(mf);
                long bad = 0;
                for (uint64_t w = 0; w < words; w++)
                    for (int b = 0; b < 8; b++)
                        if (mb[w * 8 + b] && (uint8_t)(s.dram.mem[a + w] >> (8 * b)) != eb[w * 8 + b]) bad++;
                st.rb_tensors++; st.rb_bytes += (long)words * 8;
                if (bad) { st.rb_mm++; if (st.rb_mm < 5) fprintf(stderr, "mbv2 readback img %ld tensor %d: %ld bad\n", i, k, bad); }
            }
        }
        if (check_perf && ((i + 1) % 100 == 0 || i == n - 1)) {
            bool ok = true;
            long sum = 0;
            st.perf_last.clear();
            for (int l = 0; l < L; l++) {
                s.axil_write(Sim::MEM_SEL, 6); s.axil_write(Sim::MEM_ADDR, l);
                long v = s.axil_read(Sim::RD0);
                long m = meta["layers"].arr[l]["cycles"]["total"].i(-1);
                st.perf_last.push_back(v);
                sum += v;
                if (v != m) { ok = false; if (st.perf_mm < 2) fprintf(stderr, "mbv2 PERF_LAYER[%d] = %ld, model %ld\n", l, v, m); }
                else st.perf_compared++;
            }
            long pt = s.axil_read(Sim::PERF_TOTAL);
            if (pt != sum) { st.perf_total_mm++; ok = false; }
            st.total_cycles = sum;
            st.model_total = meta["total_cycles"].i();
            st.perf_checks++;
            if (!ok) st.perf_mm++;
        }
        st.n++;
        for (int k = 0; k <= ncls; k++) st.out.push_back(k < (int)r.size() ? (int8_t)r[k] : (int8_t)0);
    }
    // RTL logits of a complete run (class + logits per image), compared with TFLite REF in scripts/summary.py
    if (st.n == nimg) {
        FILE* f = fopen((dir + "/rtl_out.bin").c_str(), "wb");
        if (f) { fwrite(st.out.data(), 1, st.out.size(), f); fclose(f); }
    }
    st.sim_cycles += s.cycle - c0;
    st.secs += std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
}

// ------------------------------------------------------------------ image framing tests
// Directed tests of spec section 6 framing rules on a 4x4 MAXPOOL program (desc 0 = MAXPOOL,
// C=1, A -> B): the 2x2 pooled output in bank B identifies exactly which pixels were stored where.
struct Beat { uint8_t d; bool sof, last; };
static std::vector<Beat> frame_beats(const std::vector<uint8_t>& px, int H, int W, int rows = -1) {
    std::vector<Beat> b;
    if (rows < 0) rows = H;
    for (int y = 0; y < rows; y++)
        for (int x = 0; x < W; x++) b.push_back({px[y * W + x], y == 0 && x == 0, x == W - 1});
    return b;
}
// drive beats back to back (each held until TREADY); false on timeout
static bool drive_beats(Sim& s, const std::vector<Beat>& b) {
    size_t k = 0;
    for (long t = 0; k < b.size(); t++) {
        if (t > 200000) { s.top->s_axis_img_tvalid = 0; return false; }
        s.top->s_axis_img_tvalid = 1; s.top->s_axis_img_tdata = b[k].d;
        s.top->s_axis_img_tuser = b[k].sof; s.top->s_axis_img_tlast = b[k].last;
        s.top->eval();
        bool f = s.top->s_axis_img_tready;
        s.tick();
        if (f) k++;
    }
    s.top->s_axis_img_tvalid = 0;
    return true;
}
static bool poll_status(Sim& s, int bit, bool val, int tries) {
    for (int t = 0; t < tries; t++) {
        if ((((s.axil_read(Sim::STATUS) >> bit) & 1) != 0) == val) return true;
        for (int k = 0; k < 16; k++) s.tick();
    }
    return false;
}
// returns number of failed checks
static int framing_case(Sim& s, const char* name, const std::vector<Beat>& beats,
                        const std::vector<uint8_t>& good, bool expect_err) {
    int fails = 0;
    auto expect = [&](const char* what, uint64_t got, uint64_t exp) {
        if (got != exp) {
            fails++;
            fprintf(stderr, "REGTEST framing[%s] %s: got 0x%llx exp 0x%llx\n", name, what,
                    (unsigned long long)got, (unsigned long long)exp);
        }
    };
    Word pz; pz.w[0] = 0xA5A5A5A5u; pz.w[1] = 0xA5A5A5A5u;
    s.mem_write(4, 0, {pz, pz, pz, pz}, 2);          // poison the pooled output
    s.mem_write(3, 0, std::vector<Word>(16, pz), 2); // and the image bank: no stale pixels can match
    uint32_t ic0 = s.axil_read(Sim::IMG_COUNT);
    s.axil_write(Sim::STATUS, 6);
    s.axil_write(Sim::CTRL, 1);
    expect("stream accepted", drive_beats(s, beats), 1);
    expect("DONE", poll_status(s, 1, true, 2000), 1);
    uint32_t st = s.axil_read(Sim::STATUS);
    expect("error flag", (st >> 2) & 1, expect_err ? 1 : 0);
    if (expect_err) expect("error code", (st >> 8) & 0xF, 1);
    s.axil_write(Sim::CTRL, 0);
    if (!poll_status(s, 0, false, 200)) {   // a frame left half-received keeps the core busy
        expect("idle after frame (loader not mid-frame)", 0, 1);
        s.axil_write(Sim::CTRL, 2);
        poll_status(s, 0, false, 200);
    }
    expect("IMG_COUNT +1", s.axil_read(Sim::IMG_COUNT) - ic0, 1);
    auto got = s.mem_read64(4, 0, 4);
    for (int oy = 0; oy < 2; oy++)
        for (int ox = 0; ox < 2; ox++) {
            uint8_t m = 0;
            for (int dy = 0; dy < 2; dy++)
                for (int dx = 0; dx < 2; dx++) m = std::max(m, good[(2 * oy + dy) * 4 + 2 * ox + dx]);
            expect("pooled word (frame content)", got[oy * 2 + ox], m);
        }
    s.axil_write(Sim::STATUS, 6);
    return fails;
}
static int framing_tests(Sim& s) {
    int fails = 0;
    // desc 0: MAXPOOL 4x4, C=1, src A -> dst B
    Word d; d.w[0] = 0x1u | (1u << 7) | (4u << 16) | (4u << 24); d.w[1] = 1u | (1u << 12);
    s.mem_write(2, 0, {d}, 4);
    s.axil_write(Sim::NUM_LAYERS, 1);
    std::vector<uint8_t> f1(16), f2(16);
    for (int k = 0; k < 16; k++) { f1[k] = (uint8_t)(k * 37 + 11); f2[k] = (uint8_t)(255 - k * 13); }
    // 0. clean frame
    fails += framing_case(s, "clean", frame_beats(f1, 4, 4), f1, false);
    // 1. pixels without SOF while waiting for a frame are dropped silently (one carries TLAST)
    {
        std::vector<Beat> b = {{201, false, false}, {202, false, false}, {203, false, true},
                               {204, false, false}, {205, false, false}};
        auto fb = frame_beats(f1, 4, 4); b.insert(b.end(), fb.begin(), fb.end());
        fails += framing_case(s, "drop-before-SOF", b, f1, false);
    }
    // 2. SOF in mid-frame: error 1, the frame restarts at the SOF pixel
    {
        auto b = frame_beats(f2, 4, 4); b.resize(6);
        auto fb = frame_beats(f1, 4, 4); b.insert(b.end(), fb.begin(), fb.end());
        fails += framing_case(s, "SOF-mid-frame", b, f1, true);
    }
    // 3. missing TLAST at the end of row 1: error 1, geometry from the descriptor
    {
        auto b = frame_beats(f1, 4, 4); b[1 * 4 + 3].last = false;
        fails += framing_case(s, "missing-TLAST", b, f1, true);
    }
    // 4. early TLAST at (y=2, x=1): error 1
    {
        auto b = frame_beats(f1, 4, 4); b[2 * 4 + 1].last = true;
        fails += framing_case(s, "early-TLAST", b, f1, true);
    }
    // 5. frame short by one row, then a full frame: error 1 + resync (no splice)
    {
        auto b = frame_beats(f2, 4, 4, 3);
        auto fb = frame_beats(f1, 4, 4); b.insert(b.end(), fb.begin(), fb.end());
        fails += framing_case(s, "short-frame-then-SOF", b, f1, true);
    }
    // 6. SOF mid-frame on the last pixel of a row (TLAST position of the restarted frame is checked)
    {
        auto b = frame_beats(f2, 4, 4); b.resize(4);
        auto fb = frame_beats(f1, 4, 4); b.insert(b.end(), fb.begin(), fb.end());
        fails += framing_case(s, "SOF-after-row0", b, f1, true);
    }
    return fails;
}

// conv1 tap packing (descriptor 0 bit 10): the loader writes, per output pixel m of the first
// CONV layer (Cin = 1), word 2m = taps 0..7 and word 2m+1 lane 0 = tap 8. Directed program: packed
// CONV HxW (SAME or VALID), Cout = 9, weight 2 on lane o for output channel o, M = 2^30, rs = 0,
// zp_out = -128: output channel o == tap o, so bank B word 2m / 2m+1 must equal the packed taps
// of the frame that was classified. Random sizes 1..16 (and W = 64), random TVALID gaps, and the
// spec section 6 framing errors during a packed frame.
static void pk_program(Sim& s, int H, int W, int pad) {
    Word d;
    d.w[0] = ((uint32_t)pad << 4) | (1u << 7) | (1u << 10) | ((uint32_t)H << 16) | ((uint32_t)W << 24);
    d.w[1] = 9u | (9u << 12) | (0x80u << 24);    // Cin 9, Cout 9, zp_out -128
    d.w[2] = 0x80u;                              // act_min -128, w_base 0, p_base 0
    s.mem_write(2, 0, {d}, 4);
    std::vector<Word> ws(32), ps(16);
    for (int nt = 0; nt < 2; nt++)
        for (int kt = 0; kt < 2; kt++)
            for (int r = 0; r < 8; r++) {
                int lane = kt * 8 + r, c = lane - nt * 8;
                if (lane < 9 && c >= 0 && c < 8) ws[(nt * 2 + kt) * 8 + r].w[c / 4] |= 2u << (8 * (c % 4));
            }
    for (int o = 0; o < 16; o++) ps[o].w[1] = 0x40000000u;   // bias 0, M = 2^30, rs = 0
    s.mem_write(0, 0, ws, 2);
    s.mem_write(1, 0, ps, 3);
    s.axil_write(Sim::NUM_LAYERS, 1);
}
static std::vector<uint64_t> pk_expect(const std::vector<uint8_t>& f, int H, int W, int pad) {
    int Ho = pad ? H : H - 2, Wo = pad ? W : W - 2;
    std::vector<uint64_t> e;
    for (int oy = 0; oy < Ho; oy++)
        for (int ox = 0; ox < Wo; ox++) {
            uint64_t w0 = 0, w1 = 0;
            for (int t = 0; t < 9; t++) {
                int y = oy + t / 3 - pad, x = ox + t % 3 - pad;
                uint64_t v = (y >= 0 && y < H && x >= 0 && x < W) ? f[y * W + x] : 0;
                if (t < 8) w0 |= v << (8 * t); else w1 = v;
            }
            e.push_back(w0); e.push_back(w1);
        }
    return e;
}
static bool drive_beats_gaps(Sim& s, const std::vector<Beat>& b, int gap_pct) {
    size_t k = 0;
    for (long t = 0; k < b.size(); t++) {
        if (t > 400000) { s.top->s_axis_img_tvalid = 0; return false; }
        bool v = !s.coin(gap_pct);
        s.top->s_axis_img_tvalid = v; s.top->s_axis_img_tdata = b[k].d;
        s.top->s_axis_img_tuser = b[k].sof; s.top->s_axis_img_tlast = b[k].last;
        s.top->eval();
        bool f = v && s.top->s_axis_img_tready;
        s.tick();
        if (f) k++;
    }
    s.top->s_axis_img_tvalid = 0;
    return true;
}
static int pk_case(Sim& s, const std::string& name, int H, int W, int pad, const std::vector<Beat>& beats,
                   const std::vector<uint8_t>& good, bool expect_err, int gap_pct) {
    int fails = 0;
    auto expect = [&](const char* what, uint64_t got, uint64_t exp) {
        if (got != exp) {
            if (fails < 4)
                fprintf(stderr, "REGTEST packed[%s H%d W%d pad%d] %s: got 0x%llx exp 0x%llx\n", name.c_str(), H, W,
                        pad, what, (unsigned long long)got, (unsigned long long)exp);
            fails++;
        }
    };
    pk_program(s, H, W, pad);
    auto e = pk_expect(good, H, W, pad);
    Word pz; pz.w[0] = 0xA5A5A5A5u; pz.w[1] = 0xA5A5A5A5u;
    s.mem_write(4, 0, std::vector<Word>(e.size(), pz), 2);   // poison the output bank
    uint32_t ic0 = s.axil_read(Sim::IMG_COUNT);
    s.axil_write(Sim::STATUS, 6);
    s.axil_write(Sim::CTRL, 1);
    expect("stream accepted", drive_beats_gaps(s, beats, gap_pct), 1);
    expect("DONE", poll_status(s, 1, true, 4000), 1);
    uint32_t st = s.axil_read(Sim::STATUS);
    expect("error flag", (st >> 2) & 1, expect_err ? 1 : 0);
    if (expect_err) expect("error code", (st >> 8) & 0xF, 1);
    s.axil_write(Sim::CTRL, 0);
    if (!poll_status(s, 0, false, 200)) {
        expect("idle after frame (loader not mid-frame)", 0, 1);
        s.axil_write(Sim::CTRL, 2);
        poll_status(s, 0, false, 200);
    }
    expect("IMG_COUNT +1", s.axil_read(Sim::IMG_COUNT) - ic0, 1);
    auto got = s.mem_read64(4, 0, (int)e.size());
    for (size_t k = 0; k < e.size(); k++) expect("packed tap word (via identity conv)", got[k], e[k]);
    s.axil_write(Sim::STATUS, 6);
    return fails;
}
static int g_packed_cases = 0, g_packed_fail = 0;
static int packed_tap_tests(Sim& s) {
    int fails = 0, n = 0;
    auto frame = [&](int H, int W) {
        std::vector<uint8_t> f(H * W);
        for (auto& v : f) v = (uint8_t)(1 + s.rng() % 255);   // nonzero: a zero tap means padding
        return f;
    };
    // edges: 1x1, single row / column, VALID minimum, W = 64 (line-buffer depth), 16x16
    int edge[][3] = {{1, 1, 1}, {1, 16, 1}, {16, 1, 1}, {2, 2, 1}, {3, 3, 0}, {3, 16, 0}, {16, 3, 0},
                     {16, 16, 0}, {16, 16, 1}, {2, 64, 1}, {4, 64, 0}};
    for (auto& g : edge) {
        auto f = frame(g[0], g[1]);
        fails += pk_case(s, "edge", g[0], g[1], g[2], frame_beats(f, g[0], g[1]), f, false, 30); n++;
    }
    // random clean frames, H, W in 1..16, random TVALID gaps
    for (int k = 0; k < 40; k++) {
        int H = 1 + (int)(s.rng() % 16), W = 1 + (int)(s.rng() % 16), pad = (int)(s.rng() % 2);
        if (!pad && (H < 3 || W < 3)) pad = 1;
        auto f = frame(H, W);
        fails += pk_case(s, "random", H, W, pad, frame_beats(f, H, W), f, false, (int)(s.rng() % 70)); n++;
    }
    // framing errors during a packed frame (SAME and VALID 5x6)
    for (int pad = 0; pad < 2; pad++) {
        const int H = 5, W = 6;
        auto f1 = frame(H, W), f2 = frame(H, W);
        {   // drop pixels without SOF while waiting
            std::vector<Beat> b = {{201, false, false}, {202, false, true}, {203, false, false}};
            auto fb = frame_beats(f1, H, W); b.insert(b.end(), fb.begin(), fb.end());
            fails += pk_case(s, "drop-before-SOF", H, W, pad, b, f1, false, 20); n++;
        }
        for (int cut : {1, 5, 6, 13, 2 * W + 3, (H - 1) * W, H * W - 1}) {   // SOF mid-frame: resync
            auto b = frame_beats(f2, H, W); b.resize(cut);
            auto fb = frame_beats(f1, H, W); b.insert(b.end(), fb.begin(), fb.end());
            fails += pk_case(s, "SOF-mid-frame@" + std::to_string(cut), H, W, pad, b, f1, true, 20); n++;
        }
        {   // missing TLAST
            auto b = frame_beats(f1, H, W); b[2 * W + W - 1].last = false;
            fails += pk_case(s, "missing-TLAST", H, W, pad, b, f1, true, 20); n++;
        }
        {   // early TLAST
            auto b = frame_beats(f1, H, W); b[3 * W + 2].last = true;
            fails += pk_case(s, "early-TLAST", H, W, pad, b, f1, true, 20); n++;
        }
        {   // short frame (one row missing), then a full frame
            auto b = frame_beats(f2, H, W, H - 1);
            auto fb = frame_beats(f1, H, W); b.insert(b.end(), fb.begin(), fb.end());
            fails += pk_case(s, "short-frame-then-SOF", H, W, pad, b, f1, true, 20); n++;
        }
    }
    printf("PACKED_TAP_TESTS cases=%d failures=%d\n", n, fails);
    g_packed_cases = n; g_packed_fail = fails;
    return fails;
}

// SOFT_RESET corner tests (spec section 7, review 2 M1/M2/m1). The core reset is registered
// (npu_top crst), so these pin down the externally visible contract: from the cycle after the
// SOFT_RESET write's B handshake on, no result beat / TVALID / TLAST, no image beat accepted, no
// DONE set by the old inference, and every AXI access sees the post-reset state (BUSY, window).
// Tiny FC program: desc 0 = FC K=1 -> RESULT, 10 classes, H=W=1 (one-pixel image), so the result
// packet (11 beats) can be cut at any beat.
static const int SR_NC = 10;
static void sr_fc_program(Sim& s) {
    Word d;
    d.w[0] = 0x2u | (2u << 7) | (1u << 9) | (1u << 16) | (1u << 24);   // FC, src A, dst RESULT, single rounding
    d.w[1] = 1u | ((uint32_t)SR_NC << 12);                             // Cin 1, Cout 10, zp_out 0
    d.w[2] = 0x80u | ((uint32_t)(SR_NC & 15) << 28);                    // act_min -128, w_base 0, p_base 0
    d.w[3] = (uint32_t)(SR_NC >> 4);
    s.mem_write(2, 0, {d}, 4);
    std::vector<Word> ws(16), ps(16);
    for (int o = 0; o < 16; o++) {
        int w = o < SR_NC ? o * 7 - 30 : 0;
        ws[(o / 8) * 8].w[(o % 8) / 4] |= (uint32_t)(uint8_t)(int8_t)w << (8 * (o % 4));
        ps[o].w[0] = (uint32_t)(o < SR_NC ? 3 * o - 10 : 0);   // bias
        ps[o].w[1] = 0x40000000u;                              // M = 2^30, rs = 0
    }
    s.mem_write(0, 0, ws, 2);
    s.mem_write(1, 0, ps, 3);
    s.axil_write(Sim::NUM_LAYERS, 1);
}
static std::vector<int32_t> sr_fc_expect(uint8_t a) {
    std::vector<int32_t> lg;
    for (int o = 0; o < SR_NC; o++) {
        int64_t x = (int64_t)a * (o * 7 - 30) + (3 * o - 10);
        int64_t y = (x * (1LL << 30) + (1LL << 30)) >> 31;
        lg.push_back((int32_t)std::min<int64_t>(127, std::max<int64_t>(-128, y)));
    }
    int best = 0;
    for (int o = 1; o < SR_NC; o++) if (lg[o] > lg[best]) best = o;
    lg.insert(lg.begin(), best);
    return lg;
}
static void sr_send_pixel(Sim& s, uint8_t a) {
    for (int t = 0; t < 1000; t++) {
        s.top->s_axis_img_tvalid = 1; s.top->s_axis_img_tdata = a;
        s.top->s_axis_img_tuser = 1; s.top->s_axis_img_tlast = 1;
        s.top->eval();
        bool f = s.top->s_axis_img_tready;
        s.tick();
        if (f) break;
    }
    s.top->s_axis_img_tvalid = 0;
}
static int soft_reset_tests(Sim& s) {
    int fails = 0;
    auto expect = [&](const std::string& what, long got, long exp) {
        if (got != exp) { fails++; fprintf(stderr, "REGTEST soft-reset %s: got %ld exp %ld\n", what.c_str(), got, exp); }
    };
    s.top->m_axis_res_tready = 1;
    s.top->s_axis_img_tvalid = 0;
    // ---- (a) window write / read and STATUS issued right after CTRL=2 from a busy core (M1)
    {
        s.axil_write(Sim::CTRL, 0); poll_status(s, 0, false, 200);
        s.axil_write(Sim::MEM_SEL, 3); s.axil_write(Sim::MEM_ADDR, 2000);
        s.axil_write(Sim::WD1, 0x0BADF00D);
        s.axil_write(Sim::STATUS, 6);
        s.axil_write(Sim::CTRL, 1);
        expect("(a) busy before reset", s.axil_read(Sim::STATUS) & 1, 1);
        s.axil_write(Sim::CTRL, 2);
        s.axil_write(Sim::CTRL, 1);                 // RUN: the FSM is in its descriptor fetch (BUSY)
        s.axil_write(Sim::CTRL, 2);                 // reset and stop (review 2 T4 sequence)
        s.axil_write(Sim::WD0, 0x5A5A1234);         // the very next AXI transaction
        uint32_t st = s.axil_read(Sim::STATUS);
        expect("(a) write after reset: BUSY", st & 1, 0);
        expect("(a) write after reset: ERROR", (st >> 2) & 1, 0);
        expect("(a) write after reset: MEM_ADDR advanced", s.axil_read(Sim::MEM_ADDR), 2001);
        s.axil_write(Sim::MEM_ADDR, 2000);
        s.axil_write(Sim::CTRL, 1);
        s.axil_write(Sim::CTRL, 2);
        uint32_t lo = s.axil_read(Sim::RD0);        // the very next AXI transaction is a window read
        uint32_t hi = s.axil_read(Sim::RD1);
        expect("(a) read after reset: RDATA0", lo, 0x5A5A1234);
        expect("(a) read after reset: RDATA1", hi, 0x0BADF00D);
        st = s.axil_read(Sim::STATUS);
        expect("(a) read after reset: ERROR", (st >> 2) & 1, 0);
        s.axil_write(Sim::CTRL, 1);
        s.axil_write(Sim::CTRL, 2);
        expect("(a) STATUS right after reset: BUSY", s.axil_read(Sim::STATUS) & 1, 0);
        // STATUS read issued in the B cycle of the SOFT_RESET write (AR overlapping B)
        s.axil_write(Sim::CTRL, 1);
        s.top->s_axil_awaddr = Sim::CTRL; s.top->s_axil_wdata = 2;
        s.top->s_axil_awvalid = 1; s.top->s_axil_wvalid = 1; s.top->s_axil_bready = 0;
        for (int g = 0; g < 100; g++) { s.top->eval(); bool ok = s.top->s_axil_awready; s.tick(); if (ok) break; }
        s.top->s_axil_awvalid = 0; s.top->s_axil_wvalid = 0;
        s.top->s_axil_bready = 1; s.top->s_axil_araddr = Sim::STATUS; s.top->s_axil_arvalid = 1;
        s.top->eval();
        expect("(a) BVALID in the cycle after the SOFT_RESET write", s.top->s_axil_bvalid, 1);
        bool ar_ok = false;
        for (int g = 0; g < 100 && !ar_ok; g++) {
            s.top->eval(); ar_ok = s.top->s_axil_arready; s.tick(); s.top->s_axil_bready = 0;
        }
        s.top->s_axil_arvalid = 0; s.top->s_axil_rready = 1;
        uint32_t rd = 0;
        for (int g = 0; g < 100; g++) { s.top->eval(); bool ok = s.top->s_axil_rvalid; rd = s.top->s_axil_rdata; s.tick(); if (ok) break; }
        s.top->s_axil_rready = 0;
        expect("(a) STATUS read overlapping the reset B: BUSY", rd & 1, 0);
        s.axil_write(Sim::STATUS, 6);
    }
    // ---- (b) SOFT_RESET with an image beat offered (TVALID held) on a waiting loader (desc 0 =
    //      4x4 MAXPOOL from framing_tests): no beat may be accepted after the B handshake
    {
        Word d; d.w[0] = 0x1u | (1u << 7) | (4u << 16) | (4u << 24); d.w[1] = 1u | (1u << 12);
        s.mem_write(2, 0, {d}, 4);
        s.axil_write(Sim::NUM_LAYERS, 1);
        for (int mid = 0; mid < 2; mid++) {
            s.axil_write(Sim::CTRL, 1);
            std::vector<Beat> part;
            if (mid) { part = frame_beats(std::vector<uint8_t>(16, 7), 4, 4); part.resize(5); drive_beats(s, part); }
            s.top->s_axis_img_tvalid = 1; s.top->s_axis_img_tdata = 99;
            s.top->s_axis_img_tuser = 1; s.top->s_axis_img_tlast = 0;   // SOF: mid-frame it would be error 1
            s.mon_ev.clear(); s.mon = true;
            s.axil_write(Sim::CTRL, 2);
            uint64_t c0 = s.cycle;
            for (int k = 0; k < 8; k++) s.tick();
            s.mon = false; s.top->s_axis_img_tvalid = 0;
            long acc = 0;
            for (auto& e : s.mon_ev) if (e.cyc >= c0 && e.iv && e.ir) acc++;
            expect(std::string("(b) image beats accepted after reset B ") + (mid ? "(mid-frame)" : "(idle)"), acc, 0);
            uint32_t st = s.axil_read(Sim::STATUS);
            expect("(b) BUSY after reset", st & 1, 0);
            s.axil_write(Sim::STATUS, 6);
        }
        std::vector<uint8_t> f(16);
        for (int k = 0; k < 16; k++) f[k] = (uint8_t)(k * 29 + 3);
        fails += framing_case(s, "after-SOFT_RESET-with-TVALID", frame_beats(f, 4, 4), f, false);
    }
    // ---- (c) SOFT_RESET while a result packet streams (TREADY=1), cut after n beats; RUN stays 1
    //      (CTRL=3). n=3: TVALID mask; n=8: the last beat (TLAST) falls in the crst cycle;
    //      n=9: the packet completes in the B cycle and S_DONE falls in the crst cycle (DONE mask).
    //      Then the next image's packet must be complete and correct.
    sr_fc_program(s);
    s.axil_write(Sim::STATUS, 6);
    s.axil_write(Sim::CTRL, 2);
    {
        s.axil_write(Sim::CTRL, 1);
        sr_send_pixel(s, 9);
        s.mon_ev.clear(); s.mon = true;
        for (int k = 0; k < 400; k++) s.tick();
        s.mon = false;
        std::vector<int32_t> pk; long lasts = 0;
        for (auto& e : s.mon_ev) if (e.rv && e.rr) { pk.push_back(e.rd); if (e.rl) lasts++; }
        auto ex = sr_fc_expect(9);
        expect("(c) sanity packet length", (long)pk.size(), (long)ex.size());
        expect("(c) sanity TLAST count", lasts, 1);
        for (size_t k = 0; k < ex.size() && k < pk.size(); k++) expect("(c) sanity beat " + std::to_string(k), pk[k], ex[k]);
        s.axil_write(Sim::CTRL, 2); s.axil_write(Sim::STATUS, 6);
    }
    for (int cut : {3, 8, 9}) {
        std::string tag = "(c) cut after " + std::to_string(cut) + " beats: ";
        s.axil_write(Sim::CTRL, 1);
        sr_send_pixel(s, (uint8_t)(20 + cut));
        int got = 0;
        for (int t = 0; t < 2000 && got < cut; t++) {
            s.top->eval();
            if (s.top->m_axis_res_tvalid) got++;
            s.tick();
        }
        expect(tag + "beats before reset", got, cut);
        s.mon_ev.clear(); s.mon = true;
        s.axil_write(Sim::CTRL, 3);
        uint64_t c0 = s.cycle;
        for (int k = 0; k < 40; k++) s.tick();
        s.mon = false;
        long pre = 0, post_v = 0, post_l = 0, pre_last = 0;
        for (auto& e : s.mon_ev) {
            if (e.cyc < c0) { if (e.rv && e.rr) { pre++; if (e.rl) pre_last++; } }
            else { if (e.rv) post_v++; if (e.rl) post_l++; }
        }
        expect(tag + "TVALID cycles after reset B", post_v, 0);
        expect(tag + "TLAST cycles after reset B", post_l, 0);
        uint32_t st = s.axil_read(Sim::STATUS);
        // the packet completed inside the CTRL write only for cut 9 (beats in the AW and B cycles);
        // its DONE would have been set in the crst cycle and must not be
        expect(tag + "packet completed before reset", pre_last, cut == 9 ? 1 : 0);
        expect(tag + "beats in the AW/B cycles", pre, 2);
        expect(tag + "DONE", (st >> 1) & 1, 0);
        expect(tag + "IMG_COUNT", s.axil_read(Sim::IMG_COUNT), 0);
        // next image: complete, correct packet
        uint8_t a = (uint8_t)(100 + cut);
        s.mon_ev.clear(); s.mon = true;
        sr_send_pixel(s, a);
        for (int k = 0; k < 400; k++) s.tick();
        s.mon = false;
        std::vector<int32_t> pk; long lasts = 0;
        for (auto& e : s.mon_ev) if (e.rv && e.rr) { pk.push_back(e.rd); if (e.rl) lasts++; }
        auto ex = sr_fc_expect(a);
        expect(tag + "next packet length", (long)pk.size(), (long)ex.size());
        expect(tag + "next packet TLAST count", lasts, 1);
        bool same = pk == ex;
        expect(tag + "next packet content", same, 1);
        expect(tag + "next DONE", (s.axil_read(Sim::STATUS) >> 1) & 1, 1);
        s.axil_write(Sim::CTRL, 2);
        s.axil_write(Sim::STATUS, 6);
    }
    // ---- (d) CTRL = SOFT_RESET | ONESHOT (0xA): SOFT_RESET takes precedence, ONESHOT is ignored
    {
        s.axil_write(Sim::CTRL, 0xA);
        for (int k = 0; k < 400; k++) s.tick();
        uint32_t st = s.axil_read(Sim::STATUS);
        expect("(d) CTRL=0xA: BUSY", st & 1, 0);
        expect("(d) CTRL=0xA: DONE", (st >> 1) & 1, 0);
        expect("(d) CTRL=0xA: PERF_LAYER0", s.axil_read(Sim::PERF_LAYER), 0);
        s.mon_ev.clear(); s.mon = true;
        s.axil_write(Sim::CTRL, 0x8);   // control: ONESHOT alone runs the FC layer and streams a packet
        for (int k = 0; k < 400; k++) s.tick();
        s.mon = false;
        long beats = 0;
        for (auto& e : s.mon_ev) if (e.rv && e.rr) beats++;
        st = s.axil_read(Sim::STATUS);
        expect("(d) CTRL=0x8: DONE", (st >> 1) & 1, 1);
        expect("(d) CTRL=0x8: packet beats", beats, SR_NC + 1);
        s.axil_write(Sim::CTRL, 2);
        s.axil_write(Sim::STATUS, 6);
    }
    return fails;
}

// Register-map self test (spec section 7): read/write regs, window round trip with
// auto-increment, busy error (code 2), TLAST error (code 1), DONE W1C, IRQ, SOFT_RESET.
static int reg_selftest(Sim& s) {
    int fails = 0;
    auto expect = [&](const char* what, uint32_t got, uint32_t exp) {
        if (got != exp) { fails++; fprintf(stderr, "REGTEST %s: got 0x%x exp 0x%x\n", what, got, exp); }
    };
    s.axil_write(Sim::NUM_LAYERS, 5); expect("NUM_LAYERS", s.axil_read(Sim::NUM_LAYERS), 5);
    s.axil_write(Sim::MEM_SEL, 2); expect("MEM_SEL", s.axil_read(Sim::MEM_SEL), 2);
    s.axil_write(Sim::MEM_ADDR, 14); expect("MEM_ADDR", s.axil_read(Sim::MEM_ADDR), 14);
    s.axil_write(Sim::CTRL, 4); expect("CTRL", s.axil_read(Sim::CTRL), 4);
    // DESC window round trip, 2 words, auto-increment
    Word w1; w1.w[0] = 0x11223344; w1.w[1] = 0x55667788; w1.w[2] = 0x99AABBCC; w1.w[3] = 0x0DDEEFF0;
    Word w2; w2.w[0] = 0xCAFEBABE; w2.w[1] = 0x01234567; w2.w[2] = 0x89ABCDEF; w2.w[3] = 0x7EDCBA98;
    s.mem_write(2, 14, {w1, w2}, 4);
    expect("MEM_ADDR after 2 writes", s.axil_read(Sim::MEM_ADDR), 16);
    s.axil_write(Sim::MEM_ADDR, 14);
    for (auto* w : {&w1, &w2}) {
        expect("RDATA0", s.axil_read(Sim::RD0), w->w[0]);
        expect("RDATA1", s.axil_read(Sim::RD1), w->w[1]);
        expect("RDATA2", s.axil_read(Sim::RD1 + 4), w->w[2]);
        expect("RDATA3", s.axil_read(Sim::RD1 + 8), w->w[3]);
    }
    expect("MEM_ADDR after 2 reads", s.axil_read(Sim::MEM_ADDR), 16);
    // tiny program: desc 0 = MAXPOOL 2x2, C=1, src A -> dst B
    Word d; d.w[0] = 0x1u | (1u << 7) | (2u << 16) | (2u << 24); d.w[1] = 1u | (1u << 12);
    s.mem_write(2, 0, {d}, 4);
    s.axil_write(Sim::NUM_LAYERS, 1);
    s.axil_write(Sim::STATUS, 6);
    // busy error, checked separately for a window WRITE and a window READ while RUN=1
    s.axil_write(Sim::CTRL, 1 | 4);
    expect("STATUS busy", s.axil_read(Sim::STATUS) & 1, 1);
    s.axil_write(Sim::MEM_SEL, 3); s.axil_write(Sim::MEM_ADDR, 0);
    expect("no error before busy access", (s.axil_read(Sim::STATUS) >> 2) & 1, 0);
    s.axil_write(Sim::WD0, 0xDEAD);
    uint32_t st = s.axil_read(Sim::STATUS);
    expect("busy write: error flag", (st >> 2) & 1, 1); expect("busy write: error code", (st >> 8) & 0xF, 2);
    expect("busy write: MEM_ADDR not incremented", s.axil_read(Sim::MEM_ADDR), 0);
    s.axil_write(Sim::STATUS, 4);
    expect("error W1C", (s.axil_read(Sim::STATUS) >> 2) & 1, 0);
    expect("busy read: RDATA0 = 0", s.axil_read(Sim::RD0), 0);
    st = s.axil_read(Sim::STATUS);
    expect("busy read: error flag", (st >> 2) & 1, 1); expect("busy read: error code", (st >> 8) & 0xF, 2);
    expect("busy read: MEM_ADDR not incremented", s.axil_read(Sim::MEM_ADDR), 0);
    s.axil_write(Sim::STATUS, 4);
    expect("error W1C (2)", (s.axil_read(Sim::STATUS) >> 2) & 1, 0);
    // 2x2 image with TLAST on the wrong pixel -> error code 1; inference still completes
    s.img_W = 2; s.img_H = 2;
    uint8_t img[4] = {10, 200, 30, 40};
    long sent = 0;
    for (long t = 0; sent < 4 && t < 10000; t++) {
        s.top->s_axis_img_tvalid = 1; s.top->s_axis_img_tdata = img[sent];
        s.top->s_axis_img_tuser = (sent == 0); s.top->s_axis_img_tlast = (sent == 0);  // wrong: pixel 0
        s.top->eval();
        bool f = s.top->s_axis_img_tready;
        s.tick();
        if (f) sent++;
    }
    s.top->s_axis_img_tvalid = 0;
    s.wait_status_bit(1, true, 10000);
    st = s.axil_read(Sim::STATUS);
    expect("TLAST error flag", (st >> 2) & 1, 1); expect("TLAST error code", (st >> 8) & 0xF, 1);
    expect("IRQ", s.axil_read(0x08), 1);
    s.axil_write(Sim::CTRL, 0);
    s.wait_status_bit(0, false, 10000);
    auto got = s.mem_read64(4, 0, 1);
    expect("pool result", (uint32_t)(got[0] & 0xFF), 200);
    expect("PERF_LAYER0 pool 2x2 (F 4 + 4 reads + POOL_LAT 4)", s.axil_read(Sim::PERF_LAYER), 12);
    expect("IMG_COUNT", s.axil_read(Sim::IMG_COUNT), 1);
    s.axil_write(Sim::STATUS, 2 | 4);
    expect("DONE W1C", (s.axil_read(Sim::STATUS) >> 1) & 1, 0);
    expect("IRQ after W1C", s.axil_read(0x08), 0);
    // image-stream framing rules (spec section 6)
    fails += framing_tests(s);
    // soft reset in the middle of an image load
    s.axil_write(Sim::CTRL, 1);
    for (int k = 0; k < 2; k++) {
        s.top->s_axis_img_tvalid = 1; s.top->s_axis_img_tdata = 1; s.top->s_axis_img_tuser = (k == 0);
        s.top->s_axis_img_tlast = 0; s.tick();
    }
    s.top->s_axis_img_tvalid = 0;
    s.axil_write(Sim::CTRL, 2);   // RUN=0, SOFT_RESET
    s.wait_status_bit(0, false, 1000);
    expect("PERF_LAYER0 cleared by SOFT_RESET", s.axil_read(Sim::PERF_LAYER), 0);
    expect("IMG_COUNT cleared by SOFT_RESET", s.axil_read(Sim::IMG_COUNT), 0);
    s.axil_write(Sim::STATUS, 6);
    {   // the loader restarts cleanly after a SOFT_RESET in mid-frame
        std::vector<uint8_t> f(16);
        for (int k = 0; k < 16; k++) f[k] = (uint8_t)(k * 71 + 5);
        fails += framing_case(s, "after-SOFT_RESET", frame_beats(f, 4, 4), f, false);
    }
    // SOFT_RESET corners: window access right after reset, image/result streams cut by reset,
    // DONE masking, SOFT_RESET | ONESHOT
    // the two directed suites below hand-build COLS = 8 weight / parameter images; with another
    // COLS they are skipped (reported as packed_tap_tests.cases = 0); their datapath is covered by
    // the one-shot suite and both programs, which are compiled for the build's COLS
    if (NPU_SIM_COLS == 8) {
        fails += soft_reset_tests(s);
        fails += packed_tap_tests(s);   // last: leaves a packed descriptor 0 behind
    } else {
        printf("REGTEST COLS=%d: soft-reset and packed-tap directed suites skipped (COLS-8 images)\n", NPU_SIM_COLS);
    }
    printf("REGTEST %s (%d failures)\n", fails ? "FAIL" : "PASS", fails);
    return fails;
}

int main(int argc, char** argv) {
    std::string prog, prog2, prog3, prog4, dump, oneshot, vit_oneshot, cov, result_json, mbv2, mbv3;
    int dram_lat = 20, dram_ival = 1, dram_rnd = 0, dram_gap = 0, mb_rb = 0;
    long mb_max = -1, mb3_max = -1;
    int mb3_rb = 0;
    uint64_t seed = 1;
    int readback = 0, dump_layer = -1, gap = 30, stall = 30;
    long max_images = -1;
    bool quiet = false;
    int burst = 0;
#ifdef NPU_SIM_VARIANT
    std::string variant = NPU_SIM_VARIANT;      // e.g. -CFLAGS '-DNPU_SIM_VARIANT="\"A\""'
#else
    std::string variant = "unspecified";
#endif
    for (int k = 1; k < argc; k++) {
        std::string a = argv[k];
        auto nxt = [&]() { if (k + 1 >= argc) { fprintf(stderr, "missing value for %s\n", a.c_str()); exit(1); } return std::string(argv[++k]); };
        if (a == "--prog") prog = nxt();
        else if (a == "--prog2") prog2 = nxt();
        else if (a == "--prog3") prog3 = nxt();   // v1.4: third program, switched without reset
        else if (a == "--prog4") prog4 = nxt();   // v2.0: Net-ViT graph program, switched without reset
        else if (a == "--seed") seed = strtoull(nxt().c_str(), nullptr, 0);
        else if (a == "--readback") readback = atoi(nxt().c_str());
        else if (a == "--dump-pe") dump = nxt();
        else if (a == "--dump-layer") dump_layer = atoi(nxt().c_str());
        else if (a == "--oneshot-tests") oneshot = nxt();
        else if (a == "--vit-oneshot-tests") vit_oneshot = nxt();
        else if (a == "--coverage") cov = nxt();
        else if (a == "--max-images") max_images = atol(nxt().c_str());
        else if (a == "--gap-pct") gap = atoi(nxt().c_str());
        else if (a == "--stall-pct") stall = atoi(nxt().c_str());
        else if (a == "--result-json") result_json = nxt();
        else if (a == "--quiet") quiet = true;
        else if (a == "--burst-stall") burst = atoi(nxt().c_str());
        else if (a == "--variant") variant = nxt();
        else if (a == "--mbv2") mbv2 = nxt();                    // v2.1 MobileNetV2 program (after the others)
        else if (a == "--mbv2-max") mb_max = atol(nxt().c_str());
        else if (a == "--mbv2-readback") mb_rb = atoi(nxt().c_str());
        else if (a == "--mbv3") mbv3 = nxt();                    // v2.2 MobileNetV3-Small (after MobileNetV2)
        else if (a == "--mbv3-max") mb3_max = atol(nxt().c_str());
        else if (a == "--mbv3-readback") mb3_rb = atoi(nxt().c_str());
        else if (a == "--dram-lat") dram_lat = atoi(nxt().c_str());
        else if (a == "--dram-ival") dram_ival = atoi(nxt().c_str());
        else if (a == "--dram-rnd-lat") dram_rnd = atoi(nxt().c_str());
        else if (a == "--dram-gap-pct") dram_gap = atoi(nxt().c_str());
        else { fprintf(stderr, "unknown option %s\n", a.c_str()); return 1; }
    }
    Verilated::commandArgs(argc, argv);
    Sim s(seed);
    s.gap_pct = gap; s.stall_pct = stall; s.burst_stall = burst;
    s.dram.lat = dram_lat; s.dram.ival = dram_ival; s.dram.rnd_lat = dram_rnd; s.dram.gap_pct = dram_gap;
    s.dram.rng.seed(seed * 7919 + 17);
    for (char& c : variant) if (c == '"' || c == '\\' || (unsigned char)c < 0x20) c = '_';
    int rc = 0;
    std::ostringstream js;
    js << "{\n  \"rtl_variant\": \"" << variant << "\",\n  \"seed\": " << seed
       << ",\n  \"burst_stall\": " << burst;
    int rf = reg_selftest(s);
    js << ",\n  \"regtest_failures\": " << rf;
    js << ",\n  \"packed_tap_tests\": {\"cases\": " << g_packed_cases << ", \"failures\": " << g_packed_fail << "}";
    if (rf) rc = 1;

    if (!oneshot.empty()) {
        OneshotStats os;
        run_oneshot(s, oneshot, os);
        printf("ONESHOT tests=%ld data_fail=%ld perf_fail=%ld invalid_skipped=%ld perf_model_missing=%ld\n",
               os.n, os.fail, os.perf_fail, os.invalid, os.perf_missing);
        js << ",\n  \"oneshot\": {\"tests\": " << os.n << ", \"data_fail\": " << os.fail
           << ", \"perf_fail\": " << os.perf_fail << ", \"invalid_skipped\": " << os.invalid
           << ", \"perf_model_missing\": " << os.perf_missing << "}";
        if (os.n == 0) fprintf(stderr, "ONESHOT: no test_* directories found in %s\n", oneshot.c_str());
        if (os.fail || os.perf_fail || os.n == 0) rc = 1;
    }

    if (!vit_oneshot.empty()) {
        OneshotStats os;
        std::map<std::string, long> pk;
        run_vit_oneshot(s, vit_oneshot, os, pk);
        printf("VIT_ONESHOT tests=%ld data_fail=%ld perf_fail=%ld perf_model_missing=%ld\n", os.n, os.fail,
               os.perf_fail, os.perf_missing);
        js << ",\n  \"vit_oneshot\": {\"tests\": " << os.n << ", \"data_fail\": " << os.fail
           << ", \"perf_fail\": " << os.perf_fail << ", \"perf_model_missing\": " << os.perf_missing << ", \"per_kind\": {";
        bool first = true;
        for (auto& kv : pk) { js << (first ? "" : ", ") << "\"" << kv.first << "\": " << kv.second; first = false; }
        js << "}}";
        if (os.fail || os.perf_fail || os.n == 0) rc = 1;
    }

    auto do_prog = [&](const std::string& dir, const char* key, bool with_dump, int rb) {
        Program p; p.load(dir);
        RunStats st;
        if (with_dump) {
            s.pe_dump = fopen(dump.c_str(), "w");
            if (dump_layer < 0) {  // default: second CONV layer
                int nconv = 0;
                for (int l = 0; l < p.L; l++)
                    if (p.meta["layers"].arr[l]["op"].str == "CONV" && ++nconv == 2) { dump_layer = l; break; }
                if (dump_layer < 0) dump_layer = 0;
            }
            s.dump_layer = dump_layer;
            fprintf(s.pe_dump, "# layer %d nt 0 kt 0 chunk 0 of image 0: rel_cycle pe_active[63:0] (bit r*8+c)\n", dump_layer);
        }
        s.axil_write(Sim::CTRL, 0);
        s.wait_status_bit(0, false, 100000);
        program_memories(s, p);
        if (rb > 0) run_readback(s, p, st, rb);
        run_program(s, p, st, max_images, quiet);
        double cps = st.secs > 0 ? st.cycles / st.secs : 0;
        long ptot = 0;
        for (auto v : st.perf_layer_last) ptot += v;
        printf("PROG %s images=%ld class_mm=%ld logit_mm=%ld perf_checks=%ld perf_mm=%ld readback_layers=%ld readback_mm=%ld "
               "cycles_per_inf=%ld sim_cycles/s=%.0f perf_compared=%ld perf_model_missing=%ld readback_missing=%ld "
               "stall_violations=%ld\n",
               p.name.c_str(), st.n, st.class_mm, st.logit_mm, st.perf_checks, st.perf_mm, st.rb_layers, st.rb_mm,
               ptot, cps, st.perf_compared, st.perf_missing, st.rb_missing, st.stall_violations);
        js << ",\n  \"" << key << "\": {\"name\": \"" << p.name << "\", \"images\": " << st.n
           << ", \"class_mismatch\": " << st.class_mm << ", \"logit_mismatch\": " << st.logit_mm
           << ", \"perf_checks\": " << st.perf_checks << ", \"perf_mismatch\": " << st.perf_mm
           << ", \"perf_compared\": " << st.perf_compared << ", \"perf_model_missing\": " << st.perf_missing
           << ", \"readback_layers\": " << st.rb_layers << ", \"readback_mismatch\": " << st.rb_mm
           << ", \"readback_missing\": " << st.rb_missing << ", \"stall_violations\": " << st.stall_violations
           << ", \"readback_per_layer\": {";
        { bool first = true;
          for (int l = 0; l < 128; l++) if (st.rb_n[l]) {
            js << (first ? "" : ", ") << "\"" << l << "\": {\"images\": " << st.rb_n[l] << ", \"compared\": "
               << st.rb_bytes[l] << ", \"mismatch\": " << st.rb_bad[l] << "}";
            first = false; } }
        js << "}, \"perf_layer\": [";
        for (size_t k = 0; k < st.perf_layer_last.size(); k++) js << (k ? ", " : "") << st.perf_layer_last[k];
        js << "], \"perf_total\": " << st.perf_total << ", \"perf_mac_active\": " << st.perf_mac
           << ", \"perf_wload_stall\": " << st.perf_wload << ", \"perf_ppu\": " << st.perf_ppu
           << ", \"perf_pool\": " << st.perf_pool << ", \"sim_cycles\": " << st.cycles
           << ", \"sim_cycles_per_s\": " << (long)cps << "}";
        if (st.class_mm || st.logit_mm || st.perf_mm || st.rb_mm || st.rb_missing || st.stall_violations) rc = 1;
        if (st.perf_compared != st.perf_checks * p.L) rc = 1;   // every read-out compared, per layer
        std::string parent = p.dir.substr(0, p.dir.find_last_of('/', p.dir.size() - 2));
        return parent + "/" + p.name + "_rtl_result.json";
    };
    std::string default_json;
    if (!prog.empty()) default_json = do_prog(prog, "prog", !dump.empty(), readback);
    if (!prog2.empty()) do_prog(prog2, "prog2", false, readback);   // same bitstream, no reset
    if (!prog3.empty()) do_prog(prog3, "prog3", false, readback);   // v1.4 (Net-DS), no reset
    if (!prog4.empty()) do_prog(prog4, "prog4", false, readback);   // v2.0 (Net-ViT), no reset
    // v2.1 / v2.2 DRAM programs (MobileNetV2, then MobileNetV3), same bitstream, no reset
    auto do_mb = [&](const std::string& dir, const char* tag, const char* key, long mx, int rb) {
        MbStats st;
        bool fixed = dram_rnd == 0 && dram_gap == 0;
        run_mbv2(s, dir, st, mx, rb, fixed);
        double cps = st.secs > 0 ? st.sim_cycles / st.secs : 0;
        printf("%s images=%ld class_mm=%ld logit_mm=%ld tensors=%ld tensor_hash_mm=%ld readback_tensors=%ld "
               "readback_mm=%ld perf_checks=%ld perf_mm=%ld perf_compared=%ld cycles_per_inf=%ld model=%ld "
               "dram_lat=%d ival=%d rnd_lat=%d gap_pct=%d dram_errors=%ld sim_cycles/s=%.0f\n",
               tag, st.n, st.class_mm, st.logit_mm, st.tensors, st.hash_mm, st.rb_tensors, st.rb_mm, st.perf_checks,
               st.perf_mm, st.perf_compared, st.total_cycles, st.model_total, dram_lat, dram_ival, dram_rnd, dram_gap,
               s.dram.errors, cps);
        js << ",\n  \"" << key << "\": {\"dir\": \"" << dir << "\", \"images\": " << st.n << ", \"class_mismatch\": " << st.class_mm
           << ", \"logit_mismatch\": " << st.logit_mm << ", \"tensors\": " << st.tensors << ", \"tensor_hash_mismatch\": "
           << st.hash_mm << ", \"readback_tensors\": " << st.rb_tensors << ", \"readback_bytes\": " << st.rb_bytes
           << ", \"readback_mismatch\": " << st.rb_mm << ", \"perf_checks\": " << st.perf_checks
           << ", \"perf_mismatch\": " << st.perf_mm << ", \"perf_compared\": " << st.perf_compared
           << ", \"perf_total_mismatch\": " << st.perf_total_mm << ", \"cycles_per_inf\": " << st.total_cycles
           << ", \"model_cycles\": " << st.model_total << ", \"timeouts\": " << st.timeouts
           << ", \"dram\": {\"lat\": " << dram_lat << ", \"ival\": " << dram_ival << ", \"rnd_lat\": " << dram_rnd
           << ", \"gap_pct\": " << dram_gap << ", \"rd_bursts\": " << s.dram.rd_bursts << ", \"wr_bursts\": "
           << s.dram.wr_bursts << ", \"rd_beats\": " << s.dram.rd_beats << ", \"wr_beats\": " << s.dram.wr_beats
           << ", \"errors\": " << s.dram.errors << "}, \"perf_layer\": [";
        for (size_t k = 0; k < st.perf_last.size(); k++) js << (k ? ", " : "") << st.perf_last[k];
        js << "], \"sim_cycles\": " << st.sim_cycles << ", \"sim_cycles_per_s\": " << (long)cps << "}";
        if (st.n == 0 || st.class_mm || st.logit_mm || st.hash_mm || st.rb_mm || st.timeouts || s.dram.errors ||
            (fixed && (st.perf_mm || st.perf_checks == 0 || st.perf_total_mm))) rc = 1;
    };
    if (!mbv2.empty()) do_mb(mbv2, "MBV2", "mbv2", mb_max, mb_rb);
    if (!mbv3.empty()) do_mb(mbv3, "MBV3", "mbv3", mb3_max, mb3_rb);
    if (burst > 0) {
        printf("BURST_STALL max=%d bursts=%ld stalled_cycles_with_next_image_offered=%ld\n", burst, s.stall_bursts,
               s.stall_overlap);
        js << ",\n  \"burst_stall_stats\": {\"bursts\": " << s.stall_bursts
           << ", \"stalled_cycles_with_next_image_offered\": " << s.stall_overlap << "}";
    }
    js << ",\n  \"pass\": " << (rc == 0 ? "true" : "false") << "\n}\n";
    if (result_json.empty()) result_json = default_json;
    if (!result_json.empty()) { std::ofstream f(result_json); f << js.str(); }
    if (s.pe_dump) fclose(s.pe_dump);
#if VM_COVERAGE
    if (!cov.empty()) s.ctx->coveragep()->write(cov.c_str());
#endif
    (void)cov;
    s.top->final();
    printf("RESULT %s\n", rc == 0 ? "PASS" : "FAIL");
    return rc;
}
