// Verilator harness for tb_window_top (win5 -> dpc / demosaic).
//
// usage: tb_window <stim.txt> <outdir> <seed>
//
// stim.txt:
//   <nframes>
//   per frame: W H phase dpc_t dpc_byp dem_mode dem_byp gap ce_mode ce_pct inv_pct
//              followed by W*H integers (sb << 12 | data) in raster order
//   gap     0: next frame's first pixel is presented in the very cycle busy is
//              seen low (zero gap); 1: wait until every stream has drained,
//              then a random idle gap, then apply the (new) configuration.
//   ce_mode 0: ce = 1; 1: ce random (ce_pct %); 2: bursty, long stalls.
//   inv_pct: probability (%) that in_valid is offered on a cycle while sending.
//
// Writes <outdir>/w5.txt, dpc.txt, dem.txt (one line per output beat,
// i.e. per cycle with ce && valid) and stats.txt. Protocol errors (busy low
// with outputs pending, hang) are reported on stderr and make it exit 1.
#include "Vtb_window_top.h"
#include "verilated.h"
#include <cstdio>
#include <cstdint>
#include <cstdlib>
#include <random>
#include <string>
#include <vector>

struct Frame {
  int W, H, phase, dpc_t, dpc_byp, dem_mode, dem_byp, gap, ce_mode, ce_pct, inv_pct;
  std::vector<uint32_t> pix;
};

static uint32_t wbits(const VlWide<10>& w, int lsb, int n) {
  uint32_t v = 0;
  for (int i = 0; i < n; i++) {
    int b = lsb + i;
    v |= ((w[b >> 5] >> (b & 31)) & 1u) << i;
  }
  return v;
}

