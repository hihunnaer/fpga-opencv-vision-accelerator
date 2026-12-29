// Verilator C++ harness for rle_top, the 2 px/clk run-length blob analyzer (docs/spec_rle.md). Derived from
// harness.cpp (ccl_top): same modes, sources, checks and result files, with these differences:
//   * one input beat carries two pixels (TDATA[7:0] = x = 2k, TDATA[15:8] = x = 2k+1); a row of width W is
//     ceil(W/2) beats; for odd W the high pixel of the last beat of each row is padding and gets a random value
//     (it must be ignored); malformed injections are placed on beats;
//   * no morphology: MORPH_EN is written (randomly) but has no effect and must read back 0; VERSION 0x524C4532;
//   * labels_used / overflow are predicted by the run-label count (runs without an 8-overlapping run in the
//     previous row, rle_count_labels below; written from the spec, not from the model);
//   * file mode also writes per frame: input stall cycles (TVALID=1 and TREADY=0 after the frame's first beat
//     was accepted), the accept span (last - first accepted beat) and the number of accepted beats.
//
// Modes (one of):
//   --file in.bin --out out.bin      frames from a vlio frame file, one frame per segment (config written
//                                    before each frame, regs read after its marker), results to out.bin
//   --exhaustive W H [--start i] [--count n]
//                                    all 2^(W*H) binary frames (MASK_MODE=1, pixel p = bit p of the frame
//                                    index, raster order LSB first), streamed back-to-back without reset
//   --random N [--maxw W] [--maxh H] [--stream] [--malformed P]
//                                    random frames (sizes, densities, shapes, front-end configs), checked
//                                    against the BFS oracle; --stream pushes segments of back-to-back frames
//                                    with constant config, otherwise config is rewritten for every frame
// Common knobs: --seed S, --gap P (TVALID gap prob), --bp P (TREADY low prob), --watchdog C (cycles w/o
//   progress, default 200000), --max-print N, --cov-file PATH (COVERAGE builds), --quiet
// Prints `RESULT frames=.. mismatches=.. errors=.. cycles=..`; exit 0 iff mismatches == errors == 0.
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cinttypes>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

#include "Vrle_top.h"
#include "verilated.h"
#if VM_COVERAGE
#include "verilated_cov.h"
#endif

#include "bfs_oracle.h"
#include "frameio.h"
#include "pixproc.h"

#ifndef HARNESS_MAX_LABELS
#define HARNESS_MAX_LABELS 4096
#endif
#ifndef HARNESS_MAX_W
#define HARNESS_MAX_W 1024
#endif

static const int64_t MAX_LABELS = HARNESS_MAX_LABELS;
static const int MAX_W = HARNESS_MAX_W;

// ---------------------------------------------------------------- register map
enum Reg : uint32_t {
    R_THRESH = 0x00, R_POLARITY = 0x04, R_MASK_MODE = 0x08, R_MORPH_EN = 0x0C, R_MIN_AREA = 0x10,
    R_WIDTH = 0x14, R_HEIGHT = 0x18, R_BLOB_COUNT = 0x1C, R_LABELS_USED = 0x20, R_STALL_CYCLES = 0x24,
    R_FRAME_COUNT = 0x28, R_STATUS = 0x2C, R_VERSION = 0x30
};
static const uint32_t VERSION_VAL = 0x524C4532u;  // "RLE2"
enum : uint32_t { MAGIC_RES_RLE = 0x31454C52u /* "RLE1" */ };

// Run-label count (docs/spec_rle.md 4.2): runs of a row with no foreground pixel among x = s-1 .. e+1 of the
// previous row. labels_used == this count (capped at MAX_LABELS-1); overflow iff it exceeds MAX_LABELS-1.
static int64_t rle_count_labels(const uint8_t* m, int W, int H) {
    int64_t n = 0;
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W;) {
            if (!m[y * W + x]) { x++; continue; }
            int s = x;
            while (x < W && m[y * W + x]) x++;
            int e = x - 1;
            bool ov = false;
            if (y > 0)
                for (int k = std::max(0, s - 1); k <= std::min(W - 1, e + 1) && !ov; k++) ov = m[(y - 1) * W + k] != 0;
            if (!ov) n++;
        }
    return n;
}

// ---------------------------------------------------------------- optional AXI-Lite ports (SFINAE)
template <class T> auto set_wstrb(T* t, int) -> decltype(t->s_axil_wstrb = 0, void()) { t->s_axil_wstrb = 0xF; }
template <class T> void set_wstrb(T*, long) {}
template <class T> auto set_awprot(T* t, int) -> decltype(t->s_axil_awprot = 0, void()) { t->s_axil_awprot = 0; }
template <class T> void set_awprot(T*, long) {}
template <class T> auto set_arprot(T* t, int) -> decltype(t->s_axil_arprot = 0, void()) { t->s_axil_arprot = 0; }
template <class T> void set_arprot(T*, long) {}

// ---------------------------------------------------------------- rng
struct Rng {
    uint64_t s;
    explicit Rng(uint64_t seed = 1) : s(mix(seed ^ 0x5DEECE66Dull)) {}
    static uint64_t mix(uint64_t z) {  // murmur3 finalizer: decorrelates consecutive seeds
        z ^= z >> 33; z *= 0xFF51AFD7ED558CCDull; z ^= z >> 33; z *= 0xC4CEB9FE1A85EC53ull; z ^= z >> 33;
        return z;
    }
    uint64_t next() {  // splitmix64
        uint64_t z = (s += 0x9E3779B97F4A7C15ull);
        z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull;
        z = (z ^ (z >> 27)) * 0x94D049BB133111EBull;
        return z ^ (z >> 31);
    }
    double uni() { return (next() >> 11) * (1.0 / 9007199254740992.0); }
    bool chance(double p) { return p > 0 && uni() < p; }
    uint32_t below(uint32_t n) { return n ? (uint32_t)(next() % n) : 0; }
    int range(int lo, int hi) { return lo + (int)below((uint32_t)(hi - lo + 1)); }  // inclusive
};

// ---------------------------------------------------------------- data types
struct Result {
    std::vector<Blob> blobs;  // emission order
    uint32_t m0 = 0, m1 = 0;
    bool len_ok = true;
    size_t nbeats = 0;
    uint64_t cycle = 0;
    int frame_id() const { return (m0 >> 16) & 0xFF; }
    int blob_count() const { return m0 & 0xFFFF; }
    int labels_used() const { return m1 >> 16; }
    int ferr() const { return (m1 >> 1) & 1; }
    int ovf() const { return m1 & 1; }
};

