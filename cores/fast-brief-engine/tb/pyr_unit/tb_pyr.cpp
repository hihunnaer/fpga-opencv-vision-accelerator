// Verilator harness for the 2-level pyramid chain (tb_pyr_chain.sv).
//
// usage: tb_pyr <jobs.bin> <out.bin> <lag0>
//
// jobs.bin (little endian): "PYR1", u32 njobs, then per job:
//   u16 W, u16 H, u8 gap_pct, u8 st1_on, u8 st1_len, u8 st2_on, u8 st2_len, u8 flags,
//   u32 seed, u32 abort_pins, u16 abort_idle, W*H bytes (row-major)
//   gap_pct   : percent chance of an idle (adv0=0, junk on pix/px/py) cycle before a pin
//   stK_on    : per-mille chance per cycle that a level-K back-end stall burst starts
//   stK_len   : mean burst length (cycles)
//   flags     : bit0 = rst_n pulse (2 cycles, junk inputs) before the frame
//   abort_pins: 0 = full frame; N > 0 = feed level-0 pins 0..N-1 only, idle abort_idle
//               cycles, then the next job's clr aborts the frame on every level.
//
// The level-0 generator pulses clr0 (adv0=0) one cycle with the frame's cfg, then walks
// the padded raster Wp x Hp; adv0 is suppressed while stall_up1 (seen lag0 cycles late)
// is 1.  After a full frame it waits for frame_done of level 1 and 2 (like a top would).
//
// Checks on the level-1 and level-2 pin buses (every cycle):
//   clr never with adv; clr precedes the first adv; padded-raster order (px, py) with
//   Wp = W'+16, Hp = H'+1; virtual pixels are 0; no adv outside a frame; frame_done
//   exactly one cycle after the last pin; adv never while that level's stall_dn = 1;
//   cfg_w/cfg_h of the level == ((W+1)/2, (H+1)/2).
// out.bin: per job, per level (1, 2): u32 n, n bytes (real pixels in bus order).
// stdout : "S cycles errors pins0 pins1 pins2 stall_up1_cycles stall_up2_cycles".
#include "Vtb_pyr_chain.h"
#include "verilated.h"
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <vector>

static uint32_t rs;
static uint32_t xr() { uint32_t x = rs; x ^= x << 13; x ^= x >> 17; x ^= x << 5; return rs = x; }

struct Job {
  uint16_t W, H; uint8_t gap, s1on, s1len, s2on, s2len, flags; uint32_t seed, abort_pins;
  uint16_t abort_idle; std::vector<uint8_t> img;
};

static Vtb_pyr_chain* top;
static uint64_t cyc = 0, errors = 0, pins[3] = {0, 0, 0}, su1c = 0, su2c = 0;
static std::vector<Job> jobs;
static int cur_job = -1;

#define ERR(...) do { errors++; if (errors <= 30) { fprintf(stderr, "ERR cyc=%llu job=%d: ", \
  (unsigned long long)cyc, cur_job); fprintf(stderr, __VA_ARGS__); fprintf(stderr, "\n"); } } while (0)

struct Lev {
  int id;
  int frame = -1;
  bool active = false;
  int W = 0, H = 0, ex = 0, ey = 0;
  uint64_t done_due = 0;   // cycle at which frame_done must pulse (0 = none)
  int done_frame = -1;     // last frame whose frame_done was seen
  std::vector<std::vector<uint8_t>> pix;
  void check(bool adv, bool clr, int pxv, int pyv, int pv, bool done, int cw, int ch,
             bool stall) {
    if (adv && clr) ERR("L%d clr with adv", id);
    if (adv && stall) ERR("L%d adv while stall_dn", id);
    if (done) {
      if (cyc != done_due) ERR("L%d unexpected frame_done", id);
      else done_frame = frame;
    } else if (done_due && cyc == done_due) {
      ERR("L%d missing frame_done", id);
    }
    if (clr) {
      frame++;
      if (frame != cur_job) ERR("L%d clr count %d != job %d", id, frame, cur_job);
      if ((int)pix.size() <= frame) pix.resize(frame + 1);
      // expected size of this level
      int w = jobs[cur_job].W, h = jobs[cur_job].H;
      for (int k = 0; k < id; k++) { w = (w + 1) / 2; h = (h + 1) / 2; }
      W = w; H = h; ex = ey = 0; active = true; done_due = 0;
      if (cw != W || ch != H) ERR("L%d cfg %dx%d expected %dx%d", id, cw, ch, W, H);
    }
    if (adv) {
      pins[id]++;
      if (!active) { ERR("L%d adv outside a frame (px=%d py=%d)", id, pxv, pyv); return; }
      if (cw != W || ch != H) ERR("L%d cfg changed mid-frame", id);
      if (pxv != ex || pyv != ey) {
        ERR("L%d pin (%d,%d) expected (%d,%d)", id, pxv, pyv, ex, ey);
        ex = pxv; ey = pyv;   // resync to limit error cascades
      }
      if (ex < W && ey < H) pix[frame].push_back((uint8_t)pv);
      else if (pv != 0) ERR("L%d virtual pixel (%d,%d) = %d", id, ex, ey, pv);
      if (ex == W + 15) {
        ex = 0;
        if (ey == H) { active = false; done_due = cyc + 1; }
        else ey++;
      } else ex++;
    }
  }
};

static Lev L1{1}, L2{2};
static bool st1 = false, st2 = false;
static std::vector<int> su1_hist(8, 0);
static int lag0 = 0;

