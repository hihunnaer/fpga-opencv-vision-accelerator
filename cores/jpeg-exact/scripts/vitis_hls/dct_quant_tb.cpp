// =============================================================================
//  NOT RUN - to be executed on a Vivado host (Vivado 2024.1); not executed in this project
//  (as the Vitis HLS csim/cosim testbench; it IS built and run with g++ here, see run_hls.tcl)
// =============================================================================
// C testbench for dct_quant: reads golden vectors written by
// `python scripts/gen_sv_vectors.py --hls` (golden/jpeg_ref.py fdct_blocks + quantize) and
// compares every coefficient. Exit 0 = pass.
//   vector file: one block per line: 64 samples, 64 Q values, 64 expected coefficients
#include <cstdio>
#include <cstdlib>

#include "dct_quant.h"

int main(int argc, char **argv) {
  const char *path = argc > 1 ? argv[1] : "dct_quant_vectors.txt";
  FILE *f = fopen(path, "r");
  if (!f) {
    fprintf(stderr, "cannot open %s\n", path);
    return 2;
  }
  int blocks = 0, errors = 0;
  while (true) {
    int16_t in[64], exp[64], out[64];
    uint8_t qt[64];
    int v, ok = 1;
    for (int i = 0; i < 64 && ok; ++i) { ok = fscanf(f, "%d", &v) == 1; in[i] = (int16_t)v; }
    for (int i = 0; i < 64 && ok; ++i) { ok = fscanf(f, "%d", &v) == 1; qt[i] = (uint8_t)v; }
    for (int i = 0; i < 64 && ok; ++i) { ok = fscanf(f, "%d", &v) == 1; exp[i] = (int16_t)v; }
    if (!ok) break;
    dct_quant(in, qt, out);
    for (int i = 0; i < 64; ++i) {
      if (out[i] != exp[i]) {
        if (errors < 10) printf("block %d coef %d: got %d expected %d\n", blocks, i, out[i], exp[i]);
        ++errors;
      }
    }
    ++blocks;
  }
  fclose(f);
  printf("dct_quant_tb: %d blocks, %d mismatches -> %s\n", blocks, errors,
         (errors == 0 && blocks > 0) ? "PASS" : "FAIL");
  return (errors == 0 && blocks > 0) ? 0 : 1;
}