struct Expect {
    bool aborted = false;
    int W = 0, H = 0;
    int64_t min_area = 0;
    std::vector<uint8_t> mask;  // post-binarize/morph (valid if !aborted)
    uint64_t tag = 0;           // input frame index
    uint64_t t_start = 0;
    bool last_of_frame = true;
    int inj = INJ_NONE;
    bool sets_framing = false;  // this frame's injection must set STATUS.framing
};

struct Config {
    int w = 64, h = 64, thresh = 127, polarity = 0, mask_mode = 0, morph_en = 0, min_area = 0;
};

static const int RING = 64;

// ---------------------------------------------------------------- simulator wrapper
struct Source {
    virtual ~Source() {}
    // Append the beats of the next frame to `beats` and push its Expect entries. false = no more frames.
    virtual bool next_frame(struct Sim& s) = 0;
};

struct Sim {
    VerilatedContext* ctx;
    Vrle_top* top;
    Rng rng;
    uint64_t cycle = 0, last_progress = 0, watchdog = 200000;
    double gap = 0, bp = 0;
    std::string cov_file = "coverage.dat";
    bool quiet = false;
    int max_print = 10;

    // pixel driver
    std::vector<uint32_t> beats;  // [15:0] two pixels, [16] SOF, [17] EOL
    size_t bpos = 0;
    bool drv_valid = false;
    bool guard_drop = false;  // frame_guard is in DROP (after an EOL-error abort, until the next SOF)
    Source* src = nullptr;
    bool src_done = true;

    // record sink
    std::vector<uint32_t> grp;
    Result ring[RING];
    uint64_t rhead = 0, rtail = 0;

    // expectations
    Expect exp[RING];
    uint64_t ehead = 0, etail = 0;

    // AXI-Lite master
    bool aw_pend = false, w_pend = false, b_wait = false, ar_pend = false, r_wait = false;
    uint32_t awaddr = 0, wdata = 0, araddr = 0, rdata = 0, bresp = 0, rresp = 0;

    // stats
    uint64_t n_markers = 0, frames_checked = 0, mismatches = 0, errors = 0, blobs_checked = 0;
    uint64_t aborted_frames = 0, overflow_frames = 0, printed = 0;
    uint64_t last_marker_cycle = 0, max_reg_latency = 0;  // marker TLAST -> FRAME_COUNT observed
    uint64_t seg_first = 0, seg_last = 0, seg_stall = 0, seg_beats = 0;  // input accepts of the current segment

    BfsOracle bfs;
    std::vector<Blob> ref, got;

    Sim(int argc, char** argv, uint64_t seed) : rng(seed) {
        ctx = new VerilatedContext;
        ctx->commandArgs(argc, argv);
        top = new Vrle_top{ctx};
        grp.reserve(1024);
        beats.reserve(4096);
    }

    void finish() {
        top->final();
#if VM_COVERAGE
        ctx->coveragep()->write(cov_file.c_str());
        if (!quiet) printf("coverage written to %s\n", cov_file.c_str());
#endif
        delete top;
        delete ctx;
    }

    void error(const char* fmt, ...) {
        errors++;
        if (printed++ < (uint64_t)max_print) {
            va_list ap;
            va_start(ap, fmt);
            printf("ERROR @%" PRIu64 ": ", cycle);
            vprintf(fmt, ap);
            printf("\n");
            va_end(ap);
        }
    }

    void fatal(const char* why) {
        printf("FATAL @%" PRIu64 ": %s (markers=%" PRIu64 ", expects pending=%" PRIu64 ", beats %zu/%zu)\n",
               cycle, why, n_markers, etail - ehead, bpos, beats.size());
        printf("RESULT frames=%" PRIu64 " mismatches=%" PRIu64 " errors=%" PRIu64 " cycles=%" PRIu64 " FATAL\n",
               frames_checked, mismatches, errors + 1, cycle);
        finish();
        exit(3);
    }

    Expect& push_expect() {
        if (etail - ehead >= RING) fatal("expect ring overflow");
        Expect& e = exp[etail++ % RING];
        e.aborted = false;
        e.last_of_frame = true;
        e.inj = INJ_NONE;
        e.sets_framing = false;
        return e;
    }

    void tick() {
        // ---- drive inputs (before the rising edge)
        if (!drv_valid) {
            if (bpos == beats.size() && !src_done) {
                beats.clear();
                bpos = 0;
                if (!src->next_frame(*this)) src_done = true;
            }
            if (bpos < beats.size() && !(gap > 0 && rng.chance(gap))) drv_valid = true;
        }
        if (drv_valid) {
            uint32_t b = beats[bpos];
            top->s_axis_tdata = b & 0xFFFF;
            top->s_axis_tuser = (b >> 16) & 1;
            top->s_axis_tlast = (b >> 17) & 1;
            top->s_axis_tvalid = 1;
        } else {
            top->s_axis_tdata = (uint16_t)(cycle * 37);  // garbage while invalid
            top->s_axis_tuser = 0;
            top->s_axis_tlast = 0;
            top->s_axis_tvalid = 0;
        }
        const bool mready = !(bp > 0 && rng.chance(bp));
        top->m_axis_tready = mready;
        top->s_axil_awvalid = aw_pend;
        top->s_axil_awaddr = awaddr;
        top->s_axil_wvalid = w_pend;
        top->s_axil_wdata = wdata;
        top->s_axil_bready = 1;
        top->s_axil_arvalid = ar_pend;
        top->s_axil_araddr = araddr;
        top->s_axil_rready = 1;

        top->clk = 0;
        top->eval();
        // ---- sample handshakes
        const bool in_fire = drv_valid && top->s_axis_tready;
        const bool in_stall = drv_valid && !top->s_axis_tready;
        const bool out_fire = top->m_axis_tvalid && mready;
        const uint32_t odata = top->m_axis_tdata;
        const bool olast = top->m_axis_tlast;
        const bool aw_fire = aw_pend && top->s_axil_awready;
        const bool w_fire = w_pend && top->s_axil_wready;
        const bool b_fire = top->s_axil_bvalid;
        const bool ar_fire = ar_pend && top->s_axil_arready;
        const bool r_fire = top->s_axil_rvalid;
        if (r_fire) { rdata = top->s_axil_rdata; rresp = top->s_axil_rresp; }
        if (b_fire) bresp = top->s_axil_bresp;

        top->clk = 1;
        top->eval();
        cycle++;

        // ---- update state
        if (in_stall && seg_first) seg_stall++;
        if (in_fire) {
            if (!seg_first) seg_first = cycle;
            seg_last = cycle;
            seg_beats++;
            bpos++; drv_valid = false;
        }
        if (out_fire) sink_beat(odata, olast);
        if (aw_fire) aw_pend = false;
        if (w_fire) w_pend = false;
        if (b_fire) {
            if (!b_wait || aw_pend || w_pend) error("unexpected BVALID");
            b_wait = false;
        }
        if (ar_fire) ar_pend = false;
        if (r_fire) {
            if (!r_wait || ar_pend) error("unexpected RVALID");
            r_wait = false;
        }
        if (in_fire || out_fire || aw_fire || w_fire || b_fire || ar_fire || r_fire)
            last_progress = cycle;
        else if (cycle - last_progress > watchdog)
            fatal("watchdog: no handshake progress");
    }

