// Verilator harness for rtl/huff_opt.sv (v4.0 gate G2, RTL part).
//
//   opt_harness <in.txt> <out.txt>
//
// in.txt: one job per line: "<mask> c0_0 .. c0_255 c1_0 .. c3_255" (4 x 256 counts, table t =
// {th, tc}: 0 DC0, 1 AC0, 2 DC1, 3 AC1). Each job loads the counts through the ld port, pulses
// gen_start and waits for gen_done.
// out.txt: per job "J <cycles> <err>" then per table in the mask:
//   "T <t> <nvals> <bits[16]> <huffval[nvals]>" and "C <t> <len:code for symbols 0..255>"
// (read back through the DHT byte port and the code port, as the encoder does).
#include <verilated.h>
#include "Vhuff_opt.h"

#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>

static Vhuff_opt* top = nullptr;
static uint64_t ncyc = 0;

static void tick() {
    top->clk = 0;
    top->eval();
    top->clk = 1;
    top->eval();
    ++ncyc;
}

int main(int argc, char** argv) {
    VerilatedContext* ctx = new VerilatedContext;
    ctx->commandArgs(argc, argv);
    if (argc < 3) {
        fprintf(stderr, "usage: opt_harness in.txt out.txt\n");
        return 2;
    }
    top = new Vhuff_opt{ctx};
    top->rst = 1;
    top->cnt_valid = 0;
    top->ld_we = 0;
    top->gen_start = 0;
    top->cd_ren = 0;
    for (int k = 0; k < 4; ++k) tick();
    top->rst = 0;
    for (int k = 0; k < 2000 && top->busy; ++k) tick();
    if (top->busy) {
        fprintf(stderr, "still clearing\n");
        return 1;
    }
    std::ifstream in(argv[1]);
    FILE* out = fopen(argv[2], "w");
    std::string line;
    int jobno = 0;
    while (std::getline(in, line)) {
        if (line.empty()) continue;
        ++jobno;
        std::istringstream ss(line);
        unsigned mask;
        ss >> mask;
        for (int a = 0; a < 1024; ++a) {
            unsigned long v;
            ss >> v;
            top->ld_we = 1;
            top->ld_addr = a;
            top->ld_data = (uint32_t)v;
            tick();
        }
        top->ld_we = 0;
        tick();
        top->gen_start = 1;
        top->gen_mask = mask;
        tick();
        top->gen_start = 0;
        uint64_t lim = 0;
        while (!top->gen_done && lim++ < 50000000ull) tick();
        if (!top->gen_done) {
            fprintf(stderr, "timeout in job line %d\n", jobno);
            return 1;
        }
        fprintf(out, "J %u %u\n", (unsigned)top->gen_cycles, (unsigned)top->gen_err);
        tick();
        for (int t = 0; t < 4; ++t) {
            if (!((mask >> t) & 1)) continue;
            unsigned nv = (unsigned)((top->nvals >> (9 * t)) & 0x1FF);
            std::vector<unsigned> b;
            for (int k = 0; k < 16 + (int)nv; ++k) {
                top->hv_raddr = t * 512 + k;
                tick();
                b.push_back(top->hv_rdata);
            }
            fprintf(out, "T %d %u", t, nv);
            for (unsigned x : b) fprintf(out, " %u", x);
            fprintf(out, "\nC %d", t);
            top->cd_ren = 1;
            for (int s = 0; s < 256; ++s) {
                top->cd_raddr = t * 256 + s;
                tick();
                unsigned v = top->cd_rdata;
                fprintf(out, " %u:%u", v >> 16, v & 0xFFFF);
            }
            top->cd_ren = 0;
            fprintf(out, "\n");
        }
    }
    fclose(out);
    top->final();
    delete top;
    delete ctx;
    return 0;
}
