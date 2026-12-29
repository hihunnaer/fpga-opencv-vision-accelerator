// Verilator C++ harness for dtof_top (see docs/spec.md §8 for the file formats).
//
//   harness --evt c.evt [--regs c.regs] --out c.sN.out --hout c.sN.hout --seed N
//           [--stats c.sN.json] [--trace c.vcd (trace build)] [--cov c.dat (coverage build)]
//           [--max-cycles N] [--log2b-max N]
//
// Seed 0: full speed (TVALID always when allowed, TREADY always 1, AXI-Lite AW+W together).
// Seed >0: seeded random TVALID gaps, TREADY stalls on both output streams (probabilities change
// in random bursts), random AW/W order and delays, random BREADY/RREADY delays, random byte
// strobes: each logical register write may be split into two bus writes with complementary WSTRB
// (the lanes a write does not enable carry ~value, so a strobe that is ignored corrupts the
// register), plus "phantom" writes with WSTRB lane 0 off and WDATA = all ones to CNT_CLR (must not
// clear). Register addresses are word addresses: addr[1:0] is ignored, only addr[7:0] is decoded.
// Checks (each failure counts as a violation; exit code 1 if any):
//   - s_axis_evt TREADY never low while a pixel is in progress (any non-first beat): a stall on a
//     non-first beat (TVALID && !TREADY) is a violation (spec §5: back-pressure only on first beats)
//   - after the last expected output, both output TREADYs are held high for 2*(1<<LOG2B_P)+64
//     cycles; no output beat may appear after that drain window (nor during the read-back)
//   - accepted beats == generated beats, depth words == pixels, end-of-run register read-back
//     (CNT_FRAMES/PHOTONS/SAT/PIXELS, ERR_FLAGS computed independently from the stimulus)
//   - AXI4-Stream: stability/hold under back-pressure (also done by SVA in dtof_chk.sv);
//     output framing: one TUSER per input SOF pixel, TLAST exactly every W_eff beats inside a frame,
//     H_eff lines in each complete frame
//   - AXI4-Lite: OKAY responses, no response without a request, hold rules
//   - dtof_chk.sv (bind): per-pixel bin sum == photons, PC, scan length (via DPI chk_fail)
#ifndef COATES_P
#define COATES_P 1   // must match the -GCOATES_P of the Verilator build (mk/top.mk passes both)
#endif
#ifndef FOURIER_P
#define FOURIER_P 0  // must match the -GFOURIER_P of the Verilator build (mk/top.mk, mk/fourier.mk)
#endif
#ifndef BPC_P
#define BPC_P 1      // must match -GBPC_P (mk/top2.mk)
#endif
#ifndef TOP2_P
#define TOP2_P 0     // must match -GTOP2_P (mk/top2.mk): pixels of frames with CTRL.bit2 = 1 have two depth words
#endif
#include <verilated.h>
#include "Vdtof_top.h"
#include "Vdtof_top__Dpi.h"
#if VM_TRACE
#include <verilated_vcd_c.h>
#endif
#if VM_COVERAGE
#include <verilated_cov.h>
#endif
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <fstream>
#include <map>
#include <random>
#include <sstream>
#include <string>
#include <vector>

static long g_viol = 0;
static void viol(const std::string& m) {
  if (g_viol < 20) fprintf(stderr, "VIOLATION: %s\n", m.c_str());
  g_viol++;
}
void chk_fail(const char* msg) { viol(std::string("[dtof_chk] ") + msg); }

double sc_time_stamp() { return 0; }

struct Rng {
  std::mt19937_64 g;
  explicit Rng(uint64_t s) : g(s * 0x9E3779B97F4A7C15ull + 12345) {}
  double u() { return std::uniform_real_distribution<double>(0, 1)(g); }
  int ri(int a, int b) { return std::uniform_int_distribution<int>(a, b)(g); }
  bool p(double x) { return u() < x; }
};

// Probability that varies in bursts (mode switches every 20..2000 cycles).
struct Burst {
  std::vector<double> modes;
  double cur = 0;
  long left = 0;
  double step(Rng& r) {
    if (modes.empty()) return 0;
    if (left-- <= 0) {
      cur = modes[r.ri(0, (int)modes.size() - 1)];
      left = r.ri(20, 2000);
    }
    return cur;
  }
};

struct RegW { uint32_t addr, val; uint8_t strb = 0xF; };