    void sink_beat(uint32_t d, bool last) {
        grp.push_back(d);
        if (!last) return;
        if (rtail - rhead >= RING) fatal("result ring overflow");
        Result& r = ring[rtail++ % RING];
        const size_t n = grp.size();
        r.nbeats = n;
        r.cycle = cycle;
        r.len_ok = n >= 2 && (n - 2) % 5 == 0;
        r.blobs.clear();
        last_marker_cycle = cycle;
        if (n >= 2) {
            r.m0 = grp[n - 2];
            r.m1 = grp[n - 1];
            for (size_t i = 0; i + 5 <= n - 2; i += 5) {
                const uint32_t* g = &grp[i];
                r.blobs.push_back(Blob{(int64_t)(g[0] & 0xFFFF), (int64_t)(g[0] >> 16), (int64_t)(g[1] & 0xFFFF),
                                       (int64_t)(g[1] >> 16), (int64_t)g[2], (int64_t)g[3], (int64_t)g[4]});
            }
        } else {
            r.m0 = r.m1 = 0;
        }
        grp.clear();
    }

    void reset() {
        top->rst = 1;
        top->s_axis_tvalid = 0;
        top->m_axis_tready = 0;
        top->s_axil_awvalid = 0;
        top->s_axil_wvalid = 0;
        top->s_axil_arvalid = 0;
        top->s_axil_bready = 0;
        top->s_axil_rready = 0;
        set_wstrb(top, 0);
        set_awprot(top, 0);
        set_arprot(top, 0);
        for (int i = 0; i < 8; i++) {
            top->clk = 0; top->eval();
            top->clk = 1; top->eval();
            cycle++;
        }
        top->rst = 0;
        last_progress = cycle;
    }

    // Synchronous reset while a frame is in flight (--rst): the frame is abandoned; every queue of the testbench
    // is cleared, frame_id restarts at 0, the registers return to their reset values (checked by the caller).
    uint64_t resets = 0, frames_after_reset = 0, frames_after_reset_bad = 0;
    bool after_reset = false;
    void hard_reset() {
        beats.clear(); bpos = 0; drv_valid = false; src_done = true;
        grp.clear(); rhead = rtail = 0; ehead = etail = 0;
        guard_drop = false; n_markers = 0;
        aw_pend = w_pend = b_wait = ar_pend = r_wait = false;
        reset();
        resets++;
        after_reset = true;
    }

    void axil_write(uint32_t addr, uint32_t data) {
        awaddr = addr; wdata = data;
        aw_pend = w_pend = b_wait = true;
        while (aw_pend || w_pend || b_wait) tick();
        if (bresp) error("BRESP=%u on write 0x%02x", bresp, addr);
    }
    // write with explicit byte strobes and AW/W skew (skew>0: W first by skew cycles, <0: AW first)
    void axil_write_skew(uint32_t addr, uint32_t data, uint32_t strb, int skew) {
        awaddr = addr; wdata = data;
        top->s_axil_wstrb = strb;
        if (skew > 0) { w_pend = true; aw_pend = false; } else if (skew < 0) { aw_pend = true; w_pend = false; }
        else { aw_pend = w_pend = true; }
        b_wait = true;
        for (int k = 0; k < (skew < 0 ? -skew : skew); k++) tick();
        if (skew > 0) aw_pend = true;
        if (skew < 0) w_pend = true;
        while (aw_pend || w_pend || b_wait) tick();
        top->s_axil_wstrb = 0xF;
        if (bresp) error("BRESP=%u on write 0x%02x", bresp, addr);
    }
    uint32_t axil_read(uint32_t addr) {
        araddr = addr;
        ar_pend = r_wait = true;
        while (ar_pend || r_wait) tick();
        if (rresp) error("RRESP=%u on read 0x%02x", rresp, addr);
        return rdata;
    }

    void write_config(const Config& c, bool readback) {
        axil_write(R_WIDTH, c.w);
        axil_write(R_HEIGHT, c.h);
        axil_write(R_THRESH, c.thresh);
        axil_write(R_POLARITY, c.polarity);
        axil_write(R_MASK_MODE, c.mask_mode);
        axil_write(R_MORPH_EN, c.morph_en);   // no effect in rle_top; reads back 0
        axil_write(R_MIN_AREA, c.min_area);
        if (readback) {
            const uint32_t a[7] = {R_WIDTH, R_HEIGHT, R_THRESH, R_POLARITY, R_MASK_MODE, R_MORPH_EN, R_MIN_AREA};
            const int v[7] = {c.w, c.h, c.thresh, c.polarity, c.mask_mode, 0, c.min_area};
            for (int i = 0; i < 7; i++) {
                uint32_t r = axil_read(a[i]);
                if (r != (uint32_t)v[i]) error("config readback 0x%02x: got %u want %d", a[i], r, v[i]);
            }
        }
    }

