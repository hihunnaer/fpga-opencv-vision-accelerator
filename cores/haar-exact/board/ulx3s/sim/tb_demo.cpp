// Verilator testbench for haar_demo (the board-independent part of the ULX3S demo).
//   * clocks as the PLL makes them: 125 MHz (8 ns), 50 MHz (20 ns), 25 MHz (40 ns), aligned at t=0
//   * logs every completed CSR write of the configuration sequencer  -> <out>/writes.txt
//   * logs every detection record leaving haar_top                    -> <out>/records.txt
//   * deserializes the TMDS lanes exactly as the ODDRX1F would send them (D0 then D1 per
//     125 MHz cycle, LSB first), finds the 10-bit word alignment from control tokens, decodes
//     TMDS (DVI 1.0 3.2.2 inverse) and checks the 800x525 raster / sync pulse geometry;
//     the first complete video frame that shows a finished overlay bank is written as
//     <out>/frame.ppm                                                 (checked by check_sim.py)
// usage: Vhaar_demo <outdir> [max_ms] [det_frames]
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <vector>
#include <string>
#include "Vhaar_demo.h"
#include "verilated.h"

// TMDS decode; returns -1..-4 for control tokens (c = -1 - code), 0..255 for data
static int tmds_decode(unsigned w) {
  switch (w) {
    case 0x354: return -1;   // 1101010100  c=00
    case 0x0AB: return -2;   // 0010101011  c=01
    case 0x154: return -3;   // 0101010100  c=10
    case 0x2AB: return -4;   // 1010101011  c=11
  }
  unsigned d = w & 0xff;
  if (w & 0x200) d = ~d & 0xff;
  unsigned o = d & 1;
  for (int i = 1; i < 8; i++) {
    unsigned b = ((d >> i) & 1) ^ ((d >> (i - 1)) & 1);
    if (!(w & 0x100)) b ^= 1;
    o |= b << i;
  }
  return (int)o;
}

