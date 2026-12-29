// Verilator harness for rimg_top (v2.0, docs/spec_v2.md). File driven: Python (tb/v2/rimg_io.py) writes the
// stimulus, this program drives it with random TVALID gaps and random TREADY back-pressure on both output streams,
// and dumps every output beat; Python compares against golden/rimg_model.py and golden/rimg_bfs.py.
//
// Input file (little-endian uint32): "RIMG" 1 n_frames rings cols, then per frame:
//   mode (bit0: wait until every earlier frame's footer has been received before this frame's register writes;
//   bit1: start this frame's register writes while the previous frame's pixels are still streaming in, from its
//   input beat 1000 on; neither bit: start them once the previous frame's input is complete),
//   n_writes, n_writes x (addr, data) (addr bit 31 set: WSTRB = addr[19:16], else 0xF; AWADDR = addr[7:0]),
//   rings*cols beats (bits 23:0 TDATA, bit 24 TUSER, bit 25 TLAST).
// Output file: "RIMO" 1, then records (kind, data, flags): kind 1 = m_axis_obj beat (flags bit0 TLAST, bit1 TUSER),
//   kind 2 = m_axis_dbg beat (flags bit0 TLAST), kind 3 = register read after the last footer (flags = address),
//   kind 9 = synchronous reset applied here (data = frame index resumed after it, flags = cycle).
// Mid-stream reset (--rst KIND:A:B:R, repeatable, applied in order): when the trigger fires, rst is held for 4
// cycles (TVALID / TREADY / AXI-Lite valids low), every frame without a footer is abandoned and the stimulus
// resumes at frame R (its register writes first). Triggers, checked after each clock edge:
//   in:F:B   input beat count of frame F reached B (pixels in flight in the front end / core)
//   eof:F:K  K cycles after the last input beat of frame F was accepted (pipeline drain, wrap pass, dump, scan)
//   obj:F:N  N object-stream beats of frame F received (records / footer, under back-pressure)
//   dbg:F:N  N debug-stream beats of frame F received (per-pixel beats or the parent-table dump)
// (output beats belong to frame `footers`: one frame in flight, and frame F's debug beats all precede its footer)
// Usage: harness --in F --out F [--seed S] [--gap P] [--bp P] [--dbg-bp P] [--watchdog CYC] [--cov-file F]
//                [--rst KIND:A:B:R]... [--quiet]
// Exit status: 0 ok, 2 usage / IO, 3 watchdog (FATAL), 4 a --rst trigger never fired; a failing SVA assertion
// stops the simulation (non-zero).
#include <cinttypes>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <random>
#include <string>
#include <vector>

#include "Vrimg_top.h"
#include "verilated.h"
#if VM_COVERAGE
#include "verilated_cov.h"
#endif

struct Frame {
    uint32_t mode;
    std::vector<std::pair<uint32_t, uint32_t>> writes;
    std::vector<uint32_t> beats;
};

static bool read_u32(FILE* f, uint32_t& v) { return fread(&v, 4, 1, f) == 1; }

struct RstSpec {
    std::string kind;
    uint64_t a, b;
    size_t resume;
};

