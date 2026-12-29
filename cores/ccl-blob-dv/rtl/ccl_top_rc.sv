// ccl_top_rc: streaming blob analyzer with label recycling (docs/spec_rc.md).
//   s_axis (8b gray, TUSER=SOF, TLAST=EOL) -> frame_guard(+binarize) -> morph_open3 -> cca_core_rc
//   -> record FIFO -> m_axis_blob (32b records in completion order + EOF marker), AXI4-Lite register bank.
// Same ports, front end and record format as ccl_top (v1); differences are listed in docs/spec_rc.md.
// MAX_LABELS default 1024 >= floor((3*MAX_W+1)/4)+1: label allocation can never fail for MAX_W <= 1024.
module ccl_top_rc #(
    parameter int MAX_W      = 1024,
    parameter int MAX_LABELS = 1024,
    parameter int LABEL_CAP  = MAX_LABELS - 1,
    parameter int FIFO_DEPTH = 32
) (
    input  logic        clk,
    input  logic        rst,
    input  logic [7:0]  s_axis_tdata,
    input  logic        s_axis_tuser,
    input  logic        s_axis_tlast,
    input  logic        s_axis_tvalid,
    output logic        s_axis_tready,
    output logic [31:0] m_axis_tdata,
    output logic        m_axis_tlast,
    output logic        m_axis_tvalid,
    input  logic        m_axis_tready,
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
    input  logic        s_axil_rready
);
    logic [7:0]  reg_thresh;
    logic        reg_polarity, reg_mask_mode, reg_morph_en;
    logic [20:0] reg_min_area;
    logic [15:0] reg_width, reg_height;
    logic [15:0] cfg_w, cfg_h;
    logic        cfg_morph;
    logic [20:0] cfg_min_area;
    logic        frame_done, framing_err_pulse, frame_start_pulse;
    logic [31:0] st_blob_count, st_allocs;
    logic [15:0] st_peak_live;
    logic [31:0] st_stall_cycles;
    logic        st_overflow, st_abort;

    // guard -> morph
    logic g_valid, g_ready, g_bit, g_eol, g_eof, g_abort;
    // guard -> skid -> morph
    logic h_valid, h_ready, h_bit, h_eol, h_eof, h_abort;
    // morph -> skid -> core
    logic n_valid, n_ready, n_bit, n_eol, n_eof, n_abort;
    logic c_valid, c_ready, c_bit, c_eol, c_eof, c_abort;
    // core -> fifo
    logic        r_valid, r_ready, r_last;
    logic [31:0] r_data;

    axil_regs_rc u_regs (
        .clk(clk), .rst(rst),
        .s_axil_awaddr(s_axil_awaddr), .s_axil_awvalid(s_axil_awvalid), .s_axil_awready(s_axil_awready),
        .s_axil_wdata(s_axil_wdata), .s_axil_wstrb(s_axil_wstrb), .s_axil_wvalid(s_axil_wvalid),
        .s_axil_wready(s_axil_wready), .s_axil_bresp(s_axil_bresp), .s_axil_bvalid(s_axil_bvalid),
        .s_axil_bready(s_axil_bready), .s_axil_araddr(s_axil_araddr), .s_axil_arvalid(s_axil_arvalid),
        .s_axil_arready(s_axil_arready), .s_axil_rdata(s_axil_rdata), .s_axil_rresp(s_axil_rresp),
        .s_axil_rvalid(s_axil_rvalid), .s_axil_rready(s_axil_rready),
        .reg_thresh(reg_thresh), .reg_polarity(reg_polarity), .reg_mask_mode(reg_mask_mode),
        .reg_morph_en(reg_morph_en), .reg_min_area(reg_min_area), .reg_width(reg_width),
        .reg_height(reg_height),
        .frame_done(frame_done), .st_blob_count(st_blob_count), .st_peak_live(st_peak_live),
        .st_allocs(st_allocs), .st_stall_cycles(st_stall_cycles), .st_overflow(st_overflow),
        .framing_err_pulse(framing_err_pulse));

    frame_guard #(.MAX_W(MAX_W)) u_guard (
        .clk(clk), .rst(rst),
        .s_axis_tdata(s_axis_tdata), .s_axis_tuser(s_axis_tuser), .s_axis_tlast(s_axis_tlast),
        .s_axis_tvalid(s_axis_tvalid), .s_axis_tready(s_axis_tready),
        .reg_thresh(reg_thresh), .reg_polarity(reg_polarity), .reg_mask_mode(reg_mask_mode),
        .reg_morph_en(reg_morph_en), .reg_min_area(reg_min_area), .reg_width(reg_width),
        .reg_height(reg_height),
        .cfg_w(cfg_w), .cfg_h(cfg_h), .cfg_morph(cfg_morph), .cfg_min_area(cfg_min_area),
        .frame_done(frame_done),
        .o_valid(g_valid), .o_ready(g_ready), .o_bit(g_bit), .o_eol(g_eol), .o_eof(g_eof),
        .o_abort(g_abort),
        .framing_err_pulse(framing_err_pulse), .frame_start_pulse(frame_start_pulse));

    morph_open3 #(.MAX_W(MAX_W)) u_morph (
        .clk(clk), .rst(rst),
        .cfg_w(cfg_w), .cfg_h(cfg_h), .cfg_en(cfg_morph),
        .i_valid(h_valid), .i_ready(h_ready), .i_bit(h_bit), .i_eol(h_eol), .i_eof(h_eof),
        .i_abort(h_abort),
        .o_valid(n_valid), .o_ready(n_ready), .o_bit(n_bit), .o_eol(n_eol), .o_eof(n_eof),
        .o_abort(n_abort));

    // register slices: keep guard / morph / core handshakes and decode logic in separate timing paths
    axis_skid #(.DW(4)) u_skid0 (
        .clk(clk), .rst(rst), .s_valid(g_valid), .s_ready(g_ready), .s_data({g_bit, g_eol, g_eof, g_abort}),
        .m_valid(h_valid), .m_ready(h_ready), .m_data({h_bit, h_eol, h_eof, h_abort}));
    axis_skid #(.DW(4)) u_skid1 (
        .clk(clk), .rst(rst), .s_valid(n_valid), .s_ready(n_ready), .s_data({n_bit, n_eol, n_eof, n_abort}),
        .m_valid(c_valid), .m_ready(c_ready), .m_data({c_bit, c_eol, c_eof, c_abort}));

    cca_core_rc #(.MAX_W(MAX_W), .MAX_LABELS(MAX_LABELS), .LABEL_CAP(LABEL_CAP)) u_core (
        .clk(clk), .rst(rst),
        .i_valid(c_valid), .i_ready(c_ready), .i_bit(c_bit), .i_eol(c_eol), .i_eof(c_eof),
        .i_abort(c_abort),
        .cfg_w(cfg_w), .cfg_min_area(cfg_min_area),
        .r_valid(r_valid), .r_data(r_data), .r_last(r_last), .r_ready(r_ready),
        .frame_done(frame_done), .st_blob_count(st_blob_count), .st_peak_live(st_peak_live),
        .st_allocs(st_allocs), .st_stall_cycles(st_stall_cycles), .st_overflow(st_overflow), .st_abort(st_abort));

    logic [32:0] f_out;
    record_fifo #(.DW(33), .DEPTH(FIFO_DEPTH)) u_fifo (
        .clk(clk), .rst(rst),
        .s_valid(r_valid), .s_ready(r_ready), .s_data({r_last, r_data}),
        .m_valid(m_axis_tvalid), .m_ready(m_axis_tready), .m_data(f_out));
    assign m_axis_tdata = f_out[31:0];
    assign m_axis_tlast = f_out[32];

    wire unused_ok = &{1'b0, frame_start_pulse, st_abort};
endmodule
