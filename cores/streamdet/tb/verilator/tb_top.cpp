// Full-system Verilator harness for the generated streamdet_top (docs/verification.md).
//
// Stimulus / expectation come from tb/verilator/make_vectors.py (a "vector directory"):
//   script.txt   commands, one per line:
//                  CSR_W <addr> <value>         AXI4-Lite write (blocking), BRESP must be OKAY
//                  CSR_WE <addr> <value>        AXI4-Lite write (blocking), BRESP must be SLVERR
//                                               (refused write, e.g. IMG_W while busy / out of range)
//                  WAITACC <n>                  run until >= n input beats (total) were accepted
//                                               (used to place CSR accesses in the middle of a frame)
//                  WAITOUT <n_out> <n_head> <g> wait like IDLE (without the busy poll), then g clocks;
//                                               every later m_axis beat / head cell is ignored until
//                                               the next RESET (the partial frame dies in the reset)
//                  RESET <n>                    rst_n = 0 for n clocks (mid-frame reset); the harness
//                                               drops TVALID and every AXI-Lite request first
//                  RESET_HOLD <n>               rst_n = 0 for n clocks while the s_axis driver keeps
//                                               offering its next beat (TVALID held high, review round 2
//                                               N2) and an AXI-Lite write (ID, ignored) + read (ID) are
//                                               held valid; afterwards the write must answer OKAY and
//                                               the read return 'SDET'
//                  WAIT <n>                     run n clocks
//                  BEATS <n>                    queue the next n input beats for the s_axis driver
//                  IDLE <n_out> <n_head> <gap>  wait until all queued beats are accepted, >= n_out
//                                               m_axis beats and >= n_head head cells were seen and
//                                               STATUS.busy == 0 (CSR poll), then <gap> clocks
//                  CHECK <addr> <value>         AXI4-Lite read, compare (mismatch = failure)
//                  END <drain>                  run <drain> more clocks (catches extra beats), stop
//   beats.bin    uint16 per input beat: pixel | sof<<8 | eol<<9
//   exp_out.bin  uint64 pairs (tdata, tlast) per expected m_axis beat
//   exp_head.bin int16 x NCH per expected head cell (mon_head_data channel c = bits [16c+:16]); NCH = 12 or
//                14 (v2.2 centre-offset head) = width of mon_head_data / 16, taken from the Verilated model
//
// Options:  --dir D  --F n  --in periodic|always|random  --in-p P  --out one|random|burst
//           --out-p P  --burst-p P --burst-min N --burst-max N  --seed S  --watchdog N
//           --max-cycles N  --report file.json  --log (write out_log.bin / acc_eol.bin into --logdir)
//           --logdir D  plus Verilator +verilator+seed+N +verilator+rand+reset+2
//
// Every m_axis beat (tdata+tlast) and every head cell is compared in order (exact sequence
// equality: no loss, no duplication, no reordering); m_axis payload must be stable while
// TVALID & !TREADY; deadlock watchdog = no input accept / output beat / head cell for N clocks
// while work remains and TREADY was not held low by the harness.
// Overlay build (-DSD_OVL, tb/verilator/build.sh <F> ovl, top rtl/generated/F<F>_ovl): additionally
//   exp_vid.bin  uint32 per expected m_axis_vid beat: rgb24 | tuser<<24 | tlast<<25
//                (make_vectors.py --overlay: golden.overlay_frame of every frame, in order)
// and every m_axis_vid beat is compared in order (stability while stalled checked too). Options
// --vout one|random|burst --vout-p P --vburst-p P (TREADY of m_axis_vid, own burst state),
// --vid-dump file (all received m_axis_vid beats, uint32 as above). RESET / WAITOUT scripts are
// not supported in this build (the video of a frame killed by a reset is not modelled).
// PCB build (-DSD_PCB, docs/pcb.md): 16-bit s_axis_tdata = {test, reference}; beats.bin is then
//   uint32 per input beat: pixel16 | sof<<16 | eol<<17 (make_vectors.py pcb_* tests).
// Reset rule (contract §4.1/§6): no s_axis / AW / W / AR handshake may happen while rst_n = 0 or
// in the first clock after it (READY outputs gated by a registered out-of-reset flag); any such
// handshake fails the run ("handshake during reset").
#include <verilated.h>
#include "Vstreamdet_top.h"
#include "Vstreamdet_top___024root.h"

#include <algorithm>
#include <cinttypes>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <memory>
#include <random>
#include <sstream>
#include <string>
#include <vector>