static void step(bool adv, bool clr, int pix, int px, int py) {
  const Job& j = jobs[cur_job];
  // back-end stall bursts
  if (st1) { if (xr() % (j.s1len ? j.s1len : 1) == 0) st1 = false; }
  else if (xr() % 1000 < j.s1on) st1 = true;
  if (st2) { if (xr() % (j.s2len ? j.s2len : 1) == 0) st2 = false; }
  else if (xr() % 1000 < j.s2on) st2 = true;
  top->rnd_stall1 = st1; top->rnd_stall2 = st2;
  top->adv0 = adv; top->clr0 = clr;
  top->pix0 = pix; top->px0 = px; top->py0 = py;
  top->clk = 0; top->eval();
  if (top->rst_n) {
    L1.check(top->adv1, top->clr1, top->px1, top->py1, top->pix1, top->done1, top->cfg_w1,
             top->cfg_h1, top->stall_dn1);
    L2.check(top->adv2, top->clr2, top->px2, top->py2, top->pix2, top->done2, top->cfg_w2,
             top->cfg_h2, top->rnd_stall2);
    if (adv) pins[0]++;
  }
  top->clk = 1; top->eval();
  cyc++;
  for (int k = 7; k > 0; k--) su1_hist[k] = su1_hist[k - 1];
  su1_hist[0] = top->stall_up1;
  su1c += top->stall_up1; su2c += top->stall_up2;
}
static void idle() { step(false, false, xr() & 0xff, xr() & 0x7ff, xr() & 0x7ff); }

int main(int argc, char** argv) {
  if (argc < 4) { fprintf(stderr, "usage: %s jobs.bin out.bin lag0\n", argv[0]); return 2; }
  Verilated::commandArgs(argc, argv);
  FILE* fi = fopen(argv[1], "rb");
  FILE* fo = fopen(argv[2], "wb");
  lag0 = atoi(argv[3]);
  if (!fi || !fo || lag0 < 0 || lag0 > 7) { perror("open"); return 2; }
  char magic[4]; uint32_t nj;
  if (fread(magic, 1, 4, fi) != 4 || fread(&nj, 4, 1, fi) != 1) return 3;
  jobs.resize(nj);
  for (auto& j : jobs) {
    if (fread(&j.W, 2, 1, fi) != 1 || fread(&j.H, 2, 1, fi) != 1 || fread(&j.gap, 1, 1, fi) != 1 ||
        fread(&j.s1on, 1, 1, fi) != 1 || fread(&j.s1len, 1, 1, fi) != 1 ||
        fread(&j.s2on, 1, 1, fi) != 1 || fread(&j.s2len, 1, 1, fi) != 1 ||
        fread(&j.flags, 1, 1, fi) != 1 || fread(&j.seed, 4, 1, fi) != 1 ||
        fread(&j.abort_pins, 4, 1, fi) != 1 || fread(&j.abort_idle, 2, 1, fi) != 1) return 3;
    j.img.resize((size_t)j.W * j.H);
    if (fread(j.img.data(), 1, j.img.size(), fi) != j.img.size()) return 3;
  }
  top = new Vtb_pyr_chain;
  rs = 0x9e3779b9u;
  cur_job = 0;
  top->rst_n = 0; top->cfg_w0 = 7; top->cfg_h0 = 7;
  for (int i = 0; i < 4; i++) idle();
  top->rst_n = 1;
  idle();

  for (cur_job = 0; cur_job < (int)nj; cur_job++) {
    const Job& j = jobs[cur_job];
    rs = j.seed ? j.seed : 1u;
    if (j.flags & 1) {
      top->rst_n = 0;
      for (int i = 0; i < 2; i++) step(xr() & 1, xr() & 1, xr() & 0xff, xr() & 0x7ff, xr() & 0x7ff);
      top->rst_n = 1;
      L1.active = L2.active = false; L1.done_due = L2.done_due = 0;
    }
    for (int i = xr() % 4; i > 0; i--) idle();
    top->cfg_w0 = j.W; top->cfg_h0 = j.H;
    step(false, true, xr() & 0xff, xr() & 0x7ff, xr() & 0x7ff);    // clr0
    const int Wp = j.W + 16, Hp = j.H + 1;
    bool aborted = false;
    for (int y = 0; y < Hp && !aborted; y++) {
      for (int x = 0; x < Wp; x++) {
        const uint32_t pin = (uint32_t)y * Wp + x;
        if (j.abort_pins && pin >= j.abort_pins) { aborted = true; break; }
        while ((xr() % 100) < j.gap) idle();
        while (su1_hist[lag0]) idle();
        step(true, false, (x < j.W && y < j.H) ? j.img[(size_t)y * j.W + x] : 0, x, y);
      }
    }
    if (aborted) {
      for (int i = 0; i < j.abort_idle; i++) idle();
    } else {
      uint64_t t0 = cyc;
      while (L1.done_frame != cur_job || L2.done_frame != cur_job) {
        idle();
        if (cyc - t0 > 50000000ull) { ERR("timeout waiting for frame_done"); break; }
      }
    }
  }
  cur_job = nj - 1;
  for (int i = 0; i < 50; i++) idle();   // nothing may move after the last frame

  for (uint32_t k = 0; k < nj; k++) {
    for (Lev* L : {&L1, &L2}) {
      uint32_t n = (k < L->pix.size()) ? (uint32_t)L->pix[k].size() : 0;
      fwrite(&n, 4, 1, fo);
      if (n) fwrite(L->pix[k].data(), 1, n, fo);
    }
  }
  printf("S %llu %llu %llu %llu %llu %llu %llu\n", (unsigned long long)cyc,
         (unsigned long long)errors, (unsigned long long)pins[0], (unsigned long long)pins[1],
         (unsigned long long)pins[2], (unsigned long long)su1c, (unsigned long long)su2c);
  top->final();
  delete top;
  fclose(fo); fclose(fi);
  return errors ? 1 : 0;
}