int main(int argc, char** argv) {
  std::string evt_path, regs_path, out_path, hout_path, stats_path, trace_path, cov_path;
  int seed = 0;
  long max_cycles = 0;
  int log2b_max = 10;
  for (int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto nxt = [&]() { if (i + 1 >= argc) { fprintf(stderr, "missing arg\n"); exit(2); } return std::string(argv[++i]); };
    if (a == "--evt") evt_path = nxt();
    else if (a == "--regs") regs_path = nxt();
    else if (a == "--out") out_path = nxt();
    else if (a == "--hout") hout_path = nxt();
    else if (a == "--stats") stats_path = nxt();
    else if (a == "--trace") trace_path = nxt();
    else if (a == "--cov") cov_path = nxt();
    else if (a == "--seed") seed = atoi(nxt().c_str());
    else if (a == "--max-cycles") max_cycles = atol(nxt().c_str());
    else if (a == "--log2b-max") log2b_max = atoi(nxt().c_str());
    else if (a.rfind("+", 0) == 0) {}  // verilator plusargs
    else { fprintf(stderr, "unknown arg %s\n", a.c_str()); return 2; }
  }
  if (evt_path.empty() || out_path.empty()) { fprintf(stderr, "need --evt and --out\n"); return 2; }

  // ------------------------------------------------------------ stimulus
  std::vector<uint16_t> evt;
  {
    std::ifstream f(evt_path, std::ios::binary);
    if (!f) { fprintf(stderr, "cannot open %s\n", evt_path.c_str()); return 2; }
    std::vector<char> buf((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
    evt.resize(buf.size() / 2);
    memcpy(evt.data(), buf.data(), evt.size() * 2);
  }
  std::map<int, std::vector<RegW>> writes;
  if (!regs_path.empty()) {
    std::ifstream f(regs_path);
    std::string line;
    while (std::getline(f, line)) {
      auto h = line.find('#');
      if (h != std::string::npos) line = line.substr(0, h);
      std::istringstream ss(line);
      std::string fi, ad, va;
      if (!(ss >> fi >> ad >> va)) continue;
      writes[std::stoi(fi)].push_back({(uint32_t)std::stoul(ad, nullptr, 16), (uint32_t)std::stoul(va, nullptr, 16)});
    }
  }
  // bus-level write schedule (seed > 0: random byte-strobe splits and phantom CNT_CLR writes); the
  // register model below uses the logical writes, whose net effect is identical
  std::map<int, std::vector<RegW>> bus_writes;
  {
    Rng srng((uint64_t)seed * 7919 + 17);
    for (auto& kv : writes) {
      auto& v = bus_writes[kv.first];
      for (auto& rw : kv.second) {
        if (seed != 0 && srng.p(0.3)) {  // phantom CNT_CLR with lane 0 disabled: must be a no-op
          v.push_back({0x54u | (uint32_t)srng.ri(0, 3), 0xFFFFFFFFu, (uint8_t)(srng.ri(0, 7) << 1)});
        }
        if (seed != 0 && srng.p(0.5)) {
          uint8_t s1 = (uint8_t)srng.ri(0, 15), s2 = (uint8_t)(~s1 & 0xF);
          auto lanes = [](uint8_t s) { uint32_t m = 0; for (int b = 0; b < 4; b++) if (s >> b & 1) m |= 0xFFu << (8 * b); return m; };
          // disabled lanes carry garbage: ~value (all ones for CNT_CLR so bit0 = 1 there)
          uint32_t g = ((rw.addr & 0xFC) == 0x54) ? 0xFFFFFFFFu : ~rw.val;
          v.push_back({rw.addr, (rw.val & lanes(s1)) | (g & ~lanes(s1)), s1});
          v.push_back({rw.addr, (rw.val & lanes(s2)) | (g & ~lanes(s2)), s2});
        } else {
          v.push_back(rw);
        }
      }
    }
  }
  const size_t NB = evt.size();
  if (NB == 0 || !((evt[NB - 1] >> 14) & 1)) { fprintf(stderr, "evt must be non-empty and end with TLAST\n"); return 2; }

  // per-beat info, register model, expected counters / flags / framing
  std::vector<int> beat_sof_frame(NB, -1);   // frame index if beat is a SOF first beat
  std::vector<uint8_t> beat_first(NB, 0);
  struct PixInfo { bool sof; int W, H; bool t2; };
  std::vector<PixInfo> pix;
  uint32_t exp_frames = 0, exp_photons = 0, exp_err = 0;
  uint64_t exp_sat = 0;
  uint32_t stg[0x38 / 4 + 1];
  {
    auto rst_regs = [&](uint32_t* r) {
      for (int i = 0; i <= 0x38 / 4; i++) r[i] = 0;
      r[0x08 / 4] = 32; r[0x0C / 4] = 24; r[0x10 / 4] = (uint32_t)log2b_max;
      r[0x14 / 4] = 0x03239BFF; r[0x18 / 4] = 2000; r[0x1C / 4] = 9600; r[0x20 / 4] = 19; r[0x24 / 4] = 8;
      r[0x34 / 4] = 1000;   // SHOTS (CTRL = 0)
    };
    rst_regs(stg);
    uint32_t act[0x38 / 4 + 1];
    rst_regs(act);
    auto weff = [](uint32_t v) { v &= 0xFFF; return v ? (int)v : 1; };
    auto leff = [&](uint32_t v) { int l = v & 0xF; return std::min(std::max(l, 4), log2b_max); };
    bool first = true;
    int frame = 0;
    uint64_t pif = 0;
    std::vector<uint32_t> hist(1u << log2b_max, 0);
    std::vector<uint32_t> touched;
    bool cur_sof = false;
    for (size_t i = 0; i < NB; i++) {
      uint16_t w = evt[i];
      bool hp = w >> 15, last = (w >> 14) & 1, sof = (w >> 13) & 1;
      beat_first[i] = first;
      if (first && sof) {
        beat_sof_frame[i] = frame;
        uint64_t wh = (uint64_t)weff(act[2]) * weff(act[3]);
        if (pif > 0 && pif < wh) exp_err |= 1;
        for (auto& rw : writes[frame]) {
          uint32_t a = rw.addr & 0xFC;   // word address (addr[1:0] ignored, 8-bit address bus)
          if (a < 0x38 && a >= 0x08) stg[a / 4] = rw.val;
        }
        memcpy(act, stg, sizeof(act));
        frame++;
        exp_frames++;
        pif = 0;
      }
      if (!first && sof) exp_err |= 4;
      if (first) cur_sof = first && sof;
      if (hp) {
        exp_photons++;
        int L = leff(act[4]);
        uint32_t b = (w & 0x3FF) >> (10 - L);
        if (hist[b]++ == 0) touched.push_back(b);
      }
      if (last) {
        for (auto b : touched) { if (hist[b] > 65535) exp_sat += hist[b] - 65535; hist[b] = 0; }
        touched.clear();
        uint64_t wh = (uint64_t)weff(act[2]) * weff(act[3]);
        if (pif >= wh) exp_err |= 2;
        pif++;
        pix.push_back({cur_sof, weff(act[2]), weff(act[3]), TOP2_P != 0 && ((act[0x30 / 4] >> 2) & 1)});
      }
      first = last;
    }
  }
  const size_t NP = pix.size();
  size_t NW = 0;                        // expected depth words (2 per top-2 pixel)
  for (auto& p : pix) NW += p.t2 ? 2 : 1;
  uint64_t n_second = 0;
  // frame of each output pixel: number of SOF pixels in a frame segment -> complete-frame check
  std::vector<size_t> seg_len(NP, 0);   // for SOF pixels: number of pixels in its segment
  {
    size_t start = 0;
    for (size_t p = 0; p <= NP; p++) {
      if (p == NP || (p > 0 && pix[p].sof)) {
        seg_len[start] = p - start;
        start = p;
      }
    }
  }

  // ------------------------------------------------------------ model
  Verilated::commandArgs(argc, argv);
  auto* top = new Vdtof_top;
#if VM_TRACE
  VerilatedVcdC* tfp = nullptr;
  if (!trace_path.empty()) {
    Verilated::traceEverOn(true);
    tfp = new VerilatedVcdC;
    top->trace(tfp, 99);
    tfp->open(trace_path.c_str());
  }
#else
  if (!trace_path.empty()) fprintf(stderr, "warning: built without --trace, ignoring --trace\n");
#endif

  Rng rng(seed);
  const bool rnd = seed != 0;
  Burst gap, dstall, hstall;
  if (rnd) {
    if (seed % 2 == 1) { gap.modes = {0, 0.1, 0.3}; dstall.modes = {0, 0.2, 0.5, 0.9}; hstall.modes = {0, 0.3, 0.7}; }
    else { gap.modes = {0, 0.5, 0.9}; dstall.modes = {0, 0.6, 0.97, 1.0}; hstall.modes = {0, 0.8, 0.99}; }
  }

  uint64_t cycle = 0;
  if (max_cycles == 0) max_cycles = (long)NB * 40 + (long)NP * ((1 << log2b_max) + 64) * 40 + 200000;

  // defaults
  top->rst = 1; top->clk = 0;
  top->s_axil_awvalid = 0; top->s_axil_wvalid = 0; top->s_axil_bready = 0;
  top->s_axil_arvalid = 0; top->s_axil_rready = 0; top->s_axil_wstrb = 0xF;
  top->s_axil_awaddr = 0; top->s_axil_wdata = 0; top->s_axil_araddr = 0;
  top->s_axis_evt_tvalid = 0; top->s_axis_evt_tdata = 0; top->s_axis_evt_tuser = 0; top->s_axis_evt_tlast = 0;
  top->m_axis_depth_tready = 0; top->m_axis_hist_tready = 0;

  auto tick = [&]() {
    top->clk = 1; top->eval();
#if VM_TRACE
    if (tfp) tfp->dump(2 * cycle + 1);
#endif
    cycle++;
    top->clk = 0; top->eval();
#if VM_TRACE
    if (tfp) tfp->dump(2 * cycle);
#endif
  };
  top->eval();
  for (int i = 0; i < 5; i++) tick();
  top->rst = 0;
  top->eval();

  // ------------------------------------------------------------ driver state
  size_t bp = 0;                // next beat to offer
  size_t accepted = 0;
  int writes_allowed = 0;       // frames whose writes may be performed (0..allowed-1 ... see below)
  int writes_done_frame = -1;   // all writes of frames <= this are complete
  int next_wr_frame = 0;        // frame whose writes are being issued
  size_t wr_idx = 0;
  long wr_delay = rnd ? rng.ri(0, 30) : 0;
  // current AXI-Lite write transaction
  bool wr_active = false, aw_sent = false, w_sent = false;
  long aw_at = 0, w_at = 0, b_at = 0;
  RegW cur_w{0, 0};
  int outstanding_b = 0;
  // read engine (end of run)
  std::deque<uint32_t> rd_addrs;
  std::vector<std::pair<uint32_t, uint32_t>> rd_results;
  bool rd_active = false; long r_at = 0; int outstanding_r = 0;
  uint32_t rd_cur = 0;

  std::vector<uint64_t> outw;
  std::vector<uint32_t> houtw;
  outw.reserve(NW);
  bool want_second = false;     // next depth word is the second word of pixel opix-1
  // monitors
  struct Snap { bool v, r; uint64_t d; } pd{false, false, 0}, ph{false, false, 0}, pb{false, false, 0}, pr{false, false, 0};
  // framing
  size_t opix = 0, seg_pos = 0, seg_start = 0, seg_lines = 0;
  uint64_t sof_out = 0, exp_sof_out = 0;
  for (auto& p : pix) exp_sof_out += p.sof;
  // stats
  uint64_t stall_cycles = 0, stall_nonfirst = 0, valid_cycles = 0, ready_low_mid = 0;
  const long DRAIN = 2L * (1L << log2b_max) + 64;   // drain window with both output TREADYs high
  bool post_drain = false;
  std::vector<uint64_t> tlast_cyc;
  tlast_cyc.reserve(NP);
  uint64_t done_cycle = 0, drain = 0;
  bool reading = false, finished = false;

  while (!finished) {
    if ((long)cycle > max_cycles) { viol("timeout: max cycles exceeded"); break; }

    // ---------------- decide inputs for this cycle (registered state already updated)
    // event stream
    if (!top->s_axis_evt_tvalid && bp < NB) {
      bool allow = true;
      int f = beat_sof_frame[bp];
      if (f >= 0 && writes_done_frame < f) allow = false;   // regs for frame f not written yet
      if (allow && rnd && rng.p(gap.step(rng))) allow = false;
      if (allow) {
        uint16_t w = evt[bp];
        top->s_axis_evt_tvalid = 1;
        top->s_axis_evt_tdata = w & 0x83FF;
        top->s_axis_evt_tuser = (w >> 13) & 1;
        top->s_axis_evt_tlast = (w >> 14) & 1;
      }
    } else if (rnd) {
      gap.step(rng);
    }
    // output ready
    top->m_axis_depth_tready = (rnd && done_cycle == 0) ? !rng.p(dstall.step(rng)) : 1;
    top->m_axis_hist_tready = (rnd && done_cycle == 0) ? !rng.p(hstall.step(rng)) : 1;
    // register writes: frame f's writes start after SOF of frame f-1 was accepted
    if (!wr_active) {
      if (next_wr_frame < writes_allowed + 1) {
        auto it = bus_writes.find(next_wr_frame);
        size_t n = (it == bus_writes.end()) ? 0 : it->second.size();
        if (wr_idx >= n) {
          writes_done_frame = next_wr_frame;
          next_wr_frame++;
          wr_idx = 0;
          wr_delay = rnd ? rng.ri(0, 40) : 0;
        } else if (wr_delay > 0) {
          wr_delay--;
        } else {
          cur_w = it->second[wr_idx];
          wr_active = true; aw_sent = false; w_sent = false;
          int mode = rnd ? rng.ri(0, 2) : 2;
          int d = rnd ? rng.ri(0, 4) : 0;
          aw_at = cycle + (mode == 1 ? d : 0);
          w_at = cycle + (mode == 0 ? d : 0);
          b_at = -1;
        }
      }
    }
    if (wr_active) {
      if (!aw_sent && (long)cycle >= aw_at) { top->s_axil_awvalid = 1; top->s_axil_awaddr = cur_w.addr & 0xFF; }
      if (!w_sent && (long)cycle >= w_at) { top->s_axil_wvalid = 1; top->s_axil_wdata = cur_w.val; top->s_axil_wstrb = cur_w.strb; }
    }
    top->s_axil_bready = rnd ? rng.p(0.6) : 1;
    // register reads (end of run)
    if (reading && !rd_active && !rd_addrs.empty()) {
      rd_cur = rd_addrs.front(); rd_addrs.pop_front();
      rd_active = true; r_at = cycle + (rnd ? rng.ri(0, 3) : 0);
    }
    if (rd_active && outstanding_r == 0 && (long)cycle >= r_at) { top->s_axil_arvalid = 1; top->s_axil_araddr = rd_cur; }
    top->s_axil_rready = rnd ? rng.p(0.5) : 1;

    top->eval();

    // ---------------- sample handshakes (before the edge)
    bool s_fire = top->s_axis_evt_tvalid && top->s_axis_evt_tready;
    bool d_fire = top->m_axis_depth_tvalid && top->m_axis_depth_tready;
    bool h_fire = top->m_axis_hist_tvalid && top->m_axis_hist_tready;
    bool aw_fire = top->s_axil_awvalid && top->s_axil_awready;
    bool w_fire = top->s_axil_wvalid && top->s_axil_wready;
    bool b_fire = top->s_axil_bvalid && top->s_axil_bready;
    bool ar_fire = top->s_axil_arvalid && top->s_axil_arready;
    bool r_fire = top->s_axil_rvalid && top->s_axil_rready;
    uint32_t rdata_pre = top->s_axil_rdata;

    // stream monitors
    uint64_t dd = (uint64_t)top->m_axis_depth_tdata | ((uint64_t)top->m_axis_depth_tuser << 32) | ((uint64_t)top->m_axis_depth_tlast << 33);
    uint64_t hd = (uint64_t)top->m_axis_hist_tdata | ((uint64_t)top->m_axis_hist_tlast << 16);
    if (pd.v && !pd.r && (!top->m_axis_depth_tvalid || dd != pd.d)) viol("m_axis_depth: unstable while stalled @" + std::to_string(cycle));
    if (ph.v && !ph.r && (!top->m_axis_hist_tvalid || hd != ph.d)) viol("m_axis_hist: unstable while stalled @" + std::to_string(cycle));
    if (pb.v && !pb.r && !top->s_axil_bvalid) viol("axil: BVALID dropped");
    if (pr.v && !pr.r && (!top->s_axil_rvalid || top->s_axil_rdata != pr.d)) viol("axil: R unstable");
    pd = {(bool)top->m_axis_depth_tvalid, (bool)top->m_axis_depth_tready, dd};
    ph = {(bool)top->m_axis_hist_tvalid, (bool)top->m_axis_hist_tready, hd};
    pb = {(bool)top->s_axil_bvalid, (bool)top->s_axil_bready, 0};
    pr = {(bool)top->s_axil_rvalid, (bool)top->s_axil_rready, top->s_axil_rdata};
    if (top->s_axil_bvalid && top->s_axil_bresp != 0) viol("axil: BRESP != OKAY");
    if (top->s_axil_rvalid && top->s_axil_rresp != 0) viol("axil: RRESP != OKAY");
    if (top->s_axil_bvalid && outstanding_b == 0) viol("axil: BVALID without write");
    if (top->s_axil_rvalid && outstanding_r == 0) viol("axil: RVALID without read");

    if (top->s_axis_evt_tvalid) {
      valid_cycles++;
      if (!top->s_axis_evt_tready) {
        stall_cycles++;
        if (!beat_first[bp]) {
          if (stall_nonfirst == 0) viol("s_axis_evt: TREADY=0 on a non-first beat of a pixel (beat " + std::to_string(bp) + ") @" + std::to_string(cycle));
          stall_nonfirst++;
        }
      }
    }
    // stronger form: TREADY must stay high while a pixel is in progress, whether or not TVALID is set
    if (bp < NB && !beat_first[bp] && !top->s_axis_evt_tready) ready_low_mid++;
    if (post_drain && (top->m_axis_depth_tvalid || top->m_axis_hist_tvalid))
      viol("output beat after the drain window @" + std::to_string(cycle));

    tick();

    // ---------------- update driver state after the edge
    if (s_fire) {
      uint16_t w = evt[bp];
      if (beat_sof_frame[bp] >= 0) writes_allowed = beat_sof_frame[bp] + 1;
      if ((w >> 14) & 1) tlast_cyc.push_back(cycle);
      bp++; accepted++;
      top->s_axis_evt_tvalid = 0;
    }
    if (d_fire) {
      outw.push_back(dd);
      bool user = (dd >> 32) & 1, last = (dd >> 33) & 1, mark = (dd >> 30) & 1;
      if (want_second) {
        // second (top-2) word of pixel opix-1: TUSER 0, marker bit 30, TLAST = that pixel's EOL
        size_t q = opix - 1;
        int W = pix[q].W;
        bool exp_last = ((seg_pos - 1) % W) == (size_t)(W - 1);
        if (user) viol("framing: TUSER on a second word at pixel " + std::to_string(q));
        if (!mark) viol("framing: second word without the marker bit at pixel " + std::to_string(q));
        if (last != exp_last) viol("framing: TLAST of a second word at pixel " + std::to_string(q));
        if (last) seg_lines++;
        n_second++;
        want_second = false;
        bool seg_end = (q + 1 == NP) || pix[q + 1].sof;
        if (seg_end && pix[seg_start].sof) {
          size_t len = seg_len[seg_start];
          if (len == (size_t)pix[seg_start].W * pix[seg_start].H && seg_lines != (size_t)pix[seg_start].H)
            viol("framing: complete frame without H lines at pixel " + std::to_string(seg_start));
        }
      } else if (opix >= NP) {
        viol("depth: more words than pixels");
        opix++;
      } else {
        if (mark) viol("framing: primary word with bit 30 set at pixel " + std::to_string(opix));
        if (user != pix[opix].sof) viol("framing: TUSER mismatch at pixel " + std::to_string(opix));
        if (user) {
          sof_out++;
          seg_start = opix; seg_pos = 0; seg_lines = 0;
        }
        int W = pix[opix].W;
        bool exp_last = (seg_pos % W) == (size_t)(W - 1);
        if (pix[opix].t2) {
          if (last) viol("framing: TLAST on the primary word of a top-2 pixel " + std::to_string(opix));
          want_second = true;
        } else {
          if (last != exp_last) viol("framing: TLAST not every W_eff beats at pixel " + std::to_string(opix));
          if (last) seg_lines++;
        }
        seg_pos++;
        // end of a SOF segment: check H lines for complete frames
        bool seg_end = (opix + 1 == NP) || pix[opix + 1].sof;
        if (!pix[opix].t2 && seg_end && pix[seg_start].sof) {
          size_t len = seg_len[seg_start];
          if (len == (size_t)pix[seg_start].W * pix[seg_start].H && seg_lines != (size_t)pix[seg_start].H)
            viol("framing: complete frame without H lines at pixel " + std::to_string(seg_start));
        }
        opix++;
      }
    }
    if (h_fire) houtw.push_back((uint32_t)hd);
    if (aw_fire) { aw_sent = true; top->s_axil_awvalid = 0; }
    if (w_fire) { w_sent = true; top->s_axil_wvalid = 0; }
    if ((aw_fire || w_fire) && aw_sent && w_sent) outstanding_b++;
    if (b_fire) {
      if (outstanding_b <= 0) viol("axil: unexpected B");
      outstanding_b--;
      wr_active = false;
      wr_idx++;
    }
    if (ar_fire) { outstanding_r++; top->s_axil_arvalid = 0; }
    if (r_fire) {
      if (outstanding_r <= 0) viol("axil: unexpected R");
      outstanding_r--;
      rd_results.push_back({rd_cur, rdata_pre});
      rd_active = false;
    }

    // ---------------- end of run
    if (!reading && bp == NB && outw.size() >= NW && writes_done_frame >= (int)exp_frames) {
      if (done_cycle == 0) done_cycle = cycle;
      // drain: both output TREADYs held high (see input decision above); after DRAIN cycles nothing
      // may be pending or appear any more (checked every cycle from here on via post_drain)
      if (++drain > DRAIN) {
        if (top->m_axis_depth_tvalid || top->m_axis_hist_tvalid) viol("output still valid at the end of the drain window");
        reading = true;
        post_drain = true;
        for (uint32_t a = 0; a <= 0x5C; a += 4) rd_addrs.push_back(a);
      }
    }
    if (reading && rd_addrs.empty() && !rd_active && !wr_active) finished = true;
  }

  // ------------------------------------------------------------ results
  std::map<uint32_t, uint32_t> rv;
  for (auto& p : rd_results) rv[p.first] = p.second;
  auto chk = [&](uint32_t a, uint64_t e, const char* n) {
    if (!rv.count(a)) { viol(std::string("readback missing ") + n); return; }
    if (rv[a] != (uint32_t)e) {
      char b[160]; snprintf(b, sizeof b, "readback %s = 0x%08x, expected 0x%08x", n, rv[a], (uint32_t)e); viol(b);
    }
  };
  bool has_clr = false;   // a logical CNT_CLR write (phantom strobe-0 writes are not counted)
  for (auto& kv : writes) for (auto& rw : kv.second) if ((rw.addr & 0xFC) == 0x54) has_clr = true;
  if (finished) {
    chk(0x00, 0x64544F46, "ID");
    chk(0x04, 0x00010000, "VERSION");
    // bit16 / bit17: Coates / Fourier unit present (= the COATES_P / FOURIER_P the model was built
    // with, -CFLAGS -DCOATES_P=... -DFOURIER_P=...)
    chk(0x2C, ((uint32_t)(TOP2_P != 0) << 19) | ((uint32_t)(BPC_P == 4) << 18) | ((uint32_t)(FOURIER_P != 0) << 17) |
              ((uint32_t)(COATES_P != 0) << 16) | (10u << 8) | (uint32_t)log2b_max, "PARAMS");
    // staging registers read back the last written value (used bits only); unmapped/WO read 0
    // (stg[] holds the staging copy as of the last SOF; later writes are applied below)
    for (auto& kv : writes)
      if (kv.first == (int)exp_frames)
        for (auto& rw : kv.second) {
          uint32_t a = rw.addr & 0xFC;
          if (a < 0x38 && a >= 0x08) stg[a / 4] = rw.val;
        }
    // CTRL: bit0 exists with COATES_P, bit1 with FOURIER_P; SHOTS only with COATES_P
    const uint32_t ctrl_used = (COATES_P ? 0x1u : 0u) | (FOURIER_P ? 0x2u : 0u) | (TOP2_P ? 0x4u : 0u);
    const uint32_t used[14] = {0, 0, 0xFFF, 0xFFF, 0xF, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFF, 0xFFFF, 0x1F, 0xFFFFFF, 0, ctrl_used,
                               COATES_P ? 0xFFFFu : 0u};
    const char* nm[14] = {"", "", "W", "H", "LOG2B", "TAPS", "T_DET", "MM_PER_BIN", "OFFSET_MM", "CONF_SHIFT", "DBG_PIXEL", "", "CTRL", "SHOTS"};
    // CTRL / SHOTS exist only with COATES_P != 0 (unmapped -> read 0 otherwise)
    for (int i = 2; i <= 13; i++) if (i != 11) chk(4 * i, stg[i] & used[i], nm[i]);
    for (uint32_t a : {0x38u, 0x3Cu, 0x54u, 0x5Cu}) chk(a, 0, "unmapped/WO");
    if (!has_clr) {
    chk(0x40, exp_frames, "CNT_FRAMES");
    chk(0x44, exp_photons, "CNT_PHOTONS");
    chk(0x48, exp_sat, "CNT_SAT");
    chk(0x50, exp_err, "ERR_FLAGS");
    chk(0x58, NP, "CNT_PIXELS");
    if (rv.count(0x4C) && rv[0x4C] != stall_cycles) {
      char b[160]; snprintf(b, sizeof b, "readback CNT_STALL = %u, harness counted %llu", rv[0x4C], (unsigned long long)stall_cycles); viol(b);
    }
    }
  }
  if (ready_low_mid) viol("s_axis_evt: TREADY=0 on " + std::to_string(ready_low_mid) + " cycles inside a pixel");
  if (stall_nonfirst) viol("s_axis_evt: " + std::to_string(stall_nonfirst) + " TVALID&&!TREADY cycles on non-first beats");
  if (accepted != NB) viol("accepted beats " + std::to_string(accepted) + " != generated " + std::to_string(NB));
  if (outw.size() != NW) viol("depth words " + std::to_string(outw.size()) + " != expected " + std::to_string(NW));
  if (sof_out != exp_sof_out) viol("framing: output SOF count != input SOF pixels");

  {
    FILE* f = fopen(out_path.c_str(), "wb");
    if (f) { fwrite(outw.data(), 8, outw.size(), f); fclose(f); }
    if (!hout_path.empty()) {
      FILE* g = fopen(hout_path.c_str(), "wb");
      if (g) { fwrite(houtw.data(), 4, houtw.size(), g); fclose(g); }
    }
  }
  // pixel period: median and mean of TLAST-to-TLAST acceptance intervals
  double per_med = 0, per_mean = 0;
  if (tlast_cyc.size() > 1) {
    std::vector<uint64_t> d;
    for (size_t i = 1; i < tlast_cyc.size(); i++) d.push_back(tlast_cyc[i] - tlast_cyc[i - 1]);
    per_mean = (double)(tlast_cyc.back() - tlast_cyc.front()) / (tlast_cyc.size() - 1);
    if (getenv("HARNESS_PERIODS")) { for (auto x : d) printf("%llu ", (unsigned long long)x); printf("\n"); }
    std::nth_element(d.begin(), d.begin() + d.size() / 2, d.end());
    per_med = (double)d[d.size() / 2];
  }
  double thr = (valid_cycles - (stall_cycles - stall_nonfirst)) ? (double)accepted / (double)(valid_cycles - (stall_cycles - stall_nonfirst)) : 0;
  if (!stats_path.empty()) {
    FILE* f = fopen(stats_path.c_str(), "w");
    if (f) {
      fprintf(f, "{\"seed\": %d, \"cycles\": %llu, \"beats\": %zu, \"accepted\": %zu, \"pixels\": %zu, "
                 "\"hist_beats\": %zu, \"stall_cycles\": %llu, \"stall_nonfirst\": %llu, \"valid_cycles\": %llu, "
                 "\"period_median\": %.2f, \"period_mean\": %.3f, \"throughput_unblocked\": %.6f, "
                 "\"ready_low_midpixel\": %llu, \"cnt_stall\": %u, \"violations\": %ld, \"coates_p\": %d, \"fourier_p\": %d, "
                 "\"rb_ctrl\": %lld, \"rb_shots\": %lld, \"rb_params\": %lld, \"bpc_p\": %d, \"top2_p\": %d, "
                 "\"second_words\": %llu, \"depth_words\": %zu}\n",
              seed, (unsigned long long)cycle, NB, accepted, NP, houtw.size(), (unsigned long long)stall_cycles,
              (unsigned long long)stall_nonfirst, (unsigned long long)valid_cycles, per_med, per_mean, thr,
              (unsigned long long)ready_low_mid, rv.count(0x4C) ? rv[0x4C] : 0, g_viol, (int)COATES_P, (int)FOURIER_P,
              rv.count(0x30) ? (long long)rv[0x30] : -1LL, rv.count(0x34) ? (long long)rv[0x34] : -1LL,
              rv.count(0x2C) ? (long long)rv[0x2C] : -1LL, (int)BPC_P, (int)TOP2_P,
              (unsigned long long)n_second, outw.size());
      fclose(f);
    }
  }
  printf("harness: %s seed=%d cycles=%llu beats=%zu/%zu pixels=%zu hist=%zu stalls=%llu (nonfirst %llu) "
         "period med=%.1f mean=%.2f violations=%ld\n",
         evt_path.c_str(), seed, (unsigned long long)cycle, accepted, NB, outw.size(), houtw.size(),
         (unsigned long long)stall_cycles, (unsigned long long)stall_nonfirst, per_med, per_mean, g_viol);
  top->final();
#if VM_COVERAGE
  if (!cov_path.empty()) Verilated::threadContextp()->coveragep()->write(cov_path.c_str());
#endif
#if VM_TRACE
  if (tfp) { tfp->close(); delete tfp; }
#endif
  delete top;
  return g_viol ? 1 : 0;
}
