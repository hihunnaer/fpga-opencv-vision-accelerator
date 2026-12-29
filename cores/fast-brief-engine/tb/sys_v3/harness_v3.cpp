// fbe_top_v3 system harness (Verilator 5.020) -- copy of tb/sys_v2/harness_v2.cpp adapted to v3:
//   top Vfbe_top_v3; one TLAST (the matcher footer) per frame; per-frame readback also reads the
//   per-level registers L<l>_DETECTED/EMITTED/DROP_MAXKP/DROP_FIFO (0x40 + 16 l + 4 k) and the v3
//   matcher registers. v2 registers (FRAME_CNT.., ERR W1C sequence, per level) are read back at the
//   v2 frame end (internal pulse fbe_top_v3.v2_irq, as harness_v2 does at its irq); the v3 registers
//   MFRAMES, MFTR_LO, MFTR_HI, MFRAMES2 (= MFRAMES again), MCTRL, RATIO, MSTAT at irq_frame_done
//   ("k CYCLE" = cycle of irq_frame_done, "k CYCLE_V2" = cycle of the v2 frame end); the init reads add
//   V3_ID, MCTRL, RATIO, MINFO, MFTR_LO/HI, MFRAMES, MSTAT and UNMAPPED_A0 / UNMAPPED_FC.
//
// Usage: Vsys <jobs.bin> <outdir> [--seed N] [--in-stall P] [--out-stall P]
//             [--axil-skew] [--max-idle N] [+verilator+... args]
//
// jobs.bin (little-endian u32 unless noted):
//   "FBJ1" n_jobs
//   per job: flags (bit0 = sync: wait for all previous footers + readbacks,
//                   bit1 = reset job: followed by 4 u32 {mode, beat, delay, len})
//            n_writes, n_writes x {addr, data}       (AXI4-Lite writes before streaming)
//            n_beats, n_beats x u8 tdata, n_beats x u8 {bit0 tuser, bit1 tlast}
// Each job must produce exactly one output footer (TLAST beat), except reset jobs:
// rst_n is asserted for `len` cycles `delay` cycles after the trigger
//   mode 1: `beat` beats of this job have been accepted (beat = n_beats: after the last)
//   mode 2: the ingress FSM is in DRAIN (u_ingress.state == 3)
// (deferred while an AXI4-Lite transaction is in flight); the job then ends without a
// footer and the rest of its beats are not sent.  Reset jobs are always synchronous.
//
// Outputs in <outdir>:
//   beats.u64  every m_axis beat (u64 little-endian), in order
//   tlast.u8   tlast per beat
//   regs.txt   "init NAME value" (all 16 registers after reset), then per footer k:
//              "k NAME value" for ERR, ERR_P (after W1C of the lowest set bit),
//              ERR_C (after W1C of all bits), FRAME_CNT, KP_DETECTED, KP_EMITTED,
//              DROP_MAXKP, DROP_FIFO, DROP_TOTAL, plus CYCLE (footer cycle);
//              reset jobs: "k RESET_OUTBEATS n" (output beats before the reset, total),
//              "k RESET_STATE s" (ingress state when rst_n was asserted), "k RESET_CYCLE c"
//   stats.txt  cycles, beats in/out, protocol errors
// Protocol checks (fatal): m_axis tdata/tlast stable while tvalid && !tready,
// tvalid not withdrawn; AXI-Lite responses OKAY; irq count == footer count.
#include "Vfbe_top_v3.h"
#include "Vfbe_top_v3___024root.h"
#include "verilated.h"
#if VM_COVERAGE
#include "verilated_cov.h"
#endif
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <random>
#include <string>
#include <vector>

struct Job {
  uint32_t flags = 0;
  std::vector<std::pair<uint32_t, uint32_t>> writes;
  std::vector<uint8_t> data, ctl;
  int64_t sof_beat = -1;  // index of first tuser beat
  uint32_t rmode = 0, rbeat = 0, rdelay = 0, rlen = 1;
};