int main(int argc, char **argv) {
  Verilated::commandArgs(argc, argv);
  std::string out = argc > 1 ? argv[1] : ".";
  double max_ms = argc > 2 ? atof(argv[2]) : 200.0;
  int want_det = argc > 3 ? atoi(argv[3]) : 2;
  FILE *fw = fopen((out + "/writes.txt").c_str(), "w");
  FILE *fr = fopen((out + "/records.txt").c_str(), "w");
  FILE *fl = fopen((out + "/sim_log.txt").c_str(), "w");
  if (!fw || !fr || !fl) { fprintf(stderr, "cannot open outputs in %s\n", out.c_str()); return 2; }

  Vhaar_demo *top = new Vhaar_demo;
  top->clk25 = 0; top->clk50 = 0; top->clk125 = 0; top->arst = 1;
  top->eval();

  // TMDS deserializer state
  unsigned long long fast_cyc = 0;
  unsigned win[4] = {0, 0, 0, 0};
  long hits[5] = {0, 0, 0, 0, 0};
  int phase = -1;
  // raster decode state
  int x = 0, y = -1, prev_vs = 1, prev_de = 0;
  long hs_pulses = 0, words_in_line = 0, line_len_err = 0, de_len_err = 0, de_run = 0;
  long vs_frames = 0;
  int capturing = 0, captured = 0, cap_lines = 0;
  std::vector<unsigned char> img(640 * 480 * 3, 0);
  long nwr = 0, nrec = 0, ntrail = 0;
  int prev_cfg_done = 0;
  long long t = 0;                       // ns
  const long long tmax = (long long)(max_ms * 1e6);
  long long t_cfg = -1, t_first_trailer = -1;

  for (t = 2; t <= tmax; t += 2) {
    bool e125 = (t % 4) == 0, e50 = (t % 10) == 0, e25 = (t % 20) == 0;
    if (!e125 && !e50 && !e25) continue;
    bool r125 = false, r50 = false;
    if (e125) { top->clk125 = !top->clk125; r125 = top->clk125; }
    if (e50)  { top->clk50 = !top->clk50;   r50 = top->clk50; }
    if (e25)  { top->clk25 = !top->clk25; }
    if (t == 400) top->arst = 0;
    top->eval();

    if (r50) {
      if (top->dbg_wr) { fprintf(fw, "%05x %08x\n", top->dbg_wr_addr, top->dbg_wr_data); nwr++; }
      if (top->dbg_rec) {
        fprintf(fr, "%08x\n", top->dbg_rec_data); nrec++;
        if (top->dbg_rec_data >> 31) {
          ntrail++;
          fprintf(fl, "t=%.3f ms: trailer %ld, %u window records\n", t / 1e6, ntrail,
                  top->dbg_rec_data & 0xffffff);
          if (t_first_trailer < 0) t_first_trailer = t;
        }
      }
      if (top->dbg_cfg_done && !prev_cfg_done) {
        t_cfg = t;
        fprintf(fl, "t=%.3f ms: configuration sequencer done, %ld CSR writes\n", t / 1e6, nwr);
      }
      prev_cfg_done = top->dbg_cfg_done;
    }

    if (r125) {
      // registered serializer outputs = ODDRX1F inputs; D0 is sent first
      for (int l = 0; l < 4; l++) {
        unsigned b0 = (top->tmds_d0 >> l) & 1, b1 = (top->tmds_d1 >> l) & 1;
        win[l] = ((win[l] >> 2) | (b0 << 8) | (b1 << 9)) & 0x3ff;
      }
      fast_cyc++;
      int p = (int)(fast_cyc % 5);
      if (phase < 0) {
        if (tmds_decode(win[0]) < 0 && win[3] == 0x01f) hits[p]++;
        if (fast_cyc == 20000) {
          int best = 0;
          for (int k = 1; k < 5; k++) if (hits[k] > hits[best]) best = k;
          phase = best;
          fprintf(fl, "TMDS word alignment: phase %d (%ld control-token words with clock-lane 0000011111)\n",
                  phase, hits[best]);
        }
      } else if (p == phase) {
        if (win[3] != 0x01f) { fprintf(fl, "ERROR clock lane word %03x\n", win[3]); }
        int b = tmds_decode(win[0]), g = tmds_decode(win[1]), r = tmds_decode(win[2]);
        int de = b >= 0;
        int hs = 1, vs = 1;
        if (!de) { int c = -1 - b; hs = c & 1; vs = (c >> 1) & 1; }
        if ((b >= 0) != (g >= 0) || (b >= 0) != (r >= 0)) fprintf(fl, "ERROR lanes disagree on DE\n");
        words_in_line++;
        // line boundary = hsync falling edge
        static int prev_hs = 1;
        if (!de && prev_hs && !hs) {
          hs_pulses++;
          if (hs_pulses > 2 && words_in_line != 800) line_len_err++;
          words_in_line = 0;
        }
        prev_hs = de ? prev_hs : hs;
        if (!de && prev_vs && !vs) {      // vsync start (line 490)
          vs_frames++;
          if (capturing) { captured = 1; }
          if (!captured && top->dbg_disp_bank && top->dbg_frames >= 1 && vs_frames >= 2) {
            capturing = 1; y = -1; cap_lines = 0;
            fprintf(fl, "t=%.3f ms: capturing the next video frame (overlay of detector frame %d)\n",
                    t / 1e6, top->dbg_frames);
          }
        }
        if (!de) prev_vs = vs;
        if (de && !prev_de) { y++; x = 0; de_run = 0; if (capturing && !captured) cap_lines++; }
        if (!de && prev_de && de_run != 640) de_len_err++;
        if (de) {
          if (capturing && !captured && y >= 0 && y < 480 && x < 640) {
            unsigned char *px = &img[(y * 640 + x) * 3];
            px[0] = r; px[1] = g; px[2] = b;
          }
          x++; de_run++;
        }
        prev_de = de;
      }
    }
    if (captured && ntrail >= want_det) break;
  }
  fprintf(fl, "end t=%.3f ms: %ld CSR writes, %ld records, %ld trailers, %ld vsyncs, %ld hsyncs, "
              "line-length errors %ld, DE-run errors %ld, captured %d (%d lines)\n",
          t / 1e6, nwr, nrec, ntrail, vs_frames, hs_pulses, line_len_err, de_len_err, captured, cap_lines);
  fprintf(fl, "t_cfg_done_ms %.3f t_first_trailer_ms %.3f\n", t_cfg / 1e6, t_first_trailer / 1e6);
  if (captured) {
    FILE *fp = fopen((out + "/frame.ppm").c_str(), "wb");
    fprintf(fp, "P6\n640 480\n255\n");
    fwrite(img.data(), 1, img.size(), fp);
    fclose(fp);
  }
  fclose(fw); fclose(fr); fclose(fl);
  top->final();
  delete top;
  return (captured && ntrail >= want_det && line_len_err == 0 && de_len_err == 0) ? 0 : 1;
}