int main(int argc, char** argv) {
  if (argc < 4) { fprintf(stderr, "usage: %s stim outdir seed\n", argv[0]); return 2; }
  Verilated::commandArgs(argc, argv);
  FILE* fs = fopen(argv[1], "r");
  if (!fs) { perror("stim"); return 2; }
  std::string od = argv[2];
  std::mt19937_64 rng(strtoull(argv[3], nullptr, 0));
  auto pct = [&](int p) { return (int)(rng() % 100) < p; };

  int nf;
  if (fscanf(fs, "%d", &nf) != 1) return 2;
  std::vector<Frame> fr(nf);
  for (auto& f : fr) {
    if (fscanf(fs, "%d %d %d %d %d %d %d %d %d %d %d", &f.W, &f.H, &f.phase, &f.dpc_t, &f.dpc_byp,
               &f.dem_mode, &f.dem_byp, &f.gap, &f.ce_mode, &f.ce_pct, &f.inv_pct) != 11) return 2;
    f.pix.resize((size_t)f.W * f.H);
    for (auto& p : f.pix) if (fscanf(fs, "%u", &p) != 1) return 2;
  }
  fclose(fs);

  FILE* fw = fopen((od + "/w5.txt").c_str(), "w");
  FILE* fd = fopen((od + "/dpc.txt").c_str(), "w");
  FILE* fm = fopen((od + "/dem.txt").c_str(), "w");

  Vtb_window_top* t = new Vtb_window_top;
  t->clk = 0; t->rst = 1; t->ce = 0; t->in_valid = 0;
  t->width = 2; t->height = 2;
  t->eval();
  auto tick = [&]() { t->clk = 1; t->eval(); t->clk = 0; t->eval(); };
  for (int i = 0; i < 6; i++) { t->ce = rng() & 1; tick(); }
  t->rst = 0;

  uint64_t total_px = 0;
  for (auto& f : fr) total_px += f.pix.size();

  enum { SEND, WAIT, IDLE } st = IDLE;
  int cur = -1;             // frame being sent / last sent
  size_t pidx = 0;
  int idle_left = 0;
  uint64_t sent = 0, nw = 0, nd = 0, nm = 0;
  uint64_t cyc = 0, ce_low = 0, last_progress = 0, stall_left = 0, max_busy_gap = 0;
  uint64_t zero_gap_starts = 0;
  int errors = 0;

  auto apply_cfg = [&](const Frame& f) {
    t->width = f.W; t->height = f.H; t->cfa_phase = f.phase; t->dpc_t = f.dpc_t;
    t->dpc_bypass = f.dpc_byp; t->dem_mode = f.dem_mode; t->dem_bypass = f.dem_byp;
  };
  // first frame starts after a drained, idle state
  st = IDLE; idle_left = rng() % 10;

  while (true) {
    const Frame& cf = fr[cur < 0 ? 0 : cur];
    // ---- clock enable pattern of the current frame
    int ce;
    if (cf.ce_mode == 0) ce = 1;
    else if (cf.ce_mode == 1) ce = pct(cf.ce_pct);
    else {
      if (stall_left) { stall_left--; ce = 0; }
      else if (pct(2)) { stall_left = 1 + rng() % 300; ce = 0; }
      else ce = pct(cf.ce_pct);
    }
    int busy = t->busy;
    int force_ce = -1;

    // ---- frame sequencing
    if (st == WAIT && cur + 1 < nf) {
      const Frame& nx = fr[cur + 1];
      if (nx.gap == 0) {
        if (!busy) {
          cur++; pidx = 0; st = SEND; apply_cfg(fr[cur]); zero_gap_starts++;
          force_ce = (rng() & 1) ? 1 : -1;   // often consume in that very cycle
        }
      } else if (!busy && nw == sent && nd == sent && nm == sent) {
        st = IDLE; idle_left = rng() % 40;
      }
    }
    if (st == IDLE) {
      if (idle_left > 0) idle_left--;
      else {
        cur++; pidx = 0; st = SEND; apply_cfg(fr[cur]);
      }
    }
    if (force_ce >= 0) ce = force_ce;

    int inv = 0;
    if (st == SEND) {
      inv = pct(fr[cur].inv_pct) || force_ce >= 0;
      uint32_t p = fr[cur].pix[pidx];
      t->in_data = p & 0xfff; t->in_sb = (p >> 12) & 1;
    }
    t->in_valid = inv;
    t->ce = ce;
    t->eval();

    // ---- protocol check: busy must stay high while outputs are pending
    if (!busy && nw < sent) {
      fprintf(stderr, "ERROR cycle %lu: busy low with %lu window(s) pending\n",
              (unsigned long)cyc, (unsigned long)(sent - nw));
      errors++;
    }

    // ---- sample outputs (registered) on ce
    if (ce) {
      if (t->w_valid) {
        fprintf(fw, "%u %u %u %u %u %u", t->w_x, t->w_y, t->w_sof, t->w_eol, t->w_eof, t->w_sb);
        for (int k = 0; k < 25; k++) fprintf(fw, " %u", wbits(t->w_win, k * 12, 12));
        fputc('\n', fw);
        nw++; last_progress = cyc;
      }
      if (t->d_valid) {
        fprintf(fd, "%u %u %u %u %u %u %u %u\n", t->d_x, t->d_y, t->d_sof, t->d_eol, t->d_eof,
                t->d_sb, t->d_pix, t->d_fire);
        nd++; last_progress = cyc;
      }
      if (t->m_valid) {
        uint64_t rgb = t->m_rgb;
        fprintf(fm, "%u %u %u %u %u %u %u %u %u\n", t->m_x, t->m_y, t->m_sof, t->m_eol, t->m_eof,
                t->m_sb, (unsigned)((rgb >> 24) & 0xfff), (unsigned)((rgb >> 12) & 0xfff),
                (unsigned)(rgb & 0xfff));
        nm++; last_progress = cyc;
      }
    } else ce_low++;

    if (ce && inv && st == SEND) {
      pidx++; sent++; last_progress = cyc;
      if (pidx == fr[cur].pix.size()) st = WAIT;
    }
    tick();
    cyc++;

    if (cur == nf - 1 && st == WAIT && !t->busy && nw == total_px && nd == total_px && nm == total_px) {
      // let a few more cycles run to catch spurious extra outputs
      for (int i = 0; i < 20; i++) {
        t->ce = 1; t->in_valid = 0; t->eval();
        if (t->w_valid || t->d_valid || t->m_valid) {
          fprintf(stderr, "ERROR: extra output after the last frame\n"); errors++;
        }
        tick();
      }
      break;
    }
    if (cyc - last_progress > 200000) {
      fprintf(stderr, "ERROR: hang at cycle %lu (frame %d sent %lu w5 %lu dpc %lu dem %lu busy %d)\n",
              (unsigned long)cyc, cur, (unsigned long)sent, (unsigned long)nw, (unsigned long)nd,
              (unsigned long)nm, (int)t->busy);
      errors++;
      break;
    }
  }
  (void)max_busy_gap;
  fclose(fw); fclose(fd); fclose(fm);
  FILE* fstat = fopen((od + "/stats.txt").c_str(), "w");
  fprintf(fstat, "cycles %lu\nce_low %lu\nsent %lu\nw5 %lu\ndpc %lu\ndem %lu\nzero_gap_starts %lu\nerrors %d\n",
          (unsigned long)cyc, (unsigned long)ce_low, (unsigned long)sent, (unsigned long)nw,
          (unsigned long)nd, (unsigned long)nm, (unsigned long)zero_gap_starts, errors);
  fclose(fstat);
  t->final();
  delete t;
  return errors ? 1 : 0;
}
