// Verilator C++ harness for haar_top.
//
// Usage: Vhaar_top <script> <out> [seed] [in_valid_pct] [out_ready_pct] [max_cycles]
//
// Script commands (one per line):
//   w <addr> <data>      AXI4-Lite write (hex or decimal)
//   r <addr>             AXI4-Lite read, prints "r <addr> <data>" to <out>
//   f <file>             queue a frame from a raw file: uint32 W, uint32 H, W*H bytes
//   wait                 run until every queued frame has produced its trailer
//   stats                wait, then dump all statistics registers ("s ..." lines)
// Output lines: "o <word> <tlast> <tuser>" for every m_axis beat, plus r/s lines.
// Video input is driven with random TVALID gaps (in_valid_pct) and the output with
// random TREADY (out_ready_pct); AXI4-Stream protocol rules are checked on both sides.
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
#include "Vhaar_top.h"
#include "verilated.h"
#if VM_COVERAGE
#include "verilated_cov.h"
#endif

static Vhaar_top *top;
static uint64_t cyc = 0;
static std::mt19937_64 rng;
static int in_pct = 100, out_pct = 100;
static uint64_t max_cycles = 4000000000ull;
static FILE *fo;

struct Pix { uint8_t d; bool sof, eol; };
static std::deque<Pix> inq;
static int frames_queued = 0, frames_done = 0, sof_accepted = 0;
static bool cur_valid = false;
static Pix cur;
// output checking
static bool prev_ovalid = false, prev_oready = false;
static uint32_t prev_odata = 0;
static int prev_olast = 0, prev_ouser = 0;
static int errors = 0;

static bool chance(int pct) { return (int)(rng() % 100) < pct; }

static void tick() {
  // drive inputs (before rising edge), sampled at the edge
  if (!cur_valid && !inq.empty() && chance(in_pct)) {
    cur = inq.front();
    inq.pop_front();
    cur_valid = true;
  }
  top->s_axis_tvalid = cur_valid;
  top->s_axis_tdata = cur.d;
  top->s_axis_tlast = cur.eol;
  top->s_axis_tuser = cur.sof;
  top->m_axis_tready = chance(out_pct);
  top->eval();
  bool in_fire = top->s_axis_tvalid && top->s_axis_tready;
  bool out_fire = top->m_axis_tvalid && top->m_axis_tready;
  // AXI-S stability check on the output: once valid, data must hold until ready
  if (prev_ovalid && !prev_oready) {
    if (!top->m_axis_tvalid || top->m_axis_tdata != prev_odata || top->m_axis_tlast != prev_olast ||
        top->m_axis_tuser != prev_ouser) {
      fprintf(stderr, "AXIS protocol violation on m_axis at cycle %llu\n", (unsigned long long)cyc);
      errors++;
    }
  }
  prev_ovalid = top->m_axis_tvalid;
  prev_oready = top->m_axis_tready;
  prev_odata = top->m_axis_tdata;
  prev_olast = top->m_axis_tlast;
  prev_ouser = top->m_axis_tuser;
  if (out_fire) {
    fprintf(fo, "o %08x %d %d\n", top->m_axis_tdata, (int)top->m_axis_tlast, (int)top->m_axis_tuser);
    if (top->m_axis_tlast) frames_done++;
  }
  top->clk = 1;
  top->eval();
  top->clk = 0;
  top->eval();
  if (in_fire) { if (cur.sof) sof_accepted++; cur_valid = false; }
  cyc++;
  if (cyc > max_cycles) {
    fprintf(stderr, "max cycles exceeded\n");
    fprintf(fo, "x timeout\n");
    fclose(fo);
    exit(3);
  }
}

static void axil_write(uint32_t a, uint32_t d) {
  top->s_axil_awaddr = a;
  top->s_axil_awvalid = 1;
  top->s_axil_wdata = d;
  top->s_axil_wstrb = 0xf;
  top->s_axil_wvalid = 1;
  top->s_axil_bready = 1;
  bool aw = false, w = false;
  int guard = 0;
  while (!(aw && w)) {
    top->eval();
    bool awf = top->s_axil_awvalid && top->s_axil_awready;
    bool wf = top->s_axil_wvalid && top->s_axil_wready;
    tick();
    if (awf) { aw = true; top->s_axil_awvalid = 0; }
    if (wf) { w = true; top->s_axil_wvalid = 0; }
    if (++guard > 1000) { fprintf(stderr, "axil write stuck\n"); exit(4); }
  }
  while (true) {
    top->eval();
    bool bf = top->s_axil_bvalid && top->s_axil_bready;
    tick();
    if (bf) break;
    if (++guard > 2000) { fprintf(stderr, "axil bresp stuck\n"); exit(4); }
  }
  top->s_axil_bready = 0;
}

