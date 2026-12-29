// Concurrent-SVA checkers for rimg_fe and rimg_top (v2.0); the cca_link_core checker is tb/sva/rimg_core_sva.sv.
// Header of the checker list: see tb/sva/rimg_core_sva.sv.

// ---------------------------------------------------------------------------- rimg_fe checker
module rimg_fe_sva #(parameter int RINGS = 32, parameter int COLS = 1024, parameter int YB = $clog2(COLS)) (
    input logic               clk,
    input logic               rst,
    input logic               m_valid, m_ready, m_obst, m_ll, m_lu, m_lw,
    input logic [1:0]         m_cls,
    input logic signed [15:0] m_px, m_py, m_pz,
    input logic               s_valid, s_ready, hold00, acc00, err_sof, err_eol,
    input logic               gnd5, seeded4, v4, ce
);
    // stream position of the output beat (the core counts the same way)
    logic [31:0] ox, oy;
    always_ff @(posedge clk)
        if (rst) begin ox <= '0; oy <= '0; end
        else if (m_valid && m_ready) begin
            if (ox == 32'(RINGS - 1)) begin ox <= '0; oy <= (oy == 32'(COLS - 1)) ? '0 : oy + 1'b1; end
            else ox <= ox + 1'b1;
        end
    a_fe_stable: assert property (@(posedge clk) disable iff (rst)
        m_valid && !m_ready |=> m_valid && $stable({m_obst, m_ll, m_lu, m_lw, m_cls, m_px, m_py, m_pz}));
    a_fe_cls: assert property (@(posedge clk) disable iff (rst) m_valid |-> (m_cls != 2'd3) && (m_obst == (m_cls == 2'd2)));
    a_fe_links_obst: assert property (@(posedge clk) disable iff (rst) m_valid && (m_ll || m_lu || m_lw) |-> m_obst);
    a_fe_ll_edge: assert property (@(posedge clk) disable iff (rst) m_valid && (ox == 0) |-> !m_ll);
    a_fe_lu_edge: assert property (@(posedge clk) disable iff (rst) m_valid && (oy == 0) |-> !m_lu);
    a_fe_lw_last: assert property (@(posedge clk) disable iff (rst) m_valid && m_lw |-> (oy == 32'(COLS - 1)));
    a_fe_hold: assert property (@(posedge clk) disable iff (rst) acc00 |-> !hold00);
    c_fe_hold:    cover property (@(posedge clk) disable iff (rst) s_valid && hold00 && !s_ready);
    c_fe_err_sof: cover property (@(posedge clk) disable iff (rst) err_sof);
    c_fe_err_eol: cover property (@(posedge clk) disable iff (rst) err_eol);
    c_fe_seed:    cover property (@(posedge clk) disable iff (rst) ce && v4 && gnd5 && !seeded4);
    c_fe_chain:   cover property (@(posedge clk) disable iff (rst) ce && v4 && gnd5 && seeded4);
    c_fe_break:   cover property (@(posedge clk) disable iff (rst) ce && v4 && !gnd5 && seeded4);
    c_fe_ll:      cover property (@(posedge clk) disable iff (rst) m_valid && m_ready && m_ll);
    c_fe_lu:      cover property (@(posedge clk) disable iff (rst) m_valid && m_ready && m_lu);
    c_fe_lw:      cover property (@(posedge clk) disable iff (rst) m_valid && m_ready && m_lw);
    c_fe_bp:      cover property (@(posedge clk) disable iff (rst) m_valid && !m_ready);
endmodule

// ---------------------------------------------------------------------------- rimg_top checker
module rimg_top_sva (
    input logic        clk,
    input logic        rst,
    input logic        s_axis_tvalid, s_axis_tready,
    input logic [31:0] m_axis_obj_tdata,
    input logic        m_axis_obj_tlast, m_axis_obj_tuser, m_axis_obj_tvalid, m_axis_obj_tready,
    input logic [31:0] m_axis_dbg_tdata,
    input logic        m_axis_dbg_tlast, m_axis_dbg_tvalid, m_axis_dbg_tready,
    input logic        busy, acc00, frame_done
);
    logic [2:0] pk;
    logic       pk_user;
    always_ff @(posedge clk)
        if (rst) begin pk <= '0; pk_user <= 1'b0; end
        else if (m_axis_obj_tvalid && m_axis_obj_tready) begin
            pk <= pk + 1'b1;
            if (pk == 3'd0) pk_user <= m_axis_obj_tuser;
        end
    a_top_obj_stable: assert property (@(posedge clk) disable iff (rst)
        m_axis_obj_tvalid && !m_axis_obj_tready |=> m_axis_obj_tvalid && $stable({m_axis_obj_tdata, m_axis_obj_tlast, m_axis_obj_tuser}));
    a_top_dbg_stable: assert property (@(posedge clk) disable iff (rst)
        m_axis_dbg_tvalid && !m_axis_dbg_tready |=> m_axis_dbg_tvalid && $stable({m_axis_dbg_tdata, m_axis_dbg_tlast}));
    a_top_pkt8: assert property (@(posedge clk) disable iff (rst)
        m_axis_obj_tvalid && m_axis_obj_tready |-> (m_axis_obj_tlast == (pk == 3'd7)));
    a_top_user: assert property (@(posedge clk) disable iff (rst)
        m_axis_obj_tvalid && m_axis_obj_tready && (pk != 3'd0) |-> (m_axis_obj_tuser == pk_user));
    a_top_footer_tag: assert property (@(posedge clk) disable iff (rst)
        m_axis_obj_tvalid && m_axis_obj_tready && m_axis_obj_tuser && (pk == 3'd0) |-> (m_axis_obj_tdata[31:24] == 8'hEF));
    a_top_one_frame: assert property (@(posedge clk) disable iff (rst) acc00 |-> !busy);
    logic [31:0] in_wait;
    always_ff @(posedge clk)
        if (rst || !s_axis_tvalid || s_axis_tready || !m_axis_obj_tready || !m_axis_dbg_tready) in_wait <= '0;
        else in_wait <= in_wait + 1'b1;
    a_top_in_live: assert property (@(posedge clk) disable iff (rst) in_wait < 32'd400000);
    c_top_frame_done: cover property (@(posedge clk) disable iff (rst) frame_done);
    c_top_in_bp:      cover property (@(posedge clk) disable iff (rst) s_axis_tvalid && !s_axis_tready);
    c_top_overlap:    cover property (@(posedge clk) disable iff (rst) busy && s_axis_tvalid && !s_axis_tready);
endmodule

bind rimg_fe rimg_fe_sva #(.RINGS(RINGS), .COLS(COLS)) u_fe_sva (
    .clk(clk), .rst(rst), .m_valid(m_valid), .m_ready(m_ready), .m_obst(m_obst), .m_ll(m_ll), .m_lu(m_lu),
    .m_lw(m_lw), .m_cls(m_cls), .m_px(m_px), .m_py(m_py), .m_pz(m_pz), .s_valid(s_valid), .s_ready(s_ready),
    .hold00(hold00), .acc00(acc00), .err_sof(err_sof), .err_eol(err_eol), .gnd5(gnd5), .seeded4(seededq),
    .v4(vq), .ce(ce));

bind rimg_top rimg_top_sva u_top_sva (
    .clk(clk), .rst(rst), .s_axis_tvalid(s_axis_tvalid), .s_axis_tready(s_axis_tready),
    .m_axis_obj_tdata(m_axis_obj_tdata), .m_axis_obj_tlast(m_axis_obj_tlast), .m_axis_obj_tuser(m_axis_obj_tuser),
    .m_axis_obj_tvalid(m_axis_obj_tvalid), .m_axis_obj_tready(m_axis_obj_tready),
    .m_axis_dbg_tdata(m_axis_dbg_tdata), .m_axis_dbg_tlast(m_axis_dbg_tlast), .m_axis_dbg_tvalid(m_axis_dbg_tvalid),
    .m_axis_dbg_tready(m_axis_dbg_tready), .busy(busy), .acc00(acc00), .frame_done(frame_done));
