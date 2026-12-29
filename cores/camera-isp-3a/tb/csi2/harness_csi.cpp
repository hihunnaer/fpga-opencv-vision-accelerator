// Dual-clock Verilator harness for camera_isp_csi2_top (v2.0).
//   argv: <dir> <byte_period_ps> <clk_period_ps> <ready_pct (0 = always)> <seed> <max_clk_cycles> <idle_end>
//   <dir>/lanes.bin : uint64 per byte clock: [31:0] lane words, [35:32] hs mask, [36] 1 = lane_ce low
//                     (a clock without a new deserializer word, as with 1:4 gearing) (streamed after GO)
//   <dir>/cmds.txt  : one command per line, executed in order in the ISP clock domain
//        CW addr data   CSI-2 CSR write          IW addr data   ISP CSR write
//        CR addr label  CSI-2 CSR read -> regs    IR addr label  ISP CSR read -> regs
//        GO             start the lane stream
//        WAIT           wait until the lane stream is consumed and both outputs are idle for idle_end clocks
//        IDLE n         n ISP clocks
//   outputs: <dir>/rx.bin  uint32 per receiver->ISP beat: [15:0] pixel, [16] tuser, [17] tlast
//            <dir>/isp.bin uint32 per ISP output beat: [23:0] tdata, [24] tuser, [25] tlast
//            <dir>/regs.txt "label value" per read
//   stdout: RESULT clk_cycles=.. byte_cycles=.. timeout=0|1 rx_beats=.. isp_beats=..
// SYNC builds (byte_clk == clk inside the DUT) are run with byte_period == clk_period.
#include <verilated.h>
#include "Vcamera_isp_csi2_top.h"
#include <cstdio>
#include <cstdint>
#include <cstdlib>
#include <string>
#include <vector>
#include <fstream>
#include <sstream>
#include <random>

struct Cmd { std::string op; uint32_t a = 0, d = 0; std::string label; };

