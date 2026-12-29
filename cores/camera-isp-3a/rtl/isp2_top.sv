// 2 pixels/clock camera ISP (stretch goal, target 1080p60 = 148.5 Mpx/s at 74.25 MHz).
//
// Two vertical stripes, each processed by one 1 px/clk isp_top ("lane"):
//   lane 0: global columns [0, S+6)        S = lane-0 WIDTH - 6
//   lane 1: global columns [S-6, W)        W = lane-0 WIDTH + lane-1 WIDTH - 12
// The 6-column overlap (OVL) covers the reach of the two 5x5 windows (DPC +-2,
// then demosaic +-2) plus the AF line filter (+-1), rounded up to keep the CFA
// phase: every kept output pixel (lane 0: x < S, lane 1: x >= S) and every AF
// filter centre inside a lane's statistics window equals the full-frame result
// (v1.6 used 4, enough for the pixels but not for AF, bug_log #34); the
// reflect-101 border of a stripe only affects discarded columns.  Firmware
// programs lane 1 with X_OFFSET = S-6
// (LSC uses global x) and the statistics windows [0,S) / [S,W), so the two
// lanes' AWB sums/counts and AE histograms add up to the full-frame values.
// S and S-6 are even, so both lanes see the same CFA phase.
//
//   s_axis : TDATA[31:0] = {pixel x+1, pixel x} (x even), TUSER = SOF, TLAST = EOL
//   m_axis : TDATA[47:0] = {pixel x+1, pixel x} (24-bit isp_top format each)
//   s0_axil_* / s1_axil_* : the two lanes' register files (same map, docs/regmap.md)
// Constraints (documented): W and S even, S >= 6, W - S >= 6, W <= 2*(LANE_MAXW-6);
// lane WIDTH registers change only while the wrapper is idle; the input must be
// well framed (each lane's frame_guard still checks its stripe, but the merge
// assumes complete frames).
//
// Data path:  input demux -> per-lane FIFO (2-px words) -> 2:1 serializer ->
// lane -> keep filter + 1:2 pairing -> per-lane output FIFO -> merge (lane-0
// pairs of a line, then lane-1 pairs) -> m_axis.
module isp2_top #(
    parameter LANE_MAXW = 1024,          // 1024 x 13 line buffers = 1 DP16KD each; W <= 2040
    parameter MAX_H     = 2048,
    parameter FDEPTH    = 1024
) (
    input  logic        clk,
    input  logic        rst,
    input  logic [31:0] s_axis_tdata,
    input  logic        s_axis_tuser,
    input  logic        s_axis_tlast,
    input  logic        s_axis_tvalid,
    output logic        s_axis_tready,
    output logic [47:0] m_axis_tdata,
    output logic        m_axis_tuser,
    output logic        m_axis_tlast,
    output logic        m_axis_tvalid,
    input  logic        m_axis_tready,
    // lane 0 AXI4-Lite
    input  logic [7:0]  s0_axil_awaddr,  input  logic s0_axil_awvalid, output logic s0_axil_awready,
    input  logic [31:0] s0_axil_wdata,   input  logic [3:0] s0_axil_wstrb, input logic s0_axil_wvalid,
    output logic        s0_axil_wready,  output logic [1:0] s0_axil_bresp, output logic s0_axil_bvalid,
    input  logic        s0_axil_bready,
    input  logic [7:0]  s0_axil_araddr,  input  logic s0_axil_arvalid, output logic s0_axil_arready,
    output logic [31:0] s0_axil_rdata,   output logic [1:0] s0_axil_rresp, output logic s0_axil_rvalid,
    input  logic        s0_axil_rready,
    // lane 1 AXI4-Lite
    input  logic [7:0]  s1_axil_awaddr,  input  logic s1_axil_awvalid, output logic s1_axil_awready,
    input  logic [31:0] s1_axil_wdata,   input  logic [3:0] s1_axil_wstrb, input logic s1_axil_wvalid,
    output logic        s1_axil_wready,  output logic [1:0] s1_axil_bresp, output logic s1_axil_bvalid,
    input  logic        s1_axil_bready,
    input  logic [7:0]  s1_axil_araddr,  input  logic s1_axil_arvalid, output logic s1_axil_arready,
    output logic [31:0] s1_axil_rdata,   output logic [1:0] s1_axil_rresp, output logic s1_axil_rvalid,
    input  logic        s1_axil_rready,
    output logic        irq0,
    output logic        irq1
);
    /* verilator lint_off UNUSEDSIGNAL */
    logic [11:0] w0_live, w1_live;        // widths are even: bit 0 unused
    /* verilator lint_on UNUSEDSIGNAL */

    // registered reset: every block of the wrapper and both lanes come out of reset in the
    // same cycle, one cycle after the rst input (lane copies below)
    (* keep *) logic rst_t;
    always_ff @(posedge clk) rst_t <= rst;

    // ------------------------------------------------------------------
    // input demux.  The routing of a beat depends only on its column (state),
    // never on TUSER/TDATA; the geometry comes from the lane-0 WIDTH register
    // (S = WIDTH0 - 4), which firmware changes only while the wrapper is idle.
    // ------------------------------------------------------------------
    logic [10:0] cin;                     // pair index within the line
    logic        l1_sof_pend;
    logic [11:0] col;
    assign col   = {cin, 1'b0};
    // geometry registers (P&R: the live WIDTH -> clamp -> compare path limited Fmax to ~51-55 MHz).
    // The lane WIDTH registers change only while the wrapper is idle, so one cycle of delay is harmless.
    localparam [11:0] OVL = 12'd6;          // stripe overlap (even)
    logic [11:0] g_s, g_s4, g_sm4, g_s2;    // S, S+OVL, S-OVL, S+OVL-2 (lane 0's last pair)
    logic [10:0] g_hs, g_hw;               // S/2, W/2
    always_ff @(posedge clk) begin
        g_s   <= w0_live - OVL;
        g_s4  <= w0_live;
        g_sm4 <= w0_live - 2 * OVL;
        g_s2  <= w0_live - 12'd2;
        g_hs  <= w0_live[11:1] - OVL[11:1];
        g_hw  <= (w0_live[11:1] + w1_live[11:1]) - OVL[10:0];
    end
    logic to0, to1;
    assign to0 = (col < g_s4);
    assign to1 = (col >= g_sm4) || (g_s <= OVL);

    logic f0_iv, f0_ir, f1_iv, f1_ir;
    logic [33:0] f0_id, f1_id;
    assign s_axis_tready = (!to0 || f0_ir) && (!to1 || f1_ir);
    wire acc = s_axis_tvalid && s_axis_tready;
    assign f0_iv = acc && to0;
    assign f1_iv = acc && to1;
    // word = {sof, eol, px1, px0} (pixels 16 bit); lane 0's EOL is its last pair (x = S+OVL-2, S+OVL-1)
    assign f0_id = {s_axis_tuser, col == g_s2, s_axis_tdata};
    assign f1_id = {s_axis_tuser || l1_sof_pend, s_axis_tlast, s_axis_tdata};

    always_ff @(posedge clk) begin
        if (rst_t) begin
            cin <= '0; l1_sof_pend <= 1'b0;
        end else if (acc) begin
            cin <= s_axis_tlast ? 11'd0 : cin + 11'd1;
            if (s_axis_tuser && !to1)  l1_sof_pend <= 1'b1;
            else if (to1)              l1_sof_pend <= 1'b0;
        end
    end

    // ------------------------------------------------------------------
    // per lane: FIFO -> serializer -> isp_top -> keep/pair -> FIFO
    // ------------------------------------------------------------------
    logic        o_val0, o_val1, o_rdy0, o_rdy1;
    logic [48:0] o_dat0;
    /* verilator lint_off UNUSEDSIGNAL */
    logic [48:0] o_dat1;                  // [48] (sof flag) is only used from lane 0
    /* verilator lint_on UNUSEDSIGNAL */

    genvar g;
    generate
        for (g = 0; g < 2; g = g + 1) begin : lane
            // lane-local copy of the registered reset (P&R: one reset net across both lanes
            // was the 2 px/clk critical path, bug_log #35); same timing as rst_t.
            // keep on the process, not only on the wire: with the wire attribute alone yosys
            // merged both copies into one flip-flop (bug_log #38)
            (* keep *) logic rst_l;
            (* keep *) always_ff @(posedge clk) rst_l <= rst;
            logic        fi_v, fi_r, fo_v, fo_r;
            logic [33:0] fi_d, fo_d;
            if (g == 0) begin : c0
                assign fi_v = f0_iv; assign fi_d = f0_id; assign f0_ir = fi_r;
            end else begin : c1
                assign fi_v = f1_iv; assign fi_d = f1_id; assign f1_ir = fi_r;
            end
            /* verilator lint_off PINCONNECTEMPTY */
            sfifo #(.W(34), .DEPTH(FDEPTH)) u_fin (
                .clk, .rst(rst_l), .in_valid(fi_v), .in_ready(fi_r), .in_ready_early(), .in_data(fi_d),
                .out_valid(fo_v), .out_ready(fo_r), .out_data(fo_d));
            /* verilator lint_on PINCONNECTEMPTY */

            // 2:1 serializer
            logic half;
            logic        sv, sr;
            logic [15:0] sd;
            logic        su, sl;
            assign sv = fo_v;
            assign sd = half ? fo_d[31:16] : fo_d[15:0];
            assign su = fo_d[33] && !half;
            assign sl = fo_d[32] && half;
            assign fo_r = sr && half;
            always_ff @(posedge clk) begin
                if (rst_l)           half <= 1'b0;
                else if (sv && sr) half <= ~half;
            end

            // the lane
            /* verilator lint_off UNUSEDSIGNAL */
            logic        dbg_dv, dbg_gv;          // debug taps unused in the 2 px/clk wrapper
            logic [35:0] dbg_dr;
            logic [23:0] dbg_gr;
            /* verilator lint_on UNUSEDSIGNAL */
            logic [23:0] m_d;
            logic        m_u, m_l, m_v, m_r;
            logic [11:0] wl;
            if (g == 0) begin : core0
                isp_top #(.MAX_W(LANE_MAXW), .MAX_H(MAX_H), .RST_REG(1)) u_isp (
                    .clk, .rst(rst),        // registered inside (RST_REG = 1): same cycle as rst_l
                    .s_axis_tdata(sd), .s_axis_tuser(su), .s_axis_tlast(sl), .s_axis_tvalid(sv), .s_axis_tready(sr),
                    .m_axis_tdata(m_d), .m_axis_tuser(m_u), .m_axis_tlast(m_l), .m_axis_tvalid(m_v), .m_axis_tready(m_r),
                    .s_axil_awaddr(s0_axil_awaddr), .s_axil_awvalid(s0_axil_awvalid), .s_axil_awready(s0_axil_awready),
                    .s_axil_wdata(s0_axil_wdata), .s_axil_wstrb(s0_axil_wstrb), .s_axil_wvalid(s0_axil_wvalid),
                    .s_axil_wready(s0_axil_wready), .s_axil_bresp(s0_axil_bresp), .s_axil_bvalid(s0_axil_bvalid),
                    .s_axil_bready(s0_axil_bready), .s_axil_araddr(s0_axil_araddr), .s_axil_arvalid(s0_axil_arvalid),
                    .s_axil_arready(s0_axil_arready), .s_axil_rdata(s0_axil_rdata), .s_axil_rresp(s0_axil_rresp),
                    .s_axil_rvalid(s0_axil_rvalid), .s_axil_rready(s0_axil_rready),
                    .dbg_dem_valid(dbg_dv), .dbg_dem_rgb(dbg_dr), .dbg_gam_valid(dbg_gv), .dbg_gam_rgb(dbg_gr),
                    .irq(irq0), .cfg_width_live(wl));
                assign w0_live = wl;
            end else begin : core1
                isp_top #(.MAX_W(LANE_MAXW), .MAX_H(MAX_H), .RST_REG(1)) u_isp (
                    .clk, .rst(rst),        // registered inside (RST_REG = 1): same cycle as rst_l
                    .s_axis_tdata(sd), .s_axis_tuser(su), .s_axis_tlast(sl), .s_axis_tvalid(sv), .s_axis_tready(sr),
                    .m_axis_tdata(m_d), .m_axis_tuser(m_u), .m_axis_tlast(m_l), .m_axis_tvalid(m_v), .m_axis_tready(m_r),
                    .s_axil_awaddr(s1_axil_awaddr), .s_axil_awvalid(s1_axil_awvalid), .s_axil_awready(s1_axil_awready),
                    .s_axil_wdata(s1_axil_wdata), .s_axil_wstrb(s1_axil_wstrb), .s_axil_wvalid(s1_axil_wvalid),
                    .s_axil_wready(s1_axil_wready), .s_axil_bresp(s1_axil_bresp), .s_axil_bvalid(s1_axil_bvalid),
                    .s_axil_bready(s1_axil_bready), .s_axil_araddr(s1_axil_araddr), .s_axil_arvalid(s1_axil_arvalid),
                    .s_axil_arready(s1_axil_arready), .s_axil_rdata(s1_axil_rdata), .s_axil_rresp(s1_axil_rresp),
                    .s_axil_rvalid(s1_axil_rvalid), .s_axil_rready(s1_axil_rready),
                    .dbg_dem_valid(dbg_dv), .dbg_dem_rgb(dbg_dr), .dbg_gam_valid(dbg_gv), .dbg_gam_rgb(dbg_gr),
                    .irq(irq1), .cfg_width_live(wl));
                assign w1_live = wl;
            end

            // keep filter + pairing: lane 0 keeps local x < S, lane 1 keeps local x >= OVL
            logic [11:0] lx, lxc, s_l;
            logic        keep;
            logic [23:0] even_d;
            logic        even_sof;
            assign lxc  = m_u ? 12'd0 : lx;
            always_ff @(posedge clk) s_l <= wl - OVL;
            assign keep = (g == 0) ? (lxc < s_l) : (lxc >= OVL);
            // the pair is registered before the FIFO (timing); the lane is stalled while the FIFO has
            // fewer than SLACK+1 = 3 free words, so the registered push always finds room
            logic        po_v, po_r, po_re;
            logic [48:0] po_d;
            always_ff @(posedge clk) begin
                if (rst_l) po_v <= 1'b0;
                else     po_v <= m_v && m_r && keep && lxc[0];
                po_d <= {even_sof, m_d, even_d};
            end
            assign m_r  = po_re;
            always_ff @(posedge clk) begin
                if (rst_l) lx <= '0;
                else if (m_v && m_r) begin
                    lx <= m_l ? 12'd0 : lxc + 12'd1;
                    if (!lxc[0]) begin even_d <= m_d; even_sof <= m_u; end
                end
            end
            logic [48:0] q_d;
            logic        q_v, q_r;
            sfifo #(.W(49), .DEPTH(FDEPTH)) u_fout (
                .clk, .rst(rst_l), .in_valid(po_v), .in_ready(po_r), .in_ready_early(po_re), .in_data(po_d),
                .out_valid(q_v), .out_ready(q_r), .out_data(q_d));
