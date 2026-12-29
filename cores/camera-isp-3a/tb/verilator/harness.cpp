// Full-frame Verilator harness for isp_top.
//
// usage: Visp_top <vector_dir> [--trace-cov <file>]
//
// <vector_dir>/cmds.txt is a list of commands executed in order while the
// clock runs (the s_axis driver, m_axis checker, tap checkers and AXI-Lite
// master all run concurrently every cycle):
//   CFG <seed> <tvalid_pct> <profile>   profile 0 always, 1 90%, 2 50%, 3 10%, 4 bursty
//   RST                                 hard reset (rst high for 4 cycles)
//   W <addr> <data>                     AXI-Lite write (blocks until BRESP)
//   WS <addr> <data> <strb>             AXI-Lite write with byte strobes
//   R <addr> <expected> <mask> <name>   AXI-Lite read + compare under mask
//   S <file>                            append input beats (u32: data | sof<<16 | eol<<17)
//   E <file>                            append expected m_axis beats (u32: tdata | tuser<<24 | tlast<<25)
//   TD <file>                           append expected dbg_dem beats (u64, 36 b)
//   TG <file>                           append expected dbg_gam beats (u32, 24 b)
//   DUMP <prefix> / ENDDUMP             capture m_axis/dbg taps to <prefix>_{out,dem,gam}.bin
//   IDLE <n>                            run n cycles
//   WAITIN                              wait until every queued input beat is accepted
//   SYNC <idle>                         WAITIN + all expectation queues empty + <idle> quiet cycles
//   BUDGET <n>                          cycle-budget watchdog: the run fails ("WATCHDOG") once more than
//                                       n cycles have been simulated (computed by run_bitexact.py)
//   READY <-1|0|1>                      force m_axis_tready low (0) / high (1), or back to the profile (-1)
//   ASSERTV                             fail unless m_axis_tvalid is high now (a beat is offered)
//   WAITOUT <n>                         wait until n m_axis beats have been delivered in total
//   WAITDRAIN                           wait until m_axis_tvalid is low (output buffer empty)
//   DISCARD                             drop every pending expectation (exp/dem/gam) - the rest of a
//                                       frame that a soft reset aborted; logged to events.txt
//   AXDELAY <n>                         AW/W/AR valid delays drawn from 0..n-1 (default 3; 1 = no delay)
//   BREADY <pct>                        P(s_axil_bready = 1) per cycle (default 60; random B back-pressure)
//   MARK <tag>                          log "MARK <tag> <cycle>" to events.txt
//   RL <addr> <name>                    AXI-Lite read, logged to events.txt (no compare)
// Expectation wildcards: exp bit 31 = TDATA don't-care (TUSER/TLAST still compared), dem bit 63 and
// gam bit 31 = don't-care (the pulse itself is still required).
// Always-on checks: every m_axis beat and dbg_dem / dbg_gam pulse must be expected (extra pulses fail);
// AXI4-Stream master rule on m_axis: once TVALID is high without TREADY, TVALID stays high and
// TDATA/TUSER/TLAST stay stable until the handshake (checked except during a hard reset).
// AXI-Lite master: random AW/W/AR delays, rready 70 %, bready 60 % per cycle.
// events.txt also logs "WR <addr> <edge>" (edge at which each AXI-Lite write took effect: the edge after
// the later of its AW / W handshakes) and
// "IRQ <v> <edge>" (every change of irq), "RD <addr> <name> <value> <edge>".
// Output: "RESULT ..." line with pass/fail and counters; result.txt in <vector_dir>.
#include "Visp_top.h"
#include "verilated.h"
#if VM_COVERAGE
#include "verilated_cov.h"
#endif
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <functional>
#include <fstream>
#include <memory>
#include <random>
#include <sstream>
#include <string>
#include <vector>

static std::unique_ptr<Visp_top> top;
static VerilatedContext* ctx;
static uint64_t cyc = 0;
static std::mt19937_64 rng(1);
static std::string vdir;

