// Unit-test wrapper: h264_frontend + h264_axil_csr connected as in the SoC
// (CSR cfg_* -> front-end cfg_*, front-end error pulses -> CSR).
// frame_done / byte_pulse / busy of the (absent) core are driven by the test.
module tb_fe_top (
    input  logic        clk,
    input  logic        rst_n,
    input  logic [15:0] s_tdata,
    input  logic        s_tuser,
    input  logic        s_tlast,
    input  logic        s_tvalid,
    output logic        s_tready,
    output logic        row_valid,
    output logic        row_bank,
    output logic        row_first,
    output logic        row_last,
    output logic [7:0]  row_w_mbs,
    output logic [7:0]  row_h_mbs,
    output logic [5:0]  row_qp,
    output logic [7:0]  row_mby,
    input  logic        row_release,
    input  logic        ly_bank,
    input  logic [3:0]  ly_y,
    input  logic [8:0]  ly_xw,
    output logic [31:0] ly_data,
    input  logic        c_bank,
    input  logic        c_comp,
    input  logic [2:0]  c_y,
    input  logic [7:0]  c_xw,
    output logic [31:0] c_data,
    output logic [4:0]  err_flags,
    output logic [4:0]  err_pulse,
    output logic        frame_err,
    output logic        fe_busy,
    // AXI-Lite
    input  logic [7:0]  s_axil_awaddr,
    input  logic        s_axil_awvalid,
    output logic        s_axil_awready,
    input  logic [31:0] s_axil_wdata,
    input  logic [3:0]  s_axil_wstrb,
    input  logic        s_axil_wvalid,
    output logic        s_axil_wready,
    output logic [1:0]  s_axil_bresp,
    output logic        s_axil_bvalid,
    input  logic        s_axil_bready,
    input  logic [7:0]  s_axil_araddr,
    input  logic        s_axil_arvalid,
    output logic        s_axil_arready,
    output logic [31:0] s_axil_rdata,
    output logic [1:0]  s_axil_rresp,
    output logic        s_axil_rvalid,
    input  logic        s_axil_rready,
    input  logic        frame_done,
    input  logic        byte_pulse,
    input  logic        core_busy,
    output logic        cfg_enable,
    output logic [5:0]  cfg_qp,
    output logic [11:0] cfg_width,
    output logic [11:0] cfg_height
);
    logic cfg_dbk, cfg_i4;
    h264_frontend u_fe (
        .clk, .rst_n,
        .s_tdata, .s_tuser, .s_tlast, .s_tvalid, .s_tready,
        .cfg_width, .cfg_height, .cfg_qp, .cfg_dbk, .cfg_i4, .cfg_rc(1'b0), .cfg_pen(1'b0), .cfg_cab(11'd0), .cfg_gop(8'd0),
        .row_dbk(), .row_i4(), .row_rc(), .row_pen(), .row_cab(), .row_gop(), .row_crop(),
        .row_valid, .row_bank, .row_first, .row_last, .row_w_mbs, .row_h_mbs,
        .row_qp, .row_mby, .row_release,
        .ly_bank, .ly_y, .ly_xw, .ly_data,
        .c_bank, .c_comp, .c_y, .c_xw, .c_data,
        .err_flags, .err_pulse, .frame_err, .busy(fe_busy)
    );

    h264_axil_csr u_csr (
        .clk, .rst_n,
        .s_axil_awaddr, .s_axil_awvalid, .s_axil_awready,
        .s_axil_wdata, .s_axil_wstrb, .s_axil_wvalid, .s_axil_wready,
        .s_axil_bresp, .s_axil_bvalid, .s_axil_bready,
        .s_axil_araddr, .s_axil_arvalid, .s_axil_arready,
        .s_axil_rdata, .s_axil_rresp, .s_axil_rvalid, .s_axil_rready,
        .frame_done, .byte_pulse, .err_pulse, .frame_err,
        .busy(fe_busy | core_busy),
        .cfg_enable, .cfg_rec_en(), .cfg_dbk, .cfg_i4, .cfg_rc(), .cfg_pen(), .cfg_cab(), .cfg_cidc(), .cfg_slr(), .cfg_gop(), .cfg_rc_target(), .cfg_qp_min(), .cfg_qp_max(), .rc_qp(6'd0), .cfg_qp, .cfg_width, .cfg_height
    );
endmodule
