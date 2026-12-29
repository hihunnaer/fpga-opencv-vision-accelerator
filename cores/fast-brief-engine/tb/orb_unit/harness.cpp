// Verilator harness for the fbe_orb_desc unit test (tb_orb_top = fbe_fast_nms + fbe_orb_desc).
//
// Drives the padded-raster pin bus of each frame with random adv gaps; adv is held low whenever
// stall_req = 1 (sampled after the previous clock edge, stall_req depends on registers only).
// Random rec_ready back-pressure.  After the last pin: frame_end pulse, run until done.
// Aborted frames: stop at pin abort_pin, sample the counters, pulse clr, drain the output buffer.
//
// usage: Vtb_orb_top frames.bin out.bin seed gap_permille ready_permille
// frames.bin: int32 n; per frame: int32 W, H, t, nms, max_kp, limit, abort_pin; W*H uint8
// out.bin   : 16 x uint32 per entry
//   record : 1, frame, x, y, score, dv, bin, desc[8] (desc[0] = bits 31:0), 0
//   summary: 2, frame, detected, emitted, drop_maxkp, drop_fifo, aborted, cycles, advs,
//            stall_cycles, n_busy, busy_max, busy_sum, timeout, 0, 0
#include "Vtb_orb_top.h"
#include "verilated.h"
#include <cstdio>
#include <cstdint>
#include <cstdlib>
#include <vector>
#include <random>

static Vtb_orb_top* top;
static FILE* fo;
static std::mt19937_64 rng;
static int ready_pm = 1000;
static uint64_t cyc = 0, stall_cyc = 0, adv_cnt = 0;
static uint64_t n_busy = 0, busy_max = 0, busy_sum = 0, busy_run = 0;
static int cur_frame = 0;

static void put(const uint32_t* r) { fwrite(r, 4, 16, fo); }

// one clock cycle with the inputs already set (except rec_ready)
static void tick() {
    top->rec_ready = ((int)(rng() % 1000) < ready_pm) ? 1 : 0;
    top->clk = 0;
    top->eval();
    if (top->adv && top->stall_req) {
        fprintf(stderr, "harness: adv while stall_req (frame %d)\n", cur_frame);
        exit(3);
    }
    if (top->rst_n && top->rec_valid && top->rec_ready) {
        uint32_t r[16] = {0};
        r[0] = 1; r[1] = cur_frame; r[2] = top->rec_x; r[3] = top->rec_y; r[4] = top->rec_score;
        r[5] = top->rec_dv; r[6] = top->rec_bin;
        for (int i = 0; i < 8; i++) r[7 + i] = top->rec_desc[i];
        put(r);
    }
    if (top->busy) {
        busy_run++;
    } else if (busy_run) {
        n_busy++; busy_sum += busy_run; if (busy_run > busy_max) busy_max = busy_run; busy_run = 0;
    }
    top->clk = 1;
    top->eval();
    cyc++;
}

static void idle_inputs() {
    top->adv = 0; top->pix = rng(); top->px = rng() & 0x7ff; top->py = rng() & 0x7ff;
    top->clr = 0; top->frame_end = 0;
}