// --- stimulus / expectation queues ----------------------------------------
static std::deque<uint32_t> in_q;
static std::deque<uint32_t> exp_q;
static std::deque<uint64_t> dem_q;
static std::deque<uint32_t> gam_q;
static int tvalid_pct = 100, profile = 0;
static bool s_hold = false;       // a beat is presented on s_axis
static uint32_t s_beat = 0;
static int burst_cnt = 0, burst_stall = 0;

// --- statistics -------------------------------------------------------------
static uint64_t n_out = 0, n_dem = 0, n_gam = 0, n_in = 0, mism = 0, reg_mism = 0, n_reads = 0;
static uint64_t extra = 0, extra_dem = 0, extra_gam = 0, axis_viol = 0;
static uint64_t budget = 0;            // 0: no watchdog
static int force_ready = -1;           // READY command
static int ax_delay_mod = 3;           // AXDELAY command
static int bready_pct = 60;            // BREADY command: P(bready) per cycle
static bool p_stall = false;           // previous cycle: m_axis_tvalid && !m_axis_tready
static uint32_t p_mbeat = 0;
static int p_irq = -1;
static FILE* ev_log = nullptr;
static int max_report = 12;
static std::vector<uint64_t> sof_cycles, eof_cycles;
static FILE *d_out = nullptr, *d_dem = nullptr, *d_gam = nullptr;
static bool fatal = false;

template <class T>
static void load(const std::string& f, std::deque<T>& q) {
    std::ifstream in(vdir + "/" + f, std::ios::binary);
    if (!in) { fprintf(stderr, "cannot open %s\n", f.c_str()); fatal = true; return; }
    in.seekg(0, std::ios::end);
    size_t n = in.tellg() / sizeof(T);
    in.seekg(0);
    std::vector<T> v(n);
    in.read(reinterpret_cast<char*>(v.data()), n * sizeof(T));
    for (auto& x : v) q.push_back(x);
}

static bool chance(int pct) { return (int)(rng() % 100) < pct; }

static bool tready_now() {
    if (force_ready >= 0) return force_ready != 0;
    switch (profile) {
        case 0: return true;
        case 1: return chance(90);
        case 2: return chance(50);
        case 3: return chance(10);
        default:   // bursty: random run of ready, then a 64-cycle stall
            if (burst_stall > 0) { burst_stall--; return false; }
            if (burst_cnt > 0) { burst_cnt--; return true; }
            burst_cnt = 64 + rng() % 512;
            burst_stall = 64;
            return true;
    }
}

// --- AXI-Lite master --------------------------------------------------------
struct Axil {
    // write
    bool w_busy = false, aw_done = false, w_done = false;
    int aw_delay = 0, w_delay = 0;
    uint32_t waddr = 0, wdata = 0, wstrb = 0xF;
    uint64_t aw_edge = 0, w_edge = 0;      // edge (cyc after it) of the AW / W handshakes
    // read
    bool r_busy = false, ar_done = false;
    int ar_delay = 0;
    uint32_t raddr = 0, rdata = 0;
    bool r_ok = false;
} ax;

static void axil_drive() {
    top->s_axil_awvalid = ax.w_busy && !ax.aw_done && ax.aw_delay == 0;
    top->s_axil_awaddr = ax.waddr;
    top->s_axil_wvalid = ax.w_busy && !ax.w_done && ax.w_delay == 0;
    top->s_axil_wdata = ax.wdata;
    top->s_axil_wstrb = ax.wstrb;
    top->s_axil_bready = chance(bready_pct) ? 1 : 0;      // random B back-pressure (review round 2, N7)
    top->s_axil_arvalid = ax.r_busy && !ax.ar_done && ax.ar_delay == 0;
    top->s_axil_araddr = ax.raddr;
    top->s_axil_rready = chance(70) ? 1 : 0;
}