#ifdef SD_PCB
typedef uint32_t beat_t;
static const int BEAT_SHIFT = 16;
#else
typedef uint16_t beat_t;
static const int BEAT_SHIFT = 8;
#endif
static const uint32_t PX_MASK = (1u << BEAT_SHIFT) - 1;
// head channels = width of mon_head_data / 16 (12, or 14 with the v2.2 centre-offset head): the Verilated
// wide port is an array of 32-bit words, 2 channels per word
static const int NCH = (int)(sizeof(((Vstreamdet_top*)nullptr)->mon_head_data) / sizeof(uint32_t)) * 2;
static_assert(sizeof(((Vstreamdet_top*)nullptr)->mon_head_data) == 24 ||
              sizeof(((Vstreamdet_top*)nullptr)->mon_head_data) == 28, "mon_head_data must be 192 or 224 bits");

struct Cmd { std::string op; uint64_t a = 0, b = 0, c = 0; };

static std::vector<uint8_t> slurp(const std::string& p) {
    std::ifstream f(p, std::ios::binary);
    if (!f) { fprintf(stderr, "cannot open %s\n", p.c_str()); exit(2); }
    return std::vector<uint8_t>((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
}

class Harness {
public:
    std::unique_ptr<VerilatedContext> ctx;
    std::unique_ptr<Vstreamdet_top> top;
    // config
    int F = 16;
    std::string in_mode = "always", out_mode = "one";
    double in_p = 0.5, out_p = 1.0, burst_p = 0.0;
    uint64_t burst_min = 100, burst_max = 2000;
    uint64_t watchdog = 300000, max_cycles = 2000000000ULL;
    bool log = false;
    std::mt19937_64 rng;
    // data
    std::vector<beat_t> beats;
    std::vector<uint64_t> exp_out;   // tdata, tlast pairs
    std::vector<int16_t> exp_head;
    // state
    uint64_t cyc = 0, last_progress = 0;
    size_t in_pos = 0, in_limit = 0;
    bool in_valid = false;
    uint64_t next_offer = 0, sched = 0;
    bool sched_init = false;
    size_t n_out = 0, n_head = 0;
    uint64_t out_mism = 0, head_mism = 0, extra_out = 0, extra_head = 0, proto_err = 0, csr_mism = 0;
    uint64_t in_stall = 0, n_acc = 0, first_acc = 0, last_acc = 0;
    uint64_t burst_left = 0, tready_low_cycles = 0;
    bool prev_mstall = false; uint64_t prev_mdata = 0; bool prev_mlast = false;
    int max_lvl[4] = {0, 0, 0, 0}, max_fi = 0, max_det = 0, max_d[4] = {0, 0, 0, 0};
    bool fail = false;
#ifdef SD_OVL
    std::string vout_mode = "one"; double vout_p = 1.0, vburst_p = 0.0; uint64_t vburst_left = 0;
    std::vector<uint32_t> exp_vid, vid_dump;
    bool dump_vid = false;
    size_t n_vid = 0;
    uint64_t vid_mism = 0, extra_vid = 0, vid_proto_err = 0, vready_low_cycles = 0;
    bool prev_vstall = false; uint32_t prev_vword = 0;
    int max_ovl_dl = 0, max_ovl_ring = 0;
#endif
    bool rst_checked = false;                    // armed after the power-on reset
    std::string fail_reason;
    bool ign_o = false, ign_h = false;          // after WAITOUT: ignore beats of the frame killed by RESET
    uint64_t ign_out = 0, ign_head = 0, n_reset = 0, n_slverr = 0, rst_hs = 0;
    bool prev_rst = true;                        // rst_n was 0 at the previous sample
    std::vector<uint64_t> out_log, acc_eol;   // (cycle, n_acc) per out beat; cycle per EOL accept
    // CSR master signals (driven in drive())
    bool aw = false, w = false, ar = false, bready = false, rready = false;
    uint8_t awaddr = 0, araddr = 0; uint32_t wdata = 0;
    bool aw_done = false, w_done = false, b_done = false, ar_done = false, r_done = false;
    uint32_t rdata = 0;
    uint32_t bresp = 0;

    void failnow(const std::string& why) {
        if (!fail) { fail = true; fail_reason = why; }
        fprintf(stderr, "FAIL @%" PRIu64 ": %s\n", cyc, why.c_str());
    }

    void drive() {
        auto* t = top.get();
        // input driver
        if (!in_valid && in_pos < in_limit) {
            if (in_mode == "always") in_valid = true;
            else if (in_mode == "periodic") {
                if (!sched_init) { sched = cyc; sched_init = true; }
                if (cyc >= sched) in_valid = true;
            } else {
                std::uniform_real_distribution<double> u(0, 1);
                if (u(rng) < in_p) in_valid = true;
            }
        }
        if (in_valid) {
            beat_t b = beats[in_pos];
            t->s_axis_tdata = b & PX_MASK; t->s_axis_tuser = (b >> BEAT_SHIFT) & 1;
            t->s_axis_tlast = (b >> (BEAT_SHIFT + 1)) & 1;
        } else {   // junk on the bus while invalid
            t->s_axis_tdata = rng() & PX_MASK; t->s_axis_tuser = rng() & 1; t->s_axis_tlast = rng() & 1;
        }
        t->s_axis_tvalid = in_valid;
        // output tready
        bool rdy = true;
        std::uniform_real_distribution<double> u(0, 1);
        if (out_mode == "random") rdy = u(rng) < out_p;
        else if (out_mode == "burst") {
            if (burst_left) { burst_left--; rdy = false; }
            else if (u(rng) < burst_p) {
                std::uniform_int_distribution<uint64_t> L(burst_min, burst_max);
                burst_left = L(rng); rdy = false;
            } else rdy = u(rng) < out_p;
        }
        if (!rdy) tready_low_cycles++;
        if (burst_left) last_progress = cyc;
        t->m_axis_tready = rdy;
#ifdef SD_OVL
        bool vrdy = true;
        if (vout_mode == "random") vrdy = u(rng) < vout_p;
        else if (vout_mode == "burst") {
            if (vburst_left) { vburst_left--; vrdy = false; }
            else if (u(rng) < vburst_p) {
                std::uniform_int_distribution<uint64_t> L(burst_min, burst_max);
                vburst_left = L(rng); vrdy = false;
            } else vrdy = u(rng) < vout_p;
        }
        if (!vrdy) vready_low_cycles++;
        if (vburst_left) last_progress = cyc;
        t->m_axis_vid_tready = vrdy;
#endif
        // CSR
        t->s_axil_awvalid = aw; t->s_axil_awaddr = awaddr;
        t->s_axil_wvalid = w; t->s_axil_wdata = wdata; t->s_axil_wstrb = 0xF;
        t->s_axil_bready = bready;
        t->s_axil_arvalid = ar; t->s_axil_araddr = araddr;
        t->s_axil_rready = rready;
    }

    void sample() {
        auto* t = top.get();
        auto* r = t->rootp;
        // handshakes while rst_n = 0 or in the first clock after it are illegal (READY gated by
        // the registered out-of-reset flag). Outputs are only defined after the first reset edge
        // (X-initialised registers), so the check is armed after the power-on reset.
        bool in_rst = !t->rst_n || prev_rst;
        if (in_rst && rst_checked) {
            bool hs = (t->s_axis_tvalid && t->s_axis_tready) || (t->s_axil_awvalid && t->s_axil_awready) ||
                      (t->s_axil_wvalid && t->s_axil_wready) || (t->s_axil_arvalid && t->s_axil_arready);
            if (hs) {
                rst_hs++;
                if (rst_hs <= 5) failnow(std::string("handshake during reset (") +
                                         (t->rst_n ? "first clock after rst_n = 0" : "rst_n = 0") + ")");
            }
        }
        prev_rst = !t->rst_n;
        if (!t->rst_n) return;
        if (in_rst && rst_checked) {             // first clock after reset: nothing is handshaken
            if (t->s_axis_tvalid && !t->s_axis_tready) in_stall++;
            return;
        }
        // input handshake
        if (t->s_axis_tvalid && !t->s_axis_tready) in_stall++;
        if (t->s_axis_tvalid && t->s_axis_tready) {
            beat_t b = beats[in_pos];
            if (log && ((b >> (BEAT_SHIFT + 1)) & 1)) acc_eol.push_back(cyc);
            in_pos++; n_acc++; in_valid = false; last_progress = cyc;
            if (n_acc == 1) first_acc = cyc;
            last_acc = cyc;
            if (in_mode == "periodic") sched += F;
        }
        // output beat
        bool mv = t->m_axis_tvalid, mr = t->m_axis_tready;
        uint64_t md = t->m_axis_tdata; bool ml = t->m_axis_tlast;
        if (prev_mstall) {
            if (!mv || md != prev_mdata || ml != prev_mlast) {
                proto_err++;
                if (proto_err <= 5) failnow("m_axis: TVALID dropped or payload changed while stalled");
            }
        }
        prev_mstall = mv && !mr; prev_mdata = md; prev_mlast = ml;
        if (mv && mr && ign_o) { ign_out++; last_progress = cyc; }
        else if (mv && mr) {
            last_progress = cyc;
            if (log) { out_log.push_back(cyc); out_log.push_back(n_acc); }
            if (n_out < exp_out.size() / 2) {
                uint64_t ed = exp_out[2 * n_out], el = exp_out[2 * n_out + 1];
                if (md != ed || (uint64_t)ml != el) {
                    out_mism++;
                    if (out_mism <= 20)
                        fprintf(stderr, "OUT MISMATCH beat %zu @%" PRIu64 ": got %016" PRIx64 "/%d exp %016" PRIx64 "/%d\n",
                                n_out, cyc, md, (int)ml, ed, (int)el);
                }
            } else {
                extra_out++;
                if (extra_out <= 5) fprintf(stderr, "EXTRA m_axis beat @%" PRIu64 ": %016" PRIx64 "\n", cyc, md);
            }
            n_out++;
        }
#ifdef SD_OVL
        {   // video output
            bool vv = t->m_axis_vid_tvalid, vr = t->m_axis_vid_tready;
            uint32_t vw = (t->m_axis_vid_tdata & 0xFFFFFF) | ((uint32_t)t->m_axis_vid_tuser << 24) |
                          ((uint32_t)t->m_axis_vid_tlast << 25);
            if (prev_vstall && (!vv || vw != prev_vword)) {
                vid_proto_err++;
                if (vid_proto_err <= 5) failnow("m_axis_vid: TVALID dropped or payload changed while stalled");
            }
            prev_vstall = vv && !vr; prev_vword = vw;
            if (vv && vr) {
                last_progress = cyc;
                if (dump_vid) vid_dump.push_back(vw);
                if (n_vid < exp_vid.size()) {
                    if (vw != exp_vid[n_vid]) {
                        vid_mism++;
                        if (vid_mism <= 20)
                            fprintf(stderr, "VID MISMATCH beat %zu @%" PRIu64 ": got %06x u%d l%d exp %06x u%d l%d\n", n_vid, cyc,
                                    vw & 0xFFFFFF, (vw >> 24) & 1, (vw >> 25) & 1, exp_vid[n_vid] & 0xFFFFFF,
                                    (exp_vid[n_vid] >> 24) & 1, (exp_vid[n_vid] >> 25) & 1);
                    }
                } else {
                    extra_vid++;
                    if (extra_vid <= 5) fprintf(stderr, "EXTRA m_axis_vid beat @%" PRIu64 "\n", cyc);
                }
                n_vid++;
            }
            int dl = (int)r->streamdet_top__DOT__lvl_ovl_dl, rg = (int)r->streamdet_top__DOT__lvl_ovl_ring;
            if (dl > max_ovl_dl) max_ovl_dl = dl;
            if (rg > max_ovl_ring) max_ovl_ring = rg;
        }
#endif
        // head monitor
        if (t->mon_head_valid && ign_h) { ign_head++; last_progress = cyc; }
        else if (t->mon_head_valid) {
            last_progress = cyc;
            if (n_head < exp_head.size() / NCH) {
                int bad = 0;
                for (int c = 0; c < NCH; c++) {
                    uint16_t got = (t->mon_head_data[c / 2] >> ((c % 2) * 16)) & 0xFFFF;
                    if (got != (uint16_t)exp_head[NCH * n_head + c]) bad++;
                }
                if (bad) {
                    head_mism++;
                    if (head_mism <= 10) {
                        fprintf(stderr, "HEAD MISMATCH cell %zu @%" PRIu64 ":", n_head, cyc);
                        for (int c = 0; c < NCH; c++)
                            fprintf(stderr, " %d/%d", (int16_t)((t->mon_head_data[c / 2] >> ((c % 2) * 16)) & 0xFFFF),
                                    exp_head[NCH * n_head + c]);
                        fprintf(stderr, "\n");
                    }
                }
            } else extra_head++;
            n_head++;
        }
        // probes (the nano top, -DSD_NANO, has no inter-layer FIFOs and no sd_conv3x3: docs/nano.md)
#ifndef SD_NANO
        int lv[4] = {(int)r->streamdet_top__DOT__lvl_l1_l2, (int)r->streamdet_top__DOT__lvl_l2_l3,
                     (int)r->streamdet_top__DOT__lvl_l3_l4, (int)r->streamdet_top__DOT__lvl_l4_l5};
        for (int i = 0; i < 4; i++) if (lv[i] > max_lvl[i]) max_lvl[i] = lv[i];
        if ((int)r->streamdet_top__DOT__fi_level > max_fi) max_fi = r->streamdet_top__DOT__fi_level;
        if ((int)r->streamdet_top__DOT__det_level > max_det) max_det = r->streamdet_top__DOT__det_level;
        int d[4] = {(int)r->streamdet_top__DOT__u_l1__DOT__dcnt, (int)r->streamdet_top__DOT__u_l2__DOT__dcnt,
                    (int)r->streamdet_top__DOT__u_l3__DOT__dcnt, (int)r->streamdet_top__DOT__u_l4__DOT__dcnt};
        for (int i = 0; i < 4; i++) if (d[i] > max_d[i]) max_d[i] = d[i];
#else
        if ((int)r->streamdet_top__DOT__fi_level > max_fi) max_fi = r->streamdet_top__DOT__fi_level;
        if ((int)r->streamdet_top__DOT__det_level > max_det) max_det = r->streamdet_top__DOT__det_level;
#endif
        // CSR handshakes
        if (aw && t->s_axil_awready) aw_done = true;
        if (w && t->s_axil_wready) w_done = true;
        if (bready && t->s_axil_bvalid) { b_done = true; bresp = t->s_axil_bresp; }
        if (ar && t->s_axil_arready) ar_done = true;
        if (rready && t->s_axil_rvalid) { r_done = true; rdata = t->s_axil_rdata; }
    }

    void tick() {
        drive();
        top->clk = 0; top->eval();
        sample();
        top->clk = 1; top->eval();
        cyc++;
        // after the edge: retire finished CSR channels
        if (aw_done) aw = false;
        if (w_done) w = false;
        if (b_done) bready = false;
        if (ar_done) ar = false;
        if (r_done) rready = false;
        bool work = in_pos < in_limit || n_out < exp_out.size() / 2 || n_head < exp_head.size() / NCH;
#ifdef SD_OVL
        work = work || n_vid < exp_vid.size();
        if (vburst_left) last_progress = cyc;
#endif
        if (work && burst_left == 0 && cyc - last_progress > watchdog) {
            failnow("no progress for " + std::to_string(watchdog) + " clocks while work remains (m_axis " + std::to_string(n_out) + "/" + std::to_string(exp_out.size() / 2) + ", head " + std::to_string(n_head) + "/" + std::to_string(exp_head.size() / NCH) + ", input " + std::to_string(in_pos) + "/" + std::to_string(in_limit) + "): deadlock or lost beats");
            throw std::runtime_error("deadlock");
        }
        if (cyc > max_cycles) { failnow("max cycles"); throw std::runtime_error("max cycles"); }
        if (ctx->gotFinish()) { failnow("$finish/$stop (assertion?)"); throw std::runtime_error("finish"); }
    }

    void csr_write(uint8_t a, uint32_t v, uint32_t exp_resp = 0) {
        aw = w = bready = true; awaddr = a; wdata = v;
        aw_done = w_done = b_done = false;
        for (int i = 0; i < 1000 && !b_done; i++) tick();
        if (!b_done) { failnow("CSR write timeout"); return; }
        if (bresp == 2) n_slverr++;
        if (bresp != exp_resp) {
            char buf[128];
            snprintf(buf, sizeof buf, "CSR write 0x%02x = %u: BRESP %u, expected %u", (unsigned)a, v,
                     (unsigned)bresp, (unsigned)exp_resp);
            failnow(buf);
        }
    }
    uint32_t csr_read(uint8_t a) {
        ar = rready = true; araddr = a; ar_done = r_done = false;
        for (int i = 0; i < 1000 && !r_done; i++) tick();
        if (!r_done) failnow("CSR read timeout");
        return rdata;
    }
};

int main(int argc, char** argv) {
    Harness h;
    h.ctx = std::make_unique<VerilatedContext>();
    h.ctx->commandArgs(argc, argv);
    std::string dir, report, logdir, vid_dump_path;
    uint64_t seed = 1;
    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        auto nx = [&]() { return std::string(argv[++i]); };
        if (a == "--dir") dir = nx();
        else if (a == "--F") h.F = std::stoi(nx());
        else if (a == "--in") h.in_mode = nx();
        else if (a == "--in-p") h.in_p = std::stod(nx());
        else if (a == "--out") h.out_mode = nx();
        else if (a == "--out-p") h.out_p = std::stod(nx());
        else if (a == "--burst-p") h.burst_p = std::stod(nx());
        else if (a == "--burst-min") h.burst_min = std::stoull(nx());
        else if (a == "--burst-max") h.burst_max = std::stoull(nx());
        else if (a == "--seed") seed = std::stoull(nx());
        else if (a == "--watchdog") h.watchdog = std::stoull(nx());
        else if (a == "--max-cycles") h.max_cycles = std::stoull(nx());
        else if (a == "--report") report = nx();
        else if (a == "--log") h.log = true;
        else if (a == "--logdir") logdir = nx();
#ifdef SD_OVL
        else if (a == "--vout") h.vout_mode = nx();
        else if (a == "--vout-p") h.vout_p = std::stod(nx());
        else if (a == "--vburst-p") h.vburst_p = std::stod(nx());
        else if (a == "--vid-dump") { h.dump_vid = true; vid_dump_path = nx(); }
#endif
    }
    if (logdir.empty()) logdir = dir;
    h.rng.seed(seed);
    {
        auto b = slurp(dir + "/beats.bin");
        h.beats.resize(b.size() / sizeof(beat_t)); memcpy(h.beats.data(), b.data(), b.size());
        auto o = slurp(dir + "/exp_out.bin");
        h.exp_out.resize(o.size() / 8); memcpy(h.exp_out.data(), o.data(), o.size());
        auto hd = slurp(dir + "/exp_head.bin");
        h.exp_head.resize(hd.size() / 2); memcpy(h.exp_head.data(), hd.data(), hd.size());
#ifdef SD_OVL
        auto v = slurp(dir + "/exp_vid.bin");
        h.exp_vid.resize(v.size() / 4); memcpy(h.exp_vid.data(), v.data(), v.size());
#endif
    }
    std::vector<Cmd> cmds;
    {
        std::ifstream f(dir + "/script.txt");
        std::string line;
        while (std::getline(f, line)) {
            if (line.empty() || line[0] == '#') continue;
            std::istringstream ss(line); Cmd c; ss >> c.op;
            std::string x;
            if (ss >> x) c.a = std::stoull(x, nullptr, 0);
            if (ss >> x) c.b = std::stoull(x, nullptr, 0);
            if (ss >> x) c.c = std::stoull(x, nullptr, 0);
            cmds.push_back(c);
        }
    }
    h.top = std::make_unique<Vstreamdet_top>(h.ctx.get());
    auto* t = h.top.get();
    std::string verdict_extra;
    try {
        t->rst_n = 0;
        for (int i = 0; i < 16; i++) h.tick();
        t->rst_n = 1;
        for (int i = 0; i < 4; i++) h.tick();
        h.last_progress = h.cyc;
        h.rst_checked = true;
        uint32_t id = h.csr_read(0x00), ff = h.csr_read(0x28);
        if (id != 0x53444554) h.failnow("CSR ID mismatch");
        if ((int)ff != h.F) h.failnow("FOLD_F mismatch: " + std::to_string(ff));
        for (auto& c : cmds) {
            if (c.op == "CSR_W") h.csr_write((uint8_t)c.a, (uint32_t)c.b, 0);
            else if (c.op == "CSR_WE") h.csr_write((uint8_t)c.a, (uint32_t)c.b, 2);
            else if (c.op == "WAITACC") {
                if (c.a > h.in_limit) { fprintf(stderr, "WAITACC %" PRIu64 " beyond queued beats\n", c.a); return 2; }
                while (h.in_pos < c.a) h.tick();
            } else if (c.op == "WAITOUT") {
                while (h.in_pos < h.in_limit || h.n_out < c.a || h.n_head < c.b) {
                    h.tick();
                    if (h.n_head >= c.b) h.ign_h = true;
                    if (h.n_out >= c.a) h.ign_o = true;
                }
                h.ign_h = h.ign_o = true;
                for (uint64_t i = 0; i < c.c; i++) h.tick();
                h.last_progress = h.cyc;
            } else if (c.op == "RESET") {
                t->rst_n = 0; h.in_valid = false;
                h.aw = h.w = h.ar = h.bready = h.rready = false;
                for (uint64_t i = 0; i < c.a; i++) h.tick();
                t->rst_n = 1;
                for (int i = 0; i < 4; i++) h.tick();
                h.prev_mstall = false; h.last_progress = h.cyc; h.ign_h = h.ign_o = false; h.n_reset++;
                fprintf(stderr, "RESET done @%" PRIu64 " (ignored so far: out %" PRIu64 ", head %" PRIu64 ")\n",
                        h.cyc, h.ign_out, h.ign_head);
            }
            else if (c.op == "RESET_HOLD") {
                // reset while the source keeps TVALID high with its next beat (not dropped) and an
                // AXI-Lite write + read are held valid: nothing may be accepted during reset
                t->rst_n = 0;
                h.aw = h.w = h.bready = true; h.awaddr = 0x00; h.wdata = 0xFFFFFFFFu;
                h.ar = h.rready = true; h.araddr = 0x00;
                h.aw_done = h.w_done = h.b_done = h.ar_done = h.r_done = false;
                for (uint64_t i = 0; i < c.a; i++) h.tick();
                t->rst_n = 1;
                h.prev_mstall = false; h.last_progress = h.cyc; h.ign_h = h.ign_o = false; h.n_reset++;
                for (int i = 0; i < 1000 && !(h.b_done && h.r_done); i++) h.tick();
                if (!h.b_done || !h.r_done) h.failnow("RESET_HOLD: AXI-Lite request held through reset not answered");
                else if (h.bresp != 0 || h.rdata != 0x53444554) h.failnow("RESET_HOLD: held AXI-Lite write/read answered wrongly");
                fprintf(stderr, "RESET_HOLD done @%" PRIu64 " (handshakes during reset: %" PRIu64 ")\n", h.cyc, h.rst_hs);
            }
            else if (c.op == "WAIT") { for (uint64_t i = 0; i < c.a; i++) h.tick(); }
            else if (c.op == "BEATS") { h.in_limit += c.a; h.sched_init = false; h.last_progress = h.cyc; }
            else if (c.op == "IDLE") {
                uint64_t poll0 = 0;
                for (;;) {
                    while (h.in_pos < h.in_limit || h.n_out < c.a || h.n_head < c.b) h.tick();
                    if (!poll0) poll0 = h.cyc;
                    if ((h.csr_read(0x14) & 2) == 0) break;
                    for (int i = 0; i < 64; i++) h.tick();
                    // STATUS.busy stuck at 1 with nothing left to do (the watchdog does not see it):
                    // bounded like the watchdog (found by overlay mutant O1, docs/bug_log.md OVL-6).
                    // v2.2 (docs/bug_log.md V22-2): counted from the last progress (an m_axis_vid beat or a
                    // harness-imposed TREADY-low burst also counts), not from the start of the poll: the
                    // overlay may still be draining its delay line through long video stalls.
                    if (h.cyc - std::max(poll0, h.last_progress) > h.watchdog) {
                        h.failnow("STATUS.busy still 1 " + std::to_string(h.watchdog) + " clocks after all expected output");
                        throw std::runtime_error("busy stuck");
                    }
                }
                for (uint64_t i = 0; i < c.c; i++) h.tick();
                h.last_progress = h.cyc;
            } else if (c.op == "CHECK") {
                uint32_t v = h.csr_read((uint8_t)c.a);
                if (v != (uint32_t)c.b) {
                    h.csr_mism++;
                    char buf[128];
                    snprintf(buf, sizeof buf, "CSR 0x%02x = %u, expected %u", (unsigned)c.a, v, (unsigned)c.b);
                    h.failnow(buf);
                }
            } else if (c.op == "END") {
                for (uint64_t i = 0; i < c.a; i++) h.tick();
                break;
            } else { fprintf(stderr, "unknown command %s\n", c.op.c_str()); return 2; }
        }
    } catch (std::exception& e) {
        verdict_extra = e.what();
    }
    uint32_t stall_csr = 0;
    if (!h.fail || verdict_extra.empty()) stall_csr = h.csr_read(0x30);
    size_t eo = h.exp_out.size() / 2, eh = h.exp_head.size() / NCH;
    if (h.n_out != eo + h.extra_out || h.n_out < eo) h.failnow("m_axis beat count " + std::to_string(h.n_out) + " != expected " + std::to_string(eo));
    if (h.n_head < eh) h.failnow("head cell count " + std::to_string(h.n_head) + " < expected " + std::to_string(eh));
    if (h.out_mism) h.failnow("m_axis mismatches");
    if (h.head_mism) h.failnow("head mismatches");
    if (h.extra_out || h.extra_head) h.failnow("extra (duplicated) beats");
    if (h.in_pos != h.beats.size()) h.failnow("not all input beats accepted");
#ifdef SD_OVL
    if (h.n_vid != h.exp_vid.size()) h.failnow("m_axis_vid beat count " + std::to_string(h.n_vid) + " != expected " + std::to_string(h.exp_vid.size()));
    if (h.vid_mism) h.failnow("m_axis_vid mismatches");
    if (h.n_reset) h.failnow("RESET scripts are not supported by the overlay harness");
    if (h.dump_vid) { FILE* f = fopen(vid_dump_path.c_str(), "wb"); fwrite(h.vid_dump.data(), 4, h.vid_dump.size(), f); fclose(f); }
#endif
    h.top->final();
    if (h.log) {
        FILE* f = fopen((logdir + "/out_log.bin").c_str(), "wb");
        fwrite(h.out_log.data(), 8, h.out_log.size(), f); fclose(f);
        f = fopen((logdir + "/acc_eol.bin").c_str(), "wb");
        fwrite(h.acc_eol.data(), 8, h.acc_eol.size(), f); fclose(f);
    }
    double cpp = h.n_acc > 1 ? double(h.last_acc - h.first_acc) / double(h.n_acc - 1) : 0;
    char js[4096];
    snprintf(js, sizeof js,
             "{\"pass\": %s, \"reason\": \"%s\", \"cycles\": %" PRIu64 ", \"in_beats\": %zu, \"in_accepted\": %" PRIu64 ","
             " \"out_beats\": %zu, \"out_expected\": %zu, \"out_mismatch\": %" PRIu64 ", \"extra_out\": %" PRIu64 ","
             " \"head_cells\": %zu, \"head_expected\": %zu, \"head_mismatch\": %" PRIu64 ", \"extra_head\": %" PRIu64 ","
             " \"axis_protocol_errors\": %" PRIu64 ", \"csr_mismatch\": %" PRIu64 ","
             " \"in_stall_cycles\": %" PRIu64 ", \"in_stall_csr\": %u, \"tready_low_cycles\": %" PRIu64 ","
             " \"first_acc\": %" PRIu64 ", \"last_acc\": %" PRIu64 ", \"clk_per_accepted_px\": %.6f,"
             " \"max_fifo_level\": [%d, %d, %d, %d], \"max_fi_level\": %d, \"max_det_level\": %d,"
             " \"max_linebuf_D\": [%d, %d, %d, %d], \"seed\": %" PRIu64 ", \"in_mode\": \"%s\", \"out_mode\": \"%s\","
             " \"resets\": %" PRIu64 ", \"reset_handshakes\": %" PRIu64 ", \"ignored_out\": %" PRIu64 ", \"ignored_head\": %" PRIu64 ", \"csr_slverr\": %" PRIu64 "}\n",
             h.fail ? "false" : "true", h.fail_reason.c_str(), h.cyc, h.beats.size(), h.n_acc,
             h.n_out, eo, h.out_mism, h.extra_out, h.n_head, eh, h.head_mism, h.extra_head,
             h.proto_err, h.csr_mism, h.in_stall, stall_csr, h.tready_low_cycles,
             h.first_acc, h.last_acc, cpp,
             h.max_lvl[0], h.max_lvl[1], h.max_lvl[2], h.max_lvl[3], h.max_fi, h.max_det,
             h.max_d[0], h.max_d[1], h.max_d[2], h.max_d[3], seed, h.in_mode.c_str(), h.out_mode.c_str(),
             h.n_reset, h.rst_hs, h.ign_out, h.ign_head, h.n_slverr);
#ifdef SD_OVL
    {   // overlay fields appended to the JSON object
        std::string j(js);
        size_t pos = j.rfind('}');
        char add[1024];
        snprintf(add, sizeof add,
                 ", \"vid_beats\": %zu, \"vid_expected\": %zu, \"vid_mismatch\": %" PRIu64 ", \"extra_vid\": %" PRIu64 ","
                 " \"vid_protocol_errors\": %" PRIu64 ", \"vready_low_cycles\": %" PRIu64 ", \"vout_mode\": \"%s\","
                 " \"max_ovl_dl_level\": %d, \"max_ovl_ring_level\": %d}\n",
                 h.n_vid, h.exp_vid.size(), h.vid_mism, h.extra_vid, h.vid_proto_err, h.vready_low_cycles,
                 h.vout_mode.c_str(), h.max_ovl_dl, h.max_ovl_ring);
        j = j.substr(0, pos) + add;
        snprintf(js, sizeof js, "%s", j.c_str());
    }
#endif
    printf("%s", js);
    if (!report.empty()) { FILE* f = fopen(report.c_str(), "w"); fputs(js, f); fclose(f); }
    printf("%s\n", h.fail ? "SYSTEM TEST FAIL" : "SYSTEM TEST PASS");
    return h.fail ? 1 : 0;
}
