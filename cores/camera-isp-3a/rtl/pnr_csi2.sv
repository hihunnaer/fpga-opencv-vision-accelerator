// pnr_csi2 -- place-and-route harness for camera_isp_csi2_top (v2.0, two clocks).
// byte_clk domain: lane words + hs from a free-running LFSR (registered);
// clk domain: both AXI4-Lite ports (all 64 word addresses read, so nothing is
// pruned - bug_log #33) and m_axis_tready from LFSRs; every output registered
// and XOR-folded in two levels onto 4 pins; registered resets (bug_log #35).
// PHY = 1: the byte domain is fed by rtl/board/dphy_rx_ecp5.sv (ECLKSYNCB / CLKDIVF / IDDRX2F,
// 1:4 gearing with a word strobe) instead of the LFSR; byte_clk is then the PHY's SCLK.
module pnr_csi2 #(
    parameter SYNC = 0,
    parameter PHY  = 0
) (
    input  logic       clk,
    input  logic       byte_clk,          // PHY = 1: the HS clock lane (DDR bit clock / 2)
    input  logic [3:0] d_lane,            // PHY = 1 only
    input  logic [3:0] hs_in,             // PHY = 1 only
    input  logic       rst,
    output logic [3:0] dout
);
    logic rst_c, rst_b, rst_b1;
    logic bclk;                           // byte-domain clock
    always_ff @(posedge clk) rst_c <= rst;
    always_ff @(posedge bclk) begin rst_b1 <= rst; rst_b <= rst_b1; end

    function automatic [31:0] lfsr_step(input logic [31:0] s);
        lfsr_step = s[0] ? ((s >> 1) ^ 32'h8020_0003) : (s >> 1);
    endfunction

    // byte-domain stimulus
    logic [63:0] lb;
    logic [31:0] lane_data;
    logic [3:0]  lane_hs;
    logic        lane_ce;
    generate
        if (PHY) begin : phy
            dphy_rx_ecp5 u_phy (.clk_lane(byte_clk), .d_lane(d_lane), .hs_in(hs_in), .sclk(bclk),
                                .o_data(lane_data), .o_hs(lane_hs), .o_ce(lane_ce));
            assign lb = '0;
        end else begin : lfsr
            assign bclk = byte_clk;
            assign lane_ce = 1'b1;
            always_ff @(posedge bclk) begin
                if (rst_b) lb <= {32'hBEEF_CAFE, 32'h1234_5679};
                else begin lb[31:0] <= lfsr_step(lb[31:0]); lb[63:32] <= lfsr_step(lb[63:32]); end
                lane_data <= lb[31:0];
                lane_hs   <= {4{|lb[35:32]}};
            end
            /* verilator lint_off UNUSEDSIGNAL */
            logic [7:0] unused_pins;
            /* verilator lint_on UNUSEDSIGNAL */
            assign unused_pins = {d_lane, hs_in};
        end
    endgenerate

    // clk stimulus
    logic [191:0] lf;
    integer i;
    always_ff @(posedge clk) begin
        if (rst_c) lf <= {32'hACE1_2468, 32'h1357_9BDF, 32'hDEAD_BEEF, 32'h0BAD_F00D, 32'h1234_5678, 32'h9ABC_DEF1};
        else for (i = 0; i < 6; i = i + 1) lf[i*32 +: 32] <= lfsr_step(lf[i*32 +: 32]);
    end
    logic [7:0]  c_aw, c_ar, s_aw, s_ar;
    logic [31:0] c_wd, s_wd;
    logic        c_awv, c_wv, c_arv, s_awv, s_wv, s_arv, m_rdy;
    always_ff @(posedge clk) begin
        c_aw <= {lf[5:0], 2'b00};   c_ar <= {lf[11:6], 2'b00};   c_wd <= lf[63:32];
        s_aw <= {lf[69:64], 2'b00}; s_ar <= {lf[75:70], 2'b00};  s_wd <= lf[127:96];
        c_awv <= &lf[130:128]; c_wv <= &lf[133:131]; c_arv <= lf[134] & lf[135];
        s_awv <= &lf[138:136]; s_wv <= &lf[141:139]; s_arv <= lf[142] & lf[143];
        m_rdy <= lf[144] | lf[145];
    end

    logic [23:0] m_d;
    logic        m_u, m_l, m_v, irq;
    logic        c_awr, c_wr, c_bv, c_arr, c_rv, s_awr, s_wr, s_bv, s_arr, s_rv;
    logic [1:0]  c_br, c_rr, s_br, s_rr;
    logic [31:0] c_rd, s_rd;
    logic [15:0] rx_d;
    logic        rx_u, rx_l, rx_v, rx_r;
    camera_isp_csi2_top #(.SYNC(SYNC)) u_top (
        .clk, .rst(rst_c), .byte_clk(bclk), .lane_data, .lane_hs, .lane_ce,
        .m_axis_tdata(m_d), .m_axis_tuser(m_u), .m_axis_tlast(m_l), .m_axis_tvalid(m_v), .m_axis_tready(m_rdy),
        .c_axil_awaddr(c_aw), .c_axil_awvalid(c_awv), .c_axil_awready(c_awr), .c_axil_wdata(c_wd),
        .c_axil_wvalid(c_wv), .c_axil_wready(c_wr), .c_axil_bresp(c_br), .c_axil_bvalid(c_bv),
        .c_axil_bready(1'b1), .c_axil_araddr(c_ar), .c_axil_arvalid(c_arv), .c_axil_arready(c_arr),
        .c_axil_rdata(c_rd), .c_axil_rresp(c_rr), .c_axil_rvalid(c_rv), .c_axil_rready(1'b1),
        .s_axil_awaddr(s_aw), .s_axil_awvalid(s_awv), .s_axil_awready(s_awr), .s_axil_wdata(s_wd),
        .s_axil_wstrb(4'hF), .s_axil_wvalid(s_wv), .s_axil_wready(s_wr), .s_axil_bresp(s_br),
        .s_axil_bvalid(s_bv), .s_axil_bready(1'b1), .s_axil_araddr(s_ar), .s_axil_arvalid(s_arv),
        .s_axil_arready(s_arr), .s_axil_rdata(s_rd), .s_axil_rresp(s_rr), .s_axil_rvalid(s_rv),
        .s_axil_rready(1'b1), .irq,
        .rx_tdata(rx_d), .rx_tuser(rx_u), .rx_tlast(rx_l), .rx_tvalid(rx_v), .rx_tready(rx_r));

    localparam integer OW = 24 + 3 + 1 + 10 + 8 + 64 + 16 + 4;
    logic [OW-1:0] obs, obs_r;
    assign obs = {m_d, m_u, m_l, m_v, irq, c_awr, c_wr, c_bv, c_arr, c_rv, s_awr, s_wr, s_bv, s_arr, s_rv,
                  c_br, c_rr, s_br, s_rr, c_rd, s_rd, rx_d, rx_u, rx_l, rx_v, rx_r};
    logic [15:0] part, part_r;
    logic [3:0]  fold;
    integer k;
    always_comb begin
        part = 16'd0;
        for (k = 0; k < OW; k = k + 1) part[k % 16] = part[k % 16] ^ obs_r[k];
        fold = 4'd0;
        for (k = 0; k < 16; k = k + 1) fold[k % 4] = fold[k % 4] ^ part_r[k];
    end
    always_ff @(posedge clk) begin
        obs_r  <= obs;
        part_r <= part;
        dout   <= fold;
    end
endmodule