    // Check one marker against its expectation. Returns true if it matched.
    bool check(const Result& r, const Expect& e) {
        frames_checked++;
        bool ok = true;
        char why[256] = "";
        auto fail = [&](const char* m) { if (ok) snprintf(why, sizeof why, "%s", m); ok = false; };
        if (!r.len_ok) fail("group length not 5k+2");
        if ((r.m0 >> 24) != 0xEF) fail("marker magic != 0xEF");
        if (r.frame_id() != (int)(n_markers & 0xFF)) fail("frame_id");
        if (r.blob_count() != (int)r.blobs.size()) fail("blob_count != number of records");
        if (r.labels_used() > MAX_LABELS - 1) fail("labels_used > MAX_LABELS-1");
        if ((r.ferr() || r.ovf()) && !r.blobs.empty()) fail("records emitted with framing_err/overflow");
        if (r.m1 & 0xFFFC) fail("marker M1 reserved bits nonzero");
        int64_t pred = 0;
        if (e.aborted) {
            aborted_frames++;
            if (!r.ferr()) fail("aborted frame without framing_err");
        } else {
            if (r.ferr()) fail("framing_err on a well-formed frame");
            pred = rle_count_labels(e.mask.data(), e.W, e.H);
            const bool exp_ovf = pred > MAX_LABELS - 1;
            if (exp_ovf) overflow_frames++;
            if (r.ovf() != (int)exp_ovf) fail("overflow flag");
            if (r.labels_used() != (int)(exp_ovf ? MAX_LABELS - 1 : pred)) fail("labels_used");
            if (!exp_ovf && !r.ovf()) {
                bfs.label(e.mask.data(), e.W, e.H, e.min_area, ref);
                got = r.blobs;
                blobs_checked += ref.size();
                if (!multiset_equal(got, ref)) fail("blob multiset != BFS oracle");
            }
        }
        n_markers++;
        if (!ok) {
            mismatches++;
            if (printed++ < (uint64_t)max_print) {
                printf("MISMATCH frame %" PRIu64 " (%dx%d%s inj=%d min_area=%" PRId64 "): %s\n", e.tag, e.W, e.H,
                       e.aborted ? " aborted" : "", e.inj, e.min_area, why);
                printf("  marker frame_id=%d blob_count=%d labels_used=%d ferr=%d ovf=%d beats=%zu; expected "
                       "frame_id=%d labels_used=%" PRId64 "\n",
                       r.frame_id(), r.blob_count(), r.labels_used(), r.ferr(), r.ovf(), r.nbeats,
                       (int)((n_markers - 1) & 0xFF), pred);
                if (!e.aborted && e.W * e.H <= 1024) {
                    printf("  mask:\n");
                    for (int y = 0; y < e.H; y++) {
                        printf("    ");
                        for (int x = 0; x < e.W; x++) putchar(e.mask[y * e.W + x] ? '#' : '.');
                        putchar('\n');
                    }
                }
                if (!e.aborted) {
                    std::vector<Blob> g = r.blobs;
                    canonicalize(g);
                    int k = 0;
                    for (auto& b : g)
                        if (!std::binary_search(ref.begin(), ref.end(), b) && k++ < 8)
                            printf("  rtl-only    %s\n", blob_str(b).c_str());
                    k = 0;
                    for (auto& b : ref)
                        if (!std::binary_search(g.begin(), g.end(), b) && k++ < 8)
                            printf("  oracle-only %s\n", blob_str(b).c_str());
                }
            }
        }
        return ok;
    }
};

// ---------------------------------------------------------------- beat construction
// Builds the beats of one frame (two pixels per beat, ceil(W/2) beats per row; for odd W the high pixel of the
// last beat of each row is random padding) with an optional malformed injection, and pushes the Expect entries.
// Injection semantics (inj_arg = position argument, counted in beats; NB = beats per frame, WB = beats per row):
//   INJ_EARLY_EOL: TLAST=1 on a beat that is not the last of its row (W <= 2 -> LATE_EOL); rest still sent
//   INJ_LATE_EOL : TLAST=0 on the last beat of row (arg % H); rest still sent         -> 1 aborted marker
//   INJ_MID_SOF  : the first 1 + arg % (NB-1) beats, then the whole frame again        -> aborted + normal marker
//   INJ_STRAY    : 1 + arg % 4 non-SOF beats before the frame's SOF (dropped; STATUS.framing as in harness.cpp)
static uint32_t pad_salt = 0x9E3779B9u;
static uint32_t make_beat(const std::vector<uint8_t>& pix, int W, int k, int WB) {
    const int y = k / WB, bx = k % WB, x = 2 * bx;
    uint32_t lo = pix[(size_t)y * W + x];
    pad_salt = pad_salt * 1664525u + 1013904223u;
    uint32_t hi = (x + 1 < W) ? pix[(size_t)y * W + x + 1] : (pad_salt >> 24);
    return lo | (hi << 8) | (k == 0 ? 0x10000u : 0) | (bx == WB - 1 ? 0x20000u : 0);
}
static int build_frame(Sim& s, const FrameDesc& d, const uint8_t* mask, uint64_t tag) {
    const int W = d.w, H = d.h, N = W * H, WB = (W + 1) / 2, NB = WB * H;
    int inj = d.inj_type();
    const uint32_t arg = d.inj_arg();
    if (inj == INJ_EARLY_EOL && WB == 1) inj = INJ_LATE_EOL;
    if (inj == INJ_MID_SOF && NB == 1) inj = INJ_LATE_EOL;
    if (inj > INJ_STRAY) inj = INJ_NONE;
    auto& B = s.beats;
    auto beat = [&](int k) -> uint32_t { return make_beat(d.pix, W, k, WB); };
    const bool framing = inj != INJ_NONE && !(inj == INJ_STRAY && s.guard_drop);
    s.guard_drop = (inj == INJ_EARLY_EOL || inj == INJ_LATE_EOL);
    auto push_good = [&]() {
        Expect& e = s.push_expect();
        e.W = W; e.H = H; e.min_area = d.min_area; e.tag = tag; e.t_start = s.cycle; e.inj = inj;
        e.sets_framing = framing;
        e.mask.assign(mask, mask + N);
    };
    auto push_abort = [&](bool last) {
        Expect& e = s.push_expect();
        e.aborted = true; e.W = W; e.H = H; e.min_area = d.min_area; e.tag = tag; e.t_start = s.cycle;
        e.last_of_frame = last; e.inj = inj; e.sets_framing = framing;
    };
    switch (inj) {
    case INJ_STRAY: {
        int n = 1 + arg % 4;
        for (int i = 0; i < n; i++) B.push_back((uint32_t)(((arg * 7 + i * 13) & 0xFFFF) | ((i & 1) ? 0x20000u : 0)));
        for (int k = 0; k < NB; k++) B.push_back(beat(k));
        push_good();
        break;
    }
    case INJ_EARLY_EOL: {
        int q = arg % NB;
        if (q % WB == WB - 1) q--;
        for (int k = 0; k < NB; k++) B.push_back(beat(k) | (k == q ? 0x20000u : 0));
        push_abort(true);
        break;
    }
    case INJ_LATE_EOL: {
        int q = (arg % H) * WB + WB - 1;
        for (int k = 0; k < NB; k++) B.push_back(k == q ? (beat(k) & ~0x20000u) : beat(k));
        push_abort(true);
        break;
    }
    case INJ_MID_SOF: {
        int kk = 1 + arg % (NB - 1);
        for (int k = 0; k < kk; k++) B.push_back(beat(k));
        for (int k = 0; k < NB; k++) B.push_back(beat(k));
        push_abort(false);
        push_good();
        break;
    }
    default:
        for (int k = 0; k < NB; k++) B.push_back(beat(k));
        push_good();
    }
    return inj;
}

