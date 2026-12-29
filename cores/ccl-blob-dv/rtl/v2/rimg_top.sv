// rimg_top: v2.0 LiDAR range-image blob analyzer (docs/spec_v2.md 1).
//   s_axis (24-bit range image, transposed: row = azimuth column) -> axis_skid -> rimg_fe -> axis_skid -> cca_link_core
//   -> axis_skid -> m_axis_obj (8-beat object records + 8-beat footer)
//                -> axis_skid -> m_axis_dbg (per-pixel {class, links, provisional label} + parent-table dump)
// One frame in flight: pixel (0,0) of the next frame is accepted only after the core has sent the footer
// (frame_done); the frame configuration is latched from the register bank in that accept cycle.
module rimg_top #(
    parameter int RINGS      = 32,
    parameter int COLS       = 1024,
    parameter int MAX_LABELS = 1024,
    parameter logic [15:0] A_LEFT_RST = 16'd3257,
    parameter logic [15:0] B_LEFT_RST = 16'd2889,
    parameter logic [15:0] A_UP_RST   = 16'd2989,
    parameter logic [15:0] B_UP_RST   = 16'd2889
) (
    input  logic        clk,
    input  logic        rst,
    input  logic [23:0] s_axis_tdata,
    input  logic        s_axis_tuser,
    input  logic        s_axis_tlast,
    input  logic        s_axis_tvalid,
    output logic        s_axis_tready,
    output logic [31:0] m_axis_obj_tdata,
    output logic        m_axis_obj_tlast,
    output logic        m_axis_obj_tuser,
    output logic        m_axis_obj_tvalid,
    input  logic        m_axis_obj_tready,
    output logic [31:0] m_axis_dbg_tdata,
    output logic        m_axis_dbg_tlast,
    output logic        m_axis_dbg_tvalid,
    input  logic        m_axis_dbg_tready,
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
    // ------------------------------------------------------------------ registers
    logic        reg_wrap_en, reg_dbg_en, reg_up_ring;
    logic [15:0] reg_h, reg_z_tol, reg_z_max, reg_al, reg_bl, reg_au, reg_bu;
    logic [11:0] reg_tan;
    logic [19:0] reg_n_min;
    logic [15:0] reg_kerb_h, reg_kerb_drho, reg_kerb_dmin;
    logic        frame_done, st_overflow, err_sof, err_eol;
    logic [15:0] st_n_obj, st_n_alloc;
    logic [31:0] st_stall;
    rimg_regs #(.A_LEFT_RST(A_LEFT_RST), .B_LEFT_RST(B_LEFT_RST), .A_UP_RST(A_UP_RST), .B_UP_RST(B_UP_RST)) u_regs (
        .clk, .rst, .s_axil_awaddr, .s_axil_awvalid, .s_axil_awready, .s_axil_wdata, .s_axil_wstrb, .s_axil_wvalid,
        .s_axil_wready, .s_axil_bresp, .s_axil_bvalid, .s_axil_bready, .s_axil_araddr, .s_axil_arvalid,
        .s_axil_arready, .s_axil_rdata, .s_axil_rresp, .s_axil_rvalid, .s_axil_rready,
        .reg_wrap_en, .reg_dbg_en, .reg_up_ring, .reg_h, .reg_z_tol, .reg_z_max, .reg_tan, .reg_al, .reg_bl, .reg_au, .reg_bu,
        .reg_n_min, .reg_kerb_h, .reg_kerb_drho, .reg_kerb_dmin, .frame_done, .st_n_obj, .st_n_alloc, .st_stall, .st_overflow, .err_sof, .err_eol);

    // ------------------------------------------------------------------ frame config latch, one frame in flight
    logic        busy, acc00;
    logic        fc_wrap_en, fc_dbg_en, fc_up_ring;
    logic [15:0] fc_h, fc_z_tol, fc_z_max, fc_al, fc_bl, fc_au, fc_bu;
    logic [11:0] fc_tan;
    logic [19:0] fc_n_min;
    logic [15:0] fc_kerb_h, fc_kerb_drho, fc_kerb_dmin;
    always_ff @(posedge clk) begin
        if (rst) begin
            busy <= 1'b0;
            fc_wrap_en <= 1'b1; fc_dbg_en <= 1'b0; fc_up_ring <= 1'b1; fc_h <= 16'd865; fc_z_tol <= 16'd150; fc_z_max <= 16'd600;
            fc_tan <= 12'd218; fc_al <= A_LEFT_RST; fc_bl <= B_LEFT_RST; fc_au <= A_UP_RST; fc_bu <= B_UP_RST;
            fc_n_min <= 20'd8;
            fc_kerb_h <= 16'd75; fc_kerb_drho <= 16'd400; fc_kerb_dmin <= 16'd75;
        end else begin
            if (acc00) begin
                busy <= 1'b1;
                fc_wrap_en <= reg_wrap_en; fc_dbg_en <= reg_dbg_en; fc_up_ring <= reg_up_ring; fc_h <= reg_h; fc_z_tol <= reg_z_tol;
                fc_z_max <= reg_z_max; fc_tan <= reg_tan; fc_al <= reg_al; fc_bl <= reg_bl; fc_au <= reg_au;
                fc_bu <= reg_bu; fc_n_min <= reg_n_min;
                fc_kerb_h <= reg_kerb_h; fc_kerb_drho <= reg_kerb_drho; fc_kerb_dmin <= reg_kerb_dmin;
            end else if (frame_done) busy <= 1'b0;
        end
    end

    // ------------------------------------------------------------------ input skid -> front end -> core
    logic        sk_valid, sk_ready, sk_sof, sk_eol;
    logic [23:0] sk_data;
    axis_skid #(.DW(26)) u_in (
        .clk, .rst, .s_valid(s_axis_tvalid), .s_ready(s_axis_tready),
        .s_data({s_axis_tuser, s_axis_tlast, s_axis_tdata}),
        .m_valid(sk_valid), .m_ready(sk_ready), .m_data({sk_sof, sk_eol, sk_data}));

    logic               fe_valid, fe_ready, fe_obst, fe_ll, fe_lu, fe_lw;
    logic [1:0]         fe_cls;
    logic signed [15:0] fe_px, fe_py, fe_pz;
    rimg_fe #(.RINGS(RINGS), .COLS(COLS)) u_fe (
        .clk, .rst, .s_valid(sk_valid), .s_ready(sk_ready), .s_data(sk_data), .s_sof(sk_sof), .s_eol(sk_eol),
        .hold00(busy), .acc00, .err_sof, .err_eol,
        .cfg_wrap_en(fc_wrap_en), .cfg_h(fc_h), .cfg_z_tol(fc_z_tol), .cfg_z_max(fc_z_max), .cfg_tan(fc_tan),
        .cfg_al(fc_al), .cfg_bl(fc_bl), .cfg_au(fc_au), .cfg_bu(fc_bu), .cfg_up_ring(fc_up_ring),
        .cfg_kerb_h(fc_kerb_h), .cfg_kerb_drho(fc_kerb_drho), .cfg_kerb_dmin(fc_kerb_dmin),
        .m_valid(fe_valid), .m_ready(fe_ready), .m_obst(fe_obst), .m_ll(fe_ll), .m_lu(fe_lu), .m_lw(fe_lw),
        .m_cls(fe_cls), .m_px(fe_px), .m_py(fe_py), .m_pz(fe_pz));

    // register slice between front end and core: the core's i_ready (find pending, debug back-pressure) no longer
    // reaches the front end's global clock enable combinationally (timing fix BUG-20)
    logic               cp_valid, cp_ready, cp_obst, cp_ll, cp_lu, cp_lw;
    logic [1:0]         cp_cls;
    logic signed [15:0] cp_px, cp_py, cp_pz;
    axis_skid #(.DW(54)) u_mid (
        .clk, .rst, .s_valid(fe_valid), .s_ready(fe_ready),
        .s_data({fe_obst, fe_ll, fe_lu, fe_lw, fe_cls, fe_px, fe_py, fe_pz}),
        .m_valid(cp_valid), .m_ready(cp_ready),
        .m_data({cp_obst, cp_ll, cp_lu, cp_lw, cp_cls, cp_px, cp_py, cp_pz}));

    logic        o_valid, o_ready, o_last, o_user, d_valid, d_ready, d_last;
    logic [31:0] o_data, d_data;
    cca_link_core #(.RINGS(RINGS), .COLS(COLS), .MAX_LABELS(MAX_LABELS)) u_core (
        .clk, .rst, .i_valid(cp_valid), .i_ready(cp_ready), .i_obst(cp_obst), .i_ll(cp_ll), .i_lu(cp_lu),
        .i_lw(cp_lw), .i_cls(cp_cls), .i_px(cp_px), .i_py(cp_py), .i_pz(cp_pz),
        .cfg_n_min(fc_n_min), .cfg_dbg_en(fc_dbg_en),
        .o_valid, .o_ready, .o_data, .o_last, .o_user, .d_valid, .d_ready, .d_data, .d_last,
        .frame_done, .st_n_obj, .st_n_alloc, .st_stall, .st_overflow);

    axis_skid #(.DW(34)) u_obj (
        .clk, .rst, .s_valid(o_valid), .s_ready(o_ready), .s_data({o_user, o_last, o_data}),
        .m_valid(m_axis_obj_tvalid), .m_ready(m_axis_obj_tready),
        .m_data({m_axis_obj_tuser, m_axis_obj_tlast, m_axis_obj_tdata}));
    axis_skid #(.DW(33)) u_dbg (
        .clk, .rst, .s_valid(d_valid), .s_ready(d_ready), .s_data({d_last, d_data}),
        .m_valid(m_axis_dbg_tvalid), .m_ready(m_axis_dbg_tready), .m_data({m_axis_dbg_tlast, m_axis_dbg_tdata}));
endmodule
