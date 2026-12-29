// Directed/random test harness for fbe_orb_bin (integer angle bin), driven by tb/orb_unit/run.py.
// usage: Vfbe_orb_bin in.bin out.bin    in: int32 n, n x (int32 m10, int32 m01);  out: n x int32 bin
#include "Vfbe_orb_bin.h"
#include "verilated.h"
#include <cstdio>
#include <cstdint>
#include <vector>

int main(int argc, char** argv) {
    if (argc < 3) return 2;
    Verilated::commandArgs(1, argv);
    FILE* fi = fopen(argv[1], "rb");
    FILE* fo = fopen(argv[2], "wb");
    if (!fi || !fo) return 2;
    int32_t n;
    if (fread(&n, 4, 1, fi) != 1) return 2;
    std::vector<int32_t> v(2 * (size_t)n);
    if (fread(v.data(), 4, v.size(), fi) != v.size()) return 2;
    Vfbe_orb_bin* t = new Vfbe_orb_bin;
    auto tick = [&]() { t->clk = 0; t->eval(); t->clk = 1; t->eval(); };
    t->rst_n = 0; t->clr = 0; t->start = 0; t->m10 = 0; t->m01 = 0;
    tick(); tick(); t->rst_n = 1;
    for (int i = 0; i < n; i++) {
        t->m10 = (uint32_t)v[2 * i] & 0xffffff; t->m01 = (uint32_t)v[2 * i + 1] & 0xffffff;
        t->start = 1; tick(); t->start = 0;
        int g = 0;
        while (!t->done && g < 20) { tick(); g++; }
        int32_t b = t->done ? (int32_t)t->bin : -1;
        fwrite(&b, 4, 1, fo);
        tick();
    }
    fclose(fo); fclose(fi); delete t;
    return 0;
}
