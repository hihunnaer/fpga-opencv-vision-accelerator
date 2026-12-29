// Verilator harness for fbe_brief: drives the pin-domain padded raster of each
// frame with random adv gaps and dumps desc at pins whose centre is desc-valid.
//
// usage: Vtb_brief_top frames.bin out.bin seed gap_permille
// frames.bin: int32 n; per frame: int32 W, int32 H, W*H uint8 (row-major)
// out.bin   : int32 lat; int32 patch; records {uint32 frame, x, y, w[8]} (w[0] = desc[31:0])
#include "Vtb_brief_top.h"
#include "verilated.h"
#include <cstdio>
#include <cstdint>
#include <cstdlib>
#include <vector>
#include <random>

static Vtb_brief_top* top;
static uint64_t cycles = 0;

static void tick() {
    top->clk = 0; top->eval();
    top->clk = 1; top->eval();
    cycles++;
}

int main(int argc, char** argv) {
    if (argc < 5) { fprintf(stderr, "usage: %s frames.bin out.bin seed gap_permille\n", argv[0]); return 2; }
    Verilated::commandArgs(1, argv);
    FILE* fi = fopen(argv[1], "rb");
    FILE* fo = fopen(argv[2], "wb");
    if (!fi || !fo) { perror("open"); return 2; }
    std::mt19937_64 rng(strtoull(argv[3], nullptr, 0));
    const int gap = atoi(argv[4]);           // per-mille probability of an idle cycle
    top = new Vtb_brief_top;

    top->rst_n = 0; top->clr = 0; top->adv = 0; top->pix = 0; top->px = 0; top->py = 0;
    for (int i = 0; i < 5; i++) tick();
    top->rst_n = 1;
    const int LAT = top->lat, PATCH = top->patch, R = (PATCH - 1) / 2;
    int32_t hdr[2] = {LAT, PATCH};
    fwrite(hdr, 4, 2, fo);

    int32_t nfr; if (fread(&nfr, 4, 1, fi) != 1) return 2;
    uint64_t nrec = 0, nadv = 0;
    for (int f = 0; f < nfr; f++) {
        int32_t wh[2]; if (fread(wh, 4, 2, fi) != 2) return 2;
        const int W = wh[0], H = wh[1];
        std::vector<uint8_t> img((size_t)W * H);
        if (fread(img.data(), 1, img.size(), fi) != img.size()) return 2;
        top->cfg_w = W;   // frame configuration (as fbe_top shadows it at SOF)
        const int Wp = W + 16, Hp = H + 1;
        // a few random idle cycles, then the clr pulse at frame start
        int idle = rng() % 4;
        for (int i = 0; i < idle; i++) { top->adv = 0; top->pix = rng(); tick(); }
        top->clr = 1; top->adv = 0; tick(); top->clr = 0;
        const long long off = (long long)(R + 2) * (Wp + 1) + LAT;
        long long p = 0;
        const long long npins = (long long)Wp * Hp;
        while (p < npins) {
            bool stall = (int)(rng() % 1000) < gap;
            if (stall && (rng() % 64) == 0) {      // occasional long stall burst
                int n = 1 + rng() % 40;
                for (int i = 0; i < n; i++) {
                    top->adv = 0; top->pix = rng(); top->px = rng() & 0x7ff; top->py = rng() & 0x7ff; tick();
                }
            }
            if (stall) {
                top->adv = 0; top->pix = rng(); top->px = rng() & 0x7ff; top->py = rng() & 0x7ff;
                tick();
                continue;
            }
            const int x = (int)(p % Wp), y = (int)(p / Wp);
            top->adv = 1;
            top->px = x; top->py = y;
            top->pix = (x < W && y < H) ? img[(size_t)y * W + x] : 0;
            top->clk = 0; top->eval();
            // desc presented at pin p -> centre c = p - off
            long long c = p - off;
            if (c >= 0) {
                int cx = (int)(c % Wp), cy = (int)(c / Wp);
                if (cx >= R + 2 && cx <= W - 3 - R && cy >= R + 2 && cy <= H - 3 - R) {
                    uint32_t rec[11];
                    rec[0] = f; rec[1] = cx; rec[2] = cy;
                    for (int i = 0; i < 8; i++) rec[3 + i] = top->desc[i];
                    fwrite(rec, 4, 11, fo);
                    nrec++;
                }
            }
            top->clk = 1; top->eval(); cycles++;
            nadv++;
            p++;
        }
    }
    top->final();
    fclose(fo); fclose(fi);
    fprintf(stderr, "harness: frames=%d adv=%llu cycles=%llu records=%llu LAT=%d PATCH=%d\n",
            nfr, (unsigned long long)nadv, (unsigned long long)cycles, (unsigned long long)nrec, LAT, PATCH);
    delete top;
    return 0;
}
