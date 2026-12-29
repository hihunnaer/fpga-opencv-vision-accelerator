// Self-checking Verilator harness: ae_fp64mul / ae_i2d vs vectors from gen_fp64.py
// (golden fp64.py) and vs the host's IEEE double multiply / int->double conversion.
#include "Vtb_fp64_top.h"
#include "verilated.h"
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <cstdlib>

static uint64_t d2b(double x) { uint64_t b; std::memcpy(&b, &x, 8); return b; }
static double b2d(uint64_t b) { double x; std::memcpy(&x, &b, 8); return x; }

int main(int argc, char** argv) {
    Verilated::commandArgs(argc, argv);
    const char* fn = argc > 1 ? argv[1] : "build/polyfit/fp64_vec.txt";
    FILE* f = fopen(fn, "r");
    if (!f) { fprintf(stderr, "cannot open %s\n", fn); return 2; }
    Vtb_fp64_top* t = new Vtb_fp64_top;
    uint64_t cyc = 0;
    auto tick = [&]() { t->clk = 0; t->eval(); t->clk = 1; t->eval(); cyc++; };
    t->rst_n = 0; t->start = 0; t->a = 0; t->b = 0; t->iv = 0;
    for (int i = 0; i < 4; i++) tick();
    t->rst_n = 1; tick();
    long nm = 0, ni = 0, bad_m = 0, bad_mh = 0, bad_i = 0, bad_ih = 0, maxlat = 0;
    char tag[4];
    while (fscanf(f, "%3s", tag) == 1) {
        if (tag[0] == 'M' || tag[0] == 'S') {   // S: saturation vector, golden only
            unsigned long long a, b, y;
            if (fscanf(f, "%llx %llx %llx", &a, &b, &y) != 3) break;
            t->a = a; t->b = b; t->start = 1; tick(); t->start = 0;
            long lat = 1;
            while (!t->done) { tick(); lat++; if (lat > 100) break; }
            if (lat > maxlat) maxlat = lat;
            uint64_t hy = t->y;
            uint64_t hw = d2b(b2d(a) * b2d(b));
            if (hy != y) { if (bad_m < 10) printf("MUL MISMATCH a=%016llx b=%016llx rtl=%016llx gold=%016llx\n", a, b, (unsigned long long)hy, y); bad_m++; }
            if (tag[0] == 'M' && hy != hw) bad_mh++;
            nm++;
        } else {
            int w; unsigned long long v, d;
            if (fscanf(f, "%d %llx %llx", &w, &v, &d) != 3) break;
            t->iv = v; tick(); tick(); tick();
            uint64_t r = w == 53 ? t->d53 : w == 46 ? t->d46 : t->d32;
            if (r != d) { if (bad_i < 10) printf("I2D MISMATCH w=%d v=%llx rtl=%016llx gold=%016llx\n", w, v, (unsigned long long)r, d); bad_i++; }
            if (r != d2b((double)v)) bad_ih++;
            ni++;
        }
    }
    fclose(f);
    printf("fp64 test: %ld mul vectors, mismatches vs fp64.py: %ld, vs host double: %ld, latency start->done %ld clk\n",
           nm, bad_m, bad_mh, maxlat);
    printf("i2d  test: %ld vectors, mismatches vs fp64.py: %ld, vs host double: %ld\n", ni, bad_i, bad_ih);
    delete t;
    bool ok = nm > 1000000 && ni > 0 && !bad_m && !bad_mh && !bad_i && !bad_ih;
    printf("%s\n", ok ? "FP64 PASS" : "FP64 FAIL");
    return ok ? 0 : 1;
}