// ---------------------------------------------------------------- segment runner
// Runs frames from `src` (constant config) back-to-back until it is exhausted and all markers are checked,
// then reads/checks the RO registers and clears STATUS. on_result (optional) sees every (result, expect, ok).
struct SegStats {
    bool any_inj = false, any_ovf = false;
    uint32_t inj_mask = 0;  // bit per injection type seen in the segment
    int last_blob_count = -1, last_labels = -1;
    uint32_t regs[5] = {0, 0, 0, 0, 0};  // BLOB_COUNT, LABELS_USED, STALL_CYCLES, FRAME_COUNT, STATUS
};

template <class OnResult>
static void run_segment(Sim& s, Source* src, SegStats& st, OnResult on_result, uint64_t rst_at = 0) {
    s.src = src;
    s.src_done = false;
    s.seg_first = s.seg_last = s.seg_stall = s.seg_beats = 0;
    for (;;) {
        s.tick();
        if (rst_at && s.cycle >= rst_at && !(s.src_done && s.ehead == s.etail)) {
            s.hard_reset();   // abandon the segment; the caller checks the register reset values
            if (s.axil_read(R_FRAME_COUNT) != 0) s.error("FRAME_COUNT not 0 after a mid-frame reset");
            if (s.axil_read(R_STATUS) != 0) s.error("STATUS not 0 after a mid-frame reset");
            if (s.axil_read(R_VERSION) != VERSION_VAL) s.error("VERSION after a mid-frame reset");
            if (s.axil_read(R_WIDTH) != 64) s.error("WIDTH not reset to 64");
            return;
        }
        while (s.rhead != s.rtail) {
            Result& r = s.ring[s.rhead++ % RING];
            if (s.ehead == s.etail) {
                s.error("unexpected marker (no frame pending) frame_id=%d", r.frame_id());
                s.n_markers++;
                continue;
            }
            Expect& e = s.exp[s.ehead++ % RING];
            bool ok = s.check(r, e);
            if (s.after_reset) {
                s.frames_after_reset++;
                if (!ok) s.frames_after_reset_bad++;
                s.after_reset = false;
            }
            if (e.inj != INJ_NONE) st.inj_mask |= 1u << e.inj;
            if (e.sets_framing) st.any_inj = true;
            if (r.ovf()) st.any_ovf = true;
            st.last_blob_count = r.blob_count();
            st.last_labels = r.labels_used();
            on_result(r, e, ok);
        }
        if (s.src_done && s.ehead == s.etail && s.bpos == s.beats.size() && !s.drv_valid) break;
    }
    // RO registers: they are updated a few cycles after the marker is pushed (frame_done follows the scanner's
    // M1 push), so the marker can reach the sink first. Poll FRAME_COUNT until it matches, then read the rest.
    {
        const uint64_t t_marker = s.last_marker_cycle, t_poll = s.cycle;
        uint32_t fc = 0;
        for (int k = 0; k < 64; k++) {
            fc = s.axil_read(R_FRAME_COUNT);
            if (fc == (uint32_t)s.n_markers) break;
        }
        if (fc != (uint32_t)s.n_markers)
            s.error("FRAME_COUNT %u did not reach %" PRIu64 " within 64 polls", fc, s.n_markers);
        else if (s.n_markers && t_poll - t_marker <= 2) {  // only when polling started right after the marker
            uint64_t lat = s.cycle - t_marker;
            if (lat > s.max_reg_latency) s.max_reg_latency = lat;
        }
    }
    st.regs[0] = s.axil_read(R_BLOB_COUNT);
    st.regs[1] = s.axil_read(R_LABELS_USED);
    st.regs[2] = s.axil_read(R_STALL_CYCLES);
    st.regs[3] = s.axil_read(R_FRAME_COUNT);
    st.regs[4] = s.axil_read(R_STATUS);
    if (st.last_blob_count >= 0 && st.regs[0] != (uint32_t)st.last_blob_count)
        s.error("BLOB_COUNT reg %u != marker %d", st.regs[0], st.last_blob_count);
    if (st.last_labels >= 0 && st.regs[1] != (uint32_t)st.last_labels)
        s.error("LABELS_USED reg %u != marker %d", st.regs[1], st.last_labels);
    if (st.regs[3] != (uint32_t)s.n_markers)
        s.error("FRAME_COUNT reg %u != markers %" PRIu64, st.regs[3], s.n_markers);
    const uint32_t exp_status = (st.any_inj ? 1u : 0u) | (st.any_ovf ? 2u : 0u);
    if (st.regs[4] != exp_status) s.error("STATUS %u != expected %u (injections seen: mask 0x%x)", st.regs[4], exp_status, st.inj_mask);
    if (st.regs[4]) {
        s.axil_write(R_STATUS, 3);
        uint32_t v = s.axil_read(R_STATUS);
        if (v) s.error("STATUS not cleared by W1C (0x%x)", v);
    }
}

