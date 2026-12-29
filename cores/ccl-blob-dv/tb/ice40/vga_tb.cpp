// Verilator test bench of ice40_vga_core (iCE40 VGA demo, docs/spec_rc.md 7): one clock = one pixel clock.
// Runs N frame periods with a given pattern select and writes, into OUTDIR:
//   fed.bin     per frame fed to the core: u32 tag 'FED1', u32 frame#, u32 npix, u32 frame period, then npix bytes in push
//               order (640*480 for a complete frame; fewer if the frame was aborted by a pixel-FIFO overflow)
//   rec.bin     the core's record stream: per beat u32 data, u32 flags (bit0 = r_last), u32 cycle
//   disp.bin    per displayed frame: u32 tag 'DSP1', u32 frame#, then 640*480 u16 RGB444 (r<<8|g<<4|b), sampled
//               from the registered VGA outputs; the active area is located from the vsync falling edge
//               (line 490 of the frame) -- the RGB and sync outputs share one pipeline
//   status.txt  per frame period p, sampled at the period boundary: mon_line_stall_max and mon_stall (STALL_CYCLES)
//               of the frame fed in period p (latched at its frame_done), counters, and mon_fifo_peak, which is
//               latched at the pattern's frame end two cycles AFTER this sample: line p holds the FIFO peak of
//               period p-1 (scripts/ice40_sim.py reads period p's peak from line p+1)
// Usage: vga_tb OUTDIR NFRAMES SEL [SEL2 FROM_FRAME]   (pattern SEL, switched to SEL2 at frame FROM_FRAME)
// Env: NODISP=1 (no disp.bin), HOLD_CORE / HOLD_DRAW = "a:b,c:d" cycle windows driving the dbg_hold test hook
// (stall the core input / the draw engine; used by the coverage runs to force FIFO-full-at-SOF, skipped frames,
// late overlays and box-FIFO drops).
#include "Vice40_vga_core.h"
#include "verilated.h"
#if VM_COVERAGE
#include "verilated_cov.h"
#endif
#include <cstdio>
#include <cstdint>
#include <cstdlib>
#include <string>
#include <vector>

