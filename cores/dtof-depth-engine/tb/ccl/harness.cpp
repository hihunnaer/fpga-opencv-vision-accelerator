// Verilator C++ harness for the CCL chain demo (stretch 5).
//
// Default build (top depth_ccl_chain): depth words in, box records out.
//   harness --in s.bin --cfg s.cfg --out s.sN.txt --seed N [--stats s.sN.json] [--drain N]
//     s.bin : little-endian u64 per input beat: bits 31:0 TDATA, bit 32 TUSER, bit 33 TLAST
//     s.cfg : one line per SOF ordinal k: "<cfg_h> <cfg_min_area> <conf_th> <depth_th>"; line k is
//             driven from the moment the k-th SOF beat is offered (line 0 also before it)
// -DENGINE build (top dtof_ccl_chain): photons in (engine .evt + .regs), boxes out.
//   harness --evt c.evt --regs c.regs --cfg c.cfg --out c.sN.txt --depth-out c.sN.dep --seed N
//     c.regs: writes of frame 0 after reset; writes of frame k >= 1 just before the SOF beat of frame k
//             is offered (after frame k-1's SOF was accepted), as in docs/spec.md §8
//     c.cfg : line k is driven while the k-th SOF depth word waits at / enters the CCL (cfg_h = that
//             frame's H, sampled by the CCL at SOF acceptance)
//     c.dep : u64 per depth word seen between engine and threshold (same layout as .exp)
//   stats: max_pkt_latency = max clk from a frame's last depth word to its trailer handshake
// Output: one line per record "<tdata hex16> <tuser> <tlast>".
// Seed 0: full speed (TVALID whenever possible, TREADY always 1). Seed > 0: random TVALID gaps on the
// input and TREADY stalls on the box output, probabilities switching in random bursts.
// Checks (violations, exit 1): box output TVALID/TDATA/TUSER/TLAST hold while stalled; all input beats
// accepted; nothing emitted after the drain window.
#include <verilated.h>
#if ENGINE
#include "Vdtof_ccl_chain.h"
typedef Vdtof_ccl_chain Top;
#else
#include "Vdepth_ccl_chain.h"
typedef Vdepth_ccl_chain Top;
#endif
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <deque>
#include <map>
#include <random>
#include <sstream>
#include <string>
#include <vector>

double sc_time_stamp() { return 0; }
static long g_viol = 0;
static void viol(const char* m) {
  if (g_viol < 20) fprintf(stderr, "VIOLATION: %s\n", m);
  g_viol++;
}

struct Rng {
  std::mt19937_64 g;
  explicit Rng(uint64_t s) : g(s * 0x9E3779B97F4A7C15ull + 777) {}
  double u() { return std::uniform_real_distribution<double>(0, 1)(g); }
  int ri(int a, int b) { return std::uniform_int_distribution<int>(a, b)(g); }
};
struct Burst {
  double cur = 0;
  long left = 0;
  std::vector<double> modes;
  bool on(Rng& r) {
    if (modes.empty()) return true;
    if (left-- <= 0) { cur = modes[r.ri(0, (int)modes.size() - 1)]; left = r.ri(5, 600); }
    return r.u() >= cur;
  }
};

static std::vector<uint64_t> read_u64(const std::string& p) {
  std::ifstream f(p, std::ios::binary);
  std::vector<uint64_t> v;
  uint64_t w;
  while (f.read(reinterpret_cast<char*>(&w), 8)) v.push_back(w);
  return v;
}

