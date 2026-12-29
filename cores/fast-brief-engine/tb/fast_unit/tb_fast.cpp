// Verilator harness for fbe_fast_nms (pin-domain interface).
//
// usage: tb_fast <frames.bin> <out.txt>
//
// frames.bin (little endian):
//   "FBF1", u32 nframes
//   per frame: u16 W, u16 H, u8 t, u8 nms, u8 clr_mode, u8 gap_pct, u32 gap_seed,
//              u32 abort_pins, W*H bytes (row-major)
//   clr_mode: 0 = no clr, 1 = clr pulse in an idle cycle before the frame,
//             2 = clr together with the adv of pin 0,
//             3 = rst_n low for 2 cycles (junk inputs, adv toggling) before the frame.
//   abort_pins: 0 = full frame; N > 0 = feed only pins 0..N-1, then (after a few
//             idle cycles) pulse clr in an idle cycle -- an aborted frame.
//   gap_pct : probability (percent) of an idle (adv=0) cycle before each pin.
//             Idle cycles drive random junk on pix/px/py.
//
// out.txt: one line per sampled keypoint "K frame pin x y score", plus
//          "F frame npins ncycles" per frame and a final "E hold_violations".
#include "Vfbe_fast_nms.h"
#include "verilated.h"
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <vector>

static uint32_t rng_state;
static uint32_t xr() {  // xorshift32
  uint32_t x = rng_state;
  x ^= x << 13; x ^= x >> 17; x ^= x << 5;
  return rng_state = x;
}

int main(int argc, char** argv) {
  if (argc < 3) { fprintf(stderr, "usage: %s frames.bin out.txt\n", argv[0]); return 2; }
  Verilated::commandArgs(argc, argv);
  FILE* fi = fopen(argv[1], "rb");
  FILE* fo = fopen(argv[2], "w");
  if (!fi || !fo) { perror("open"); return 2; }
  char magic[4]; uint32_t nfr;
  if (fread(magic, 1, 4, fi) != 4 || fread(&nfr, 4, 1, fi) != 1) return 2;

  Vfbe_fast_nms* top = new Vfbe_fast_nms;
  uint64_t hold_viol = 0;
  auto tick = [&]() {
    top->clk = 0; top->eval();
    top->clk = 1; top->eval();
  };

  // reset
  top->rst_n = 0; top->clr = 0; top->adv = 0; top->pix = 0; top->px = 0; top->py = 0;
  top->cfg_w = 7; top->cfg_h = 7; top->cfg_t = 0; top->cfg_nms = 0;
  for (int i = 0; i < 4; i++) tick();
  top->rst_n = 1;
  tick();

  std::vector<uint8_t> img;
  for (uint32_t f = 0; f < nfr; f++) {
    uint16_t W, H; uint8_t t, nms, clr_mode, gap_pct; uint32_t gseed, abort_pins;
    if (fread(&W, 2, 1, fi) != 1 || fread(&H, 2, 1, fi) != 1 || fread(&t, 1, 1, fi) != 1 ||
        fread(&nms, 1, 1, fi) != 1 || fread(&clr_mode, 1, 1, fi) != 1 ||
        fread(&gap_pct, 1, 1, fi) != 1 || fread(&gseed, 4, 1, fi) != 1 ||
        fread(&abort_pins, 4, 1, fi) != 1) return 3;
    img.resize((size_t)W * H);
    if (fread(img.data(), 1, img.size(), fi) != img.size()) return 3;
    rng_state = gseed ? gseed : 0x12345678u;

    const int Wp = W + 16, Hp = H + 1;
    top->cfg_w = W; top->cfg_h = H; top->cfg_t = t; top->cfg_nms = nms;
    uint64_t ncyc = 0;

    if (clr_mode == 1) {
      top->adv = 0; top->clr = 1;
      top->pix = xr() & 0xff; top->px = xr() & 0x7ff; top->py = xr() & 0x7ff;
      tick(); ncyc++;
      top->clr = 0;
    } else if (clr_mode == 3) {
      top->rst_n = 0; top->clr = 0;
      for (int i = 0; i < 2; i++) {
        top->adv = xr() & 1;
        top->pix = xr() & 0xff; top->px = xr() & 0x7ff; top->py = xr() & 0x7ff;
        tick(); ncyc++;
      }
      top->rst_n = 1;
    }
    bool aborted = false;
    for (int y = 0; y < Hp && !aborted; y++) {
      for (int x = 0; x < Wp; x++) {
        const uint32_t pin = (uint32_t)y * Wp + x;
        if (abort_pins && pin >= abort_pins) {
          // abort: stop feeding, a few idle cycles, then a clr pulse
          top->adv = 0; top->clr = 0;
          for (int i = 0; i < 3; i++) { tick(); ncyc++; }
          top->clr = 1; tick(); ncyc++; top->clr = 0;
          aborted = true;
          break;
        }
        // idle cycles: outputs must hold (registers update only on adv)
        while ((xr() % 100) < gap_pct) {
          top->adv = 0; top->clr = 0;
          top->pix = xr() & 0xff; top->px = xr() & 0x7ff; top->py = xr() & 0x7ff;
          top->clk = 0; top->eval();
          uint32_t v = top->kp_valid, a = top->kp_x, b = top->kp_y, c = top->kp_score;
          top->clk = 1; top->eval();
          top->clk = 0; top->eval();
          if (v != top->kp_valid || a != top->kp_x || b != top->kp_y || c != top->kp_score)
            hold_viol++;
          ncyc++;
        }
        top->adv = 1;
        top->clr = (clr_mode == 2 && pin == 0) ? 1 : 0;
        top->pix = (x < W && y < H) ? img[(size_t)y * W + x] : 0;
        top->px = x; top->py = y;
        top->clk = 0; top->eval();
        // sample the registered outputs at this adv cycle -> presented at `pin`
        if (top->kp_valid)
          fprintf(fo, "K %u %u %u %u %u\n", f, pin, (unsigned)top->kp_x, (unsigned)top->kp_y,
                  (unsigned)top->kp_score);
        top->clk = 1; top->eval();
        ncyc++;
      }
    }
    top->clr = 0;
    fprintf(fo, "F %u %u %llu\n", f, aborted ? abort_pins : (unsigned)(Wp * Hp),
            (unsigned long long)ncyc);
  }
  fprintf(fo, "E %llu\n", (unsigned long long)hold_viol);
  top->final();
  delete top;
  fclose(fo);
  fclose(fi);
  return 0;
}