// sample handshakes (before the edge), update master state
struct Hs { bool aw, w, b, ar, r; uint32_t rdata; };
static Hs axil_sample() {
    Hs h;
    h.aw = top->s_axil_awvalid && top->s_axil_awready;
    h.w = top->s_axil_wvalid && top->s_axil_wready;
    h.b = top->s_axil_bvalid && top->s_axil_bready;
    h.ar = top->s_axil_arvalid && top->s_axil_arready;
    h.r = top->s_axil_rvalid && top->s_axil_rready;
    h.rdata = top->s_axil_rdata;
    return h;
}
static void axil_update(const Hs& h) {
    if (ax.aw_delay) ax.aw_delay--;
    if (ax.w_delay) ax.w_delay--;
    if (ax.ar_delay) ax.ar_delay--;
    if (h.aw) { ax.aw_done = true; ax.aw_edge = cyc; }
    if (h.w) { ax.w_done = true; ax.w_edge = cyc; }
    if (h.b && ax.w_busy) {
        if (!(ax.aw_done && ax.w_done)) { fprintf(stderr, "BRESP before AW/W\n"); fatal = true; }
        ax.w_busy = false;
        // the write takes effect at the edge after the later of the AW / W handshakes (axil_regs:
        // aw_have && w_have -> do_wr for one cycle), independent of when B is accepted (random bready)
        uint64_t e = (ax.aw_edge > ax.w_edge ? ax.aw_edge : ax.w_edge) + 1;
        if (ev_log) fprintf(ev_log, "WR %x %lu\n", ax.waddr, (unsigned long)e);
    }
    if (h.ar) ax.ar_done = true;
    if (h.r && ax.r_busy) {
        ax.rdata = h.rdata;
        ax.r_ok = true;
        ax.r_busy = false;
    }
}

