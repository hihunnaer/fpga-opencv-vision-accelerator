// Self-checking unit testbench for haar_engine (Verilator).
//
// Usage: Vtb_engine <vectors> <rom_hex> [seed] [rom_lat_max] [kill_pct] [summary_out]
//
// Vectors come from tests/unit/engine_vectors.py (golden model).  The harness models
//   * the integral band memory: 32 slots x ROWLEN entries of 18 bit, NCOPY identical copies,
//     each with ports A (index 2c) and B (2c+1); registered read, data for the address
//     presented in cycle t is visible in cycle t+1 (haar_ram_rw_r).  band_stall in cycle t
//     means the producer writes port A in cycle t+1: port A then returns garbage;
//   * the cascade ROM port: random rom_gnt; rvalid/rdata exactly one cycle after a granted
//     request (haar_rom_arb contract), or with rom_lat_max > 1 an in-order response latency
//     of 1..rom_lat_max cycles (stress mode: exercises the response-drop path after a flush);
//   * random band_stall, random gaps between windows, random kill injection.
// Each window is placed at a random x in [0, ROWLEN-25] and slot base in [0, 31] of a
// 25-row integral strip of a random background (values mod 2^18, with random per-row and
// per-column offsets that cancel in every rectangle sum).
// Checks: rep_s0_v / rep_s0_rej / rep_done_v / rep_pass / rep_exit / rep_tag against the
// vectors, exactly one done report per non-killed window, exactly one s0 report per
// non-killed window (at most one for a killed one, never after the kill), busy / cur_tag
// behaviour, no reports or ROM requests while idle, ROM address range.
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <cstring>
#include <deque>
#include <random>
#include <string>
#include <vector>
#include <fstream>
#include <sstream>
#include "Vhaar_engine.h"
#include "verilated.h"
#if VM_COVERAGE
#include "verilated_cov.h"
#endif

#ifndef NCOPY
#define NCOPY 1
#endif
static const int ROWLEN = 321, BAW = 14, NSLOT = 32, NSTUMPS = 2913, WIN = 24;
static const uint32_t M18 = (1u << 18) - 1;

struct Vec {
  int id, max_stages, s0rej, pass, exit;
  uint32_t vnf;
  uint64_t nf;
  std::string cat;
  int px[WIN][WIN];
};

static Vhaar_engine *top;
static std::mt19937_64 rng;
static uint64_t cyc = 0;
static int errors = 0;
static std::vector<uint32_t> rom;       // NSTUMPS * 5 words
static std::vector<uint32_t> mem;       // NSLOT * ROWLEN

static uint32_t rnd(uint32_t n) { return (uint32_t)(rng() % n); }
static bool chance(int pct) { return (int)rnd(100) < pct; }

#define ERR(...) do { if (errors < 30) { fprintf(stderr, "ERROR cycle %llu: ", (unsigned long long)cyc); \
  fprintf(stderr, __VA_ARGS__); fprintf(stderr, "\n"); } errors++; } while (0)

// ---- assignment of wide / narrow signals from 32-bit word arrays
static void put(CData &d, const uint32_t *w) { d = (CData)w[0]; }
static void put(SData &d, const uint32_t *w) { d = (SData)w[0]; }
static void put(IData &d, const uint32_t *w) { d = w[0]; }
static void put(QData &d, const uint32_t *w) { d = (QData)w[0] | ((QData)w[1] << 32); }
template <std::size_t N> static void put(VlWide<N> &d, const uint32_t *w) {
  for (std::size_t i = 0; i < N; i++) d[i] = w[i];
}
static void setbits(uint32_t *w, int lsb, int width, uint32_t v) {
  for (int b = 0; b < width; b++) {
    int k = lsb + b;
    if ((v >> b) & 1) w[k / 32] |= 1u << (k % 32);
    else w[k / 32] &= ~(1u << (k % 32));
  }
}