// ---------------------------------------------------------------- random frame generation
static void gen_shape(Rng& r, int W, int H, uint8_t* m) {
    const int N = W * H;
    std::memset(m, 0, N);
    auto set = [&](int x, int y) { if (x >= 0 && x < W && y >= 0 && y < H) m[y * W + x] = 1; };
    switch (r.below(15)) {
    case 0: { double p = r.uni(); for (int i = 0; i < N; i++) m[i] = r.uni() < p; break; }
    case 1: { double p = r.uni() * 0.1; for (int i = 0; i < N; i++) m[i] = r.uni() < p; break; }
    case 2: { double p = 0.8 + r.uni() * 0.2; for (int i = 0; i < N; i++) m[i] = r.uni() < p; break; }
    case 3: {
        int n = r.range(1, 30);
        for (int k = 0; k < n; k++) {
            int x0 = r.below(W), y0 = r.below(H), w = r.range(1, std::max(1, W / 3)), h = r.range(1, std::max(1, H / 3));
            for (int y = y0; y < y0 + h; y++) for (int x = x0; x < x0 + w; x++) set(x, y);
        }
        break;
    }
    case 4: { int sp = r.range(2, 5); for (int y = 0; y < H; y += sp) for (int x = 0; x < W; x += sp) set(x, y); break; }
    case 5: { int ph = r.below(2); for (int y = 0; y < H; y++) for (int x = 0; x < W; x++) m[y * W + x] = ((x + y + ph) & 1); break; }
    case 6: {  // comb
        int pitch = r.range(2, 4); bool up = r.below(2);
        for (int y = 0; y < H; y++) for (int x = 0; x < W; x += pitch) set(x, y);
        for (int x = 0; x < W; x++) set(x, up ? H - 1 : 0);
        break;
    }
    case 7: {  // stripes
        int k = r.below(3), pitch = r.range(2, 4);
        for (int y = 0; y < H; y++) for (int x = 0; x < W; x++)
            m[y * W + x] = k == 0 ? (y % pitch == 0) : k == 1 ? (x % pitch == 0) : ((x + y) % pitch == 0);
        break;
    }
    case 8: std::memset(m, 1, N); break;
    case 9: break;
    case 10: set(r.below(W), r.below(H)); break;
    case 11: {  // staircase diagonals merging at the bottom row
        int step = r.range(1, 3);
        for (int k = 0; k < W + H; k += 2 * step) for (int y = 0; y < H; y++) set(k - y, y);
        for (int x = 0; x < W; x++) set(x, H - 1);
        break;
    }
    case 12: {  // random walks
        int n = r.range(1, 6);
        for (int k = 0; k < n; k++) {
            int x = r.below(W), y = r.below(H), len = r.range(1, 4 * (W + H));
            for (int i = 0; i < len; i++) { set(x, y); x += r.range(-1, 1); y += r.range(-1, 1); }
        }
        break;
    }
    case 13: {  // W / zig-zag bars: merges in first/last rows
        int arms = r.range(2, 7);
        std::vector<int> xs;
        for (int i = 0; i < arms; i++) xs.push_back(arms == 1 ? 0 : (int)((int64_t)i * (W - 1) / (arms - 1)));
        for (int x : xs) for (int y = 0; y < H; y++) set(x, y);
        for (int i = 0; i + 1 < arms; i++) for (int x = xs[i]; x <= xs[i + 1]; x++) set(x, i % 2 ? 0 : H - 1);
        break;
    }
    default: {  // concentric square rings
        int step = r.range(2, 4);
        for (int y = 0; y < H; y++) for (int x = 0; x < W; x++) {
            int dx = std::abs(2 * x - (W - 1)), dy = std::abs(2 * y - (H - 1));
            m[y * W + x] = ((std::max(dx, dy) / 2) % step) == 0;
        }
    }
    }
}

// Fill d.pix so that the front-end (cfg) sees mask m (where representable); random upper bits in mask mode.
static void paint(Rng& r, const Config& c, const uint8_t* m, int N, std::vector<uint8_t>& pix) {
    pix.resize(N);
    for (int i = 0; i < N; i++) {
        if (c.mask_mode) { pix[i] = (uint8_t)((r.next() & 0xFE) | m[i]); continue; }
        bool gt = m[i] ^ c.polarity;  // want v > thresh
        if (gt && c.thresh < 255) pix[i] = (uint8_t)r.range(c.thresh + 1, 255);
        else if (!gt) pix[i] = (uint8_t)r.range(0, c.thresh);
        else pix[i] = (uint8_t)r.next();
    }
}

static int rand_dim(Rng& r, int maxd) {
    double u = r.uni();
    if (u < 0.35) return r.range(1, std::min(8, maxd));
    if (u < 0.7) return r.range(1, std::min(32, maxd));
    return r.range(1, maxd);
}

static Config rand_config(Rng& r, int W, int H) {
    Config c;
    c.w = W; c.h = H;
    c.mask_mode = r.below(2);
    c.thresh = r.chance(0.1) ? (r.below(2) ? 0 : 255) : r.range(0, 255);
    c.polarity = r.below(2);
    c.morph_en = r.chance(0.2);
    c.min_area = r.chance(0.7) ? 0 : r.range(1, 30);
    return c;
}

struct FrameSource : Source {
    // generic source: emits frames via a generator callback
    FrameDesc d;
    std::vector<uint8_t> mask, tmp;
    uint64_t next_tag = 0, remaining = 0;
    void make_mask() {
        const int N = d.w * d.h;
        mask.resize(N);
        binarize(d.pix.data(), N, d.thresh, d.polarity, d.mask_mode, mask.data());
        (void)tmp;   // no morphology in rle_top: MORPH_EN has no effect
    }
};

struct RandomSource : FrameSource {
    Rng& r;
    Config cfg;
    double p_mal;
    std::vector<uint8_t> shape;
    uint64_t frames_made = 0;
    RandomSource(Rng& rr, double pm) : r(rr), p_mal(pm) {}
    bool next_frame(Sim& s) override {
        if (!remaining) return false;
        remaining--;
        const int N = cfg.w * cfg.h;
        shape.resize(N);
        gen_shape(r, cfg.w, cfg.h, shape.data());
        d.w = cfg.w; d.h = cfg.h; d.thresh = cfg.thresh; d.polarity = cfg.polarity; d.mask_mode = cfg.mask_mode;
        d.morph_en = cfg.morph_en; d.min_area = cfg.min_area;
        paint(r, cfg, shape.data(), N, d.pix);
        d.flags = 0;
        if (r.chance(p_mal)) d.flags = (uint32_t)r.range(1, 4) | ((uint32_t)(r.next() & 0xFFFFFF) << 8);
        make_mask();
        build_frame(s, d, mask.data(), next_tag++);
        frames_made++;
        return true;
    }
};

struct ExhaustiveSource : Source {
    int W, H, N;
    uint64_t idx, end;
    std::vector<uint8_t> mask, pix;
    ExhaustiveSource(int w, int h, uint64_t start, uint64_t count) : W(w), H(h), N(w * h), idx(start), end(start + count) {
        mask.resize(N);
    }
    bool next_frame(Sim& s) override {
        if (idx >= end) return false;
        for (int p = 0; p < N; p++) mask[p] = (idx >> p) & 1;
        pix.assign(mask.begin(), mask.end());
        const int WB = (W + 1) / 2;
        for (int k = 0; k < WB * H; k++) s.beats.push_back(make_beat(pix, W, k, WB));
        Expect& e = s.push_expect();
        e.W = W; e.H = H; e.min_area = 0; e.tag = idx; e.t_start = s.cycle;
        e.mask.assign(mask.begin(), mask.end());
        idx++;
        return true;
    }
};

struct OneFrameSource : FrameSource {
    uint64_t tag = 0;
    bool pending = false;
    bool next_frame(Sim& s) override {
        if (!pending) return false;
        pending = false;
        make_mask();
        build_frame(s, d, mask.data(), tag);
        return true;
    }
};

