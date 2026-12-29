// Raw stereo camera pair -> rectification -> census + SGM -> disparity (v2.0 top level).
//
// s_axis: TDATA[15:0] = {right[7:0], left[7:0]} UNRECTIFIED gray pair, TUSER = SOF, TLAST = EOL.
// m_axis: as in sgm_top. With RECT_ONLY = 1 the SGM engine is left out and m_axis carries the
//         rectified pair {right, left} (16 bit): the build used to check the front end alone.
// AXI4-Lite: 0x000-0x0FF = sgm_top registers, 0x100-0x1FF = rect_regs. WIDTH and HEIGHT exist in both
// blocks and must be programmed to the same values.
module stereo_top #(
    parameter D = 64,
    parameter PATHS = 4,
    parameter AW = 10,
    parameter II = 1,
    parameter WTA_REG_EVERY = 2,
    parameter DIAG_MIN_REG_EVERY = 0,
    parameter G = 4,                     // log2 of the map cell size
    parameter LOGN = 5,                  // log2 of the line-buffer rows per camera
    parameter NA = 11,                   // log2 of the map nodes per camera
    parameter RECT_ONLY = 0
) (
    input  wire        clk,
    input  wire        rst,
    input  wire [15:0] s_axis_tdata,
    input  wire        s_axis_tvalid,
    output wire        s_axis_tready,
    input  wire        s_axis_tuser,
    input  wire        s_axis_tlast,
    output wire [(RECT_ONLY != 0 ? 16 : 8)-1:0] m_axis_tdata,
    output wire        m_axis_tvalid,
    input  wire        m_axis_tready,
    output wire        m_axis_tuser,
    output wire        m_axis_tlast,
    input  wire [8:0]  s_axil_awaddr,
    input  wire        s_axil_awvalid,
    output wire        s_axil_awready,
    input  wire [31:0] s_axil_wdata,
    input  wire [3:0]  s_axil_wstrb,
    input  wire        s_axil_wvalid,
    output wire        s_axil_wready,
    output wire [1:0]  s_axil_bresp,
    output wire        s_axil_bvalid,
    input  wire        s_axil_bready,
    input  wire [8:0]  s_axil_araddr,
    input  wire        s_axil_arvalid,
    output wire        s_axil_arready,
    output wire [31:0] s_axil_rdata,
    output wire [1:0]  s_axil_rresp,
    output wire        s_axil_rvalid,
    input  wire        s_axil_rready
);
    // ---------------- AXI4-Lite decode (one response outstanding across both blocks) ----------------
    wire        r_awrdy, r_wrdy, r_bv, r_arrdy, r_rv, g_awrdy, g_wrdy, g_bv, g_arrdy, g_rv;
    wire [31:0] r_rd, g_rd;
    wire        wsel = s_axil_awaddr[8], rsel = s_axil_araddr[8];
    assign s_axil_awready = wsel ? (r_awrdy && !g_bv) : (g_awrdy && !r_bv);
    assign s_axil_wready  = wsel ? (r_wrdy && !g_bv) : (g_wrdy && !r_bv);
    assign s_axil_bvalid  = r_bv || g_bv;
    assign s_axil_bresp   = 2'b00;
    assign s_axil_arready = rsel ? (r_arrdy && !g_rv) : (g_arrdy && !r_rv);
    assign s_axil_rvalid  = r_rv || g_rv;
    assign s_axil_rdata   = r_rv ? r_rd : g_rd;
    assign s_axil_rresp   = 2'b00;

    // ---------------- rectification ----------------
    wire        r_en, r_done;
    wire [10:0] r_w;
    wire [11:0] r_h;
    wire [LOGN-1:0] r_u;
    wire [1:0]  nwe;
    wire [NA-1:0] nwaddr;
    wire [31:0] nwdata;
    wire [5:0]  r_err;
    rect_regs #(.G(G), .LOGN(LOGN), .AW(AW), .NA(NA)) u_rregs (
        .clk(clk), .rst(rst),
        .awaddr(s_axil_awaddr[7:0]), .awvalid(s_axil_awvalid && wsel && !g_bv), .awready(r_awrdy),
        .wdata(s_axil_wdata), .wvalid(s_axil_wvalid), .wready(r_wrdy), .bvalid(r_bv), .bready(s_axil_bready),
        .araddr(s_axil_araddr[7:0]), .arvalid(s_axil_arvalid && rsel && !g_rv), .arready(r_arrdy),
        .rdata(r_rd), .rvalid(r_rv), .rready(s_axil_rready),
        .enable(r_en), .width(r_w), .height(r_h), .rows_up(r_u),
        .nwe(nwe), .nwaddr(nwaddr), .nwdata(nwdata), .err_set(r_err), .frame_done(r_done));

    wire [15:0] x_td;
    wire        x_tv, x_tr, x_tu, x_tl;
    rect_core #(.G(G), .LOGN(LOGN), .AW(AW), .NA(NA)) u_rect (
        .clk(clk), .rst(rst), .enable(r_en), .w_cfg(r_w), .h_cfg(r_h), .u_cfg(r_u),
        .nwe(nwe), .nwaddr(nwaddr), .nwdata(nwdata),
        .s_tdata(s_axis_tdata), .s_tvalid(s_axis_tvalid), .s_tready(s_axis_tready),
        .s_tuser(s_axis_tuser), .s_tlast(s_axis_tlast),
        .m_tdata(x_td), .m_tvalid(x_tv), .m_tready(x_tr), .m_tuser(x_tu), .m_tlast(x_tl),
        .err_set(r_err), .frame_done(r_done));

    // ---------------- SGM engine ----------------
    generate
        if (RECT_ONLY != 0) begin : ro
            assign m_axis_tdata = x_td;
            assign m_axis_tvalid = x_tv;
            assign x_tr = m_axis_tready;
            assign m_axis_tuser = x_tu;
            assign m_axis_tlast = x_tl;
            // register block 0 absent: writes are acknowledged and ignored, reads return 0
            reg bv, rv;
            wire w = s_axil_awvalid && !wsel && s_axil_wvalid && !bv && !r_bv;
            assign g_awrdy = s_axil_awvalid && s_axil_wvalid && !bv;
            assign g_wrdy = g_awrdy;
            assign g_bv = bv;
            assign g_arrdy = !rv;
            assign g_rv = rv;
            assign g_rd = 32'd0;
            always @(posedge clk) begin
                if (rst) begin bv <= 1'b0; rv <= 1'b0; end
                else begin
                    bv <= w || (bv && !s_axil_bready);
                    rv <= (s_axil_arvalid && !rsel && !rv && !r_rv) || (rv && !s_axil_rready);
                end
            end
        end else begin : sg
            /* verilator lint_off PINCONNECTEMPTY */
            sgm_top #(.D(D), .PATHS(PATHS), .AW(AW), .II(II), .WTA_REG_EVERY(WTA_REG_EVERY),
                      .DIAG_MIN_REG_EVERY(DIAG_MIN_REG_EVERY)) u_sgm (
                .clk(clk), .rst(rst),
                .s_axis_tdata(x_td), .s_axis_tvalid(x_tv), .s_axis_tready(x_tr),
                .s_axis_tuser(x_tu), .s_axis_tlast(x_tl),
                .m_axis_tdata(m_axis_tdata), .m_axis_tvalid(m_axis_tvalid), .m_axis_tready(m_axis_tready),
                .m_axis_tuser(m_axis_tuser), .m_axis_tlast(m_axis_tlast),
                .s_axil_awaddr(s_axil_awaddr[7:0]), .s_axil_awvalid(s_axil_awvalid && !wsel && !r_bv),
                .s_axil_awready(g_awrdy), .s_axil_wdata(s_axil_wdata), .s_axil_wstrb(s_axil_wstrb),
                .s_axil_wvalid(s_axil_wvalid), .s_axil_wready(g_wrdy), .s_axil_bresp(), .s_axil_bvalid(g_bv),
                .s_axil_bready(s_axil_bready), .s_axil_araddr(s_axil_araddr[7:0]),
                .s_axil_arvalid(s_axil_arvalid && !rsel && !r_rv), .s_axil_arready(g_arrdy),
                .s_axil_rdata(g_rd), .s_axil_rresp(), .s_axil_rvalid(g_rv), .s_axil_rready(s_axil_rready));
            /* verilator lint_on PINCONNECTEMPTY */
        end
    endgenerate
endmodule
