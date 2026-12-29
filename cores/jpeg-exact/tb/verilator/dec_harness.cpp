// File-driven Verilator harness for the decoder top jpeg_dec_top (docs/dec_spec.md).
//
//   dec_harness <script.txt> <outdir> [--seed N] [--tready PROFILE] [--tvalid-gap P]
//               [--max-cycles N] [--watchdog N] [--coverage file]
//
// PROFILE: 100 | 90 | 50 | 10 | bursty (same PRNG and profiles as tb/verilator/harness.cpp).
//
// Script language (one command per line, '#' starts a comment):
//   W <addr> <value>          AXI4-Lite write (BRESP must be OKAY)
//   R <addr> <name>           AXI4-Lite read, stored as <name> in regs.json
//   FILE <path.jpg> [TRUNC n] [FLIP seed nflips] [FMT gray|rgb|ycc]
//                             queue the file's bytes on s_axis (TLAST on the last streamed byte).
//                             TRUNC keeps the first n bytes; FLIP xors nflips seeded random bits at
//                             byte offsets >= 2 (applied after TRUNC, so every flip is streamed).
//                             FMT decides how frames are written (default rgb). Files queue
//                             back-to-back; the script continues while they stream.
//   WAIT_IDLE                 wait until no FILE is pending, m_axis has been quiet for 3000 cycles
//                             and STATUS.busy == 0
//
// Output: <outdir>/frame_<n>.raw (per pixel: gray -> Y=[7:0]; rgb -> R=[23:16],G=[7:0],B=[15:8];
// ycc -> Y=[7:0],Cb=[15:8],Cr=[23:16]) and frame_<n>.json {w,h,bytes_per_px,fmt,file,...};
// <outdir>/in_<k>.jpg (the bytes actually streamed for FILE k), regs.json, result.json.
// A frame starts at a TUSER beat and ends at the next TUSER beat or at the end of the run.
// Exit 0 = pass, 1 = fail, 2 = usage.
#include <verilated.h>
#if VM_COVERAGE
#include <verilated_cov.h>
#endif
#include "Vjpeg_dec_top.h"

#include <cerrno>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <fstream>
#include <memory>
#include <sstream>
#include <string>
#include <sys/stat.h>
#include <vector>

// ---------------------------------------------------------------------------
// Deterministic PRNG (xorshift64*), identical to the encoder harness.
// scripts/run_dec_corrupt.py mirrors Rng/mix_seed to predict FLIP positions.
// ---------------------------------------------------------------------------
struct Rng {
    uint64_t s;
    explicit Rng(uint64_t seed) : s(seed ? seed : 0x9E3779B97F4A7C15ull) {
        for (int i = 0; i < 8; ++i) next();
    }
    uint64_t next() {
        s ^= s >> 12;
        s ^= s << 25;
        s ^= s >> 27;
        return s * 0x2545F4914F6CDD1Dull;
    }
    uint32_t below(uint32_t n) { return n ? (uint32_t)((next() >> 32) % n) : 0; }
    bool percent(int p) { return (int)below(100) < p; }
};

static uint64_t mix_seed(uint64_t seed, uint64_t stream) {
    uint64_t z = seed * 0x9E3779B97F4A7C15ull + stream * 0xD1B54A32D192ED03ull + 0x632BE59BD9B4E019ull;
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBull;
    return z ^ (z >> 31);
}

// ---------------------------------------------------------------------------
enum Fmt { FMT_GRAY, FMT_RGB, FMT_YCC };
static const char* fmt_name(int f) { return f == FMT_GRAY ? "gray" : f == FMT_YCC ? "ycc" : "rgb"; }

struct FileIn {
    std::string path;
    std::vector<uint8_t> bytes;
    long trunc = -1;
    uint64_t flip_seed = 0;
    int nflips = 0;
    std::vector<std::pair<long, int>> flips;   // (byte offset, bit)
    int fmt = FMT_RGB;
    int index = 0;
    // run-time
    int64_t first_cycle = -1, last_cycle = -1;
    uint64_t accepted = 0;
};

struct Cmd {
    enum Kind { W, R, FILE_, WAIT_IDLE } kind;
    uint32_t addr = 0, value = 0;
    std::string name;
    int file = -1;
    int line = 0;
};

static std::string g_outdir;
static std::vector<std::string> g_errors;
static void fail(const std::string& m) {
    if (g_errors.size() < 50) g_errors.push_back(m);
}

