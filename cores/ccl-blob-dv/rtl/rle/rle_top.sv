// rle_top: 2 pixels / clock run-length blob analyzer (docs/spec_rle.md).
//   s_axis (16b = two 8-bit pixels, TUSER=SOF, TLAST=EOL) -> rle_guard (+binarize) -> skid -> rle_runs
//   -> run FIFO (fwft_fifo, 2^RUN_AW entries) -> cca_rle_core (+ v1 eof_scanner) -> record FIFO -> m_axis_blob
// Output records, EOF marker and register map are those of the v1 ccl_top (docs/spec.md 1.1, 1.2) with the
// differences listed in docs/spec_rle.md 1: VERSION reads 0x524C4532 ("RLE2"), MORPH_EN reads 0 and has no
// effect, LABELS_USED counts run labels, STALL_CYCLES counts labeller work cycles. The v1 modules sdp_ram,
// axis_skid, record_fifo, fwft_fifo, eof_scanner and axil_regs are instantiated unchanged.
module rle_top #(
    parameter int MAX_W      = 1024,
    parameter int MAX_LABELS = 4096,
    parameter int FIFO_DEPTH = 32,
    parameter int RUN_AW     = 9
) (
    input  logic        clk,
    input  logic        rst,
    input  logic [15:0] s_axis_tdata,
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
    localparam int XB = $clog2(MAX_W);
    localparam int EW = 5 + 6 * XB;
    localparam logic [31:0] RLE_VERSION = 32'h524C4532;

    logic [7:0]  reg_thresh;
    logic        reg_polarity, reg_mask_mode, reg_morph_en;
    logic [20:0] reg_min_area;
    logic [15:0] reg_width, reg_height;
    logic [15:0] cfg_w;
    logic [20:0] cfg_min_area;
    logic        frame_done, framing_err_pulse;
    logic [15:0] st_blob_count, st_labels_used;
    logic [31:0] st_stall_cycles;
    logic        st_overflow, st_abort;
    logic [31:0] regs_rdata;

    axil_regs u_regs (
        .clk(clk), .rst(rst),
        .s_axil_awaddr(s_axil_awaddr), .s_axil_awvalid(s_axil_awvalid), .s_axil_awready(s_axil_awready),
        .s_axil_wdata(s_axil_wdata), .s_axil_wstrb(s_axil_wstrb), .s_axil_wvalid(s_axil_wvalid),
        .s_axil_wready(s_axil_wready), .s_axil_bresp(s_axil_bresp), .s_axil_bvalid(s_axil_bvalid),
        .s_axil_bready(s_axil_bready), .s_axil_araddr(s_axil_araddr), .s_axil_arvalid(s_axil_arvalid),
        .s_axil_arready(s_axil_arready), .s_axil_rdata(regs_rdata), .s_axil_rresp(s_axil_rresp),
        .s_axil_rvalid(s_axil_rvalid), .s_axil_rready(s_axil_rready),
        .reg_thresh(reg_thresh), .reg_polarity(reg_polarity), .reg_mask_mode(reg_mask_mode),
        .reg_morph_en(reg_morph_en), .reg_min_area(reg_min_area), .reg_width(reg_width),
        .reg_height(reg_height),
        .frame_done(frame_done), .st_blob_count(st_blob_count), .st_labels_used(st_labels_used),
        .st_stall_cycles(st_stall_cycles), .st_overflow(st_overflow),
        .framing_err_pulse(framing_err_pulse));

    // read-data overrides of the reused v1 register bank: VERSION and MORPH_EN (captured at the AR handshake,
    // the same cycle in which axil_regs registers its read data)
    logic rd_ver, rd_morph;
    always_ff @(posedge clk) begin
        if (rst) begin
            rd_ver <= 1'b0; rd_morph <= 1'b0;
        end else if (s_axil_arvalid && s_axil_arready) begin
            rd_ver   <= (s_axil_araddr[7:2] == 6'h0C);
            rd_morph <= (s_axil_araddr[7:2] == 6'h03);
        end
    end
    assign s_axil_rdata = rd_ver ? RLE_VERSION : rd_morph ? 32'd0 : regs_rdata;

    // guard -> skid -> run extractor
    logic g_valid, g_ready, g_b0, g_b1, g_eol, g_eof, g_abort;
    logic h_valid, h_ready, h_b0, h_b1, h_eol, h_eof, h_abort;
    rle_guard #(.MAX_W(MAX_W)) u_guard (
        .clk(clk), .rst(rst),
        .s_axis_tdata(s_axis_tdata), .s_axis_tuser(s_axis_tuser), .s_axis_tlast(s_axis_tlast),
        .s_axis_tvalid(s_axis_tvalid), .s_axis_tready(s_axis_tready),
        .reg_thresh(reg_thresh), .reg_polarity(reg_polarity), .reg_mask_mode(reg_mask_mode),
        .reg_min_area(reg_min_area), .reg_width(reg_width), .reg_height(reg_height),
        .cfg_w(cfg_w), .cfg_min_area(cfg_min_area), .frame_done(frame_done),
        .o_valid(g_valid), .o_ready(g_ready), .o_b0(g_b0), .o_b1(g_b1), .o_eol(g_eol), .o_eof(g_eof),
        .o_abort(g_abort), .framing_err_pulse(framing_err_pulse));
    axis_skid #(.DW(5)) u_skid (
        .clk(clk), .rst(rst), .s_valid(g_valid), .s_ready(g_ready), .s_data({g_b0, g_b1, g_eol, g_eof, g_abort}),
        .m_valid(h_valid), .m_ready(h_ready), .m_data({h_b0, h_b1, h_eol, h_eof, h_abort}));

    logic          q_valid, q_ready, f_valid, f_ready;
    logic [EW-1:0] q_data, f_data;
    logic [RUN_AW:0] f_level;
    rle_runs #(.MAX_W(MAX_W)) u_runs (
        .clk(clk), .rst(rst),
        .i_valid(h_valid), .i_ready(h_ready), .i_b0(h_b0), .i_b1(h_b1), .i_eol(h_eol), .i_eof(h_eof),
        .i_abort(h_abort), .o_valid(q_valid), .o_ready(q_ready), .o_data(q_data));
    fwft_fifo #(.DW(EW), .AW(RUN_AW)) u_rfifo (
        .clk(clk), .rst(rst), .s_valid(q_valid), .s_ready(q_ready), .s_data(q_data),
        .m_valid(f_valid), .m_ready(f_ready), .m_data(f_data), .level(f_level));

    logic        r_valid, r_ready, r_last;
    logic [31:0] r_data;
    cca_rle_core #(.MAX_W(MAX_W), .MAX_LABELS(MAX_LABELS)) u_core (
        .clk(clk), .rst(rst),
        .f_valid(f_valid), .f_ready(f_ready), .f_data(f_data),
        .cfg_w(cfg_w), .cfg_min_area(cfg_min_area),
        .r_valid(r_valid), .r_data(r_data), .r_last(r_last), .r_ready(r_ready),
        .frame_done(frame_done), .st_blob_count(st_blob_count), .st_labels_used(st_labels_used),
        .st_stall_cycles(st_stall_cycles), .st_overflow(st_overflow), .st_abort(st_abort));

    logic [32:0] f_out;
    record_fifo #(.DW(33), .DEPTH(FIFO_DEPTH)) u_fifo (
        .clk(clk), .rst(rst),
        .s_valid(r_valid), .s_ready(r_ready), .s_data({r_last, r_data}),
        .m_valid(m_axis_tvalid), .m_ready(m_axis_tready), .m_data(f_out));
    assign m_axis_tdata = f_out[31:0];
    assign m_axis_tlast = f_out[32];

    wire unused_ok = &{1'b0, reg_morph_en, st_abort, f_level};
endmodule