// ---------------------------------------------------------------- main
static void usage() {
    fprintf(stderr,
            "usage: harness MODE [opts]\n"
            "  --file in.bin --out out.bin\n"
            "  --exhaustive W H [--start i] [--count n]\n"
            "  --random N [--maxw W] [--maxh H] [--stream] [--malformed P]\n"
            "  common: --seed S --gap P --bp P --watchdog CYC --max-print N --cov-file F --quiet\n");
    exit(2);
}

int main(int argc, char** argv) {
    std::string mode, fin, fout;
    int ex_w = 0, ex_h = 0, maxw = 128, maxh = 128;
    uint64_t start = 0, count = UINT64_MAX, nrand = 0, seed = 1, watchdog = 200000;
    double gap = 0, bp = 0, p_mal = 0.05, p_rst = 0;
    bool stream = false, quiet = false;
    int max_print = 10;
    std::string cov_file = "coverage.dat";
    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        auto need = [&](int k) { if (i + k >= argc) usage(); };
        if (a == "--file") { need(1); mode = "file"; fin = argv[++i]; }
        else if (a == "--out") { need(1); fout = argv[++i]; }
        else if (a == "--exhaustive") { need(2); mode = "exh"; ex_w = atoi(argv[++i]); ex_h = atoi(argv[++i]); }
        else if (a == "--start") { need(1); start = strtoull(argv[++i], 0, 0); }
        else if (a == "--count") { need(1); count = strtoull(argv[++i], 0, 0); }
        else if (a == "--regtest") { need(1); mode = "regtest"; nrand = strtoull(argv[++i], 0, 0); }
        else if (a == "--random") { need(1); mode = "rand"; nrand = strtoull(argv[++i], 0, 0); }
        else if (a == "--rst") { need(1); p_rst = atof(argv[++i]); }   // random mode: P(reset during a frame)
        else if (a == "--maxw") { need(1); maxw = atoi(argv[++i]); }
        else if (a == "--maxh") { need(1); maxh = atoi(argv[++i]); }
        else if (a == "--stream") stream = true;
        else if (a == "--malformed") { need(1); p_mal = atof(argv[++i]); }
        else if (a == "--seed") { need(1); seed = strtoull(argv[++i], 0, 0); }
        else if (a == "--gap") { need(1); gap = atof(argv[++i]); }
        else if (a == "--bp") { need(1); bp = atof(argv[++i]); }
        else if (a == "--watchdog") { need(1); watchdog = strtoull(argv[++i], 0, 0); }
        else if (a == "--max-print") { need(1); max_print = atoi(argv[++i]); }
        else if (a == "--cov-file") { need(1); cov_file = argv[++i]; }
        else if (a == "--quiet") quiet = true;
        else if (a.rfind("+", 0) == 0) {}  // verilator plusargs
        else { fprintf(stderr, "unknown option %s\n", a.c_str()); usage(); }
    }
    if (mode.empty()) usage();
    maxw = std::min(maxw, MAX_W);
    maxh = std::min(maxh, MAX_W);

    Sim s(argc, argv, seed);
    s.gap = gap; s.bp = bp; s.watchdog = watchdog; s.max_print = max_print; s.cov_file = cov_file; s.quiet = quiet;
    s.reset();
    uint32_t ver = s.axil_read(R_VERSION);
    if (ver != VERSION_VAL) s.error("VERSION 0x%08x != 0x%08x", ver, VERSION_VAL);
    if (s.axil_read(R_FRAME_COUNT) != 0) s.error("FRAME_COUNT not 0 after reset");
    if (s.axil_read(R_STATUS) != 0) s.error("STATUS not 0 after reset");

    auto t0 = std::chrono::steady_clock::now();
    const char* tag = "";
    uint64_t frames_in = 0;

    if (mode == "exh") {
        tag = "exhaustive";
        const int N = ex_w * ex_h;
        if (ex_w < 1 || ex_h < 1 || N > 40 || ex_w > MAX_W || ex_h > MAX_W) { fprintf(stderr, "bad W/H\n"); return 2; }
        const uint64_t total = 1ull << N;
        if (start > total) start = total;
        if (count > total - start) count = total - start;
        Config c; c.w = ex_w; c.h = ex_h; c.mask_mode = 1; c.morph_en = 0; c.min_area = 0;
        s.write_config(c, true);
        ExhaustiveSource src(ex_w, ex_h, start, count);
        SegStats st;
        run_segment(s, &src, st, [](const Result&, const Expect&, bool) {});
        frames_in = count;
        if (!quiet) printf("exhaustive %dx%d frames [%" PRIu64 ", %" PRIu64 ")\n", ex_w, ex_h, start, start + count);
    } else if (mode == "regtest") {
        // register-bank stress: random address / data / byte strobes / AW-W skew, mirrored RW registers,
        // W1C STATUS, unmapped and read-only writes; then a frame with WIDTH/HEIGHT above MAX_W (clamped)
        tag = "regtest";
        Rng r(seed ^ 0x77ull);
        const uint32_t rw[7] = {R_THRESH, R_POLARITY, R_MASK_MODE, R_MORPH_EN, R_MIN_AREA, R_WIDTH, R_HEIGHT};
        const uint32_t msk[7] = {0xFF, 1, 1, 1, 0x1FFFFF, 0xFFFF, 0xFFFF};
        uint32_t mir[7] = {127, 0, 0, 0, 0, 64, 64};
        for (uint64_t t = 0; t < nrand; t++) {
            uint32_t addr = (uint32_t)r.below(256);
            if (r.chance(0.6)) addr = rw[r.below(7)] | (uint32_t)r.below(4);
            uint32_t data = (uint32_t)r.next();
            if (r.chance(0.2)) data = r.below(2) ? 0xFFFFFFFFu : 0;
            uint32_t strb = r.chance(0.5) ? 0xF : (uint32_t)r.below(16);
            int skew = r.chance(0.5) ? 0 : (int)r.range(-3, 3);
            s.axil_write_skew(addr, data, strb, skew);
            for (int i = 0; i < 7; i++)
                if ((addr >> 2) == (rw[i] >> 2)) {
                    uint32_t v = mir[i];
                    for (int b = 0; b < 4; b++) if (strb >> b & 1) v = (v & ~(0xFFu << (8 * b))) | (data & (0xFFu << (8 * b)));
                    mir[i] = v & msk[i];
                }
            uint32_t ra = r.chance(0.7) ? rw[r.below(7)] : (uint32_t)r.below(256);
            uint32_t got = s.axil_read(ra);
            for (int i = 0; i < 7; i++)
                if ((ra >> 2) == (rw[i] >> 2) && got != (rw[i] == R_MORPH_EN ? 0u : mir[i]))
                    s.error("regtest 0x%02x: got 0x%x want 0x%x", ra, got, rw[i] == R_MORPH_EN ? 0u : mir[i]);
            if ((ra >> 2) > (R_VERSION >> 2) && got != 0) s.error("regtest unmapped 0x%02x read 0x%x", ra, got);
            if ((ra >> 2) == (R_VERSION >> 2) && got != VERSION_VAL) s.error("regtest VERSION");
        }
        // big frames: WIDTH/HEIGHT written above MAX_W are clamped to MAX_W; full frame (area 2^20), MORPH_EN set
        // (no effect),
        // then the same with MIN_AREA above the area (no blobs), then a random dense frame
        for (int k = 0; k < 3; k++) {
            OneFrameSource src;
            Config c; c.w = MAX_W; c.h = MAX_W; c.mask_mode = 1; c.morph_en = (k != 1); c.thresh = 0; c.polarity = 0;
            c.min_area = (k == 1) ? 0x1FFFFF : 0;
            s.write_config(c, false);
            s.axil_write(R_WIDTH, 0xFFFF); s.axil_write(R_HEIGHT, 0x8000 + MAX_W);
            src.d.w = c.w; src.d.h = c.h; src.d.thresh = 0; src.d.polarity = 0; src.d.mask_mode = 1;
            src.d.morph_en = c.morph_en; src.d.min_area = c.min_area; src.d.flags = 0;
            src.d.pix.assign((size_t)c.w * c.h, 1);
            if (k == 2) for (auto& p : src.d.pix) p = (r.below(100) < 85);
            src.pending = true; src.tag = k;
            SegStats st;
            run_segment(s, &src, st, [](const Result&, const Expect&, bool) {});
            frames_in++;
        }
    } else if (mode == "rand") {
        tag = stream ? "random-stream" : "random";
        Rng r(seed ^ 0xA5A5A5A5ull);
        RandomSource src(r, p_mal);
        uint64_t left = nrand;
        while (left) {
            int W = rand_dim(r, maxw), H = rand_dim(r, maxh);
            src.cfg = rand_config(r, W, H);
            uint64_t n = stream ? std::min<uint64_t>(left, r.range(1, 64)) : 1;
            src.remaining = n;
            left -= n;
            s.write_config(src.cfg, r.chance(0.1));
            SegStats st;
            uint64_t rst_at = 0;
            if (r.chance(p_rst))   // reset somewhere between the first beat and (about) the end of the scan
                rst_at = s.cycle + 1 + r.below((uint32_t)(n * ((uint64_t)W * H * 3 / 2 + 400)));
            run_segment(s, &src, st, [](const Result&, const Expect&, bool) {}, rst_at);
        }
        frames_in = nrand;
    } else if (mode == "file") {
        tag = "file";
        if (fout.empty()) usage();
        FILE* fi = fopen(fin.c_str(), "rb");
        FILE* fo = fopen(fout.c_str(), "wb");
        if (!fi || !fo) { perror("open"); return 2; }
        OneFrameSource src;
        std::vector<std::pair<Result, Expect>> recs;
        int rc;
        while ((rc = read_frame(fi, src.d)) == 1) {
            if ((int)src.d.w < 1 || (int)src.d.h < 1 || (int)src.d.w > MAX_W || (int)src.d.h > MAX_W) {
                fprintf(stderr, "frame %" PRIu64 ": bad size %ux%u\n", frames_in, src.d.w, src.d.h);
                return 2;
            }
            Config c; c.w = src.d.w; c.h = src.d.h; c.thresh = src.d.thresh; c.polarity = src.d.polarity;
            c.mask_mode = src.d.mask_mode; c.morph_en = src.d.morph_en; c.min_area = src.d.min_area;
            s.write_config(c, false);
            src.tag = frames_in;
            src.pending = true;
            recs.clear();
            SegStats st;
            run_segment(s, &src, st, [&](const Result& r, const Expect& e, bool) { recs.emplace_back(r, e); });
            for (size_t k = 0; k < recs.size(); k++) {
                const Result& r = recs[k].first;
                const bool lastrec = k + 1 == recs.size();
                uint32_t h[17] = {MAGIC_RES_RLE, (uint32_t)frames_in, (uint32_t)r.frame_id(), (uint32_t)r.blob_count(),
                                  (uint32_t)r.labels_used(), (uint32_t)r.ferr(), (uint32_t)r.ovf(),
                                  lastrec ? st.regs[0] : ~0u, lastrec ? st.regs[1] : ~0u, lastrec ? st.regs[2] : ~0u,
                                  lastrec ? st.regs[3] : ~0u, lastrec ? st.regs[4] : ~0u,
                                  (uint32_t)(r.cycle - recs[k].second.t_start), (uint32_t)r.blobs.size(),
                                  lastrec ? (uint32_t)s.seg_stall : ~0u, lastrec ? (uint32_t)(s.seg_last - s.seg_first) : ~0u,
                                  lastrec ? (uint32_t)s.seg_beats : ~0u};
                fwrite(h, 4, 17, fo);
                for (auto& b : r.blobs) {
                    uint32_t v[7] = {(uint32_t)b.xmin, (uint32_t)b.ymin, (uint32_t)b.w, (uint32_t)b.h,
                                     (uint32_t)b.area, (uint32_t)b.sum_x, (uint32_t)b.sum_y};
                    fwrite(v, 4, 7, fo);
                }
            }
            frames_in++;
        }
        fclose(fi);
        fclose(fo);
        if (rc < 0) { fprintf(stderr, "frame file format error at frame %" PRIu64 "\n", frames_in); s.errors++; }
    }

    double secs = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    if (p_rst > 0)
        printf("RESETS resets=%" PRIu64 " frames_after_reset=%" PRIu64 " frames_after_reset_bad=%" PRIu64 "\n",
               s.resets, s.frames_after_reset, s.frames_after_reset_bad);
    printf("RESULT mode=%s frames=%" PRIu64 " markers=%" PRIu64 " mismatches=%" PRIu64 " errors=%" PRIu64
           " cycles=%" PRIu64 " blobs=%" PRIu64 " aborted=%" PRIu64 " overflow=%" PRIu64
           " reg_latency_max=%" PRIu64 " seconds=%.2f frames_per_s=%.0f\n",
           tag, frames_in, s.n_markers, s.mismatches, s.errors, s.cycle, s.blobs_checked, s.aborted_frames,
           s.overflow_frames, s.max_reg_latency, secs, secs > 0 ? s.frames_checked / secs : 0.0);
    const bool ok = s.mismatches == 0 && s.errors == 0;
    s.finish();
    return ok ? 0 : 1;
}