static std::string json_escape(const std::string& s) {
    std::string o;
    for (char c : s) {
        if (c == '"' || c == '\\') { o += '\\'; o += c; }
        else if ((unsigned char)c < 0x20) { char b[8]; snprintf(b, sizeof b, "\\u%04x", c); o += b; }
        else o += c;
    }
    return o;
}

static bool parse_num(const std::string& t, uint64_t& v) {
    if (t.empty()) return false;
    char* end = nullptr;
    errno = 0;
    if (t.size() > 2 && t[0] == '0' && (t[1] == 'x' || t[1] == 'X'))
        v = strtoull(t.c_str() + 2, &end, 16);
    else
        v = strtoull(t.c_str(), &end, 10);
    return errno == 0 && end && *end == 0;
}

static bool parse_script(const std::string& path, std::vector<Cmd>& cmds, std::vector<FileIn>& files) {
    std::ifstream f(path);
    if (!f) { fprintf(stderr, "cannot open script %s\n", path.c_str()); return false; }
    std::string line;
    int ln = 0;
    std::string dir = path.find('/') == std::string::npos ? "." : path.substr(0, path.rfind('/'));
    while (std::getline(f, line)) {
        ++ln;
        auto hash = line.find('#');
        if (hash != std::string::npos) line = line.substr(0, hash);
        std::istringstream ss(line);
        std::vector<std::string> t;
        std::string x;
        while (ss >> x) t.push_back(x);
        if (t.empty()) continue;
        Cmd c;
        c.line = ln;
        uint64_t a, v;
        auto bad = [&](const std::string& why) {
            fprintf(stderr, "%s:%d: %s\n", path.c_str(), ln, why.c_str());
            return false;
        };
        if (t[0] == "W") {
            if (t.size() != 3 || !parse_num(t[1], a) || !parse_num(t[2], v)) return bad("W <addr> <value>");
            c.kind = Cmd::W; c.addr = (uint32_t)a; c.value = (uint32_t)v;
        } else if (t[0] == "R") {
            if (t.size() != 3 || !parse_num(t[1], a)) return bad("R <addr> <name>");
            c.kind = Cmd::R; c.addr = (uint32_t)a; c.name = t[2];
        } else if (t[0] == "FILE") {
            if (t.size() < 2) return bad("FILE <path.jpg> [TRUNC n] [FLIP seed nflips] [FMT gray|rgb|ycc]");
            FileIn fi;
            fi.path = t[1];
            struct stat st;
            if (fi.path[0] != '/' && stat(fi.path.c_str(), &st) != 0) fi.path = dir + "/" + fi.path;
            for (size_t i = 2; i < t.size(); ++i) {
                if (t[i] == "TRUNC" && i + 1 < t.size()) {
                    if (!parse_num(t[++i], v) || v < 1) return bad("TRUNC n (n >= 1)");
                    fi.trunc = (long)v;
                } else if (t[i] == "FLIP" && i + 2 < t.size()) {
                    if (!parse_num(t[i + 1], fi.flip_seed) || !parse_num(t[i + 2], v)) return bad("FLIP seed n");
                    fi.nflips = (int)v;
                    i += 2;
                } else if (t[i] == "FMT" && i + 1 < t.size()) {
                    std::string m = t[++i];
                    if (m == "gray") fi.fmt = FMT_GRAY;
                    else if (m == "rgb") fi.fmt = FMT_RGB;
                    else if (m == "ycc") fi.fmt = FMT_YCC;
                    else return bad("FMT gray|rgb|ycc");
                } else {
                    return bad("unknown FILE option " + t[i]);
                }
            }
            std::ifstream in(fi.path, std::ios::binary);
            if (!in) return bad("cannot open " + fi.path);
            fi.bytes.assign(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
            if (fi.bytes.empty()) return bad("empty file " + fi.path);
            if (fi.trunc > 0 && (size_t)fi.trunc < fi.bytes.size()) fi.bytes.resize(fi.trunc);
            if (fi.nflips > 0) {
                if (fi.bytes.size() <= 2) return bad("FLIP needs a file longer than 2 bytes");
                Rng r(mix_seed(fi.flip_seed, 3));
                for (int k = 0; k < fi.nflips; ++k) {
                    long pos = 2 + (long)r.below((uint32_t)(fi.bytes.size() - 2));
                    int bit = (int)r.below(8);
                    fi.bytes[pos] ^= (uint8_t)(1u << bit);
                    fi.flips.emplace_back(pos, bit);
                }
            }
            fi.index = (int)files.size();
            c.kind = Cmd::FILE_;
            c.file = fi.index;
            files.push_back(std::move(fi));
        } else if (t[0] == "WAIT_IDLE") {
            c.kind = Cmd::WAIT_IDLE;
        } else {
            return bad("unknown command");
        }
        cmds.push_back(std::move(c));
    }
    return true;
}

// ---------------------------------------------------------------------------
struct Frame {
    int index = 0;
    int file = -1;          // index of the latest FILE whose first byte was accepted at SOF time
    int fmt = FMT_RGB;
    uint64_t sof_cycle = 0, end_cycle = 0;
    std::vector<uint32_t> px;
    std::vector<long> line_len;
    long cur_line = 0;      // pixels in the current (open) line
};

struct FrameOut {
    int w, h, bpp, file;
    std::string fmt;
    uint64_t pixels, sof_cycle, end_cycle;
    bool complete;
};

int main(int argc, char** argv) {
    if (argc < 3) {
        fprintf(stderr,
                "usage: %s <script.txt> <outdir> [--seed N] [--tready 100|90|50|10|bursty] "
                "[--tvalid-gap P] [--max-cycles N] [--watchdog N] [--coverage file]\n",
                argv[0]);
        return 2;
    }
    std::string script = argv[1];
    g_outdir = argv[2];
    uint64_t seed = 1, max_cycles = 0, watchdog = 0;
    std::string profile = "100", cov_file;
    int gap = 0;
    for (int i = 3; i < argc; ++i) {
        std::string a = argv[i];
        auto val = [&]() -> std::string {
            if (i + 1 >= argc) { fprintf(stderr, "missing value for %s\n", a.c_str()); exit(2); }
            return argv[++i];
        };
        uint64_t v;
        if (a == "--seed") { if (!parse_num(val(), seed)) return 2; }
        else if (a == "--tready") {
            profile = val();
            if (profile != "100" && profile != "90" && profile != "50" && profile != "10" && profile != "bursty") {
                fprintf(stderr, "bad --tready profile %s\n", profile.c_str());
                return 2;
            }
        } else if (a == "--tvalid-gap") { if (!parse_num(val(), v) || v > 99) return 2; gap = (int)v; }
        else if (a == "--max-cycles") { if (!parse_num(val(), max_cycles)) return 2; }
        else if (a == "--watchdog") { if (!parse_num(val(), watchdog)) return 2; }
        else if (a == "--coverage") { cov_file = val(); }
        else if (a.size() && a[0] == '+') { /* plusarg: passed to Verilator */ }
        else { fprintf(stderr, "unknown option %s\n", a.c_str()); return 2; }
    }
    mkdir(g_outdir.c_str(), 0755);

    std::vector<Cmd> cmds;
    std::vector<FileIn> files;
    if (!parse_script(script, cmds, files)) return 2;
    uint64_t total_bytes = 0;
    for (auto& f : files) total_bytes += f.bytes.size();
    if (!max_cycles) max_cycles = 20000000ull + 2000ull * total_bytes;
    for (auto& f : files) {   // the bytes actually streamed (after TRUNC / FLIP)
        char name[64];
        snprintf(name, sizeof name, "/in_%d.jpg", f.index);
        FILE* fo = fopen((g_outdir + name).c_str(), "wb");
        if (fo) { fwrite(f.bytes.data(), 1, f.bytes.size(), fo); fclose(fo); }
    }

    auto ctx = std::make_unique<VerilatedContext>();
    ctx->commandArgs(argc, argv);
    ctx->randReset(0);
    auto top = std::make_unique<Vjpeg_dec_top>(ctx.get(), "TOP");

    Rng rin(mix_seed(seed, 1)), rout(mix_seed(seed, 2));
    int ready_pct = profile == "bursty" ? -1 : atoi(profile.c_str());
    bool bursty = profile == "bursty";
    int burst_on = 0, burst_off = 0;
    if (bursty) burst_on = (int)rout.below(201);

    // ---- default inputs + reset
    top->clk = 0;
    top->rst = 1;
    top->s_axil_awaddr = 0; top->s_axil_awvalid = 0;
    top->s_axil_wdata = 0; top->s_axil_wstrb = 0xF; top->s_axil_wvalid = 0;
    top->s_axil_bready = 0;
    top->s_axil_araddr = 0; top->s_axil_arvalid = 0; top->s_axil_rready = 0;
    top->s_axis_tdata = 0; top->s_axis_tlast = 0; top->s_axis_tvalid = 0;
    top->m_axis_tready = 0;
    uint64_t cycle = 0;
    auto tick = [&]() {
        top->clk = 1; top->eval();
        top->clk = 0; top->eval();
        ++cycle;
    };
    top->eval();
    for (int i = 0; i < 16; ++i) tick();
    top->rst = 0;
    top->eval();
    for (int i = 0; i < 4; ++i) tick();
    uint64_t t_start = cycle;

    // ---- state
    std::deque<int> pending;            // FILE indices queued for streaming
    size_t byte_idx = 0;
    bool in_valid = false;
    uint64_t in_accepted = 0, s_stall = 0, m_stall = 0, out_pixels = 0;
    int files_started = 0;              // files whose first byte was accepted
    int latest_started = -1;

    std::vector<std::pair<std::string, uint32_t>> regs;
    size_t pc = 0;
    enum { OP_NONE, OP_W, OP_R, OP_WAIT } op = OP_NONE;
    bool aw_done = false, w_done = false;
    uint64_t op_start = 0;
    uint64_t quiet = 0;
    bool wait_reading = false, status_busy = false;
    uint64_t last_hs = 0;               // cycle of the last s_axis / m_axis handshake
    bool hang = false, timeout = false, done = false;

    // output side
    std::vector<FrameOut> frames_out;
    std::unique_ptr<Frame> fr;
    int nframes = 0;
    bool prev_m_stall = false;
    uint32_t prev_md = 0;
    bool prev_mu = false, prev_ml = false;

    auto close_frame = [&](bool at_end) {
        if (!fr) return;
        Frame& F = *fr;
        std::string tag = "frame " + std::to_string(F.index);
        bool complete = F.cur_line == 0 && !F.line_len.empty();
        if (F.cur_line != 0)
            fail(tag + (at_end ? ": run ended" : ": next SOF arrived") + " inside a line (" +
                 std::to_string(F.cur_line) + " pixels after the last TLAST)");
        long w = F.line_len.empty() ? F.cur_line : F.line_len[0];
        for (size_t y = 1; y < F.line_len.size(); ++y)
            if (F.line_len[y] != w) {
                fail(tag + ": line " + std::to_string(y) + " has " + std::to_string(F.line_len[y]) +
                     " pixels, line 0 has " + std::to_string(w));
                complete = false;
                break;
            }
        int h = (int)F.line_len.size();
        int bpp = F.fmt == FMT_GRAY ? 1 : 3;
        std::vector<uint8_t> raw;
        raw.reserve(F.px.size() * bpp);
        for (uint32_t d : F.px) {
            if (F.fmt == FMT_GRAY) raw.push_back(d & 0xFF);
            else if (F.fmt == FMT_RGB) { raw.push_back((d >> 16) & 0xFF); raw.push_back(d & 0xFF); raw.push_back((d >> 8) & 0xFF); }
            else { raw.push_back(d & 0xFF); raw.push_back((d >> 8) & 0xFF); raw.push_back((d >> 16) & 0xFF); }
        }
        char name[64];
        snprintf(name, sizeof name, "/frame_%d.raw", F.index);
        FILE* fo = fopen((g_outdir + name).c_str(), "wb");
        if (fo) { fwrite(raw.data(), 1, raw.size(), fo); fclose(fo); }
        else fail("cannot write " + g_outdir + name);
        snprintf(name, sizeof name, "/frame_%d.json", F.index);
        fo = fopen((g_outdir + name).c_str(), "w");
        if (fo) {
            fprintf(fo, "{\"w\": %ld, \"h\": %d, \"bytes_per_px\": %d, \"fmt\": \"%s\", \"file\": %d, "
                        "\"pixels\": %zu, \"complete\": %s, \"sof_cycle\": %llu, \"end_cycle\": %llu}\n",
                    w, h, bpp, fmt_name(F.fmt), F.file, F.px.size(), complete ? "true" : "false",
                    (unsigned long long)F.sof_cycle, (unsigned long long)F.end_cycle);
            fclose(fo);
        }
        frames_out.push_back(FrameOut{(int)w, h, bpp, F.file, fmt_name(F.fmt), (uint64_t)F.px.size(),
                                      F.sof_cycle, F.end_cycle, complete});
        fr.reset();
    };

    while (!done) {
        if (cycle - t_start >= max_cycles) { timeout = true; break; }
        if (ctx->gotFinish()) { fail("$finish called by DUT"); break; }

        // ---------- command sequencer
        while (op == OP_NONE) {
            if (pc >= cmds.size()) { done = true; break; }
            Cmd& c = cmds[pc];
            if (c.kind == Cmd::FILE_) { pending.push_back(c.file); ++pc; continue; }
            op_start = cycle;
            if (c.kind == Cmd::W) {
                op = OP_W; aw_done = w_done = false;
                top->s_axil_awaddr = c.addr & 0xFF; top->s_axil_wdata = c.value;
                top->s_axil_wstrb = 0xF;
                top->s_axil_awvalid = 1; top->s_axil_wvalid = 1; top->s_axil_bready = 1;
            } else if (c.kind == Cmd::R) {
                op = OP_R;
                top->s_axil_araddr = c.addr & 0xFF; top->s_axil_arvalid = 1; top->s_axil_rready = 1;
            } else {
                op = OP_WAIT; quiet = 0; wait_reading = false; status_busy = false;
            }
        }
        if (done) break;
        if ((op == OP_W || op == OP_R) && cycle - op_start > 20000) {
            fail("AXI-Lite " + std::string(op == OP_W ? "write" : "read") + " not answered in 20000 cycles "
                 "(script line " + std::to_string(cmds[pc].line) + ")");
            break;
        }

        // ---------- drive stream inputs
        FileIn* fi = pending.empty() ? nullptr : &files[pending.front()];
        if (fi && !in_valid) {
            if (gap == 0 || !rin.percent(gap)) {
                in_valid = true;
                top->s_axis_tdata = fi->bytes[byte_idx];
                top->s_axis_tlast = byte_idx + 1 == fi->bytes.size();
            }
        }
        top->s_axis_tvalid = in_valid;
        if (!in_valid) top->s_axis_tlast = 0;

        bool rdy;
        if (bursty) {
            if (burst_on > 0) { rdy = true; --burst_on; }
            else {
                rdy = false;
                if (++burst_off == 64) { burst_off = 0; burst_on = (int)rout.below(201); }
            }
        } else {
            rdy = ready_pct >= 100 ? true : rout.percent(ready_pct);
        }
        top->m_axis_tready = rdy;

        // ---------- WAIT_IDLE status poll
        if (op == OP_WAIT && !wait_reading && pending.empty() && !in_valid && quiet >= 3000) {
            wait_reading = true;
            top->s_axil_araddr = 0x20; top->s_axil_arvalid = 1; top->s_axil_rready = 1;
        }

        top->eval();

        // ---------- sample handshakes (pre-edge)
        bool s_fire = in_valid && top->s_axis_tready;
        if (in_valid && !top->s_axis_tready) ++s_stall;
        bool mv = top->m_axis_tvalid;
        uint32_t md = top->m_axis_tdata & 0xFFFFFF;
        bool mu = top->m_axis_tuser, ml = top->m_axis_tlast;
        bool m_fire = mv && rdy;
        if (prev_m_stall) {
            if (!mv) fail("cycle " + std::to_string(cycle) + ": m_axis_tvalid dropped while stalled");
            else if (md != prev_md || mu != prev_mu || ml != prev_ml)
                fail("cycle " + std::to_string(cycle) + ": m_axis payload changed while stalled");
        }
        prev_m_stall = mv && !rdy;
        prev_md = md; prev_mu = mu; prev_ml = ml;
        if (mv && !rdy) ++m_stall;
        if (mv && files_started == 0 && !s_fire)
            fail("cycle " + std::to_string(cycle) + ": m_axis_tvalid before any input byte was accepted");

        bool aw_fire = top->s_axil_awvalid && top->s_axil_awready;
        bool w_fire = top->s_axil_wvalid && top->s_axil_wready;
        bool b_fire = top->s_axil_bvalid && top->s_axil_bready;
        bool ar_fire = top->s_axil_arvalid && top->s_axil_arready;
        bool r_fire = top->s_axil_rvalid && top->s_axil_rready;
        uint32_t rdata = top->s_axil_rdata;
        uint32_t bresp = top->s_axil_bresp, rresp = top->s_axil_rresp;

        // ---------- clock edge
        top->clk = 1; top->eval();
        top->clk = 0;
        uint64_t now = cycle - t_start;
        ++cycle;

        // ---------- stream input state
        if (s_fire) {
            FileIn& F = *fi;
            if (byte_idx == 0) { F.first_cycle = (int64_t)now; ++files_started; latest_started = F.index; }
            F.last_cycle = (int64_t)now;
            ++F.accepted;
            ++in_accepted;
            in_valid = false;
            if (++byte_idx == F.bytes.size()) { pending.pop_front(); byte_idx = 0; }
            last_hs = cycle;
        }
        // ---------- output collection + checks
        if (m_fire) {
            last_hs = cycle;
            ++out_pixels;
            if (mu) {
                close_frame(false);
                fr.reset(new Frame());
                fr->index = nframes++;
                fr->file = latest_started;
                fr->fmt = latest_started >= 0 ? files[latest_started].fmt : FMT_RGB;
                fr->sof_cycle = now;
            }
            if (!fr) {
                if (out_pixels <= 1 || g_errors.size() < 40)
                    fail("cycle " + std::to_string(now) + ": output pixel outside a frame (no TUSER yet)");
            } else {
                Frame& F = *fr;
                if (F.fmt == FMT_GRAY && (md >> 8) != 0)
                    fail("frame " + std::to_string(F.index) + " pixel " + std::to_string(F.px.size()) +
                         ": gray output with TDATA[23:8] = 0x" + ([&] { char b[16]; snprintf(b, sizeof b, "%X", md >> 8); return std::string(b); })());
                F.px.push_back(md);
                F.end_cycle = now;
                ++F.cur_line;
                if (ml) {
                    if (!F.line_len.empty() && F.cur_line != F.line_len[0])
                        fail("frame " + std::to_string(F.index) + " line " + std::to_string(F.line_len.size()) +
                             ": " + std::to_string(F.cur_line) + " pixels, line 0 had " +
                             std::to_string(F.line_len[0]));
                    F.line_len.push_back(F.cur_line);
                    F.cur_line = 0;
                } else if (!F.line_len.empty() && F.cur_line > F.line_len[0]) {
                    if (F.cur_line == F.line_len[0] + 1)
                        fail("frame " + std::to_string(F.index) + " line " + std::to_string(F.line_len.size()) +
                             ": no TLAST after " + std::to_string(F.line_len[0]) + " pixels");
                }
            }
        }
        if (mv) quiet = 0; else ++quiet;

        // ---------- watchdog
        bool active = !pending.empty() || in_valid || (op == OP_WAIT && status_busy);
        if (!active && !mv) last_hs = cycle;
        if (watchdog && active && cycle - last_hs >= watchdog) {
            hang = true;
            fail("hang: no s_axis/m_axis handshake for " + std::to_string(watchdog) + " cycles at cycle " +
                 std::to_string(now) + (pending.empty() ? " (STATUS.busy=1, no input pending)"
                                                        : " (input pending: file " + std::to_string(pending.front()) +
                                                              " byte " + std::to_string(byte_idx) + ")"));
            break;
        }

        // ---------- AXI-Lite op progress
        if (op == OP_W) {
            if (aw_fire) { aw_done = true; top->s_axil_awvalid = 0; }
            if (w_fire) { w_done = true; top->s_axil_wvalid = 0; }
            if (b_fire) {
                if (!aw_done && !aw_fire) fail("bvalid before aw handshake (script line " + std::to_string(cmds[pc].line) + ")");
                if (bresp != 0) fail("BRESP=" + std::to_string(bresp) + " at script line " + std::to_string(cmds[pc].line));
                top->s_axil_bready = 0;
                op = OP_NONE; ++pc;
            }
        } else if (op == OP_R || (op == OP_WAIT && wait_reading)) {
            if (ar_fire) top->s_axil_arvalid = 0;
            if (r_fire) {
                top->s_axil_rready = 0;
                if (rresp != 0) fail("RRESP=" + std::to_string(rresp));
                if (op == OP_R) {
                    regs.emplace_back(cmds[pc].name, rdata);
                    op = OP_NONE; ++pc;
                } else {
                    wait_reading = false;
                    status_busy = rdata & 1;
                    if (!status_busy && pending.empty() && quiet >= 3000) { op = OP_NONE; ++pc; }
                    else quiet = 0;
                }
            }
        }
        top->eval();
    }
    close_frame(true);
    if (timeout) {
        std::string where = pc < cmds.size() ? " at script line " + std::to_string(cmds[pc].line) : "";
        fail("timeout after " + std::to_string(max_cycles) + " cycles" + where + " (accepted " +
             std::to_string(in_accepted) + "/" + std::to_string(total_bytes) + " bytes)");
    }
    top->final();

#if VM_COVERAGE
    if (!cov_file.empty()) ctx->coveragep()->write(cov_file.c_str());
#else
    if (!cov_file.empty()) fprintf(stderr, "warning: --coverage ignored (not built with --coverage)\n");
#endif

    {
        FILE* fo = fopen((g_outdir + "/regs.json").c_str(), "w");
        if (fo) {
            fprintf(fo, "{");
            for (size_t i = 0; i < regs.size(); ++i)
                fprintf(fo, "%s\n \"%s\": %u", i ? "," : "", json_escape(regs[i].first).c_str(), regs[i].second);
            fprintf(fo, "\n}\n");
            fclose(fo);
        }
    }
    bool pass = g_errors.empty();
    {
        FILE* fo = fopen((g_outdir + "/result.json").c_str(), "w");
        if (fo) {
            fprintf(fo, "{\n \"pass\": %s,\n \"errors\": [", pass ? "true" : "false");
            for (size_t i = 0; i < g_errors.size(); ++i)
                fprintf(fo, "%s\"%s\"", i ? ", " : "", json_escape(g_errors[i]).c_str());
            fprintf(fo, "],\n \"hang\": %s,\n \"timeout\": %s,\n \"cycles\": %llu,\n \"frames\": [",
                    hang ? "true" : "false", timeout ? "true" : "false", (unsigned long long)(cycle - t_start));
            for (size_t i = 0; i < frames_out.size(); ++i) {
                auto& F = frames_out[i];
                fprintf(fo, "%s\n  {\"w\": %d, \"h\": %d, \"pixels\": %llu, \"bytes_per_px\": %d, \"fmt\": \"%s\", "
                            "\"file\": %d, \"complete\": %s, \"sof_cycle\": %llu, \"end_cycle\": %llu}",
                        i ? "," : "", F.w, F.h, (unsigned long long)F.pixels, F.bpp, F.fmt.c_str(), F.file,
                        F.complete ? "true" : "false", (unsigned long long)F.sof_cycle,
                        (unsigned long long)F.end_cycle);
            }
            fprintf(fo, "],\n \"files\": [");
            for (size_t i = 0; i < files.size(); ++i) {
                auto& F = files[i];
                fprintf(fo, "%s\n  {\"path\": \"%s\", \"bytes\": %zu, \"accepted\": %llu, \"first_cycle\": %lld, "
                            "\"last_cycle\": %lld, \"trunc\": %ld, \"flips\": [",
                        i ? "," : "", json_escape(F.path).c_str(), F.bytes.size(), (unsigned long long)F.accepted,
                        (long long)F.first_cycle, (long long)F.last_cycle, F.trunc);
                for (size_t k = 0; k < F.flips.size(); ++k)
                    fprintf(fo, "%s[%ld, %d]", k ? ", " : "", F.flips[k].first, F.flips[k].second);
                fprintf(fo, "]}");
            }
            fprintf(fo,
                    "],\n \"input_bytes\": %llu,\n \"script_bytes\": %llu,\n \"output_pixels\": %llu,\n"
                    " \"stall_cycles\": %llu,\n \"m_stall_cycles\": %llu,\n \"seed\": %llu,\n"
                    " \"tready\": \"%s\",\n \"tvalid_gap\": %d,\n \"max_cycles\": %llu,\n \"watchdog\": %llu\n}\n",
                    (unsigned long long)in_accepted, (unsigned long long)total_bytes,
                    (unsigned long long)out_pixels, (unsigned long long)s_stall, (unsigned long long)m_stall,
                    (unsigned long long)seed, profile.c_str(), gap, (unsigned long long)max_cycles,
                    (unsigned long long)watchdog);
            fclose(fo);
        }
    }
    for (auto& e : g_errors) fprintf(stderr, "FAIL: %s\n", e.c_str());
    return pass ? 0 : 1;
}