int main(int argc, char** argv) {
  std::string in, cfgp, outp, statsp, evtp, regsp, depp;
  int seed = 0;
  long drain = 40000;
  for (int i = 1; i + 1 < argc; i += 2) {
    std::string a = argv[i], v = argv[i + 1];
    if (a == "--in") in = v;
    else if (a == "--cfg") cfgp = v;
    else if (a == "--out") outp = v;
    else if (a == "--stats") statsp = v;
    else if (a == "--evt") evtp = v;
    else if (a == "--regs") regsp = v;
    else if (a == "--depth-out") depp = v;
    else if (a == "--seed") seed = atoi(v.c_str());
    else if (a == "--drain") drain = atol(v.c_str());
  }
  std::vector<std::vector<long>> cfg;
  {
    std::ifstream f(cfgp);
    std::string line;
    while (std::getline(f, line)) {
      std::istringstream s(line);
      long h, m, c, d;
      if (s >> h >> m >> c >> d) cfg.push_back({h, m, c, d});
    }
    if (cfg.empty()) { fprintf(stderr, "no cfg\n"); return 2; }
  }
  Rng rng(seed);
  Burst gap, stall;
  if (seed > 0) { gap.modes = {0.0, 0.3, 0.7, 0.95}; stall.modes = {0.0, 0.5, 0.9, 0.99}; }

  Verilated::commandArgs(argc, argv);
  Top* t = new Top;
  auto tick = [&]() { t->clk = 0; t->eval(); t->clk = 1; t->eval(); };
  auto set_cfg = [&](size_t k) {
    const std::vector<long>& c = cfg[std::min(k, cfg.size() - 1)];
    t->cfg_h = c[0]; t->cfg_min_area = c[1]; t->cfg_conf_th = c[2]; t->cfg_depth_th = c[3];
  };
  set_cfg(0);
  t->rst = 1;
#if ENGINE
  std::vector<uint16_t> evt;
  {
    std::ifstream f(evtp, std::ios::binary);
    uint16_t w;
    while (f.read(reinterpret_cast<char*>(&w), 2)) evt.push_back(w);
  }
  t->s_axis_evt_tvalid = 0; t->s_axil_awvalid = 0; t->s_axil_wvalid = 0; t->s_axil_bready = 1;
  t->s_axil_arvalid = 0; t->s_axil_rready = 1; t->s_axil_wstrb = 0xF;
  for (int i = 0; i < 4; i++) tick();
  t->rst = 0;
  std::map<unsigned, std::vector<std::pair<unsigned, unsigned>>> regw;
  {
    std::ifstream f(regsp);
    std::string line;
    while (std::getline(f, line)) {
      if (line.empty() || line[0] == '#') continue;
      unsigned fr, a, v;
      if (sscanf(line.c_str(), "%u %x %x", &fr, &a, &v) == 3) regw[fr].push_back({a, v});
    }
  }
  long n_wr_cyc = 0;
  auto axil_frame = [&](unsigned fr) {  // AW + W together, wait for B; other inputs held
    for (auto& av : regw[fr]) {
      t->s_axil_awaddr = av.first; t->s_axil_wdata = av.second; t->s_axil_awvalid = 1; t->s_axil_wvalid = 1;
      bool aw = false, w = false;
      for (int k = 0; k < 1000 && !(aw && w); k++) {
        t->eval();
        bool fa = t->s_axil_awvalid && t->s_axil_awready, fw = t->s_axil_wvalid && t->s_axil_wready;
        tick(); n_wr_cyc++;
        if (fa) { aw = true; t->s_axil_awvalid = 0; }
        if (fw) { w = true; t->s_axil_wvalid = 0; }
      }
      for (int k = 0; k < 1000; k++) { t->eval(); bool b = t->s_axil_bvalid; tick(); n_wr_cyc++; if (b) break; }
    }
  };
  axil_frame(0);   // nothing in flight yet; later frames' writes run inside the main loop
  std::deque<std::pair<unsigned, unsigned>> wq;
  bool wq_aw = false, wq_w = false, wq_b = false;
  size_t wq_frame = 1;
  bool ev_first = true;
  size_t dsof = 0;
  long last_dep = -1, max_lat = 0;
  const size_t n_in = evt.size();
  std::FILE* fdep = depp.empty() ? nullptr : std::fopen(depp.c_str(), "wb");
#else
  std::vector<uint64_t> beats = read_u64(in);
  t->s_axis_tvalid = 0;
  for (int i = 0; i < 4; i++) tick();
  t->rst = 0;
  const size_t n_in = beats.size();
#endif
  std::FILE* fo = std::fopen(outp.c_str(), "w");
  size_t idx = 0, nsof = 0, nrec = 0;
  long cyc = 0, quiet = 0, max_cyc = 2000000000L;
  bool have = false, hold = false;
  uint64_t hold_d = 0;
  int hold_u = 0, hold_l = 0;
  long late = 0;
#if !ENGINE
  long stall_run = 0, max_stall = 0, max_pix = 0;
  bool out_in_run = false;
#endif
  while (cyc < max_cyc) {
    // ---- drive input
    if (!have && idx < n_in && gap.on(rng)) {
#if ENGINE
      uint16_t w = evt[idx];
      bool sof = ev_first && ((w >> 13) & 1);
      if (sof && nsof > 0 && wq_frame == nsof) {   // frame nsof's register writes before its SOF beat
        for (auto& av : regw[(unsigned)nsof]) wq.push_back(av);
        wq_frame++;
      }
      if (!wq.empty()) goto no_offer;
      if (sof) nsof++;
      t->s_axis_evt_tdata = w & 0x83FF;
      t->s_axis_evt_tuser = (w >> 13) & 1;
      t->s_axis_evt_tlast = (w >> 14) & 1;
      t->s_axis_evt_tvalid = 1;
#else
      uint64_t w = beats[idx];
      if ((w >> 32) & 1) set_cfg(nsof++);
      t->s_axis_tdata = (uint32_t)w;
      t->s_axis_tuser = (w >> 32) & 1;
      t->s_axis_tlast = (w >> 33) & 1;
      t->s_axis_tvalid = 1;
#endif
      have = true;
    }
#if ENGINE
  no_offer:
    if (!wq.empty() && !wq_b) {
      t->s_axil_awaddr = wq.front().first; t->s_axil_wdata = wq.front().second;
      t->s_axil_awvalid = !wq_aw; t->s_axil_wvalid = !wq_w;
    }
#endif
#if ENGINE
    t->m_axis_box_tready = stall.on(rng) ? 1 : 0;
#else
    t->m_axis_tready = stall.on(rng) ? 1 : 0;
#endif
    t->eval();
#if ENGINE
    if (t->mon_depth_tvalid && t->mon_depth_tuser) { set_cfg(dsof); t->eval(); }
    bool w_fa = t->s_axil_awvalid && t->s_axil_awready, w_fw = t->s_axil_wvalid && t->s_axil_wready;
    bool w_b = wq_b && t->s_axil_bvalid;
    bool in_fire = t->s_axis_evt_tvalid && t->s_axis_evt_tready;
    bool ov = t->m_axis_box_tvalid, orr = t->m_axis_box_tready;
    uint64_t od = t->m_axis_box_tdata;
    int ou = t->m_axis_box_tuser, ol = t->m_axis_box_tlast;
    bool dep = t->mon_depth_fire;
    uint64_t dw = (uint64_t)t->mon_depth_tdata | ((uint64_t)t->mon_depth_tuser << 32) |
                  ((uint64_t)t->mon_depth_tlast << 33);
#else
    bool in_fire = t->s_axis_tvalid && t->s_axis_tready;
    bool ov = t->m_axis_tvalid, orr = t->m_axis_tready;
    uint64_t od = t->m_axis_tdata;
    int ou = t->m_axis_tuser, ol = t->m_axis_tlast;
    bool dep = false;
#endif
    if (hold && !(ov && od == hold_d && ou == hold_u && ol == hold_l)) viol("box output changed while stalled");
    hold = ov && !orr;
    hold_d = od; hold_u = ou; hold_l = ol;
    bool act = in_fire || (ov && orr) || dep;
    if (ov && orr) {
      std::fprintf(fo, "%016llx %d %d\n", (unsigned long long)od, ou, ol);
      nrec++;
      if (idx >= n_in && quiet > drain) late++;
    }
#if ENGINE
    if (dep && fdep) std::fwrite(&dw, 8, 1, fdep);
    if (dep) { last_dep = cyc; if (t->mon_depth_tuser) dsof++; }
    if (ov && orr && ol && last_dep >= 0) max_lat = std::max(max_lat, cyc - last_dep);
    if (in_fire) ev_first = (t->s_axis_evt_tlast != 0);
#else
    if (in_fire) {   // a non-SOF pixel accepted after a stall with no record sent: pure pixel-processing time
      if (!out_in_run && !t->s_axis_tuser) max_pix = std::max(max_pix, stall_run + 1);
      stall_run = 0; out_in_run = false;
    } else if (t->s_axis_tvalid) {
      max_stall = std::max(max_stall, ++stall_run);
      if (ov && orr) out_in_run = true;
    }
#endif
    tick();
    cyc++;
#if ENGINE
    if (w_fa) { wq_aw = true; t->s_axil_awvalid = 0; }
    if (w_fw) { wq_w = true; t->s_axil_wvalid = 0; }
    if (wq_aw && wq_w && !wq_b) wq_b = true;
    else if (w_b) { wq.pop_front(); wq_aw = wq_w = wq_b = false; }
    if (!wq.empty()) act = true, quiet = -1;
#endif
    if (in_fire) {
      have = false;
      idx++;
#if ENGINE
      t->s_axis_evt_tvalid = 0;
#else
      t->s_axis_tvalid = 0;
#endif
    }
    quiet = act ? 0 : quiet + 1;
    if (idx >= n_in && quiet > drain + 2000) break;
  }
  if (idx < n_in) viol("not all input beats accepted");
  if (late) viol("output after the drain window");
  std::fclose(fo);
#if ENGINE
  if (fdep) std::fclose(fdep);
#endif
  if (!statsp.empty()) {
    std::FILE* fs = std::fopen(statsp.c_str(), "w");
#if ENGINE
    std::fprintf(fs, "{\"cycles\": %ld, \"in_beats\": %zu, \"records\": %zu, \"violations\": %ld, "
                 "\"in_sofs\": %zu, \"depth_sofs\": %zu, \"max_pkt_latency\": %ld, \"axil_cycles\": %ld}\n",
                 cyc, idx, nrec, g_viol, nsof, dsof, max_lat, n_wr_cyc);
#else
    std::fprintf(fs, "{\"cycles\": %ld, \"in_beats\": %zu, \"records\": %zu, \"violations\": %ld, "
                 "\"max_input_stall\": %ld, \"max_pixel_period\": %ld}\n", cyc, idx, nrec, g_viol, max_stall, max_pix);
#endif
    std::fclose(fs);
  }
  t->final();
  delete t;
  return g_viol ? 1 : 0;
}
