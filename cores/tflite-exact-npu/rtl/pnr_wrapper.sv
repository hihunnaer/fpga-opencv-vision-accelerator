// P&R wrapper: drives every npu_top input from LFSRs and XOR-folds the registered outputs
// to a few pins, so that place-and-route sees the full design with only clk/rst/4 pins.
`ifndef NPU_ARRAY_VARIANT
`define NPU_ARRAY_VARIANT 0
`endif
module pnr_wrapper #(
    parameter int ARRAY_VARIANT = `NPU_ARRAY_VARIANT
) (
    input  logic       clk,
    input  logic       rst,
    output logic [3:0] dout
);
    // 128-bit LFSR state built from four 32-bit maximal-length Galois LFSRs
    logic [127:0] lf;
    genvar g;
    generate
        for (g = 0; g < 4; g = g + 1) begin : g_lfsr
            always_ff @(posedge clk) begin
                if (rst) lf[g*32 +: 32] <= 32'hACE1_0000 ^ (32'h1357_9BDF * (g + 1));
                else lf[g*32 +: 32] <= {1'b0, lf[g*32+1 +: 31]} ^ (lf[g*32] ? 32'hA300_0000 : 32'd0);
            end
        end
    endgenerate

    logic [31:0]  s_axil_rdata, m_axis_res_tdata;
    logic [1:0]   s_axil_bresp, s_axil_rresp;
    logic         s_axil_awready, s_axil_wready, s_axil_bvalid, s_axil_arready, s_axil_rvalid;
    logic         s_axis_img_tready, m_axis_res_tvalid, m_axis_res_tlast, irq;
    logic [63:0]  dbg_pe_active;
    logic [3:0]   dbg_layer;
    logic         dbg_tile0_issue;
    // v2.1 AXI4 master (DRAM): inputs from the LFSRs, outputs folded like the rest
    logic [31:0]  m_axi_araddr, m_axi_awaddr;
    logic [7:0]   m_axi_arlen, m_axi_awlen;
    logic [63:0]  m_axi_wdata;
    logic         m_axi_arvalid, m_axi_rready, m_axi_awvalid, m_axi_wvalid, m_axi_wlast, m_axi_bready;

    npu_top #(.ARRAY_VARIANT(ARRAY_VARIANT)) u_top (
        .clk(clk), .rst(rst),
        .s_axil_awaddr({lf[7:2], 2'b00}), .s_axil_awvalid(lf[8]), .s_axil_awready(s_axil_awready),
        .s_axil_wdata(lf[71:40]), .s_axil_wstrb(lf[75:72]), .s_axil_wvalid(lf[9]), .s_axil_wready(s_axil_wready),
        .s_axil_bresp(s_axil_bresp), .s_axil_bvalid(s_axil_bvalid), .s_axil_bready(lf[10]),
        .s_axil_araddr({lf[17:12], 2'b00}), .s_axil_arvalid(lf[11]), .s_axil_arready(s_axil_arready),
        .s_axil_rdata(s_axil_rdata), .s_axil_rresp(s_axil_rresp), .s_axil_rvalid(s_axil_rvalid),
        .s_axil_rready(lf[18]),
        .s_axis_img_tdata(lf[87:80]), .s_axis_img_tvalid(lf[19]), .s_axis_img_tready(s_axis_img_tready),
        .s_axis_img_tlast(lf[20]), .s_axis_img_tuser(lf[21]),
        .m_axis_res_tdata(m_axis_res_tdata), .m_axis_res_tvalid(m_axis_res_tvalid),
        .m_axis_res_tready(lf[22]), .m_axis_res_tlast(m_axis_res_tlast), .irq(irq),
        .m_axi_araddr(m_axi_araddr), .m_axi_arlen(m_axi_arlen), .m_axi_arvalid(m_axi_arvalid),
        .m_axi_arready(lf[23]), .m_axi_rdata(lf[127:64]), .m_axi_rvalid(lf[24]), .m_axi_rready(m_axi_rready),
        .m_axi_awaddr(m_axi_awaddr), .m_axi_awlen(m_axi_awlen), .m_axi_awvalid(m_axi_awvalid),
        .m_axi_awready(lf[25]), .m_axi_wdata(m_axi_wdata), .m_axi_wvalid(m_axi_wvalid), .m_axi_wready(lf[26]),
        .m_axi_wlast(m_axi_wlast), .m_axi_bvalid(lf[27]), .m_axi_bready(m_axi_bready),
        .dbg_pe_active(dbg_pe_active), .dbg_layer(dbg_layer), .dbg_tile0_issue(dbg_tile0_issue)
    );

    // register all outputs, then XOR-fold to 4 pins
    logic [143:0] oreg;
    always_ff @(posedge clk) begin
        oreg <= {s_axil_rdata, m_axis_res_tdata, dbg_pe_active[0], dbg_layer, dbg_tile0_issue,
                 s_axil_bresp, s_axil_rresp, s_axil_awready, s_axil_wready, s_axil_bvalid,
                 s_axil_arready, s_axil_rvalid, s_axis_img_tready, m_axis_res_tvalid,
                 m_axis_res_tlast, irq, 47'd0, ^m_axi_araddr, ^m_axi_arlen, m_axi_arvalid, m_axi_rready,
                 ^m_axi_awaddr, ^m_axi_awlen, m_axi_awvalid, ^m_axi_wdata[63:32], ^m_axi_wdata[31:0], m_axi_wvalid,
                 m_axi_wlast, m_axi_bready, lf[127:126]};
        dout <= {^oreg[143:108], ^oreg[107:72], ^oreg[71:36], ^oreg[35:0]};
    end
    // dbg_pe_active is 64 copies of one bit in Variant A; only bit 0 is folded
    /* verilator lint_off UNUSEDSIGNAL */
    logic unused_pe;
    assign unused_pe = ^dbg_pe_active[63:1];
    /* verilator lint_on UNUSEDSIGNAL */
endmodule
