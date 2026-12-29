// Verilator harness for rtl/fbe_match.sv (AXI4-Stream in -> AXI4-Stream out).
//
// usage: Vmatch <in.bin> <outdir> [--seed N] [--in-stall P] [--out-stall P]
//               [--max-idle N] [+verilator+...]
//
// in.bin  : u64 n_beats, n_beats x u64 tdata, n_beats x u8 tlast  (little endian)
// outdir  : out.u64 (every m_axis beat), out_tlast.u8, out_cyc.u64 (handshake cycle per output
//           beat), in_cyc.u64 (handshake cycle per input beat), stats.txt
// Stalls  : before presenting each input beat the source idles with probability in-stall
//           (geometric gaps); m_axis_tready is low with probability out-stall each cycle.
// Checks (fatal, exit 3): m_axis tdata/tlast stable and tvalid held while tvalid && !tready;
//           no progress for --max-idle cycles (deadlock).
#include "Vfbe_match.h"
#include "verilated.h"
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <random>
#include <string>
#include <vector>

static void die(const char* m) { fprintf(stderr, "HARNESS FATAL: %s\n", m); exit(3); }

int main(int argc, char** argv) {
  if (argc < 3) { fprintf(stderr, "usage: %s in.bin outdir [opts]\n", argv[0]); return 2; }
  Verilated::commandArgs(argc, argv);
  std::string inp = argv[1], od = argv[2];
  uint64_t seed = 1, max_idle = 200000;
  double in_stall = 0.0, out_stall = 0.0;
  for (int i = 3; i < argc; i++) {
    if (!strcmp(argv[i], "--seed") && i + 1 < argc) seed = strtoull(argv[++i], 0, 0);
    else if (!strcmp(argv[i], "--in-stall") && i + 1 < argc) in_stall = atof(argv[++i]);
    else if (!strcmp(argv[i], "--out-stall") && i + 1 < argc) out_stall = atof(argv[++i]);
    else if (!strcmp(argv[i], "--max-idle") && i + 1 < argc) max_idle = strtoull(argv[++i], 0, 0);
  }
  FILE* fi = fopen(inp.c_str(), "rb");
  if (!fi) die("cannot open input");
  uint64_t n = 0;
  if (fread(&n, 8, 1, fi) != 1) die("bad input");
  std::vector<uint64_t> data(n);
  std::vector<uint8_t> last(n);
  if (n && (fread(data.data(), 8, n, fi) != n || fread(last.data(), 1, n, fi) != n)) die("short input");
  fclose(fi);
  uint64_t n_tlast_in = 0;
  for (auto t : last) n_tlast_in += t;

  std::mt19937_64 rng(seed * 0x9E3779B97F4A7C15ull + 12345);
  std::uniform_real_distribution<double> U(0.0, 1.0);

  Vfbe_match* top = new Vfbe_match;
  std::vector<uint64_t> out, out_cyc, in_cyc;
  std::vector<uint8_t> out_last;
  out.reserve(n); in_cyc.reserve(n);

  top->clk = 0; top->rst_n = 0; top->s_axis_tvalid = 0; top->s_axis_tdata = 0;
  top->s_axis_tlast = 0; top->m_axis_tready = 0;
  for (int i = 0; i < 5; i++) { top->clk = 0; top->eval(); top->clk = 1; top->eval(); }
  top->rst_n = 1;

  uint64_t ip = 0, cyc = 0, idle = 0, n_tlast_out = 0;
  uint64_t in_stall_cyc = 0, out_bp_cyc = 0;
  bool src_valid = false;
  bool prev_hold = false; uint64_t prev_data = 0; uint8_t prev_last = 0;
  while (true) {
    // source: decide whether to present the next beat (AXI: never withdraw a presented beat)
    if (!src_valid && ip < n) src_valid = !(U(rng) < in_stall);
    top->s_axis_tvalid = src_valid;
    top->s_axis_tdata = src_valid ? data[ip] : (rng() & 0xFFFFFFFFFFFFFFFFull);  // junk when idle
    top->s_axis_tlast = src_valid ? last[ip] : (rng() & 1);
    top->m_axis_tready = !(U(rng) < out_stall);
    top->clk = 0; top->eval();
    // sample handshakes before the edge
    bool in_hs = top->s_axis_tvalid && top->s_axis_tready;
    bool out_v = top->m_axis_tvalid;
    bool out_hs = out_v && top->m_axis_tready;
    if (prev_hold) {
      if (!out_v) die("m_axis_tvalid withdrawn while stalled");
      if (top->m_axis_tdata != prev_data || top->m_axis_tlast != prev_last)
        die("m_axis tdata/tlast changed while stalled");
    }
    prev_hold = out_v && !top->m_axis_tready;
    prev_data = top->m_axis_tdata; prev_last = top->m_axis_tlast;
    if (src_valid && !top->s_axis_tready) in_stall_cyc++;
    if (out_v && !top->m_axis_tready) out_bp_cyc++;
    if (out_hs) {
      out.push_back(top->m_axis_tdata); out_last.push_back(top->m_axis_tlast);
      out_cyc.push_back(cyc);
      if (top->m_axis_tlast) n_tlast_out++;
    }
    top->clk = 1; top->eval();
    cyc++;
    if (in_hs) { in_cyc.push_back(cyc - 1); ip++; src_valid = false; }
    idle = (in_hs || out_hs) ? 0 : idle + 1;
    if (ip == n && n_tlast_out == n_tlast_in) break;
    if (idle > max_idle) {
      fprintf(stderr, "deadlock: ip=%llu/%llu out=%zu footers %llu/%llu\n",
              (unsigned long long)ip, (unsigned long long)n, out.size(),
              (unsigned long long)n_tlast_out, (unsigned long long)n_tlast_in);
      die("no progress");
    }
  }
  // a few extra cycles: nothing more may come out
  for (int i = 0; i < 64; i++) {
    top->s_axis_tvalid = 0; top->m_axis_tready = 1;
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
  wr("in_cyc.u64", in_cyc.data(), 8, in_cyc.size());
  std::string sf = od + "/stats.txt";
  FILE* fs = fopen(sf.c_str(), "w");
  fprintf(fs, "cycles %llu\nbeats_in %llu\nbeats_out %zu\nin_stall_cycles %llu\nout_bp_cycles %llu\n",
          (unsigned long long)cyc, (unsigned long long)n, out.size(),
          (unsigned long long)in_stall_cyc, (unsigned long long)out_bp_cyc);
  fclose(fs);
  delete top;
  return 0;
}