static const char* REGN[16] = {"ID", "CTRL", "THRESH", "WIDTH", "HEIGHT", "MAX_KP",
                               "KP_FIFO_LIMIT", "ERR", "FRAME_CNT", "KP_DETECTED",
                               "KP_EMITTED", "DROP_MAXKP", "DROP_FIFO", "DROP_TOTAL",
                               "INFO", "LAT"};

enum OpKind { OP_WR, OP_RD };
struct Op {
  OpKind kind;
  uint32_t addr, data;
  int tag;          // frame index (-1 = init, -2 = cfg write)
  std::string name; // name for the record
};

static void die(const char* msg) {
  fprintf(stderr, "HARNESS FATAL: %s\n", msg);
  exit(2);
}

static uint32_t rd32(FILE* f) {
  uint32_t v;
  if (fread(&v, 4, 1, f) != 1) die("short job file");
  return v;
}

int main(int argc, char** argv) {
  if (argc < 3) die("usage: Vsys jobs.bin outdir [opts]");
  std::string jobs_path = argv[1], outdir = argv[2];
  uint64_t seed = 1;
  double in_stall = 0.0, out_stall = 0.0;
  bool axil_skew = false;
  uint64_t max_idle = 4000000;
  for (int i = 3; i < argc; i++) {
    std::string a = argv[i];
    if (a == "--seed" && i + 1 < argc) seed = strtoull(argv[++i], 0, 0);
    else if (a == "--in-stall" && i + 1 < argc) in_stall = atof(argv[++i]);
    else if (a == "--out-stall" && i + 1 < argc) out_stall = atof(argv[++i]);
    else if (a == "--axil-skew") axil_skew = true;
    else if (a == "--max-idle" && i + 1 < argc) max_idle = strtoull(argv[++i], 0, 0);
  }

  // ---------------------------------------------------------------- jobs
  FILE* jf = fopen(jobs_path.c_str(), "rb");
  if (!jf) die("cannot open jobs file");
  char magic[4];
  if (fread(magic, 1, 4, jf) != 4 || memcmp(magic, "FBJ1", 4)) die("bad magic");
  uint32_t nj = rd32(jf);
  std::vector<Job> jobs(nj);
  for (auto& j : jobs) {
    j.flags = rd32(jf);
    if (j.flags & 2) {
      j.rmode = rd32(jf); j.rbeat = rd32(jf); j.rdelay = rd32(jf); j.rlen = rd32(jf);
      j.flags |= 1;
    }
    uint32_t nw = rd32(jf);
    for (uint32_t k = 0; k < nw; k++) {
      uint32_t a = rd32(jf), d = rd32(jf);
      j.writes.push_back({a, d});
    }
    uint32_t nb = rd32(jf);
    j.data.resize(nb);
    j.ctl.resize(nb);
    if (nb && fread(j.data.data(), 1, nb, jf) != nb) die("short beats");
    if (nb && fread(j.ctl.data(), 1, nb, jf) != nb) die("short ctl");
    for (uint32_t k = 0; k < nb; k++)
      if (j.ctl[k] & 1) { j.sof_beat = k; break; }
  }
  fclose(jf);

  // ---------------------------------------------------------------- model
  const std::unique_ptr<VerilatedContext> ctx{new VerilatedContext};
  ctx->commandArgs(argc, argv);
  const std::unique_ptr<Vfbe_top_v3> top{new Vfbe_top_v3{ctx.get(), "TOP"}};
  std::mt19937_64 rng(seed);
  std::uniform_real_distribution<double> U(0.0, 1.0);

  FILE* fb = fopen((outdir + "/beats.u64").c_str(), "wb");
  FILE* ft = fopen((outdir + "/tlast.u8").c_str(), "wb");
  FILE* fr = fopen((outdir + "/regs.txt").c_str(), "w");
  if (!fb || !ft || !fr) die("cannot open outputs");

  // inputs idle
  top->clk = 0;
  top->rst_n = 0;
  top->s_axis_tvalid = 0; top->s_axis_tdata = 0; top->s_axis_tuser = 0; top->s_axis_tlast = 0;
  top->m_axis_tready = 0;
  top->s_axil_awvalid = 0; top->s_axil_awaddr = 0; top->s_axil_wvalid = 0;
  top->s_axil_wdata = 0; top->s_axil_wstrb = 0; top->s_axil_bready = 0;
  top->s_axil_arvalid = 0; top->s_axil_araddr = 0; top->s_axil_rready = 0;
  for (int i = 0; i < 8; i++) {
    top->clk = 0; top->eval(); top->clk = 1; top->eval();
  }
  top->rst_n = 1;

  // ---------------------------------------------------------------- TB state
  std::deque<Op> prio_q, cfg_q;
  // writes to RO / unmapped addresses must be ignored (checked through the init reads)
  prio_q.push_back({OP_WR, 0x00, 0xDEADBEEFu, -3, ""});
  prio_q.push_back({OP_WR, 0x80, 0xFFFFFFFFu, -3, ""});
  prio_q.push_back({OP_WR, 0x20, 0x12345678u, -3, ""});
  for (int r = 0; r < 16; r++) prio_q.push_back({OP_RD, (uint32_t)(4 * r), 0, -1, REGN[r]});
  prio_q.push_back({OP_RD, 0x70, 0, -1, "UNMAPPED_70"});
  prio_q.push_back({OP_RD, 0x40, 0, -1, "L0_DETECTED"});
  prio_q.push_back({OP_RD, 0xFC, 0, -1, "UNMAPPED_FC"});
  {
    static const char* V3N[8] = {"V3_ID", "MCTRL", "RATIO", "MINFO", "MFTR_LO", "MFTR_HI",
                                 "MFRAMES", "MSTAT"};
    prio_q.push_back({OP_WR, 0x8C, 0xFFFFFFFFu, -3, ""});   // RO: ignored
    prio_q.push_back({OP_WR, 0xA0, 0xFFFFFFFFu, -3, ""});   // unmapped: ignored
    for (int r = 0; r < 8; r++) prio_q.push_back({OP_RD, (uint32_t)(0x80 + 4 * r), 0, -1, V3N[r]});
    prio_q.push_back({OP_RD, 0xA0, 0, -1, "UNMAPPED_A0"});
  }
  bool op_active = false;
  Op cur{};
  bool aw_done = false, w_done = false, ar_done = false;
  int aw_delay = 0, w_delay = 0;
  uint32_t last_err = 0;  // value of ERR read for the frame being processed

  uint64_t cyc = 0, last_prog = 0;
  size_t jd = 0;           // job being driven
  size_t bi = 0;           // beat index within job
  int phase = 0;           // 0 = wait start, 1 = cfg writes pending, 2 = streaming, 3 = done
  size_t cfg_pending = 0;  // writes queued for job jd not yet completed
  std::vector<int64_t> sof_done(nj, 0);  // SOF beat (or all beats) of job handshaked
  size_t footers = 0, irqs = 0, rb_frames_done = 0;
  size_t beats_in = 0, beats_out = 0;
  bool tv = false;         // s_axis_tvalid currently asserted
  // m_axis protocol check
  bool m_pend = false; uint64_t m_pd = 0; int m_pl = 0;
  int rb_outstanding = 0;  // frames whose v2 readback is not complete
  int rb3_outstanding = 0; // frames whose v3 readback is not complete
  size_t irq2s = 0;        // v2 frame-done pulses
  size_t resets = 0;       // reset jobs completed
  bool rtrig = false;      // reset trigger seen for the current job
  uint32_t rcount = 0;     // cycles since trigger

  auto job_can_start = [&](size_t j) -> bool {
    if (j == 0) return true;
    if (jobs[j].flags & 1) return footers + resets >= j && irq2s + resets >= j && rb_outstanding == 0 &&
                                  rb3_outstanding == 0 && !op_active &&
                                  prio_q.empty();
    return sof_done[j - 1] != 0;
  };

  while (true) {
    // ---------------- choose driver actions (inputs for this cycle)
    if (phase == 0 && jd < nj && job_can_start(jd)) {
      for (auto& w : jobs[jd].writes) cfg_q.push_back({OP_WR, w.first, w.second, -2, ""});
      cfg_pending = jobs[jd].writes.size();
      phase = 1;
    }
    if (phase == 1 && cfg_pending == 0) { phase = 2; bi = 0; }
    if (phase == 2 && bi >= jobs[jd].data.size() && !(jobs[jd].flags & 2)) {
      if (jobs[jd].sof_beat < 0) sof_done[jd] = 1;
      jd++; phase = (jd < nj) ? 0 : 3;
      if (phase == 0 && job_can_start(jd)) {
        for (auto& w : jobs[jd].writes) cfg_q.push_back({OP_WR, w.first, w.second, -2, ""});
        cfg_pending = jobs[jd].writes.size();
        phase = 1;
        if (cfg_pending == 0) { phase = 2; bi = 0; }
      }
    }
    // ---------------- reset jobs
    if (phase == 2 && (jobs[jd].flags & 2)) {
      const Job& J = jobs[jd];
      if (!rtrig) {
        if (J.rmode == 1 && bi >= J.rbeat) rtrig = true;
        if (J.rmode == 2 && top->rootp->fbe_top_v3__DOT__u_v2__DOT__u_ingress__DOT__state == 3) rtrig = true;
        if (footers + resets > jd) die("reset trigger missed: frame already finished");
        rcount = 0;
      }
      if (rtrig && rcount >= J.rdelay && !op_active && prio_q.empty() && cfg_q.empty()) {
        if (footers + resets > jd) die("reset job produced a footer before the reset");
        if (irq2s + resets > jd) die("reset job: v2 frame completed before the reset");
        fprintf(fr, "%zu RESET_OUTBEATS %zu\n%zu RESET_STATE %d\n%zu RESET_CYCLE %llu\n", jd,
                beats_out, jd, (int)top->rootp->fbe_top_v3__DOT__u_v2__DOT__u_ingress__DOT__state, jd,
                (unsigned long long)cyc);
        top->rst_n = 0;
        top->s_axis_tvalid = 0;
        uint32_t n = J.rlen ? J.rlen : 1;
        for (uint32_t c = 0; c < n; c++) {
          top->m_axis_tready = rng() & 1;
          top->clk = 0; top->eval(); top->clk = 1; top->eval(); cyc++;
          if (top->irq_frame_done || top->rootp->fbe_top_v3__DOT__v2_irq) die("irq during reset");
        }
        top->rst_n = 1;
        m_pend = false;
        tv = false;           // a beat presented at reset time is withdrawn
        resets++; rtrig = false; last_prog = cyc;
        jd++; phase = (jd < nj) ? 0 : 3;
        continue;
      }
      if (rtrig) rcount++;
    }
    if (!tv && phase == 2 && bi < jobs[jd].data.size()) {
      if (in_stall <= 0.0 || U(rng) >= in_stall) tv = true;
    }
    if (tv) {
      top->s_axis_tvalid = 1;
      top->s_axis_tdata = jobs[jd].data[bi];
      top->s_axis_tuser = jobs[jd].ctl[bi] & 1;
      top->s_axis_tlast = (jobs[jd].ctl[bi] >> 1) & 1;
    } else {
      top->s_axis_tvalid = 0;
      top->s_axis_tdata = (uint8_t)rng();  // garbage when idle
      top->s_axis_tuser = rng() & 1;
      top->s_axis_tlast = rng() & 1;
    }
    top->m_axis_tready = (out_stall <= 0.0 || U(rng) >= out_stall) ? 1 : 0;

    // AXI-Lite master
    if (!op_active) {
      if (!prio_q.empty()) { cur = prio_q.front(); prio_q.pop_front(); op_active = true; }
      else if (!cfg_q.empty()) { cur = cfg_q.front(); cfg_q.pop_front(); op_active = true; }
      if (op_active) {
        aw_done = w_done = ar_done = false;
        aw_delay = axil_skew ? (int)(rng() % 3) : 0;
        w_delay = axil_skew ? (int)(rng() % 3) : 0;
      }
    }
    top->s_axil_awvalid = 0; top->s_axil_wvalid = 0; top->s_axil_arvalid = 0;
    top->s_axil_bready = axil_skew ? (rng() & 1) : 1;
    top->s_axil_rready = axil_skew ? (rng() & 1) : 1;
    if (op_active) {
      if (cur.kind == OP_WR) {
        if (!aw_done && aw_delay == 0) { top->s_axil_awvalid = 1; top->s_axil_awaddr = cur.addr; }
        if (!w_done && w_delay == 0) {
          top->s_axil_wvalid = 1; top->s_axil_wdata = cur.data; top->s_axil_wstrb = 0xF;
        }
      } else {
        if (!ar_done) { top->s_axil_arvalid = 1; top->s_axil_araddr = cur.addr; }
      }
    }

    // ---------------- evaluate, sample handshakes
    top->clk = 0;
    top->eval();
    bool s_hs = top->s_axis_tvalid && top->s_axis_tready;
    bool m_hs = top->m_axis_tvalid && top->m_axis_tready;
    uint64_t mdata = top->m_axis_tdata;
    int mlast = top->m_axis_tlast;
    bool aw_hs = top->s_axil_awvalid && top->s_axil_awready;
    bool w_hs = top->s_axil_wvalid && top->s_axil_wready;
    bool b_hs = top->s_axil_bvalid && top->s_axil_bready;
    bool ar_hs = top->s_axil_arvalid && top->s_axil_arready;
    bool r_hs = top->s_axil_rvalid && top->s_axil_rready;
    uint32_t rdata = top->s_axil_rdata;
    int bresp = top->s_axil_bresp, rresp = top->s_axil_rresp;
    bool irq = top->irq_frame_done;
    bool irq2 = top->rootp->fbe_top_v3__DOT__v2_irq;

    // m_axis stability
    if (m_pend) {
      if (!top->m_axis_tvalid) die("m_axis_tvalid withdrawn before handshake");
      if (mdata != m_pd || mlast != m_pl) die("m_axis_tdata/tlast changed while stalled");
    }
    m_pend = top->m_axis_tvalid && !top->m_axis_tready;
    m_pd = mdata; m_pl = mlast;

    top->clk = 1;
    top->eval();
    cyc++;

    // ---------------- update TB state
    if (s_hs) {
      if ((int64_t)bi == jobs[jd].sof_beat) sof_done[jd] = 1;
      bi++; beats_in++; tv = false; last_prog = cyc;
    }
    if (m_hs) {
      fwrite(&mdata, 8, 1, fb);
      uint8_t tl = (uint8_t)mlast;
      fwrite(&tl, 1, 1, ft);
      beats_out++; last_prog = cyc;
      if (mlast) footers++;
    }
    if (irq2) {
      // v2 readback at the v2 frame end (v2 status registers updated at this edge), as harness_v2
      int k = (int)(irq2s + resets);
      fprintf(fr, "%d CYCLE_V2 %llu\n", k, (unsigned long long)cyc);
      static const int rb[] = {8, 9, 10, 11, 12, 13, 7};
      for (int r : rb) prio_q.push_back({OP_RD, (uint32_t)(4 * r), 0, k, REGN[r]});
      static const char* LN[4] = {"DETECTED", "EMITTED", "DROP_MAXKP", "DROP_FIFO"};
      for (int lv = 0; lv < 3; lv++)
        for (int q = 0; q < 4; q++)
          prio_q.insert(prio_q.end() - 1, {OP_RD, (uint32_t)(0x40 + 16 * lv + 4 * q), 0, k,
                                           "L" + std::to_string(lv) + "_" + LN[q]});
      irq2s++; rb_outstanding++; last_prog = cyc;
    }
    if (irq) {
      // v3 readback at the end of the whole frame (matcher footer accepted). MFRAMES is read before and
      // after MFTR_LO/HI (the next frame's footer may land in between: the checker uses MFTR only if
      // both MFRAMES reads agree).
      int k = (int)(irqs + resets);
      fprintf(fr, "%d CYCLE %llu\n", k, (unsigned long long)cyc);
      static const char* V3R[7] = {"MFRAMES", "MFTR_LO", "MFTR_HI", "MFRAMES2", "MCTRL", "RATIO", "MSTAT"};
      static const int V3A[7] = {0x98, 0x90, 0x94, 0x98, 0x84, 0x88, 0x9C};
      for (int q = 0; q < 7; q++) prio_q.push_back({OP_RD, (uint32_t)V3A[q], 0, k, V3R[q]});
      irqs++; rb3_outstanding++; last_prog = cyc;
    }
    if (op_active) {
      if (cur.kind == OP_WR) {
        if (aw_delay > 0) aw_delay--;
        if (w_delay > 0) w_delay--;
        if (aw_hs) aw_done = true;
        if (w_hs) w_done = true;
        if (b_hs) {
          if (!(aw_done && w_done)) die("BVALID before AW/W handshakes");
          if (bresp != 0) die("BRESP not OKAY");
          op_active = false;
          if (cur.tag == -2) cfg_pending--;
        }
      } else {
        if (ar_hs) ar_done = true;
        if (r_hs) {
          if (!ar_done) die("RVALID before AR handshake");
          if (rresp != 0) die("RRESP not OKAY");
          op_active = false;
          if (cur.tag == -1) {
            fprintf(fr, "init %s %u\n", cur.name.c_str(), rdata);
          } else {
            fprintf(fr, "%d %s %u\n", cur.tag, cur.name.c_str(), rdata);
            if (cur.name == "ERR") {
              last_err = rdata;
              if (rdata) {
                uint32_t lsb = rdata & (~rdata + 1);
                // W1C partial (lowest set bit), read, W1C all, read
                prio_q.push_front({OP_RD, 0x1C, 0, cur.tag, "ERR_C"});
                prio_q.push_front({OP_WR, 0x1C, 0xFFFFFFFFu, cur.tag, ""});
                prio_q.push_front({OP_RD, 0x1C, 0, cur.tag, "ERR_P"});
                prio_q.push_front({OP_WR, 0x1C, lsb, cur.tag, ""});
              } else {
                fprintf(fr, "%d ERR_P 0\n%d ERR_C 0\n", cur.tag, cur.tag);
                rb_outstanding--; rb_frames_done++;
              }
            } else if (cur.name == "ERR_C") {
              rb_outstanding--; rb_frames_done++;
            } else if (cur.name == "MSTAT") {
              rb3_outstanding--;
            }
          }
        }
      }
    }
    (void)last_err;

    if (jd >= nj && footers + resets >= nj && irqs + resets >= nj && irq2s + resets >= nj &&
        rb_outstanding == 0 && rb3_outstanding == 0 &&
        !op_active &&
        prio_q.empty() && cfg_q.empty())
      break;
    if (footers + resets > nj) die("more footers than jobs");
    if (cyc - last_prog > max_idle) {
      fprintf(stderr, "HARNESS TIMEOUT at cycle %llu: job %zu/%u beat %zu phase %d footers %zu\n",
              (unsigned long long)cyc, jd, nj, bi, phase, footers);
      fclose(fb); fclose(ft); fclose(fr);
      exit(3);
    }
    if (ctx->gotFinish()) die("$finish/$stop from RTL");
  }
  if (irqs != footers) die("irq count != footer count");
  if (irq2s != footers) die("v2 frame-done count != footer count");
  fprintf(fr, "stat RESETS %zu\n", resets);
  // a few idle cycles to make sure nothing else comes out
  for (int i = 0; i < 64; i++) {
    top->m_axis_tready = 1;
    top->clk = 0; top->eval();
    if (top->m_axis_tvalid) die("extra output beat after last footer");
    top->clk = 1; top->eval();
    cyc++;
  }

  fclose(fb); fclose(ft); fclose(fr);
  FILE* fs = fopen((outdir + "/stats.txt").c_str(), "w");
  fprintf(fs, "cycles %llu\nbeats_in %zu\nbeats_out %zu\nframes %u\n",
          (unsigned long long)cyc, beats_in, beats_out, nj);
  fclose(fs);
  top->final();
#if VM_COVERAGE
  ctx->coveragep()->write((outdir + "/coverage.dat").c_str());
#endif
  return 0;
}