static void load_rom(const char *path) {
  std::ifstream f(path);
  if (!f) { fprintf(stderr, "cannot open %s\n", path); exit(2); }
  std::string line;
  while (std::getline(f, line)) {
    if (line.size() >= 2 && line[0] == '/' && line[1] == '/') continue;
    std::string h;
    for (char c : line) if (isxdigit((unsigned char)c)) h += c;
    if (h.empty()) continue;
    uint32_t w[5] = {0, 0, 0, 0, 0};
    int nb = 0;
    for (int i = (int)h.size() - 1; i >= 0 && nb < 160; i--, nb += 4) {
      char c = h[i];
      uint32_t v = (c <= '9') ? c - '0' : (tolower(c) - 'a' + 10);
      w[nb / 32] |= v << (nb % 32);
    }
    w[4] &= 0x7fffffffu;   // 159-bit word
    for (int i = 0; i < 5; i++) rom.push_back(w[i]);
  }
  if (rom.size() != (size_t)NSTUMPS * 5) {
    fprintf(stderr, "ROM: %zu words, expected %d\n", rom.size() / 5, NSTUMPS);
    exit(2);
  }
}

static std::vector<Vec> load_vectors(const char *path) {
  std::ifstream f(path);
  if (!f) { fprintf(stderr, "cannot open %s\n", path); exit(2); }
  std::vector<Vec> v;
  std::string line;
  while (std::getline(f, line)) {
    std::istringstream is(line);
    std::string k;
    is >> k;
    if (k == "W") {
      Vec x;
      std::string vh;
      is >> x.id >> x.cat >> x.max_stages >> vh >> x.s0rej >> x.pass >> x.exit >> x.nf;
      x.vnf = (uint32_t)strtoul(vh.c_str(), 0, 16);
      v.push_back(x);
    } else if (k == "I") {
      if (v.empty()) { fprintf(stderr, "I before W\n"); exit(2); }
      static int64_t I[WIN + 1][WIN + 1];
      for (int r = 0; r <= WIN; r++)
        for (int c = 0; c <= WIN; c++) is >> I[r][c];
      if (!is) { fprintf(stderr, "short I line\n"); exit(2); }
      Vec &x = v.back();
      for (int r = 0; r < WIN; r++)
        for (int c = 0; c < WIN; c++) {
          int64_t p = I[r + 1][c + 1] - I[r][c + 1] - I[r + 1][c] + I[r][c];
          if (p < 0 || p > 255 || I[0][c] != 0 || I[r][0] != 0) { fprintf(stderr, "bad integral, window %d\n", x.id); exit(2); }
          x.px[r][c] = (int)p;
        }
      // cross-check nf of the inner 22x22 region
      int64_t s = I[23][23] - I[1][23] - I[23][1] + I[1][1], q = 0;
      for (int r = 1; r < 23; r++)
        for (int c = 1; c < 23; c++) q += (int64_t)x.px[r][c] * x.px[r][c];
      if ((uint64_t)(484 * q - s * s) != x.nf) { fprintf(stderr, "nf mismatch, window %d\n", x.id); exit(2); }
    }
  }
  return v;
}

// integral band for one window: background strip, window at column wx, rows at slots g..g+24
static void build_band(const Vec &v, int wx, int g) {
  static int pix[WIN][ROWLEN - 1];
  for (int r = 0; r < WIN; r++)
    for (int c = 0; c < ROWLEN - 1; c++) pix[r][c] = (int)rnd(256);
  for (int r = 0; r < WIN; r++)
    for (int c = 0; c < WIN; c++) pix[r][wx + c] = v.px[r][c];
  for (auto &m : mem) m = (uint32_t)rng() & M18;      // slots not in the strip: garbage
  std::vector<uint32_t> T(ROWLEN);
  for (auto &t : T) t = (uint32_t)rng();
  std::vector<uint32_t> colsum(ROWLEN, 0);               // integral of the rows above
  for (int r = 0; r <= WIN; r++) {
    uint32_t R = (uint32_t)rng();
    int slot = (g + r) % NSLOT;
    // colsum[c] = sum of the strip pixels in rows < r, cols < c
    for (int c = 0; c < ROWLEN; c++) mem[slot * ROWLEN + c] = (R + T[c] + colsum[c]) & M18;
    if (r < WIN) {
      uint32_t acc = 0;
      for (int c = 1; c < ROWLEN; c++) {
        acc += pix[r][c - 1];
        colsum[c] += acc;
      }
    }
  }
}

