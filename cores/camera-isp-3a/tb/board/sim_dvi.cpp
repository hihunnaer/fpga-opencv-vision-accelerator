// Verilator harness for dvi_core: run <cycles>, dump one u32 per pixel clock
// (tmds_r | tmds_g << 10 | tmds_b << 20) to tmds.bin in the current directory.
#include "Vdvi_core.h"
#include "verilated.h"
#include <cstdio>
#include <cstdlib>
int main(int argc, char** argv) {
    Verilated::commandArgs(argc, argv);
    long n = argc > 1 ? atol(argv[1]) : 2000000;
    Vdvi_core* t = new Vdvi_core;
    FILE* f = fopen("tmds.bin", "wb");
    t->rst = 1;
    for (int i = 0; i < 20; i++) { t->clk = 0; t->eval(); t->clk = 1; t->eval(); }
    t->rst = 0;
    long cfg_cycle = -1;
    for (long c = 0; c < n; c++) {
        t->clk = 0; t->eval(); t->clk = 1; t->eval();
        unsigned w = (unsigned)t->tmds_r | ((unsigned)t->tmds_g << 10) | ((unsigned)t->tmds_b << 20);
        fwrite(&w, 4, 1, f);
        if (cfg_cycle < 0 && t->cfg_done) cfg_cycle = c;
    }
    fclose(f);
    printf("RESULT cycles=%ld cfg_done_cycle=%ld locked=%d resyncs=%d csi_errs=%d csi_frames=%d\n", n, cfg_cycle,
           (int)t->locked, (int)t->resyncs, (int)t->csi_errs, (int)t->csi_frames);
    delete t;
    return 0;
}