int main(int argc, char** argv) {
    if (argc < 6) {
        fprintf(stderr, "usage: %s frames.bin out.bin seed gap_permille ready_permille\n", argv[0]);
        return 2;
    }
    Verilated::commandArgs(argc, argv);
    FILE* fi = fopen(argv[1], "rb");
    fo = fopen(argv[2], "wb");
    if (!fi || !fo) { perror("open"); return 2; }
    rng.seed(strtoull(argv[3], nullptr, 0));
    const int gap = atoi(argv[4]);
    ready_pm = atoi(argv[5]);
    top = new Vtb_orb_top;

    idle_inputs();
    top->rst_n = 0;
    top->cfg_w = 7; top->cfg_h = 7; top->cfg_t = 20; top->cfg_nms = 1;
    top->cfg_max_kp = 0x1fffff; top->cfg_limit = 1024;
    for (int i = 0; i < 5; i++) tick();
    top->rst_n = 1;

    int32_t nfr;
    if (fread(&nfr, 4, 1, fi) != 1) return 2;
    for (int f = 0; f < nfr; f++) {
        int32_t hd[7];
        if (fread(hd, 4, 7, fi) != 7) return 2;
        const int W = hd[0], H = hd[1];
        const long long abort_pin = hd[6];
        std::vector<uint8_t> img((size_t)W * H);
        if (fread(img.data(), 1, img.size(), fi) != img.size()) return 2;
        cur_frame = f;
        // frame configuration (as a top shadows it at SOF), then a few idle cycles and clr
        top->cfg_w = W; top->cfg_h = H; top->cfg_t = hd[2]; top->cfg_nms = hd[3];
        top->cfg_max_kp = hd[4]; top->cfg_limit = hd[5];
        const uint64_t c0 = cyc, s0 = stall_cyc, a0 = adv_cnt;
        n_busy = busy_max = busy_sum = busy_run = 0;
        idle_inputs(); tick(); tick();
        int idle = rng() % 4;
        for (int i = 0; i < idle; i++) { idle_inputs(); tick(); }
        idle_inputs(); top->clr = 1; tick(); top->clr = 0;

        const int Wp = W + 16, Hp = H + 1;
        const long long npins = (long long)Wp * Hp;
        long long p = 0;
        bool aborted = false;
        while (p < npins) {
            if (abort_pin >= 0 && p == abort_pin) { aborted = true; break; }
            top->clk = 0; top->eval();               // stall_req of this cycle (registers only)
            bool st = top->stall_req;
            bool g = (int)(rng() % 1000) < gap;
            if (g && (rng() % 64) == 0) {            // occasional long gap burst
                int n = 1 + rng() % 40;
                for (int i = 0; i < n; i++) { idle_inputs(); if (top->stall_req) stall_cyc++; tick(); }
                continue;
            }
            if (st || g) {
                if (st) stall_cyc++;
                idle_inputs(); tick();
                continue;
            }
            const int x = (int)(p % Wp), y = (int)(p / Wp);
            top->adv = 1; top->clr = 0; top->frame_end = 0;
            top->px = x; top->py = y;
            top->pix = (x < W && y < H) ? img[(size_t)y * W + x] : 0;
            tick();
            adv_cnt++;
            p++;
        }
        uint32_t s[16] = {0};
        s[0] = 2; s[1] = f;
        int timeout = 0;
        if (aborted) {
            // counters before the abort, then clr, then drain the output buffer
            idle_inputs(); tick();
            s[2] = top->cnt_detected; s[3] = top->cnt_emitted; s[4] = top->cnt_drop_maxkp;
            s[5] = top->cnt_drop_fifo; s[6] = 1;
            idle_inputs(); top->clr = 1; tick(); top->clr = 0;
            long long guard = 0;
            while (top->rec_valid && guard < 100000) { idle_inputs(); tick(); guard++; }
            if (top->busy) timeout = 2;
        } else {
            idle_inputs(); top->frame_end = 1; tick(); top->frame_end = 0;
            long long guard = 0;
            while (!top->done && guard < 50000000) { idle_inputs(); tick(); guard++; }
            if (!top->done) timeout = 1;
            s[2] = top->cnt_detected; s[3] = top->cnt_emitted; s[4] = top->cnt_drop_maxkp;
            s[5] = top->cnt_drop_fifo; s[6] = 0;
            idle_inputs(); tick();
            if (top->rec_valid) timeout = 3;          // record after done
        }
        if (busy_run) { n_busy++; busy_sum += busy_run; if (busy_run > busy_max) busy_max = busy_run; busy_run = 0; }
        s[7] = (uint32_t)(cyc - c0); s[8] = (uint32_t)(adv_cnt - a0); s[9] = (uint32_t)(stall_cyc - s0);
        s[10] = (uint32_t)n_busy; s[11] = (uint32_t)busy_max; s[12] = (uint32_t)busy_sum; s[13] = timeout;
        put(s);
    }
    top->final();
    fclose(fo); fclose(fi);
    fprintf(stderr, "harness: frames=%d cycles=%llu advs=%llu stall_cycles=%llu\n", nfr,
            (unsigned long long)cyc, (unsigned long long)adv_cnt, (unsigned long long)stall_cyc);
    delete top;
    return 0;
}
