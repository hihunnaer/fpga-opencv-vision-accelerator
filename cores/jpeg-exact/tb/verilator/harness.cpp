// File-driven Verilator harness for jpeg_enc_top.
//
//   harness <script.txt> <outdir> [--seed N] [--tready PROFILE] [--tvalid-gap P]
//           [--max-cycles N] [--coverage file]
//
// PROFILE: 100 | 90 | 50 | 10 | bursty.  See docs (scripts/run_cases.py) for the
// script language (W / R / FRAME / WAIT_IDLE).  Writes <outdir>/out_<n>.jpg,
// <outdir>/regs.json and <outdir>/result.json.  Exit 0 = pass, 1 = fail, 2 = usage.
#include <verilated.h>
#if VM_COVERAGE
#include <verilated_cov.h>
#endif
#include "Vjpeg_enc_top.h"

#include <cerrno>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <fstream>
#include <map>
#include <memory>
#include <sstream>
#include <string>
#include <sys/stat.h>
#include <vector>

// ---------------------------------------------------------------------------
// Deterministic PRNG (xorshift64*), separate streams for input and output side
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
    // uniform integer in [0, n)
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
struct Beat {
    uint32_t data;
    bool user, last;
};

struct Cmd {
    enum Kind { W, R, FRAME, WAIT_IDLE } kind;
    uint32_t addr = 0, value = 0;
    std::string name;                 // R: register name
    std::vector<Beat> beats;          // FRAME: pre-built beat list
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

// Binary PGM (P5) or PPM (P6), maxval 255.
static bool read_pnm(const std::string& path, int& w, int& h, int& ch, std::vector<uint8_t>& px,
                     std::string& err) {
    std::ifstream f(path, std::ios::binary);
    if (!f) { err = "cannot open " + path; return false; }
    std::string magic;
    auto token = [&](std::string& t) -> bool {
        t.clear();
        int c;
        while ((c = f.get()) != EOF) {
            if (c == '#') { while ((c = f.get()) != EOF && c != '\n') {} continue; }
            if (isspace(c)) { if (!t.empty()) return true; continue; }
            t += (char)c;
        }
        return !t.empty();
    };
    std::string sw, sh, sm;
    if (!token(magic) || !token(sw) || !token(sh) || !token(sm)) { err = "bad PNM header " + path; return false; }
    if (magic == "P5") ch = 1;
    else if (magic == "P6") ch = 3;
    else { err = "unsupported PNM magic " + magic; return false; }
    w = atoi(sw.c_str()); h = atoi(sh.c_str());
    if (w <= 0 || h <= 0 || atoi(sm.c_str()) != 255) { err = "bad PNM dims/maxval " + path; return false; }
    // token() consumed exactly one whitespace byte after maxval
    px.resize((size_t)w * h * ch);
    f.read((char*)px.data(), px.size());
    if ((size_t)f.gcount() != px.size()) { err = "short PNM data " + path; return false; }
    return true;
}

// Build the beat list for a frame, with optional error injection.
static bool build_frame(const std::string& path, const std::string& kind, long index,
                        std::vector<Beat>& out, std::string& err) {
    int w, h, ch;
    std::vector<uint8_t> px;
    if (!read_pnm(path, w, h, ch, px, err)) return false;
    long n = (long)w * h;
    if (!kind.empty() && (index < 0 || index >= n)) { err = "ERR index out of range"; return false; }
    auto pix = [&](long i) -> uint32_t {
        if (ch == 1) return px[i];
        uint32_t r = px[3 * i], g = px[3 * i + 1], b = px[3 * i + 2];
        return (r << 16) | (b << 8) | g;  // UG934: G=[7:0], B=[15:8], R=[23:16]
    };
    out.clear();
    out.reserve(n + 2);
    long err_row = kind.empty() ? -1 : index / w;
    for (long y = 0; y < h; ++y) {
        for (long x = 0; x < w; ++x) {
            long i = y * w + x;
            if (kind == "trunc" && i == index) return true;  // frame cut here; next FRAME's SOF arrives mid-frame
            Beat b{pix(i), i == 0, x == w - 1};
            if (kind == "nosof" && i == 0) b.user = false;
            if (kind == "midsof" && i == index) b.user = true;
            if (kind == "short" && i == index) {
                b.last = true;
                out.push_back(b);
                break;  // rest of this line is cut; next line starts right after
            }
            if (kind == "long" && y == err_row && x == w - 1) {
                b.last = false;
                out.push_back(b);
                out.push_back(Beat{b.data, false, true});  // one extra pixel, then next line
                continue;
            }
            out.push_back(b);
        }
    }
    return true;
}

static bool parse_script(const std::string& path, std::vector<Cmd>& cmds, uint64_t& total_px) {
    std::ifstream f(path);
    if (!f) { fprintf(stderr, "cannot open script %s\n", path.c_str()); return false; }
    std::string line;
    int ln = 0;
    total_px = 0;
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
        auto bad = [&](const char* why) {
            fprintf(stderr, "%s:%d: %s\n", path.c_str(), ln, why);
            return false;
        };
        if (t[0] == "W") {
            if (t.size() != 3 || !parse_num(t[1], a) || !parse_num(t[2], v)) return bad("W <addr> <value>");
            c.kind = Cmd::W; c.addr = (uint32_t)a; c.value = (uint32_t)v;
        } else if (t[0] == "R") {
            if (t.size() != 3 || !parse_num(t[1], a)) return bad("R <addr> <name>");
            c.kind = Cmd::R; c.addr = (uint32_t)a; c.name = t[2];
        } else if (t[0] == "FRAME") {
            std::string kind;
            long idx = -1;
            if (t.size() == 5 && t[2] == "ERR") {
                kind = t[3];
                if (kind != "midsof" && kind != "short" && kind != "long" && kind != "nosof" && kind != "trunc")
                    return bad("ERR kind must be midsof|short|long|nosof|trunc");
                if (!parse_num(t[4], v)) return bad("bad ERR index");
                idx = (long)v;
            } else if (t.size() != 2) {
                return bad("FRAME <image.pnm> [ERR <kind> <index>]");
            }
            std::string img = t[1];
            struct stat st;
            if (img[0] != '/' && stat(img.c_str(), &st) != 0) img = dir + "/" + img;  // script-relative
            std::string err;
            if (!build_frame(img, kind, idx, c.beats, err)) return bad(err.c_str());
            c.kind = Cmd::FRAME;
            total_px += c.beats.size();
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
int main(int argc, char** argv) {
    if (argc < 3) {
        fprintf(stderr,
                "usage: %s <script.txt> <outdir> [--seed N] [--tready 100|90|50|10|bursty] "
                "[--tvalid-gap P] [--max-cycles N] [--coverage file]\n",
                argv[0]);
        return 2;
    }
    std::string script = argv[1];
    g_outdir = argv[2];
    uint64_t seed = 1, max_cycles = 0;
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
        } else if (a == "--tvalid-gap") { if (!parse_num(val(), v) || v > 100) return 2; gap = (int)v; }
        else if (a == "--max-cycles") { if (!parse_num(val(), max_cycles)) return 2; }
        else if (a == "--coverage") { cov_file = val(); }
        else if (a.size() && a[0] == '+') { /* plusarg: passed to Verilator */ }
        else { fprintf(stderr, "unknown option %s\n", a.c_str()); return 2; }
    }
    mkdir(g_outdir.c_str(), 0755);

    std::vector<Cmd> cmds;
    uint64_t total_px = 0;
    if (!parse_script(script, cmds, total_px)) return 2;
    if (!max_cycles) max_cycles = 50 * total_px + 2000000;
    cmds.reserve(cmds.size() + 1);  // implicit WAIT_IDLE must not move FRAME beat vectors

    auto ctx = std::make_unique<VerilatedContext>();
    ctx->commandArgs(argc, argv);
    ctx->randReset(0);
    auto top = std::make_unique<Vjpeg_enc_top>(ctx.get(), "TOP");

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
    top->s_axis_tdata = 0; top->s_axis_tuser = 0; top->s_axis_tlast = 0; top->s_axis_tvalid = 0;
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
    std::deque<const std::vector<Beat>*> frames;  // FRAMEs queued for streaming
    size_t beat_idx = 0;
    bool in_valid = false;                         // TVALID currently asserted (held until accepted)
    uint64_t in_accepted = 0, s_stall = 0, m_stall = 0;
    bool sof_seen = false;

    std::vector<std::pair<std::string, uint32_t>> regs;
    size_t pc = 0;
    // AXI-Lite op state
    enum { OP_NONE, OP_W, OP_R, OP_WAIT } op = OP_NONE;
    bool aw_done = false, w_done = false, ar_done = false;
    // WAIT_IDLE state
    uint64_t quiet = 0;
    bool wait_reading = false;

    // output side
    std::vector<uint8_t> cur;
    std::vector<size_t> file_bytes;
    int nfiles = 0;
    bool prev_m_stall = false;
    uint8_t prev_m_data = 0;
    bool prev_m_last = false;

    auto write_file = [&](void) {
        char name[64];
        snprintf(name, sizeof name, "/out_%d.jpg", nfiles);
        FILE* fo = fopen((g_outdir + name).c_str(), "wb");
        if (fo) { fwrite(cur.data(), 1, cur.size(), fo); fclose(fo); }
        else fail("cannot write " + g_outdir + name);
    };

    bool timeout = false, done = false;
    bool implicit_wait_added = false;
    Cmd implicit_wait;
    implicit_wait.kind = Cmd::WAIT_IDLE;

    while (!done) {
        if (cycle - t_start >= max_cycles) { timeout = true; break; }
        if (ctx->gotFinish()) { fail("$finish called by DUT"); break; }

        // ---------- command sequencer (issues new ops)
        while (op == OP_NONE) {
            if (pc >= cmds.size()) {
                if (!implicit_wait_added && (cmds.empty() || cmds.back().kind != Cmd::WAIT_IDLE)) {
                    implicit_wait_added = true;
                    cmds.push_back(implicit_wait);
                    continue;
                }
                done = true;
                break;
            }
            Cmd& c = cmds[pc];
            if (c.kind == Cmd::FRAME) { frames.push_back(&c.beats); ++pc; continue; }
            if (c.kind == Cmd::W) {
                op = OP_W; aw_done = w_done = false;
                top->s_axil_awaddr = c.addr & 0xFF; top->s_axil_wdata = c.value;
                top->s_axil_wstrb = 0xF;
                top->s_axil_awvalid = 1; top->s_axil_wvalid = 1; top->s_axil_bready = 1;
            } else if (c.kind == Cmd::R) {
                op = OP_R; ar_done = false;
                top->s_axil_araddr = c.addr & 0xFF; top->s_axil_arvalid = 1; top->s_axil_rready = 1;
            } else {
                op = OP_WAIT; quiet = 0; wait_reading = false;
            }
        }
        if (done) break;

        // ---------- drive stream inputs for this cycle
        const std::vector<Beat>* fr = frames.empty() ? nullptr : frames.front();
        if (fr && !in_valid) {
            // new pixel available: optionally insert a gap (TVALID never drops once asserted)
            if (gap == 0 || !rin.percent(gap)) {
                const Beat& b = (*fr)[beat_idx];
                in_valid = true;
                top->s_axis_tdata = b.data; top->s_axis_tuser = b.user; top->s_axis_tlast = b.last;
            }
        }
        top->s_axis_tvalid = in_valid;
        if (!in_valid) { top->s_axis_tuser = 0; top->s_axis_tlast = 0; }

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

        // ---------- WAIT_IDLE status read issue
        if (op == OP_WAIT && !wait_reading && frames.empty() && quiet >= 2000) {
            wait_reading = true; ar_done = false;
            top->s_axil_araddr = 0x20; top->s_axil_arvalid = 1; top->s_axil_rready = 1;
        }

        top->eval();

        // ---------- sample handshakes (pre-edge)
        bool s_fire = in_valid && top->s_axis_tready;
        if (in_valid && !top->s_axis_tready) ++s_stall;
        bool mv = top->m_axis_tvalid;
        uint8_t md = top->m_axis_tdata;
        bool ml = top->m_axis_tlast;
        bool m_fire = mv && rdy;
        if (prev_m_stall) {
            if (!mv) fail("cycle " + std::to_string(cycle) + ": m_axis_tvalid dropped while stalled");
            else if (md != prev_m_data || ml != prev_m_last)
                fail("cycle " + std::to_string(cycle) + ": m_axis payload changed while stalled");
        }
        prev_m_stall = mv && !rdy;
        prev_m_data = md; prev_m_last = ml;
        if (mv && !rdy) ++m_stall;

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
        ++cycle;

        // ---------- update stream input state
        if (s_fire) {
            const Beat& b = (*fr)[beat_idx];
            if (b.user) sof_seen = true;
            ++in_accepted;
            in_valid = false;
            if (++beat_idx == fr->size()) { frames.pop_front(); beat_idx = 0; }
        }
        // ---------- output collection + checks
        if (m_fire) {
            if (!sof_seen)
                fail("m_axis byte before first SOF pixel accepted (cycle " + std::to_string(cycle) + ")");
            cur.push_back(md);
            if (cur.size() == 1 && md != 0xFF) fail("file " + std::to_string(nfiles) + ": byte0 != 0xFF");
            if (cur.size() == 2 && md != 0xD8) fail("file " + std::to_string(nfiles) + ": byte1 != 0xD8");
            if (ml) {
                if (cur.size() < 4 || md != 0xD9 || cur[cur.size() - 2] != 0xFF)
                    fail("file " + std::to_string(nfiles) + ": TLAST not on FF D9 (byte " +
                         std::to_string(cur.size() - 1) + ")");
                write_file();
                file_bytes.push_back(cur.size());
                cur.clear();
                ++nfiles;
            }
        }
        if (mv) quiet = 0; else ++quiet;

        // ---------- AXI-Lite op progress
        if (op == OP_W) {
            if (aw_fire) { aw_done = true; top->s_axil_awvalid = 0; }
            if (w_fire) { w_done = true; top->s_axil_wvalid = 0; }
            if (b_fire) {
                if (!aw_done || !w_done) fail("bvalid before aw/w handshake (script line " +
                                              std::to_string(cmds[pc].line) + ")");
                if (bresp != 0) fail("BRESP=" + std::to_string(bresp) + " at script line " +
                                     std::to_string(cmds[pc].line));
                top->s_axil_bready = 0;
                op = OP_NONE; ++pc;
            }
        } else if (op == OP_R || (op == OP_WAIT && wait_reading)) {
            if (ar_fire) { ar_done = true; top->s_axil_arvalid = 0; }
            if (r_fire) {
                top->s_axil_rready = 0;
                if (rresp != 0) fail("RRESP=" + std::to_string(rresp));
                if (op == OP_R) {
                    regs.emplace_back(cmds[pc].name, rdata);
                    op = OP_NONE; ++pc;
                } else {
                    wait_reading = false;
                    if (!(rdata & 1) && frames.empty() && quiet >= 2000) { op = OP_NONE; ++pc; }
                    else quiet = 0;  // still busy: wait another quiet window
                }
            }
        }
        top->eval();
    }

    if (!cur.empty()) {
        fail("unterminated output file " + std::to_string(nfiles) + " (" + std::to_string(cur.size()) +
             " bytes without TLAST)");
        write_file();  // keep partial output for debugging (not counted)
    }
    if (timeout) {
        std::string where = pc < cmds.size() ? " at script line " + std::to_string(cmds[pc].line) : "";
        fail("timeout after " + std::to_string(max_cycles) + " cycles" + where +
             " (accepted " + std::to_string(in_accepted) + "/" + std::to_string(total_px) + " pixels)");
    }
    top->final();

#if VM_COVERAGE
    if (!cov_file.empty()) ctx->coveragep()->write(cov_file.c_str());
#else
    if (!cov_file.empty()) fprintf(stderr, "warning: --coverage ignored (not built with --coverage)\n");
#endif

    // ---- regs.json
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
    // ---- result.json
    bool pass = g_errors.empty();
    {
        FILE* fo = fopen((g_outdir + "/result.json").c_str(), "w");
        if (fo) {
            fprintf(fo, "{\n \"pass\": %s,\n \"errors\": [", pass ? "true" : "false");
            for (size_t i = 0; i < g_errors.size(); ++i)
                fprintf(fo, "%s\"%s\"", i ? ", " : "", json_escape(g_errors[i]).c_str());
            fprintf(fo, "],\n \"cycles\": %llu,\n \"files\": %d,\n \"file_bytes\": [",
                    (unsigned long long)(cycle - t_start), nfiles);
            for (size_t i = 0; i < file_bytes.size(); ++i) fprintf(fo, "%s%zu", i ? ", " : "", file_bytes[i]);
            fprintf(fo,
                    "],\n \"stall_cycles\": %llu,\n \"m_stall_cycles\": %llu,\n \"input_pixels\": %llu,\n"
                    " \"script_pixels\": %llu,\n \"seed\": %llu,\n"
                    " \"tready\": \"%s\",\n \"tvalid_gap\": %d,\n \"max_cycles\": %llu,\n \"timeout\": %s\n}\n",
                    (unsigned long long)s_stall, (unsigned long long)m_stall, (unsigned long long)in_accepted,
                    (unsigned long long)total_px, (unsigned long long)seed,
                    profile.c_str(), gap, (unsigned long long)max_cycles, timeout ? "true" : "false");
            fclose(fo);
        }
    }
    for (auto& e : g_errors) fprintf(stderr, "FAIL: %s\n", e.c_str());
    return pass ? 0 : 1;
}