// --- one clock cycle ----------------------------------------------------------
static bool in_rst = false;
static void tick() {
    // drive inputs for this cycle
    if (!s_hold && !in_q.empty() && !in_rst && chance(tvalid_pct)) {
        s_hold = true;
        s_beat = in_q.front();
        in_q.pop_front();
    }
    top->s_axis_tvalid = s_hold;
    top->s_axis_tdata = s_beat & 0xFFFF;
    top->s_axis_tuser = (s_beat >> 16) & 1;
    top->s_axis_tlast = (s_beat >> 17) & 1;
    top->m_axis_tready = tready_now();
    axil_drive();
    top->rst = in_rst;
    top->clk = 0;
    top->eval();

    // sample handshakes before the edge
    bool s_hs = top->s_axis_tvalid && top->s_axis_tready;
    bool m_hs = top->m_axis_tvalid && top->m_axis_tready;
    bool m_valid_pre = top->m_axis_tvalid, m_ready_pre = top->m_axis_tready;
    uint32_t m_beat = (top->m_axis_tdata & 0xFFFFFF) | ((uint32_t)top->m_axis_tuser << 24) |
                      ((uint32_t)top->m_axis_tlast << 25);
    bool dv = top->dbg_dem_valid, gv = top->dbg_gam_valid;
    uint64_t dval = top->dbg_dem_rgb;
    uint32_t gval = top->dbg_gam_rgb;
    Hs h = axil_sample();

    top->clk = 1;
    top->eval();
    cyc++;

    if (in_rst) { p_stall = false; p_irq = -1; return; }
    if (budget && cyc > budget && !fatal) {
        fprintf(stderr, "WATCHDOG: cycle budget of %lu cycles exceeded (in_q=%zu exp_q=%zu dem_q=%zu gam_q=%zu) - "
                "hung or never-ending run\n", (unsigned long)budget, in_q.size(), exp_q.size(), dem_q.size(), gam_q.size());
        fatal = true;
    }
    // AXI4-Stream: a beat offered without TREADY must stay offered, unchanged
    bool m_valid = m_valid_pre;
    if (p_stall && (!m_valid || m_beat != p_mbeat)) {
        axis_viol++;
        if (axis_viol <= 4)
            fprintf(stderr, "AXIS_VIOLATION @%lu: stalled beat %07x %s\n", (unsigned long)cyc, p_mbeat,
                    m_valid ? "changed" : "withdrawn (TVALID dropped)");
    }
    p_stall = m_valid && !m_ready_pre;
    p_mbeat = m_beat;
    int irq_now = top->irq;
    if (irq_now != p_irq && ev_log && p_irq >= 0) fprintf(ev_log, "IRQ %d %lu\n", irq_now, (unsigned long)cyc);
    p_irq = irq_now;
    if (s_hs) {
        s_hold = false;
        n_in++;
        if ((s_beat >> 16) & 1) sof_cycles.push_back(cyc);
    }
    if (m_hs) {
        if (d_out) fwrite(&m_beat, 4, 1, d_out);
        if (exp_q.empty()) {
            extra++;
            if (mism + extra <= (uint64_t)max_report) fprintf(stderr, "unexpected out beat #%lu: %07x\n", (unsigned long)n_out, m_beat);
        } else {
            uint32_t e = exp_q.front();
            exp_q.pop_front();
            uint32_t cmp_mask = ((e >> 31) & 1) ? 0x3000000u : 0x3FFFFFFu;   // wildcard: framing only
            if ((e ^ m_beat) & cmp_mask) {
                mism++;
                if (mism + extra <= (uint64_t)max_report)
                    fprintf(stderr, "out beat #%lu @%lu: got %07x exp %07x\n", (unsigned long)n_out, (unsigned long)cyc, m_beat, e);
            }
        }
        if ((m_beat >> 25) & 1) eof_cycles.push_back(cyc);
        n_out++;
    }
    if (dv) {
        if (d_dem) fwrite(&dval, 8, 1, d_dem);
        if (dem_q.empty()) {
            extra_dem++;
            if (mism + extra + extra_dem + extra_gam <= (uint64_t)max_report)
                fprintf(stderr, "unexpected dbg_dem pulse #%lu: %09lx\n", (unsigned long)n_dem, (unsigned long)dval);
        } else {
            uint64_t e = dem_q.front();
            dem_q.pop_front();
            if (!((e >> 63) & 1) && e != dval) {
                mism++;
                if (mism + extra <= (uint64_t)max_report)
                    fprintf(stderr, "dem tap #%lu: got %09lx exp %09lx\n", (unsigned long)n_dem, (unsigned long)dval, (unsigned long)e);
            }
        }
        n_dem++;
    }
    if (gv) {
        if (d_gam) fwrite(&gval, 4, 1, d_gam);
        if (gam_q.empty()) {
            extra_gam++;
            if (mism + extra + extra_dem + extra_gam <= (uint64_t)max_report)
                fprintf(stderr, "unexpected dbg_gam pulse #%lu: %06x\n", (unsigned long)n_gam, gval);
        } else {
            uint32_t e = gam_q.front();
            gam_q.pop_front();
            if (!((e >> 31) & 1) && e != gval) {
                mism++;
                if (mism + extra <= (uint64_t)max_report)
                    fprintf(stderr, "gam tap #%lu: got %06x exp %06x\n", (unsigned long)n_gam, gval, e);
            }
        }
        n_gam++;
    }
    axil_update(h);
}

static const uint64_t TIMEOUT = 200000000ULL;
static bool wait_until(const std::function<bool()>& f, uint64_t limit = 0) {
    uint64_t start = cyc;
    while (!f()) {
        tick();
        if (fatal) return false;
        // per-wait limit: the explicit one, else the run's cycle budget (watchdog), else TIMEOUT
        if (cyc - start > (limit ? limit : (budget && budget < TIMEOUT ? budget : TIMEOUT))) return false;
    }
    return true;
}