int main(int argc, char** argv) {
    if (argc < 4) { fprintf(stderr, "usage: vga_tb OUTDIR NFRAMES SEL [SEL2 FROM]\n"); return 2; }
    std::string od = argv[1];
    const int nframes = atoi(argv[2]);
    const int sel = atoi(argv[3]);
    const int sel2 = argc > 5 ? atoi(argv[4]) : sel;
    const int from = argc > 5 ? atoi(argv[5]) : 1 << 30;
    VerilatedContext ctx;
    ctx.commandArgs(argc, argv);
    Vice40_vga_core t{&ctx};
    FILE* ff = fopen((od + "/fed.bin").c_str(), "wb");
    FILE* fr = fopen((od + "/rec.bin").c_str(), "wb");
    FILE* fd = fopen((od + "/disp.bin").c_str(), "wb");
    FILE* fs = fopen((od + "/status.txt").c_str(), "w");
    if (!ff || !fr || !fd || !fs) { perror("open"); return 2; }
    const uint64_t PER = 800ull * 525ull;
    auto windows = [](const char* e) {
        std::vector<std::pair<uint64_t, uint64_t>> w;
        if (!e) return w;
        std::string s(e);
        size_t pos = 0;
        while (pos < s.size()) {
            size_t c = s.find(',', pos); if (c == std::string::npos) c = s.size();
            std::string t = s.substr(pos, c - pos);
            size_t m = t.find(':');
            if (m != std::string::npos) w.push_back({strtoull(t.c_str(), 0, 10), strtoull(t.c_str() + m + 1, 0, 10)});
            pos = c + 1;
        }
        return w;
    };
    const auto hold_core = windows(getenv("HOLD_CORE")), hold_draw = windows(getenv("HOLD_DRAW"));
    auto in_win = [](const std::vector<std::pair<uint64_t, uint64_t>>& w, uint64_t c) {
        for (auto& p : w) if (c >= p.first && c < p.second) return true;
        return false;
    };
    const bool nodisp = getenv("NODISP") != nullptr;
    t.dbg_hold = 0;
    t.sel = sel; t.rst = 1; t.clk = 0;
    for (int i = 0; i < 4; i++) { t.clk = 0; t.eval(); t.clk = 1; t.eval(); }
    t.rst = 0;
    // every pixel pushed into the pixel FIFO, in order; mon_frame_fed is registered: it is seen one cycle after
    // the push of the frame's first pixel, so that frame starts at the previous push
    std::vector<uint8_t> allpix;
    std::vector<size_t> starts;
    std::vector<uint64_t> start_cyc;
    // display capture: the frame whose vsync falls at cycle tv started (pixel (0,0) on the outputs) 490 lines earlier
    std::vector<uint16_t> ring(PER * 2);
    uint64_t cyc = 0, last_vs_fall = 0;
    int prev_vs = 1, disp_no = 0;
    uint64_t total = PER * (uint64_t)(nframes + 1);
    int period = 0;
    while (cyc < total) {
        if ((int)(cyc / PER) >= from) t.sel = sel2;
        t.dbg_hold = (in_win(hold_core, cyc) ? 1 : 0) | (in_win(hold_draw, cyc) ? 2 : 0);
        t.clk = 0; t.eval();
        // sample monitors (combinational outputs of registered state, before the edge)
        const bool push = t.mon_push, fgb = t.mon_fg, fedp = t.mon_frame_fed;
        const bool rv = t.mon_rv, rl = t.mon_rl;
        const uint32_t rd = t.mon_rd;
        t.clk = 1; t.eval();
        // outputs after the edge
        ring[cyc % ring.size()] = (uint16_t)((t.vga_r << 8) | (t.vga_g << 4) | t.vga_b);
        if (fedp) { starts.push_back(allpix.empty() ? 0 : allpix.size() - 1); start_cyc.push_back(cyc); }
        if (push) allpix.push_back(fgb ? 1 : 0);
        if (rv) { uint32_t b[3] = {rd, (uint32_t)rl, (uint32_t)cyc}; fwrite(b, 4, 3, fr); }
        const int vs = t.vga_vs;
        if (prev_vs && !vs) {
            uint64_t origin = cyc - 490ull * 800ull;
            if (!nodisp && cyc >= 490ull * 800ull && origin + PER <= cyc + ring.size() / 2 && disp_no < 1000) {
                uint32_t h[2] = {0x31505344u, (uint32_t)disp_no};
                fwrite(h, 4, 2, fd);
                std::vector<uint16_t> img(640 * 480);
                for (int y = 0; y < 480; y++)
                    for (int x = 0; x < 640; x++) img[y * 640 + x] = ring[(origin + (uint64_t)y * 800 + x) % ring.size()];
                fwrite(img.data(), 2, img.size(), fd);
            }
            disp_no++;
            last_vs_fall = cyc;
        }
        prev_vs = vs;
        cyc++;
        if (cyc % PER == 0) {
            fprintf(fs, "period %d line_stall_max %u fifo_peak %u stall %u drop %u skip %u late %u box_drop %u markers %u ferr %u\n",
                    period++, (unsigned)t.mon_line_stall_max, (unsigned)t.mon_fifo_peak, (unsigned)t.mon_stall,
                    (unsigned)t.st_drop, (unsigned)t.st_skip, (unsigned)t.st_late, (unsigned)t.st_box_drop,
                    (unsigned)t.st_markers, (unsigned)t.st_ferr);
        }
    }
    for (size_t k = 0; k < starts.size(); k++) {
        size_t a = starts[k], b = (k + 1 < starts.size()) ? starts[k + 1] : allpix.size();
        uint32_t h[4] = {0x31444546u, (uint32_t)k, (uint32_t)(b - a), (uint32_t)(start_cyc[k] / PER)};
        fwrite(h, 4, 4, ff);
        fwrite(allpix.data() + a, 1, b - a, ff);
    }
    fprintf(stderr, "cycles=%llu displayed=%d last_vs=%llu\n", (unsigned long long)cyc, disp_no,
            (unsigned long long)last_vs_fall);
    fclose(ff); fclose(fr); fclose(fd); fclose(fs);
    t.final();
#if VM_COVERAGE
    ctx.coveragep()->write(getenv("COV_FILE") ? getenv("COV_FILE") : (od + "/coverage.dat").c_str());
#endif
    return 0;
}