int main(int argc, char** argv) {
    if (argc < 8) { fprintf(stderr, "usage\n"); return 2; }
    std::string dir = argv[1];
    const uint64_t pb = strtoull(argv[2], 0, 10), pc = strtoull(argv[3], 0, 10);
    const int ready_pct = atoi(argv[4]);
    std::mt19937 rng(atoi(argv[5]));
    const uint64_t max_cyc = strtoull(argv[6], 0, 10);
    const uint64_t idle_end = strtoull(argv[7], 0, 10);

    std::vector<uint64_t> lanes;
    { FILE* f = fopen((dir + "/lanes.bin").c_str(), "rb");
      if (f) { uint64_t w; while (fread(&w, 8, 1, f) == 1) lanes.push_back(w); fclose(f); } }
    std::vector<Cmd> cmds;
    { std::ifstream f(dir + "/cmds.txt"); std::string line;
      while (std::getline(f, line)) { if (line.empty()) continue; std::istringstream s(line); Cmd c; s >> c.op;
        if (c.op == "CW" || c.op == "IW") { s >> std::hex >> c.a >> c.d; }
        else if (c.op == "CR" || c.op == "IR") { s >> std::hex >> c.a >> std::dec >> c.label; }
        else if (c.op == "IDLE") { s >> std::dec >> c.a; }
        cmds.push_back(c); } }
    FILE* frx = fopen((dir + "/rx.bin").c_str(), "wb");
    FILE* fisp = fopen((dir + "/isp.bin").c_str(), "wb");
    FILE* freg = fopen((dir + "/regs.txt").c_str(), "w");

    VerilatedContext ctx;
    Vcamera_isp_csi2_top* t = new Vcamera_isp_csi2_top(&ctx);
    t->clk = 0; t->byte_clk = 0; t->rst = 1; t->lane_data = 0; t->lane_hs = 0; t->lane_ce = 1; t->m_axis_tready = 1;
    t->c_axil_awvalid = 0; t->c_axil_wvalid = 0; t->c_axil_bready = 1; t->c_axil_arvalid = 0; t->c_axil_rready = 1;
    t->s_axil_awvalid = 0; t->s_axil_wvalid = 0; t->s_axil_bready = 1; t->s_axil_arvalid = 0; t->s_axil_rready = 1;
    t->s_axil_wstrb = 0xF;
    t->eval();

    uint64_t now = 0, nb = pb / 2, nc = pc / 2;      // next toggle times
    uint64_t ccyc = 0, bcyc = 0, li = 0;
    bool go = false, timeout = false;
    size_t ci = 0;
    // AXI master state
    int ax = 0;              // 0 idle, 1 write addr/data, 2 wait b, 3 read addr, 4 wait r
    bool ax_csi = false; std::string ax_label;
    uint64_t idle_cnt = 0, idle_wait = 0, rx_beats = 0, isp_beats = 0;
    int rst_cnt = 64;
    while (true) {
        uint64_t tn = std::min(nb, nc);
        now = tn;
        bool eb = (nb == tn), ec = (nc == tn);
        if (eb) { t->byte_clk = !t->byte_clk; nb += pb / 2; }
        if (ec) { t->clk = !t->clk; nc += pc / 2; }
        bool rise_b = eb && t->byte_clk, rise_c = ec && t->clk;
        // sample outputs before the edge (handshakes completing on this edge)
        bool rx_hs = rise_c && t->rx_tvalid && t->rx_tready;
        uint32_t rxw = t->rx_tdata | ((uint32_t)t->rx_tuser << 16) | ((uint32_t)t->rx_tlast << 17);
        bool isp_hs = rise_c && t->m_axis_tvalid && t->m_axis_tready;
        uint32_t ispw = (t->m_axis_tdata & 0xFFFFFF) | ((uint32_t)t->m_axis_tuser << 24) | ((uint32_t)t->m_axis_tlast << 25);
        bool c_aw = t->c_axil_awvalid && t->c_axil_awready, s_aw = t->s_axil_awvalid && t->s_axil_awready;
        bool c_w = t->c_axil_wvalid && t->c_axil_wready, s_w = t->s_axil_wvalid && t->s_axil_wready;
        bool c_b = t->c_axil_bvalid, s_b = t->s_axil_bvalid;
        bool c_ar = t->c_axil_arvalid && t->c_axil_arready, s_ar = t->s_axil_arvalid && t->s_axil_arready;
        bool c_r = t->c_axil_rvalid, s_r = t->s_axil_rvalid;
        uint32_t c_rd = t->c_axil_rdata, s_rd = t->s_axil_rdata;
        t->eval();
        if (rise_b) {
            bcyc++;
            uint64_t w = 0;
            if (go && li < lanes.size()) w = lanes[li++];
            t->lane_data = (uint32_t)w;
            t->lane_hs = (w >> 32) & 0xF;
            t->lane_ce = !((w >> 36) & 1);       // bit 36 = no new deserializer word this clock (v2.5)
        }
        if (rise_c) {
            ccyc++;
            if (rx_hs) { fwrite(&rxw, 4, 1, frx); rx_beats++; }
            if (isp_hs) { fwrite(&ispw, 4, 1, fisp); isp_beats++; }
            bool act = rx_hs || isp_hs || (go && li < lanes.size());
            idle_cnt = act ? 0 : idle_cnt + 1;
            t->m_axis_tready = (ready_pct == 0) ? 1 : ((int)(rng() % 100) < ready_pct);
            if (rst_cnt > 0) { if (--rst_cnt == 0) t->rst = 0; }
            else {
                // AXI master
                if (ax == 1) {
                    if (ax_csi) { if (c_aw) t->c_axil_awvalid = 0; if (c_w) t->c_axil_wvalid = 0;
                                  if (!t->c_axil_awvalid && !t->c_axil_wvalid) ax = 2; }
                    else        { if (s_aw) t->s_axil_awvalid = 0; if (s_w) t->s_axil_wvalid = 0;
                                  if (!t->s_axil_awvalid && !t->s_axil_wvalid) ax = 2; }
                } else if (ax == 2) {
                    if (ax_csi ? c_b : s_b) ax = 0;
                } else if (ax == 3) {
                    if (ax_csi ? c_ar : s_ar) { if (ax_csi) t->c_axil_arvalid = 0; else t->s_axil_arvalid = 0; ax = 4; }
                } else if (ax == 4) {
                    if (ax_csi ? c_r : s_r) { fprintf(freg, "%s %u\n", ax_label.c_str(), ax_csi ? c_rd : s_rd); ax = 0; }
                }
                if (ax == 0 && idle_wait == 0 && ci < cmds.size()) {
                    Cmd& c = cmds[ci];
                    if (c.op == "CW" || c.op == "IW") {
                        ax_csi = (c.op == "CW");
                        if (ax_csi) { t->c_axil_awaddr = c.a; t->c_axil_wdata = c.d; t->c_axil_awvalid = 1; t->c_axil_wvalid = 1; }
                        else { t->s_axil_awaddr = c.a; t->s_axil_wdata = c.d; t->s_axil_awvalid = 1; t->s_axil_wvalid = 1; }
                        ax = 1; ci++;
                    } else if (c.op == "CR" || c.op == "IR") {
                        ax_csi = (c.op == "CR"); ax_label = c.label;
                        if (ax_csi) { t->c_axil_araddr = c.a; t->c_axil_arvalid = 1; } else { t->s_axil_araddr = c.a; t->s_axil_arvalid = 1; }
                        ax = 3; ci++;
                    } else if (c.op == "GO") { go = true; ci++; }
                    else if (c.op == "WAIT") {
                        if (li >= lanes.size() && idle_cnt >= idle_end) ci++;
                    } else if (c.op == "IDLE") { idle_wait = c.a; ci++; }
                    else ci++;
                }
                if (idle_wait > 0) idle_wait--;
            }
            if (ci >= cmds.size() && ax == 0 && idle_wait == 0) break;
            if (ccyc >= max_cyc) { timeout = true; break; }
        }
        t->eval();
    }
    printf("RESULT clk_cycles=%llu byte_cycles=%llu timeout=%d rx_beats=%llu isp_beats=%llu\n",
           (unsigned long long)ccyc, (unsigned long long)bcyc, timeout ? 1 : 0,
           (unsigned long long)rx_beats, (unsigned long long)isp_beats);
    fclose(frx); fclose(fisp); fclose(freg);
    t->final();
#if VM_COVERAGE
    Verilated::threadContextp()->coveragep()->write((dir + "/coverage.dat").c_str());
#endif
    delete t;
    return 0;
}