// ---- simulation
struct Resp { uint64_t t; uint32_t addr; };
static std::deque<Resp> rq;
static int rom_lat_max = 1;
static int gnt_pct = 100, stall_pct = 0;
static bool stall_d1 = false;
static uint64_t last_resp_t = 0;
static uint64_t stat_grant = 0, stat_rvalid = 0, stat_stall = 0;

struct Win {
  bool active = false;
  int vi = -1, tag = 0;
  bool s0 = false, done = false, killed = false;
  uint64_t start_cyc = 0, kill_at = UINT64_MAX;
  int kill_mode = 0;       // 0 none, 1 at kill_at, 2 when s0 reported, 3 when done reported
};

static void edge(uint64_t baddr_pre) {
  top->clk = 1;
  top->eval();
  top->clk = 0;
  // RAM: data for the address presented before this edge
  uint32_t w[3] = {0, 0, 0};
  for (int p = 0; p < 2 * NCOPY; p++) {
    uint32_t a = (uint32_t)((baddr_pre >> (p * BAW)) & ((1u << BAW) - 1));
    uint32_t d;
    if ((p % 2 == 0) && stall_d1) d = (uint32_t)rng() & M18;        // port A was writing
    else if (a < (uint32_t)(NSLOT * ROWLEN)) d = mem[a];
    else d = (uint32_t)rng() & M18;   // b_addr of a unit that is not issued may be anything
    setbits(w, p * 18, 18, d);
  }
  put(top->b_data, w);
  top->eval();
  cyc++;
}

