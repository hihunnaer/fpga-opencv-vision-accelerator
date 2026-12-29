// Verilator C++ harness for dtof_flash_top (flash-array mode, stretch 4). Build with -DFLASH_P=<P> and
// -GFLASH_P=<P> (mk/flash.mk); tb/verilator/dtof_chk.sv is bound into every lane (dtof_top).
//
//   flash_harness --case PREFIX --out OUTPREFIX --seed N [--stats f.json] [--max-cycles N]
//     reads  PREFIX.regs (broadcast register writes, docs/spec.md §8) and PREFIX.L<k>.evt (lane k)
//     writes OUTPREFIX.L<k>.out (u64: TDATA | TUSER[k] << 32 | TLAST[k] << 33, lane k's field of every
//            P-wide depth beat) and OUTPREFIX.L<k>.hout (u32: TDATA | TLAST << 16)
//
// Seed 0: every lane offers a beat whenever it may, all TREADYs high, AW+W together.
// Seed > 0: per-lane random TVALID gaps (independent burst probabilities per lane, so the lanes drift apart
// and the output join really waits), random stalls of the P-wide depth TREADY and of every lane's hist
// TREADY, random AW/W order and delays, random BREADY / RREADY delays.
// Register writes of frame f are performed after every lane has accepted its SOF beat of frame f-1 and
// before any lane offers its SOF beat of frame f (the broadcast analogue of spec §8).
// Checks (violations, exit 1): a lane stalled on a non-first beat; m_axis_depth TVALID dropped / payload
// changed while stalled; output beats after the drain window; accepted beats != stimulus; per-lane
// read-back (lane select in ARADDR[8+]) of CNT_FRAMES / CNT_PHOTONS / CNT_PIXELS / ERR_FLAGS / W;
// AXI-Lite responses OKAY; timeout; every dtof_chk (bind) violation in any lane.
#ifndef FLASH_P
#define FLASH_P 4
#endif
#include <verilated.h>
#include "Vdtof_flash_top.h"
#include "Vdtof_flash_top__Dpi.h"
#include <cstdint>
#include <cstdio>
#include <cstdlib>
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

// ---- generic bit access for Verilator port types (CData/SData/IData/QData/VlWide)
template <class T> static void setb(T& s, int lo, int w, uint64_t v) {
  uint64_t m = (w >= 64 ? ~0ull : ((1ull << w) - 1)) << lo;
  s = (T)(((uint64_t)s & ~m) | ((v << lo) & m));
}
template <class T> static uint64_t getb(const T& s, int lo, int w) {
  return ((uint64_t)s >> lo) & (w >= 64 ? ~0ull : ((1ull << w) - 1));
}
template <std::size_t N> static void setb(VlWide<N>& s, int lo, int w, uint64_t v) {
  for (int i = 0; i < w; i++) {
    int b = lo + i;
    uint32_t m = 1u << (b % 32);
    if ((v >> i) & 1) s[b / 32] |= m; else s[b / 32] &= ~m;
  }
}
template <std::size_t N> static uint64_t getb(const VlWide<N>& s, int lo, int w) {
  uint64_t r = 0;
  for (int i = 0; i < w; i++) { int b = lo + i; r |= (uint64_t)((s[b / 32] >> (b % 32)) & 1) << i; }
  return r;
}

struct Rng {
  std::mt19937_64 g;
  explicit Rng(uint64_t s) : g(s * 0x9E3779B97F4A7C15ull + 777) {}
  double u() { return std::uniform_real_distribution<double>(0, 1)(g); }
  int ri(int a, int b) { return std::uniform_int_distribution<int>(a, b)(g); }
  bool p(double x) { return u() < x; }
};
struct Burst {
  std::vector<double> modes;
  double cur = 0;
  long left = 0;
  double step(Rng& r) {
    if (modes.empty()) return 0;
    if (left-- <= 0) { cur = modes[r.ri(0, (int)modes.size() - 1)]; left = r.ri(20, 3000); }
    return cur;
  }
};