`ifndef SYNTHESIS
            always_ff @(posedge clk) if (!rst_l) assert (!po_v || po_r);   // registered push always fits
`endif
            if (g == 0) begin : o0
                assign o_val0 = q_v; assign o_dat0 = q_d; assign q_r = o_rdy0;
            end else begin : o1
                assign o_val1 = q_v; assign o_dat1 = q_d; assign q_r = o_rdy1;
            end
        end
    endgenerate

    // ------------------------------------------------------------------
    // merge: per line S/2 lane-0 pairs, then (W-S)/2 lane-1 pairs
    // ------------------------------------------------------------------
    logic [10:0] cx;                       // output pair index within the line
    logic [10:0] s2, w2;
    assign s2 = g_hs;                      // S/2
    assign w2 = g_hw;                      // W/2
    logic src1;
    assign src1 = (cx >= s2);
    assign m_axis_tvalid = src1 ? o_val1 : o_val0;
    assign m_axis_tdata  = src1 ? o_dat1[47:0] : o_dat0[47:0];
    assign m_axis_tuser  = !src1 && o_dat0[48];
    assign m_axis_tlast  = (cx == w2 - 11'd1);
    assign o_rdy0 = m_axis_tready && !src1;
    assign o_rdy1 = m_axis_tready && src1;
    always_ff @(posedge clk) begin
        if (rst_t) cx <= '0;
        else if (m_axis_tvalid && m_axis_tready) cx <= m_axis_tlast ? 11'd0 : cx + 11'd1;
    end
endmodule