int main(int argc, char** argv) {
    std::string in_file, out_file, cov_file = "coverage.dat";
    uint64_t seed = 1, watchdog = 400000;
    double gap = 0.0, bp = 0.0, dbp = -1.0;
    bool quiet = false;
    std::vector<RstSpec> rsts;
    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        auto need = [&](void) { if (i + 1 >= argc) { fprintf(stderr, "missing value for %s\n", a.c_str()); exit(2); } };
        if (a == "--in") { need(); in_file = argv[++i]; }
        else if (a == "--out") { need(); out_file = argv[++i]; }
        else if (a == "--seed") { need(); seed = strtoull(argv[++i], nullptr, 0); }
        else if (a == "--gap") { need(); gap = atof(argv[++i]); }
        else if (a == "--bp") { need(); bp = atof(argv[++i]); }
        else if (a == "--dbg-bp") { need(); dbp = atof(argv[++i]); }
        else if (a == "--watchdog") { need(); watchdog = strtoull(argv[++i], nullptr, 0); }
        else if (a == "--cov-file") { need(); cov_file = argv[++i]; }
        else if (a == "--quiet") quiet = true;
        else if (a == "--rst") {
            need();
            std::string v = argv[++i];
            char kind[8] = {0};
            unsigned long long x = 0, y = 0, r = 0;
            if (sscanf(v.c_str(), "%7[a-z]:%llu:%llu:%llu", kind, &x, &y, &r) != 4) { fprintf(stderr, "bad --rst %s\n", v.c_str()); return 2; }
            std::string k = kind;
            if (k != "in" && k != "eof" && k != "obj" && k != "dbg") { fprintf(stderr, "bad --rst kind %s\n", kind); return 2; }
            rsts.push_back(RstSpec{k, x, y, (size_t)r});
        }
        else if (a.rfind("+", 0) == 0) {}
        else { fprintf(stderr, "unknown argument %s\n", a.c_str()); return 2; }
    }
    if (dbp < 0) dbp = bp;
    FILE* fi = fopen(in_file.c_str(), "rb");
    if (!fi) { fprintf(stderr, "cannot open %s\n", in_file.c_str()); return 2; }
    uint32_t magic, ver, nf, rings, cols;
    if (!read_u32(fi, magic) || !read_u32(fi, ver) || !read_u32(fi, nf) || !read_u32(fi, rings) || !read_u32(fi, cols)
        || magic != 0x474D4952u) { fprintf(stderr, "bad input header\n"); return 2; }
    std::vector<Frame> frames(nf);
    for (auto& fr : frames) {
        uint32_t nw;
        if (!read_u32(fi, fr.mode) || !read_u32(fi, nw)) { fprintf(stderr, "truncated input\n"); return 2; }
        fr.writes.resize(nw);
        for (auto& w : fr.writes) if (!read_u32(fi, w.first) || !read_u32(fi, w.second)) return 2;
        fr.beats.resize((size_t)rings * cols);
        if (fread(fr.beats.data(), 4, fr.beats.size(), fi) != fr.beats.size()) { fprintf(stderr, "truncated beats\n"); return 2; }
    }
    fclose(fi);
    FILE* fo = fopen(out_file.c_str(), "wb");
    if (!fo) { fprintf(stderr, "cannot open %s\n", out_file.c_str()); return 2; }
    uint32_t hdr[2] = {0x4F4D4952u, 1};
    fwrite(hdr, 4, 2, fo);
    auto emit = [&](uint32_t kind, uint32_t data, uint32_t flags) { uint32_t r[3] = {kind, data, flags}; fwrite(r, 4, 3, fo); };

    VerilatedContext* ctx = new VerilatedContext;
    ctx->commandArgs(argc, argv);
    Vrimg_top* top = new Vrimg_top{ctx};
    std::mt19937_64 rng(seed);
    std::uniform_real_distribution<double> U(0.0, 1.0);
    uint64_t cycle = 0, last_progress = 0;

    auto tick = [&]() {
        top->clk = 0; top->eval(); ctx->timeInc(1);
        top->clk = 1; top->eval(); ctx->timeInc(1);
        cycle++;
    };
    top->rst = 1;
    top->s_axis_tvalid = 0; top->m_axis_obj_tready = 0; top->m_axis_dbg_tready = 0;
    top->s_axil_awvalid = 0; top->s_axil_wvalid = 0; top->s_axil_bready = 0; top->s_axil_arvalid = 0; top->s_axil_rready = 0;
    for (int i = 0; i < 4; i++) tick();
    top->rst = 0;

    size_t fidx = 0, bidx = 0, widx = 0, wf = 0;   // wf: frame whose register writes are being issued
    uint64_t footers = 0, obj_beats = 0, dbg_beats = 0;
    bool wr_aw = false, wr_w = false, wr_b = false;
    int aw_delay = 0, w_delay = 0;            // AW and W presented on different cycles (AXI-Lite hold paths)
    size_t rst_next = 0;                      // next --rst trigger
    std::vector<uint64_t> in_done(nf, 0);     // cycle at which the last input beat of each frame was accepted
    std::vector<bool> in_done_v(nf, false);
    uint64_t cur_obj = 0, cur_dbg = 0;        // output beats of the frame currently being output (index footers)
    bool drv_valid = false;
    uint32_t drv_data = 0;
    auto fatal = [&](const char* why) {
        printf("FATAL @%" PRIu64 ": %s (frame %zu beat %zu footers %" PRIu64 ")\n", cycle, why, fidx, bidx, footers);
        fflush(fo); fclose(fo);
        top->final();
        exit(3);
    };
    while (true) {
        // ---------------- drive (before the rising edge)
        bool done_in = fidx >= frames.size();
        // register writes of frame wf (the beats of frame fidx are driven only once its writes are done: wf > fidx)
        while (wf < frames.size() && widx >= frames[wf].writes.size() && !wr_b) { wf++; widx = 0; }
        if (wf < frames.size()) {
            Frame& fr = frames[wf];
            bool may = (fr.mode & 1) ? (footers >= wf && fidx >= wf)
                     : (fr.mode & 2) ? (fidx >= wf || (wf >= 1 && fidx == wf - 1 && bidx >= 1000))
                     : (fidx >= wf);
            if (may && !wr_aw && !wr_w && !wr_b && widx < fr.writes.size()) {
                uint32_t wa = fr.writes[widx].first;
                top->s_axil_awaddr = wa & 0xFF;
                top->s_axil_wdata = fr.writes[widx].second;
                top->s_axil_wstrb = (wa & 0x80000000u) ? ((wa >> 16) & 0xF) : 0xF;
                int k = (int)(U(rng) * 3.0);      // 0: together, 1: AW first, 2: W first
                aw_delay = (k == 2) ? 1 + (int)(U(rng) * 3.0) : 0;
                w_delay = (k == 1) ? 1 + (int)(U(rng) * 3.0) : 0;
                wr_aw = wr_w = wr_b = true;
            }
            if (wr_aw && !top->s_axil_awvalid) { if (aw_delay > 0) aw_delay--; else top->s_axil_awvalid = 1; }
            if (wr_w && !top->s_axil_wvalid) { if (w_delay > 0) w_delay--; else top->s_axil_wvalid = 1; }
        }
        top->s_axil_bready = 1;
        if (!done_in && wf > fidx && !drv_valid && bidx < frames[fidx].beats.size() && U(rng) >= gap) {
            drv_valid = true; drv_data = frames[fidx].beats[bidx];
        }
        top->s_axis_tvalid = drv_valid;
        top->s_axis_tdata = drv_data & 0xFFFFFF;
        top->s_axis_tuser = (drv_data >> 24) & 1;
        top->s_axis_tlast = (drv_data >> 25) & 1;
        top->m_axis_obj_tready = U(rng) >= bp;
        top->m_axis_dbg_tready = U(rng) >= dbp;
        top->clk = 0; top->eval();
        bool in_fire = top->s_axis_tvalid && top->s_axis_tready;
        bool o_fire = top->m_axis_obj_tvalid && top->m_axis_obj_tready;
        bool d_fire = top->m_axis_dbg_tvalid && top->m_axis_dbg_tready;
        bool aw_fire = top->s_axil_awvalid && top->s_axil_awready;
        bool w_fire = top->s_axil_wvalid && top->s_axil_wready;
        bool b_fire = top->s_axil_bvalid && top->s_axil_bready;
        uint64_t out_frame = footers;         // frame of this cycle's output beats (before a footer completes)
        if (o_fire) {
            emit(1, top->m_axis_obj_tdata, (top->m_axis_obj_tlast ? 1u : 0u) | (top->m_axis_obj_tuser ? 2u : 0u));
            obj_beats++; cur_obj++;
            if (top->m_axis_obj_tlast && top->m_axis_obj_tuser) footers++;
        }
        if (d_fire) { emit(2, top->m_axis_dbg_tdata, top->m_axis_dbg_tlast ? 1u : 0u); dbg_beats++; cur_dbg++; }
        ctx->timeInc(1);
        top->clk = 1; top->eval(); ctx->timeInc(1);
        cycle++;
        if (ctx->gotFinish()) fatal("$finish / $stop (assertion?)");
        // ---------------- bookkeeping (after the edge)
        // after a handshake the bus values are don't-care: drive garbage so the slave must use what it captured
        if (aw_fire) { top->s_axil_awvalid = 0; wr_aw = false; top->s_axil_awaddr = (uint32_t)(rng() & 0xFF); }
        if (w_fire) { top->s_axil_wvalid = 0; wr_w = false; top->s_axil_wdata = (uint32_t)rng(); top->s_axil_wstrb = (uint32_t)(rng() & 0xF); }
        if (b_fire) { wr_b = false; widx++; }
        if (in_fire) {
            drv_valid = false;
            bidx++;
            if (bidx >= frames[fidx].beats.size()) {
                in_done[fidx] = cycle; in_done_v[fidx] = true;
                fidx++; bidx = 0;
            }
        }
        if (in_fire || o_fire || d_fire || aw_fire || w_fire || b_fire) last_progress = cycle;
        else if (cycle - last_progress > watchdog) fatal("watchdog: no handshake progress");
        // ---------------- mid-stream synchronous reset
        if (rst_next < rsts.size()) {
            const RstSpec& r = rsts[rst_next];
            bool hit = false;
            if (r.kind == "in") hit = in_fire && fidx == r.a && bidx == r.b;   // 0 < B < beats per frame
            else if (r.kind == "eof") hit = r.a < nf && in_done_v[r.a] && cycle - in_done[r.a] == r.b;
            else if (r.kind == "obj") hit = o_fire && out_frame == r.a && cur_obj == r.b;
            else hit = d_fire && out_frame == r.a && cur_dbg == r.b;
            if (hit) {
                if (r.resume > nf) fatal("--rst resume frame out of range");
                if (!quiet) printf("RESET @%" PRIu64 " trigger %zu: input frame %zu beat %zu, writes frame %zu/%zu, footers %" PRIu64 " -> resume %zu\n",
                                   cycle, rst_next, fidx, bidx, wf, widx, footers, r.resume);
                top->s_axis_tvalid = 0; top->m_axis_obj_tready = 0; top->m_axis_dbg_tready = 0;
                top->s_axil_awvalid = 0; top->s_axil_wvalid = 0; top->s_axil_arvalid = 0;
                top->rst = 1;
                for (int i = 0; i < 4; i++) tick();
                top->rst = 0;
                emit(9, (uint32_t)r.resume, (uint32_t)cycle);
                fidx = r.resume; bidx = 0; wf = r.resume; widx = 0; footers = r.resume;
                drv_valid = false; wr_aw = wr_w = wr_b = false; aw_delay = w_delay = 0;
                for (size_t k = r.resume; k < nf; k++) in_done_v[k] = false;
                last_progress = cycle;
                rst_next++;
                cur_obj = cur_dbg = 0;
            }
        }
        if (footers != out_frame) cur_obj = cur_dbg = 0;
        if (fidx >= frames.size() && footers >= frames.size()) break;
    }
    if (rst_next < rsts.size()) {
        printf("FATAL: --rst trigger %zu (%s:%" PRIu64 ":%" PRIu64 ") never fired (footers %" PRIu64 ")\n", rst_next, rsts[rst_next].kind.c_str(),
               rsts[rst_next].a, rsts[rst_next].b, footers);
        fclose(fo); top->final(); return 4;
    }
    // drain any trailing debug beats (the dump ends before the footer), then read the registers
    for (int i = 0; i < 64; i++) { top->m_axis_dbg_tready = 1; top->m_axis_obj_tready = 1; top->clk = 0; top->eval();
        if (top->m_axis_dbg_tvalid) { emit(2, top->m_axis_dbg_tdata, top->m_axis_dbg_tlast ? 1u : 0u); dbg_beats++; }
        if (top->m_axis_obj_tvalid) { emit(1, top->m_axis_obj_tdata, (top->m_axis_obj_tlast ? 1u : 0u) | (top->m_axis_obj_tuser ? 2u : 0u)); obj_beats++; }
        ctx->timeInc(1); top->clk = 1; top->eval(); ctx->timeInc(1); cycle++; }
    std::vector<uint32_t> raddrs;
    for (uint32_t a = 0; a < 0x4C; a += 4) raddrs.push_back(a);   // through KERB_DRHO_MIN (0x48, v2.1)
    raddrs.push_back(0x83); raddrs.push_back(0xFF);          // unmapped, unaligned / bit 7: must read 0
    for (uint32_t a : raddrs) {
        top->s_axil_araddr = a; top->s_axil_arvalid = 1; top->s_axil_rready = 1;
        int guard = 0;
        while (true) {
            top->clk = 0; top->eval();
            bool ar = top->s_axil_arvalid && top->s_axil_arready;
            bool r = top->s_axil_rvalid && top->s_axil_rready;
            if (r) emit(3, top->s_axil_rdata, a);
            ctx->timeInc(1); top->clk = 1; top->eval(); ctx->timeInc(1); cycle++;
            if (ar) top->s_axil_arvalid = 0;
            if (r) break;
            if (++guard > 100) fatal("register read timeout");
        }
    }
    if (!quiet) printf("RESULT frames=%zu footers=%" PRIu64 " obj_beats=%" PRIu64 " dbg_beats=%" PRIu64 " cycles=%" PRIu64 "\n",
                       frames.size(), footers, obj_beats, dbg_beats, cycle);
    fclose(fo);
    top->final();
#if VM_COVERAGE
    ctx->coveragep()->write(cov_file.c_str());
#endif
    delete top;
    delete ctx;
    return 0;
}