int main(int argc, char **argv) {
  Verilated::commandArgs(argc, argv);
  if (argc < 3) { fprintf(stderr, "usage: Vtb_engine <vectors> <rom_hex> [seed] [rom_lat_max] [kill_pct] [summary]\n"); return 2; }
  uint64_t seed = argc > 3 ? strtoull(argv[3], 0, 0) : 1;
  rom_lat_max = argc > 4 ? atoi(argv[4]) : 1;
  int kill_pct = argc > 5 ? atoi(argv[5]) : 12;
  const char *summ = argc > 6 ? argv[6] : nullptr;
  rng.seed(seed);
  load_rom(argv[2]);
  std::vector<Vec> vec = load_vectors(argv[1]);
  mem.assign(NSLOT * ROWLEN, 0);

  top = new Vhaar_engine;
  top->clk = 0;
  top->rst = 1;
  top->start = 0;
  top->kill = 0;
  top->max_stages = 25;
  top->rom_gnt = 0;
  top->rom_rvalid = 0;
  top->band_stall = 0;
  for (int i = 0; i < 5; i++) { top->eval(); edge(0); }
  top->rst = 0;

  Win w;
  size_t next = 0;
  int gap = 0;
  int tagc = 0;
  uint64_t n_done = 0, n_s0 = 0, n_killed = 0, n_kill_req = 0, n_pass = 0, n_kill_done = 0;
  uint64_t n_mismatch = 0, n_windows_checked = 0, kill_after_s0 = 0;
  uint64_t lat_hist[8] = {0};
  const uint64_t WIN_TIMEOUT = 400000;

  while (next < vec.size() || w.active) {
    // ------------------------------------------------ drive inputs for this cycle
    bool start = false, kill = false;
    top->eval();
    if (!w.active) {
      if (gap > 0) gap--;
      else if (next < vec.size()) {
        if (top->busy) ERR("busy while no window is active");
        const Vec &v = vec[next];
        int wx = (int)rnd(ROWLEN - WIN);        // 0..296
        int g = (int)rnd(NSLOT);
        build_band(v, wx, g);
        w = Win();
        w.active = true;
        w.vi = (int)next++;
        w.tag = tagc;
        tagc = (tagc + 1) & 63;
        w.start_cyc = cyc;
        if (chance(kill_pct)) {
          int m = (int)rnd(10);
          if (m < 6) {
            w.kill_mode = 1;
            static const uint32_t span[4] = {5, 50, 500, 5000};
            w.kill_at = cyc + 1 + rnd(span[rnd(4)]);
          } else if (m < 8) w.kill_mode = 2;
          else w.kill_mode = 3;
          n_kill_req++;
        }
        static const int gp[6] = {100, 100, 90, 60, 30, 10};
        static const int sp[5] = {0, 0, 5, 20, 50};
        gnt_pct = gp[rnd(6)];
        stall_pct = sp[rnd(5)];
        if (getenv("TB_GNT")) gnt_pct = atoi(getenv("TB_GNT"));        // debug overrides
        if (getenv("TB_STALL")) stall_pct = atoi(getenv("TB_STALL"));
        start = true;
        top->start_tag = w.tag;
        top->start_x = wx;
        top->start_g = (uint16_t)((rng() & 0xffe0) | g);
        top->start_vnf = v.vnf;
        top->max_stages = v.max_stages;
      }
    }
    top->start = start;
    bool bstall = chance(stall_pct);
    top->band_stall = bstall;
    top->rom_gnt = chance(gnt_pct);
    uint32_t rd[5];
    for (int i = 0; i < 5; i++) rd[i] = (uint32_t)rng();
    rd[4] &= 0x7fffffffu;
    bool rv = !rq.empty() && rq.front().t == cyc;
    if (rv) {
      memcpy(rd, &rom[rq.front().addr * 5], sizeof rd);
      rq.pop_front();
      stat_rvalid++;
    }
    if (!rq.empty() && rq.front().t <= cyc) ERR("internal: ROM response queue out of order");
    top->rom_rvalid = rv;
    put(top->rom_rdata, rd);
    top->kill = 0;
    top->eval();
    if (w.active && !start) {
      if (w.kill_mode == 1 && cyc == w.kill_at) kill = true;
      if (w.kill_mode == 2 && top->rep_s0_v && !top->rep_done_v) kill = true;
      if (w.kill_mode == 3 && top->rep_done_v) kill = true;
    }
    if (kill) {
      top->kill = 1;
      top->eval();
    }

    // ------------------------------------------------ check outputs
    if (w.active && !start) {
      if (!top->busy) ERR("window %d: busy low while active", vec[w.vi].id);
      if (top->cur_tag != (unsigned)w.tag) ERR("window %d: cur_tag %d expected %d", vec[w.vi].id, top->cur_tag, w.tag);
    } else if (top->busy) {
      ERR("busy high while idle");
    }
    if (top->rom_req) {
      if (!top->busy) ERR("rom_req while not busy");
      if (top->rom_addr >= NSTUMPS) ERR("rom_addr %u out of range", top->rom_addr);
      if (top->rom_gnt) {
        uint64_t lat = 1 + rnd(rom_lat_max);
        uint64_t t = cyc + lat;
        if (t <= last_resp_t) t = last_resp_t + 1;
        last_resp_t = t;
        lat_hist[std::min<uint64_t>(t - cyc, 7)]++;
        rq.push_back(Resp{t, (uint32_t)top->rom_addr});
        stat_grant++;
      }
    }
    if (bstall && top->busy) stat_stall++;
    bool ended = false;
    if (top->rep_s0_v || top->rep_done_v) {
      if (!w.active || start) {
        ERR("report while no window is active (s0_v=%d done_v=%d tag=%d)", top->rep_s0_v, top->rep_done_v, top->rep_tag);
        n_mismatch++;
      } else {
        const Vec &v = vec[w.vi];
        if (top->rep_tag != (unsigned)w.tag) { ERR("window %d: rep_tag %d expected %d", v.id, top->rep_tag, w.tag); n_mismatch++; }
        if (top->rep_s0_v) {
          n_s0++;
          if (w.s0) { ERR("window %d: second s0 report", v.id); n_mismatch++; }
          if (top->rep_s0_rej != (unsigned)v.s0rej) {
            ERR("window %d (%s): s0_rej %d expected %d", v.id, v.cat.c_str(), top->rep_s0_rej, v.s0rej);
            n_mismatch++;
          }
          w.s0 = true;
        }
        if (top->rep_done_v) {
          n_done++;
          if (!w.s0) { ERR("window %d: done report before s0 report", v.id); n_mismatch++; }
          if (top->rep_pass != (unsigned)v.pass || top->rep_exit != (unsigned)v.exit) {
            ERR("window %d (%s, max_stages %d, nf %llu): pass %d exit %d expected pass %d exit %d (start cycle %llu)",
                v.id, v.cat.c_str(), v.max_stages, (unsigned long long)v.nf, top->rep_pass, top->rep_exit,
                v.pass, v.exit, (unsigned long long)w.start_cyc);
            n_mismatch++;
          }
          if (v.pass) n_pass++;
          w.done = true;
          if (kill) n_kill_done++;
          ended = true;
        }
      }
    }
    if (kill && !w.done) {
      w.killed = true;
      n_killed++;
      if (w.s0) kill_after_s0++;
      ended = true;
    }
    if (w.active && !ended && cyc - w.start_cyc > WIN_TIMEOUT) {
      ERR("window %d: timeout", vec[w.vi].id);
      n_mismatch++;
      ended = true;
      top->kill = 1;
      top->eval();
    }
    if (ended) {
      n_windows_checked++;
      w.active = false;
      uint32_t r = rnd(10);
      gap = r < 4 ? 0 : (r < 8 ? 1 + (int)rnd(3) : 4 + (int)rnd(37));
    }
    // band_stall in this cycle = port A writes in the NEXT cycle: the read at this edge is
    // clobbered only if band_stall was high in the previous cycle (stall_d1)
    edge((uint64_t)top->b_addr);
    stall_d1 = bstall;
    if (errors > 1000) break;
  }
  // drain: no report may appear after the last window
  for (int i = 0; i < 40; i++) {
    top->start = 0; top->kill = 0; top->rom_gnt = 1; top->band_stall = 0;
    bool rv = !rq.empty() && rq.front().t == cyc;
    if (rv) rq.pop_front();
    top->rom_rvalid = rv;
    top->eval();
    if (top->rep_s0_v || top->rep_done_v) ERR("report after the last window");
    if (top->busy || top->rom_req) ERR("busy/rom_req after the last window");
    stall_d1 = false;
    edge((uint64_t)top->b_addr);
  }
  uint64_t expect_done = vec.size() - n_killed;
  if (n_done != expect_done) ERR("done reports %llu, expected %llu", (unsigned long long)n_done, (unsigned long long)expect_done);
  if (n_s0 < expect_done) ERR("s0 reports %llu < non-killed windows %llu", (unsigned long long)n_s0, (unsigned long long)expect_done);

  char buf[1024];
  snprintf(buf, sizeof buf,
           "tb_engine NCOPY=%d seed=%llu rom_lat_max=%d: windows %zu, done %llu (pass %llu), s0 %llu, killed %llu "
           "(kill requested %llu, killed after s0 %llu, kill same cycle as done %llu), mismatches %llu, errors %d, "
           "cycles %llu, rom grants %llu (latency hist 1:%llu 2:%llu 3:%llu), stalls %llu",
           NCOPY, (unsigned long long)seed, rom_lat_max, vec.size(), (unsigned long long)n_done,
           (unsigned long long)n_pass, (unsigned long long)n_s0, (unsigned long long)n_killed,
           (unsigned long long)n_kill_req, (unsigned long long)kill_after_s0, (unsigned long long)n_kill_done,
           (unsigned long long)n_mismatch, errors, (unsigned long long)cyc, (unsigned long long)stat_grant,
           (unsigned long long)lat_hist[1], (unsigned long long)lat_hist[2], (unsigned long long)lat_hist[3],
           (unsigned long long)stat_stall);
  printf("%s\n%s\n", buf, errors ? "FAIL" : "PASS");
  if (summ) {
    FILE *f = fopen(summ, "w");
    if (f) {
      fprintf(f, "windows=%zu done=%llu pass=%llu s0=%llu killed=%llu mismatches=%llu errors=%d cycles=%llu\n",
              vec.size(), (unsigned long long)n_done, (unsigned long long)n_pass, (unsigned long long)n_s0,
              (unsigned long long)n_killed, (unsigned long long)n_mismatch, errors, (unsigned long long)cyc);
      fclose(f);
    }
  }
#if VM_COVERAGE
  if (getenv("COV_FILE")) VerilatedCov::write(getenv("COV_FILE"));
#endif
  top->final();
  delete top;
  return errors ? 1 : 0;
}