static bool axil_write(uint32_t a, uint32_t d, uint32_t strb = 0xF) {
    ax.w_busy = true; ax.aw_done = ax.w_done = false;
    ax.waddr = a; ax.wdata = d; ax.wstrb = strb;
    ax.aw_delay = rng() % ax_delay_mod; ax.w_delay = rng() % ax_delay_mod;
    return wait_until([] { return !ax.w_busy; }, 1000);
}
static bool axil_read(uint32_t a, uint32_t& d) {
    ax.r_busy = true; ax.ar_done = false; ax.r_ok = false;
    ax.raddr = a; ax.ar_delay = rng() % ax_delay_mod;
    bool ok = wait_until([] { return !ax.r_busy; }, 1000);
    d = ax.rdata;
    return ok;
}

int main(int argc, char** argv) {
    if (argc < 2) { fprintf(stderr, "usage: %s <vector_dir>\n", argv[0]); return 2; }
    vdir = argv[1];
    ctx = new VerilatedContext;
    ctx->randReset(2);
    const char* vargs[] = {"harness", "+verilator+seed+7", "+verilator+rand+reset+2"};
    ctx->commandArgs(3, vargs);
    top.reset(new Visp_top{ctx});
    ev_log = fopen((vdir + "/events.txt").c_str(), "w");

    std::ifstream cf(vdir + "/cmds.txt");
    if (!cf) { fprintf(stderr, "no cmds.txt in %s\n", vdir.c_str()); return 2; }
    std::string line, err_txt;
    int lineno = 0;
    // power-on: reset
    in_rst = true;
    for (int i = 0; i < 4; i++) tick();
    in_rst = false;

    while (!fatal && std::getline(cf, line)) {
        lineno++;
        std::istringstream ss(line);
        std::string op;
        if (!(ss >> op) || op[0] == '#') continue;
        bool ok = true;
        if (op == "CFG") {
            uint64_t seed;
            ss >> seed >> tvalid_pct >> profile;
            rng.seed(seed);
        } else if (op == "RST") {
            in_rst = true;
            for (int i = 0; i < 4; i++) tick();
            in_rst = false;
            s_hold = false;
        } else if (op == "W") {
            uint32_t a, d;
            ss >> std::hex >> a >> d;
            ok = axil_write(a, d);
        } else if (op == "WS") {
            uint32_t a, d, st;
            ss >> std::hex >> a >> d >> st;
            ok = axil_write(a, d, st);
        } else if (op == "R") {
            uint32_t a, e, m, d = 0;
            std::string name;
            ss >> std::hex >> a >> e >> m >> name;
            ok = axil_read(a, d);
            n_reads++;
            if (ok && ((d ^ e) & m)) {
                reg_mism++;
                fprintf(stderr, "reg %s (0x%02x): got 0x%08x exp 0x%08x mask 0x%08x\n", name.c_str(), a, d, e, m);
            }
        } else if (op == "S") {
            std::string f; ss >> f; load(f, in_q);
        } else if (op == "E") {
            std::string f; ss >> f; load(f, exp_q);
        } else if (op == "TD") {
            std::string f; ss >> f; load(f, dem_q);
        } else if (op == "TG") {
            std::string f; ss >> f; load(f, gam_q);
        } else if (op == "DUMP") {
            std::string p; ss >> p;
            d_out = fopen((vdir + "/" + p + "_out.bin").c_str(), "wb");
            d_dem = fopen((vdir + "/" + p + "_dem.bin").c_str(), "wb");
            d_gam = fopen((vdir + "/" + p + "_gam.bin").c_str(), "wb");
        } else if (op == "ENDDUMP") {
            if (d_out) fclose(d_out);
            if (d_dem) fclose(d_dem);
            if (d_gam) fclose(d_gam);
            d_out = d_dem = d_gam = nullptr;
        } else if (op == "BUDGET") {
            ss >> budget;
        } else if (op == "BREADY") {
            ss >> bready_pct;
        } else if (op == "AXDELAY") {
            ss >> ax_delay_mod;
            if (ax_delay_mod < 1) ax_delay_mod = 1;
        } else if (op == "READY") {
            ss >> force_ready;
        } else if (op == "ASSERTV") {
            if (!top->m_axis_tvalid) {
                fprintf(stderr, "ASSERTV at cmds.txt line %d, cycle %lu: m_axis_tvalid is low\n", lineno, (unsigned long)cyc);
                reg_mism++;
            }
        } else if (op == "WAITOUT") {
            uint64_t n = 0;
            ss >> n;
            ok = wait_until([n] { return n_out >= n; });
        } else if (op == "WAITDRAIN") {
            ok = wait_until([] { return !top->m_axis_tvalid; });
        } else if (op == "DISCARD") {
            if (ev_log) fprintf(ev_log, "DISCARD %zu %zu %zu %lu\n", exp_q.size(), dem_q.size(), gam_q.size(), (unsigned long)cyc);
            exp_q.clear(); dem_q.clear(); gam_q.clear();
        } else if (op == "MARK") {
            std::string tag; ss >> tag;
            if (ev_log) fprintf(ev_log, "MARK %s %lu\n", tag.c_str(), (unsigned long)cyc);
        } else if (op == "RL") {
            uint32_t a, d = 0;
            std::string name;
            ss >> std::hex >> a >> name;
            ok = axil_read(a, d);
            n_reads++;
            if (ev_log) fprintf(ev_log, "RD %x %s %u %lu\n", a, name.c_str(), d, (unsigned long)cyc);
        } else if (op == "IDLE") {
            uint64_t n = 0;
            ss >> n;
            for (uint64_t i = 0; i < n && !fatal; i++) tick();
        } else if (op == "WAITIN") {
            ok = wait_until([] { return in_q.empty() && !s_hold; });
        } else if (op == "SYNC") {
            uint64_t idle = 0;
            ss >> idle;
            ok = wait_until([] { return in_q.empty() && !s_hold && exp_q.empty() && dem_q.empty() && gam_q.empty(); });
            for (uint64_t i = 0; ok && i < idle; i++) tick();
        } else {
            fprintf(stderr, "bad command line %d: %s\n", lineno, line.c_str());
            fatal = true;
        }
        if (!ok) {
            fprintf(stderr, "TIMEOUT at cmds.txt line %d (%s), cycle %lu: in_q=%zu exp_q=%zu dem_q=%zu gam_q=%zu\n",
                    lineno, line.c_str(), (unsigned long)cyc, in_q.size(), exp_q.size(), dem_q.size(), gam_q.size());
            fatal = true;
        }
    }
    // let everything settle; anything unexpected afterwards counts as extra
    for (int i = 0; i < 64 && !fatal; i++) tick();
    bool pass = !fatal && mism == 0 && extra == 0 && extra_dem == 0 && extra_gam == 0 && axis_viol == 0 &&
                reg_mism == 0 && exp_q.empty() && dem_q.empty() && gam_q.empty() && in_q.empty();
    if (ev_log) fclose(ev_log);
    std::ostringstream r;
    r << "RESULT pass=" << (pass ? 1 : 0) << " cycles=" << cyc << " in_beats=" << n_in << " out_beats=" << n_out
      << " dem_beats=" << n_dem << " gam_beats=" << n_gam << " mismatches=" << mism << " extra=" << extra
      << " extra_dem=" << extra_dem << " extra_gam=" << extra_gam << " axis_violations=" << axis_viol
      << " reg_reads=" << n_reads << " reg_mismatches=" << reg_mism << " left_exp=" << exp_q.size()
      << " left_in=" << in_q.size() << " fatal=" << (fatal ? 1 : 0);
    r << " sof_cycles=";
    for (size_t i = 0; i < sof_cycles.size(); i++) r << (i ? "," : "") << sof_cycles[i];
    r << " eof_cycles=";
    for (size_t i = 0; i < eof_cycles.size(); i++) r << (i ? "," : "") << eof_cycles[i];
    printf("%s\n", r.str().c_str());
    std::ofstream(vdir + "/result.txt") << r.str() << "\n";
    top->final();
#if VM_COVERAGE
    ctx->coveragep()->write((vdir + "/coverage.dat").c_str());
#endif
    return pass ? 0 : 1;
}