static uint32_t axil_read(uint32_t a) {
  top->s_axil_araddr = a;
  top->s_axil_arvalid = 1;
  top->s_axil_rready = 1;
  int guard = 0;
  while (true) {
    top->eval();
    bool af = top->s_axil_arvalid && top->s_axil_arready;
    tick();
    if (af) break;
    if (++guard > 1000) { fprintf(stderr, "axil ar stuck\n"); exit(4); }
  }
  top->s_axil_arvalid = 0;
  uint32_t d = 0;
  while (true) {
    top->eval();
    bool rf = top->s_axil_rvalid && top->s_axil_rready;
    d = top->s_axil_rdata;
    tick();
    if (rf) break;
    if (++guard > 2000) { fprintf(stderr, "axil r stuck\n"); exit(4); }
  }
  top->s_axil_rready = 0;
  return d;
}

static void queue_frame(const std::string &path) {
  std::ifstream f(path, std::ios::binary);
  if (!f) { fprintf(stderr, "cannot open %s\n", path.c_str()); exit(2); }
  uint32_t W, H;
  f.read((char *)&W, 4);
  f.read((char *)&H, 4);
  std::vector<uint8_t> px(W * H);
  f.read((char *)px.data(), W * H);
  for (uint32_t y = 0; y < H; y++)
    for (uint32_t x = 0; x < W; x++)
      inq.push_back(Pix{px[y * W + x], x == 0 && y == 0, x == W - 1});
  frames_queued++;
}

static void wait_frames() {
  while (frames_done < frames_queued) tick();
}

int main(int argc, char **argv) {
  Verilated::commandArgs(argc, argv);
  if (argc < 3) { fprintf(stderr, "usage\n"); return 1; }
  uint64_t seed = argc > 3 ? strtoull(argv[3], 0, 0) : 1;
  if (argc > 4) in_pct = atoi(argv[4]);
  if (argc > 5) out_pct = atoi(argv[5]);
  if (argc > 6) max_cycles = strtoull(argv[6], 0, 0);
  rng.seed(seed);
  fo = fopen(argv[2], "w");
  top = new Vhaar_top;
  top->clk = 0;
  top->rst = 1;
  for (int i = 0; i < 10; i++) tick();
  top->rst = 0;
  tick();
  std::ifstream sc(argv[1]);
  std::string line;
  while (std::getline(sc, line)) {
    std::istringstream is(line);
    std::string cmd;
    is >> cmd;
    if (cmd == "w") {
      std::string a, d;
      is >> a >> d;
      axil_write(strtoul(a.c_str(), 0, 0), strtoul(d.c_str(), 0, 0));
    } else if (cmd == "r") {
      std::string a;
      is >> a;
      uint32_t addr = strtoul(a.c_str(), 0, 0);
      fprintf(fo, "r %x %x\n", addr, axil_read(addr));
    } else if (cmd == "f") {
      std::string p;
      is >> p;
      queue_frame(p);
    } else if (cmd == "b") {
      // raw beats: file of lines "<data> <sof> <eol>"; counts as one frame if expect=1
      std::string p;
      int expect = 0;
      is >> p >> expect;
      std::ifstream bf(p);
      int d, s, e;
      while (bf >> d >> s >> e) inq.push_back(Pix{(uint8_t)d, s != 0, e != 0});
      frames_queued += expect;
    } else if (cmd == "ws") {
      // wait until n SOF beats have been accepted by the DUT
      int n = 0;
      is >> n;
      while (sof_accepted < n) tick();
    } else if (cmd == "idle") {
      int n = 0;
      is >> n;
      for (int i = 0; i < n; i++) tick();
    } else if (cmd == "wait") {
      wait_frames();
    } else if (cmd == "stats") {
      wait_frames();
      fprintf(fo, "s");
      for (uint32_t a = 0x40; a < 0x80; a += 4) fprintf(fo, " %x", axil_read(a));
      for (uint32_t a = 0x80; a <= 0xE4; a += 4) fprintf(fo, " %x", axil_read(a));
      fprintf(fo, "\n");
    }
  }
  wait_frames();
  for (int i = 0; i < 20; i++) tick();
  fprintf(fo, "c %llu\n", (unsigned long long)cyc);
  fprintf(fo, "e %d\n", errors);
  fclose(fo);
#if VM_COVERAGE
  if (getenv("COV_FILE")) VerilatedCov::write(getenv("COV_FILE"));
#endif
  top->final();
  delete top;
  return errors ? 1 : 0;
}
