// Verilator harness for rtl/fbe_bfm.sv (train + query AXI4-Stream in, results AXI4-Stream out).
//
// usage: Vbfm <cases.bin> <outdir> [--seed N] [--t-stall P] [--q-stall P] [--out-stall P]
//             [--manual-swap] [--max-idle N] [+verilator+...]
//
// cases.bin (all little-endian u64): n_cases, then per case
//   has_train, mode, ratio_en, num, den, reset_after (int64, -1 = none), n_tbeats, n_qbeats,
//   tdata[n_tbeats], tlast[n_tbeats], qdata[n_qbeats], qlast[n_qbeats]
// Sequencing (what an integration top must guarantee, docs in rtl/fbe_bfm.sv):
//   * query set k starts (first beat presented) only after train set k's tlast was accepted (if the
//     case has a train set; otherwise it reuses the current read bank) and, with --manual-swap, after
//     the swap_req pulse that follows that tlast;
//   * the tlast of train set k is presented only after query set k-1 has started (so that the swap
//     it requests cannot overtake query set k-1).
//   CSR cfg_* = values of the case whose query set is being presented while its first beat waits,
//   random junk afterwards (the DUT latches them at the first beat). Auto swap unless --manual-swap
//   (then swap_req is pulsed one clock after every train tlast handshake, and the next train set
//   starts only after that pulse).
//   reset_after >= 0: rst_n is pulled low for 4 clocks reset_after clocks after the case's query set
//   started; both sources then restart at the next case (which must have a train set). The output
//   index at which the reset happened is written to stats.txt (reset_pos).
// Stalls: each source idles before a beat with its probability; m_axis_tready low with out-stall.
// Checks (exit 3): m_axis stable while stalled, no deadlock (--max-idle clocks without progress),
//   no output after the last expected footer.
// Outputs in outdir: out.u64, out_tlast.u8, out_cyc.u64, stats.txt
#include "Vfbe_bfm.h"
#include "verilated.h"
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <random>
#include <string>
#include <vector>

static void die(const char* m) { fprintf(stderr, "HARNESS FATAL: %s\n", m); exit(3); }

struct Case {
  uint64_t has_train, mode, ratio_en, num, den;
  int64_t reset_after;
  std::vector<uint64_t> td, tl, qd, ql;
};

