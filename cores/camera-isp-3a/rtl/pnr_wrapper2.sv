// pnr_wrapper2 -- place-and-route harness for isp2_top (2 px/clk stripes).
// Same idea as pnr_wrapper: every input from free-running LFSRs (each lane's
// AXI4-Lite from different LFSR bits, so the two lanes cannot be merged by
// the synthesizer), every output registered and XOR-folded onto 4 pins.
module pnr_wrapper2 (
    input  logic       clk,
    input  logic       rst,
    output logic [3:0] dout
);
    // the reset pin is registered before use (harness: no pin-to-logic path, bug_log #35)
    logic rst_q;
    always_ff @(posedge clk) rst_q <= rst;
    logic [191:0] lf;
    function automatic [31:0] lfsr_step(input logic [31:0] s);
        lfsr_step = s[0] ? ((s >> 1) ^ 32'h8020_0003) : (s >> 1);
    endfunction
    integer i;
    always_ff @(posedge clk) begin
        if (rst_q) lf <= {32'hACE1_2468, 32'h1357_9BDF, 32'hDEAD_BEEF, 32'h0BAD_F00D, 32'h1234_5678, 32'h9ABC_DEF1};
        else for (i = 0; i < 6; i = i + 1) lf[i*32 +: 32] <= lfsr_step(lf[i*32 +: 32]);
    end

    logic [31:0] s_tdata;
    logic        s_tuser, s_tlast, s_tvalid, m_tready;
    logic [7:0]  awaddr0, araddr0, awaddr1, araddr1;
    logic [31:0] wdata0, wdata1;
    logic        awv0, wv0, br0, arv0, rr0, awv1, wv1, br1, arv1, rr1;
    always_ff @(posedge clk) begin
        s_tdata  <= lf[31:0];
        s_tuser  <= &lf[41:32];
        s_tlast  <= &lf[47:42];
        s_tvalid <= lf[48] | lf[49];
        m_tready <= lf[50] | lf[51] | lf[52];
        awaddr0  <= {lf[58:53], 2'b00};   araddr0 <= {lf[63:58], 2'b00};   // all 64 word addresses (incl. AF_DATA 0xFC)
        wdata0   <= lf[95:64];
        awv0 <= &lf[98:96]; wv0 <= &lf[101:99]; br0 <= lf[102]; arv0 <= lf[103] & lf[104]; rr0 <= lf[105];
        awaddr1  <= {lf[111:106], 2'b00}; araddr1 <= {lf[117:112], 2'b00};
        wdata1   <= lf[159:128];
        awv1 <= &lf[162:160]; wv1 <= &lf[165:163]; br1 <= lf[166]; arv1 <= lf[167] & lf[168]; rr1 <= lf[169];
    end

    logic        s_tready, m_tvalid, m_tuser, m_tlast, irq0, irq1;
    logic [47:0] m_tdata;
    logic        awr0, wr0, bv0, arr0, rv0, awr1, wr1, bv1, arr1, rv1;
    logic [1:0]  bresp0, rresp0, bresp1, rresp1;
    logic [31:0] rd0, rd1;
    isp2_top u_isp2 (
        .clk, .rst(rst_q),
        .s_axis_tdata(s_tdata), .s_axis_tuser(s_tuser), .s_axis_tlast(s_tlast), .s_axis_tvalid(s_tvalid),
        .s_axis_tready(s_tready),
        .m_axis_tdata(m_tdata), .m_axis_tuser(m_tuser), .m_axis_tlast(m_tlast), .m_axis_tvalid(m_tvalid),
        .m_axis_tready(m_tready),
        .s0_axil_awaddr(awaddr0), .s0_axil_awvalid(awv0), .s0_axil_awready(awr0), .s0_axil_wdata(wdata0),
        .s0_axil_wstrb(4'hF), .s0_axil_wvalid(wv0), .s0_axil_wready(wr0), .s0_axil_bresp(bresp0),
        .s0_axil_bvalid(bv0), .s0_axil_bready(br0), .s0_axil_araddr(araddr0), .s0_axil_arvalid(arv0),
        .s0_axil_arready(arr0), .s0_axil_rdata(rd0), .s0_axil_rresp(rresp0), .s0_axil_rvalid(rv0),
        .s0_axil_rready(rr0),
        .s1_axil_awaddr(awaddr1), .s1_axil_awvalid(awv1), .s1_axil_awready(awr1), .s1_axil_wdata(wdata1),
        .s1_axil_wstrb(4'hF), .s1_axil_wvalid(wv1), .s1_axil_wready(wr1), .s1_axil_bresp(bresp1),
        .s1_axil_bvalid(bv1), .s1_axil_bready(br1), .s1_axil_araddr(araddr1), .s1_axil_arvalid(arv1),
        .s1_axil_arready(arr1), .s1_axil_rdata(rd1), .s1_axil_rresp(rresp1), .s1_axil_rvalid(rv1),
        .s1_axil_rready(rr1),
        .irq0, .irq1
    );

    localparam integer OW = 1 + 48 + 3 + 2 + 2 * (5 + 4 + 32);
    logic [OW-1:0] obs, obs_r;
    assign obs = {s_tready, m_tdata, m_tuser, m_tlast, m_tvalid, irq0, irq1,
                  awr0, wr0, bv0, arr0, rv0, bresp0, rresp0, rd0,
                  awr1, wr1, bv1, arr1, rv1, bresp1, rresp1, rd1};
    // two registered fold levels (OW -> 16 -> 4): a one-level fold of ~40 inputs per pin
    // became the critical path of the harness itself once the design grew (bug_log #35)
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