static std::vector<uint16_t> read_u16(const std::string& p) {
  std::ifstream f(p, std::ios::binary);
  if (!f) { fprintf(stderr, "cannot open %s\n", p.c_str()); exit(2); }
  std::vector<char> b((std::istreambuf_iterator<char>(f)), {});
  std::vector<uint16_t> v(b.size() / 2);
  for (size_t i = 0; i < v.size(); i++) v[i] = (uint8_t)b[2 * i] | ((uint8_t)b[2 * i + 1] << 8);
  return v;
}

int main(int argc, char** argv) {
  std::string cas, outp, stats;
  int seed = 0;
  long max_cycles = 0;
  for (int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto nxt = [&]() { if (i + 1 >= argc) { fprintf(stderr, "missing arg\n"); exit(2); } return std::string(argv[++i]); };
    if (a == "--case") cas = nxt();
    else if (a == "--out") outp = nxt();
    else if (a == "--stats") stats = nxt();
    else if (a == "--seed") seed = atoi(nxt().c_str());
    else if (a == "--max-cycles") max_cycles = atol(nxt().c_str());
    else if (a.rfind("+", 0) == 0) {}
    else { fprintf(stderr, "unknown arg %s\n", a.c_str()); return 2; }
  }
  if (cas.empty() || outp.empty()) { fprintf(stderr, "need --case and --out\n"); return 2; }
  const int P = FLASH_P;
  int LW = 1;
  while ((1 << LW) < P) LW++;

  // ------------------------------------------------------------ stimulus
  std::vector<std::vector<uint16_t>> evt(P);
  std::vector<long> n_pix(P, 0), n_ph(P, 0), n_sof(P, 0);
  size_t total_beats = 0;
  for (int k = 0; k < P; k++) {
    evt[k] = read_u16(cas + ".L" + std::to_string(k) + ".evt");
    bool first = true;
    for (uint16_t w : evt[k]) {
      if (first && (w >> 13 & 1)) n_sof[k]++;
      if (w >> 15 & 1) n_ph[k]++;
      if (w >> 14 & 1) n_pix[k]++;
      first = (w >> 14) & 1;
    }
    total_beats += evt[k].size();
    if (n_pix[k] != n_pix[0]) { fprintf(stderr, "lanes must carry the same number of pixels\n"); return 2; }
  }
  std::map<int, std::vector<std::pair<uint32_t, uint32_t>>> wr;
  uint32_t last_w = 32;
  {
    std::ifstream f(cas + ".regs");
    std::string line;
    while (std::getline(f, line)) {
      auto h = line.find('#');
      if (h != std::string::npos) line = line.substr(0, h);
      std::istringstream ss(line);
      int fr; std::string a, v;
      if (ss >> fr >> a >> v) {
        uint32_t aa = std::stoul(a, nullptr, 16), vv = std::stoul(v, nullptr, 16);
        wr[fr].push_back({aa, vv});
        if ((aa & 0xFC) == 0x08) last_w = vv & 0xFFF;
      }
    }
  }
  const long NF = n_sof[0];
  for (int k = 0; k < P; k++)
    if (n_sof[k] != NF) { fprintf(stderr, "lanes must carry the same number of frames\n"); return 2; }

  Verilated::commandArgs(argc, argv);
  auto* top = new Vdtof_flash_top;
  Rng rng(seed);
  const bool rnd = seed != 0;
  std::vector<Burst> gap(P), hst(P);
  Burst dst;
  if (rnd) {
    for (int k = 0; k < P; k++) {
      gap[k].modes = (seed % 2) ? std::vector<double>{0, 0.1, 0.3, 0.6} : std::vector<double>{0, 0.5, 0.9};
      hst[k].modes = {0, 0.3, 0.8};
    }
    dst.modes = (seed % 2) ? std::vector<double>{0, 0.2, 0.5, 0.9} : std::vector<double>{0, 0.6, 0.97};
  }
  long maxlen = 0;
  for (int k = 0; k < P; k++) maxlen = std::max<long>(maxlen, (long)evt[k].size());
  if (max_cycles == 0) max_cycles = (maxlen + n_pix[0] * 1100L) * (rnd ? 40 : 4) + 200000;

  top->clk = 0; top->rst = 1;
  top->s_axil_awvalid = 0; top->s_axil_wvalid = 0; top->s_axil_bready = 0; top->s_axil_arvalid = 0;
  top->s_axil_rready = 0; top->s_axil_wstrb = 0xF; top->s_axil_awaddr = 0; top->s_axil_wdata = 0;
  top->s_axil_araddr = 0; top->s_axis_evt_tvalid = 0; top->s_axis_evt_tuser = 0; top->s_axis_evt_tlast = 0;
  top->m_axis_depth_tready = 0; top->m_axis_hist_tready = 0;
  uint64_t cycle = 0;
  auto tick = [&]() { top->clk = 1; top->eval(); cycle++; top->clk = 0; top->eval(); };
  top->eval();
  for (int i = 0; i < 5; i++) tick();
  top->rst = 0;
  top->eval();

  // ------------------------------------------------------------ driver state
  std::vector<size_t> pos(P, 0);
  std::vector<bool> lv(P, false), lfirst(P, true);
  std::vector<long> sof_acc(P, 0), acc_beats(P, 0);
  long regs_done = 0;          // frames 0..regs_done-1 have all their writes completed
  long wr_frame = 0;           // frame whose writes are being issued
  size_t wr_i = 0;
  bool aw_v = false, w_v = false, aw_done = false, w_done = false, b_wait = false;
  int aw_dly = 0, w_dly = 0;
  std::vector<std::vector<uint64_t>> dout(P);
  std::vector<std::vector<uint32_t>> hout(P);
  bool p_dv = false, p_dr = false;
  std::vector<uint64_t> p_dw(P);
  long stalls_nonfirst = 0;
  // read-back state
  enum { RUN, DRAIN, READ, DONE } ph = RUN;
  long drain_left = 0;
  std::vector<std::pair<int, uint32_t>> rd_list;   // (lane, addr)
  std::vector<uint32_t> rd_val;
  size_t rd_i = 0;
  bool ar_v = false, r_wait = false, ar_scr = false;

  auto fire_lane_ok = [&](int k) {
    if (pos[k] >= evt[k].size()) return false;
    uint16_t w = evt[k][pos[k]];
    if (lfirst[k] && (w >> 13 & 1)) return regs_done > sof_acc[k];   // SOF beat of frame sof_acc[k]
    return true;
  };

  while (ph != DONE) {
    if ((long)cycle > max_cycles) { viol("timeout"); break; }
    // ---------------- writes for frame wr_frame (start when every lane has accepted SOF of frame wr_frame-1)
    if (regs_done < NF) {
      bool may = true;
      for (int k = 0; k < P; k++) if (sof_acc[k] < wr_frame) may = false;
      if (may && !aw_v && !w_v && !b_wait && !aw_done && !w_done) {
        auto it = wr.find((int)wr_frame);
        if (it == wr.end() || wr_i >= it->second.size()) {
          regs_done = wr_frame + 1; wr_frame++; wr_i = 0;
        } else {
          top->s_axil_awaddr = it->second[wr_i].first;
          top->s_axil_wdata = it->second[wr_i].second;
          aw_v = w_v = true;
          aw_dly = rnd ? rng.ri(0, 3) : 0;
          w_dly = rnd ? rng.ri(0, 3) : 0;
        }
      }
    }
    top->s_axil_awvalid = aw_v && aw_dly == 0;
    top->s_axil_wvalid = w_v && w_dly == 0;
    top->s_axil_bready = b_wait && (!rnd || rng.p(0.6));
    // ---------------- lanes
    uint32_t tv = 0, tu = 0, tl = 0;
    for (int k = 0; k < P; k++) {
      if (!lv[k] && fire_lane_ok(k) && !(rnd && rng.p(gap[k].step(rng)))) lv[k] = true;
      if (lv[k]) {
        uint16_t w = evt[k][pos[k]];
        setb(top->s_axis_evt_tdata, 16 * k, 16, w & 0x83FF);
        tv |= 1u << k; tu |= (uint32_t)(w >> 13 & 1) << k; tl |= (uint32_t)(w >> 14 & 1) << k;
      }
    }
    top->s_axis_evt_tvalid = tv; top->s_axis_evt_tuser = tu; top->s_axis_evt_tlast = tl;
    bool drain = ph != RUN;
    top->m_axis_depth_tready = drain || !rnd || !rng.p(dst.step(rng));
    uint32_t hr = 0;
    for (int k = 0; k < P; k++) if (drain || !rnd || !rng.p(hst[k].step(rng))) hr |= 1u << k;
    top->m_axis_hist_tready = hr;
    // ---------------- reads
    if (ph == READ && !ar_v && !r_wait) {
      if (rd_i < rd_list.size()) {
        top->s_axil_araddr = ((uint32_t)rd_list[rd_i].first << 8) | rd_list[rd_i].second;
        ar_v = true;
      } else ph = DONE;
    }
    top->s_axil_arvalid = ar_v;
    top->s_axil_rready = r_wait && (!rnd || rng.p(0.6));
    top->eval();

    // ---------------- sample handshakes
    uint32_t trdy = (uint32_t)top->s_axis_evt_tready;
    for (int k = 0; k < P; k++) {
      bool v = lv[k], r = (trdy >> k) & 1;
      if (v && !r && !lfirst[k]) { stalls_nonfirst++; viol("lane " + std::to_string(k) + ": stall on a non-first beat"); }
      if (v && r) {
        uint16_t w = evt[k][pos[k]];
        if (lfirst[k] && (w >> 13 & 1)) sof_acc[k]++;
        lfirst[k] = (w >> 14) & 1;
        pos[k]++; acc_beats[k]++; lv[k] = false;
      }
    }
    bool dv = top->m_axis_depth_tvalid, dr = top->m_axis_depth_tready;
    std::vector<uint64_t> dw(P);
    for (int k = 0; k < P; k++)
      dw[k] = getb(top->m_axis_depth_tdata, 32 * k, 32) | ((uint64_t)((top->m_axis_depth_tuser >> k) & 1) << 32) |
              ((uint64_t)((top->m_axis_depth_tlast >> k) & 1) << 33);
    if (p_dv && !p_dr && (!dv || dw != p_dw)) viol("m_axis_depth: TVALID dropped or payload changed while stalled");
    p_dv = dv; p_dr = dr; p_dw = dw;
    if (dv && dr) {
      if (ph != RUN && (long)dout[0].size() >= n_pix[0]) viol("depth beat after the last expected one");
      for (int k = 0; k < P; k++) dout[k].push_back(dw[k]);
    }
    for (int k = 0; k < P; k++) {
      if ((((uint32_t)top->m_axis_hist_tvalid & (uint32_t)top->m_axis_hist_tready) >> k) & 1) {
        if (ph == READ) viol("hist beat during the read-back");
        hout[k].push_back((uint32_t)getb(top->m_axis_hist_tdata, 16 * k, 16) |
                          ((uint32_t)(((uint32_t)top->m_axis_hist_tlast >> k) & 1) << 16));
      }
    }
    if (top->s_axil_awvalid && top->s_axil_awready) { aw_v = false; aw_done = true; }
    if (top->s_axil_wvalid && top->s_axil_wready) { w_v = false; w_done = true; }
    if (top->s_axil_bvalid && top->s_axil_bready) {
      if (!b_wait) viol("B without a request");
      if (top->s_axil_bresp != 0) viol("BRESP != OKAY");
      b_wait = false; wr_i++;
    }
    if (top->s_axil_arvalid && top->s_axil_arready) {
      ar_v = false; r_wait = true;
      ar_scr = rnd;
    }
    if (top->s_axil_rvalid && top->s_axil_rready) {
      if (!r_wait) viol("R without a request");
      if (top->s_axil_rresp != 0) viol("RRESP != OKAY");
      rd_val.push_back(top->s_axil_rdata); r_wait = false; rd_i++;
    }
    tick();
    // ARADDR is don't-care after the AR handshake: scramble it (after the edge that sampled it)
    if (ar_scr) { top->s_axil_araddr = (uint32_t)rng.ri(0, 0xFFFF) & ((1u << (8 + LW)) - 1); ar_scr = false; }
    if (aw_dly > 0) aw_dly--;
    if (w_dly > 0) w_dly--;
    if (aw_done && w_done && !b_wait && aw_v == false && w_v == false) { b_wait = true; aw_done = w_done = false; }

    // ---------------- phase changes
    if (ph == RUN) {
      bool in_done = true;
      for (int k = 0; k < P; k++) in_done &= pos[k] >= evt[k].size();
      if (in_done && (long)dout[0].size() >= n_pix[0]) { ph = DRAIN; drain_left = 2 * 1024 + 64; }
    } else if (ph == DRAIN) {
      if (--drain_left <= 0) {
        ph = READ;
        for (int k = 0; k < P; k++)
          for (uint32_t a : {0x40u, 0x44u, 0x58u, 0x50u, 0x08u}) rd_list.push_back({k, a});
      }
    }
  }

  // ------------------------------------------------------------ checks + results
  for (int k = 0; k < P; k++) {
    if (acc_beats[k] != (long)evt[k].size()) viol("lane " + std::to_string(k) + ": accepted beats != stimulus");
    if ((long)dout[k].size() != n_pix[k]) viol("lane " + std::to_string(k) + ": depth words != pixels");
  }
  bool rb_ok = rd_val.size() == rd_list.size();
  if (rb_ok) {
    for (int k = 0; k < P; k++) {
      const uint32_t* r = &rd_val[5 * k];
      uint32_t ex[5] = {(uint32_t)n_sof[k], (uint32_t)n_ph[k], (uint32_t)n_pix[k], 0u, last_w};
      for (int j = 0; j < 5; j++)
        if (r[j] != ex[j]) {
          rb_ok = false;
          char b[160];
          snprintf(b, sizeof b, "lane %d read-back 0x%02x = %u, expected %u", k, rd_list[5 * k + j].second, r[j], ex[j]);
          viol(b);
        }
    }
  } else viol("read-back incomplete");
  for (int k = 0; k < P; k++) {
    FILE* f = fopen((outp + ".L" + std::to_string(k) + ".out").c_str(), "wb");
    fwrite(dout[k].data(), 8, dout[k].size(), f);
    fclose(f);
    FILE* g = fopen((outp + ".L" + std::to_string(k) + ".hout").c_str(), "wb");
    fwrite(hout[k].data(), 4, hout[k].size(), g);
    fclose(g);
  }
  if (!stats.empty()) {
    FILE* f = fopen(stats.c_str(), "w");
    fprintf(f, "{\"P\": %d, \"seed\": %d, \"cycles\": %llu, \"beats\": %zu, \"pixels_per_lane\": %ld, "
               "\"frames\": %ld, \"violations\": %ld, \"stalls_nonfirst\": %ld, \"readback_ok\": %s}\n",
            P, seed, (unsigned long long)cycle, total_beats, n_pix[0], NF, g_viol, stalls_nonfirst,
            rb_ok ? "true" : "false");
    fclose(f);
  }
  top->final();
  delete top;
  return g_viol ? 1 : 0;
}