int main(int argc, char** argv) {
  if (argc < 3) { fprintf(stderr, "usage: %s cases.bin outdir [opts]\n", argv[0]); return 2; }
  Verilated::commandArgs(argc, argv);
  std::string inp = argv[1], od = argv[2];
  uint64_t seed = 1, max_idle = 400000;
  double t_stall = 0, q_stall = 0, out_stall = 0;
  bool manual = false;
  for (int i = 3; i < argc; i++) {
    if (!strcmp(argv[i], "--seed") && i + 1 < argc) seed = strtoull(argv[++i], 0, 0);
    else if (!strcmp(argv[i], "--t-stall") && i + 1 < argc) t_stall = atof(argv[++i]);
    else if (!strcmp(argv[i], "--q-stall") && i + 1 < argc) q_stall = atof(argv[++i]);
    else if (!strcmp(argv[i], "--out-stall") && i + 1 < argc) out_stall = atof(argv[++i]);
    else if (!strcmp(argv[i], "--manual-swap")) manual = true;
    else if (!strcmp(argv[i], "--max-idle") && i + 1 < argc) max_idle = strtoull(argv[++i], 0, 0);
  }
  FILE* fi = fopen(inp.c_str(), "rb");
  if (!fi) die("cannot open input");
  auto rd = [&](void) -> uint64_t { uint64_t v; if (fread(&v, 8, 1, fi) != 1) die("short input"); return v; };
  auto rdv = [&](std::vector<uint64_t>& v, uint64_t n) { v.resize(n); if (n && fread(v.data(), 8, n, fi) != n) die("short input"); };
  uint64_t nc = rd();
  std::vector<Case> cs(nc);
  for (auto& c : cs) {
    c.has_train = rd(); c.mode = rd(); c.ratio_en = rd(); c.num = rd(); c.den = rd();
    c.reset_after = (int64_t)rd();
    uint64_t nt = rd(), nq = rd();
    rdv(c.td, nt); rdv(c.tl, nt); rdv(c.qd, nq); rdv(c.ql, nq);
  }
  fclose(fi);

  std::mt19937_64 rng(seed * 0x9E3779B97F4A7C15ull + 777);
  std::uniform_real_distribution<double> U(0.0, 1.0);
  Vfbe_bfm* top = new Vfbe_bfm;

  std::vector<uint64_t> out, out_cyc;
  std::vector<uint8_t> out_last;
  // per-case progress
  std::vector<int64_t> t_done_cyc(nc, -1), q_start_cyc(nc, -1), q_done_cyc(nc, -1), swap_cyc(nc, -1);
  size_t tc = 0, tp = 0, qc = 0, qp = 0, seg = 0;   // seg = first case of the current reset segment
  int64_t reset_pos = -1, pulse_at = -1;
  int rst_left = 5;
  uint64_t cyc = 0, idle = 0, footers_seg = 0, t_stall_cyc = 0, q_stall_cyc = 0, out_bp_cyc = 0;
  bool t_val = false, q_val = false, prev_hold = false;
  uint64_t prev_data = 0; uint8_t prev_last = 0;

  auto skip_no_train = [&]() { while (tc < nc && !cs[tc].has_train) tc++; };
  skip_no_train();

  while (true) {
    bool in_reset = rst_left > 0;
    top->rst_n = !in_reset;
    // ---- train source
    bool t_ok = false;
    if (!in_reset && tc < nc) {
      const Case& c = cs[tc];
      bool is_last = c.tl[tp] != 0;
      t_ok = true;
      if (is_last && tc > seg && q_start_cyc[tc - 1] < 0) t_ok = false;
      // manual swap: a new train set starts only after the swap_req of the previous one was sampled
      // (the DUT then holds it off until the swap; a swap requested mid-set would wait for that set)
      if (manual && tp == 0 && pulse_at >= 0 && (int64_t)cyc <= pulse_at) t_ok = false;
    }
    if (t_ok && !t_val) t_val = !(U(rng) < t_stall);
    if (!t_ok) t_val = false;
    top->s_t_axis_tvalid = t_val;
    top->s_t_axis_tdata = t_val ? cs[tc].td[tp] : rng();
    top->s_t_axis_tlast = t_val ? (uint8_t)cs[tc].tl[tp] : (uint8_t)(rng() & 1);
    // ---- query source
    bool q_ok = false;
    if (!in_reset && qc < nc) {
      const Case& c = cs[qc];
      q_ok = true;
      if (qp == 0 && c.has_train) {
        if (t_done_cyc[qc] < 0) q_ok = false;
        if (manual && (swap_cyc[qc] < 0 || (int64_t)cyc <= swap_cyc[qc])) q_ok = false;
      }
    }
    if (q_ok && !q_val) q_val = !(U(rng) < q_stall);
    if (!q_ok) q_val = false;
    top->s_q_axis_tvalid = q_val;
    top->s_q_axis_tdata = q_val ? cs[qc].qd[qp] : rng();
    top->s_q_axis_tlast = q_val ? (uint8_t)cs[qc].ql[qp] : (uint8_t)(rng() & 1);
    // ---- CSR
    bool cfg_hold = qc < nc && qp == 0;
    top->cfg_mode = cfg_hold ? cs[qc].mode : (rng() & 3);
    top->cfg_ratio_en = cfg_hold ? cs[qc].ratio_en : (rng() & 1);
    top->cfg_num = cfg_hold ? cs[qc].num : (rng() & 255);
    top->cfg_den = cfg_hold ? cs[qc].den : (rng() & 255);
    top->cfg_auto_swap = !manual;
    top->swap_req = (manual && pulse_at >= 0 && (uint64_t)pulse_at == cyc);
    top->m_axis_tready = !(U(rng) < out_stall);

    top->clk = 0; top->eval();
    bool t_hs = t_val && top->s_t_axis_tready;
    bool q_hs = q_val && top->s_q_axis_tready;
    bool out_v = top->m_axis_tvalid;
    bool out_hs = !in_reset && out_v && top->m_axis_tready;
    if (!in_reset && prev_hold) {
      if (!out_v) die("m_axis_tvalid withdrawn while stalled");
      if (top->m_axis_tdata != prev_data || top->m_axis_tlast != prev_last) die("m_axis changed while stalled");
    }
    prev_hold = !in_reset && out_v && !top->m_axis_tready;
    prev_data = top->m_axis_tdata; prev_last = top->m_axis_tlast;
    if (t_val && !top->s_t_axis_tready) t_stall_cyc++;
    if (q_val && !top->s_q_axis_tready) q_stall_cyc++;
    if (out_v && !top->m_axis_tready) out_bp_cyc++;
    if (out_hs) {
      out.push_back(top->m_axis_tdata); out_last.push_back(top->m_axis_tlast); out_cyc.push_back(cyc);
      if (top->m_axis_tlast) footers_seg++;
    }
    top->clk = 1; top->eval();

    if (in_reset) {
      rst_left--;
    } else {
      if (t_hs) {
        bool last = cs[tc].tl[tp] != 0;
        t_val = false;
        if (last) {
          t_done_cyc[tc] = cyc;
          if (manual) { swap_cyc[tc] = cyc + 1; pulse_at = cyc + 1; }
          tc++; tp = 0; skip_no_train();
        } else tp++;
      }
      if (q_hs) {
        q_val = false;
        if (qp == 0) q_start_cyc[qc] = cyc;
        if (cs[qc].ql[qp]) { q_done_cyc[qc] = cyc; qc++; qp = 0; } else qp++;
      }
      // reset injection
      for (size_t k = seg; k < nc && k <= qc; k++) {
        if (cs[k].reset_after >= 0 && q_start_cyc[k] >= 0 && (int64_t)cyc == q_start_cyc[k] + cs[k].reset_after) {
          reset_pos = (int64_t)out.size();
          rst_left = 4;
          seg = k + 1; tc = k + 1; tp = 0; qc = k + 1; qp = 0;
          t_val = q_val = false; prev_hold = false; pulse_at = -1;
          for (size_t m = 0; m <= k; m++) { if (q_start_cyc[m] < 0) q_start_cyc[m] = cyc; if (t_done_cyc[m] < 0) t_done_cyc[m] = cyc; }
          footers_seg = 0;
          if (tc < nc && !cs[tc].has_train) die("case after a reset must have a train set");
          skip_no_train();
          break;
        }
      }
    }
    cyc++;
    idle = (t_hs || q_hs || out_hs || in_reset) ? 0 : idle + 1;
    if (qc >= nc && tc >= nc && footers_seg == nc - seg) break;
    if (idle > max_idle) {
      fprintf(stderr, "deadlock: tc=%zu tp=%zu qc=%zu qp=%zu out=%zu footers_seg=%llu seg=%zu\n", tc, tp, qc, qp,
              out.size(), (unsigned long long)footers_seg, seg);
      die("no progress");
    }
  }
  for (int i = 0; i < 64; i++) {
    top->s_t_axis_tvalid = 0; top->s_q_axis_tvalid = 0; top->m_axis_tready = 1; top->swap_req = 0;
    top->clk = 0; top->eval();
    if (top->m_axis_tvalid) die("extra output beat after the last footer");
    top->clk = 1; top->eval();
  }
  top->final();

  auto wr = [&](const char* name, const void* p, size_t sz, size_t cnt) {
    std::string fn = od + "/" + name;
    FILE* f = fopen(fn.c_str(), "wb");
    if (!f) die("cannot write output");
    if (cnt) fwrite(p, sz, cnt, f);
    fclose(f);
  };
  wr("out.u64", out.data(), 8, out.size());
  wr("out_tlast.u8", out_last.data(), 1, out_last.size());
  wr("out_cyc.u64", out_cyc.data(), 8, out_cyc.size());
  std::string sf = od + "/stats.txt";
  FILE* fs = fopen(sf.c_str(), "w");
  fprintf(fs, "cycles %llu\nbeats_out %zu\nt_stall_cycles %llu\nq_stall_cycles %llu\nout_bp_cycles %llu\nreset_pos %lld\n",
          (unsigned long long)cyc, out.size(), (unsigned long long)t_stall_cyc, (unsigned long long)q_stall_cyc,
          (unsigned long long)out_bp_cyc, (long long)reset_pos);
  fclose(fs);
  delete top;
  return 0;
}
