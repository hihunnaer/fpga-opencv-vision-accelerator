// Concurrent-SVA checkers of the 2 px/clk run-length blob analyzer (rtl/rle/, docs/spec_rle.md), bound with
// `bind` (Verilator 5.020 --assert). Same conventions as tb/sva/ccl_sva.sv: labelled assertions, liveness through
// auxiliary counters (no ## ranges in Verilator 5.020), covers counted with --coverage-user and required hit by
// scripts/rle_coverage.py. The eof_scanner checker is a copy of ccl_scan_sva (v1 file not compiled here).

// ---------------------------------------------------------------------------- cca_rle_core checker
module rle_core_sva #(
    parameter int MAX_W = 1024,
    parameter int MAX_LABELS = 4096,
    parameter int LW = $clog2(MAX_LABELS),
    parameter int XB = $clog2(MAX_W),
    parameter int RS = 2 * XB,
    parameter int PWI = 2 * XB + LW
) (
    input logic          clk,
    input logic          rst,
    input logic [4:0]    st,
    input logic          f_valid,
    input logic          e_abort, e_eof, e_eor, e_extra, e_rv,
    input logic [XB-1:0] e_s, e_e,
    input logic [RS-1:0] e_sx, e_sy,
    input logic [15:0]   cfg_w,
    input logic [XB-1:0] y, k, j, n_prev,
    input logic          mt_we,
    input logic [LW-1:0] mt_wa, mt_wd,
    input logic          ft_we,
    input logic [LW-1:0] ft_wa,
    input logic          pr_we,
    input logic [PWI-1:0] pr_wd,
    input logic [LW-1:0] L, h_root, u_lo, u_hi,
    input logic          h_v, h_rv, h_left, h_ovl, h_keep, lab_full,
    input logic [LW:0]   next_label,
    input logic [LW-1:0] f_cur, f_q,
    input logic [1:0]    f_dep,
    input logic          r_valid, r_ready, r_last,
    input logic [31:0]   r_data,
    // area fields of the ft_merge operands (S_UN4: u_loq / u_hiq; S_FL3: u_loq / run_feat)
    input logic [2*XB:0] mg_lo_area, mg_hi_area, mg_run_area
);
    localparam logic [4:0] S_IDLE = 5'd0, S_CMP = 5'd1, S_FCHK = 5'd6, S_UN1 = 5'd7, S_UN4 = 5'd10,
                           S_FIN = 5'd11, S_FL3 = 5'd13, S_EOR = 5'd14, S_SWAIT = 5'd16;
    wire scanning = (st == S_SWAIT);

    // shadow merger table
    logic [LW-1:0] smt [0:MAX_LABELS-1];
    always_ff @(posedge clk) if (mt_we) smt[mt_wa] <= mt_wd;
    function automatic logic is_root(input logic [LW-1:0] l);
        is_root = (l != '0) && ((mt_we && mt_wa == l) ? (mt_wd == l) : (smt[l] == l));
    endfunction

    // every ft_merge operand is a live feature word (area >= 1): the area == 0 branches of ft_merge (inherited from
    // cca_core) are unreachable in the run labeller; scripts/rle_coverage.py waives exactly those lines on this basis
    a_merge_nz_un: assert property (@(posedge clk) disable iff (rst)
        (st == S_UN4) |-> (mg_lo_area != '0) && (mg_hi_area != '0));
    a_merge_nz_fl: assert property (@(posedge clk) disable iff (rst)
        (st == S_FL3) |-> (mg_lo_area != '0) && (mg_run_area != '0));
    a_rec_stable: assert property (@(posedge clk) disable iff (rst)
        r_valid && !r_ready |=> r_valid && $stable(r_data) && $stable(r_last));
    // ---- union-find invariants
    a_mt_le: assert property (@(posedge clk) disable iff (rst)
        mt_we && !scanning |-> (mt_wd <= mt_wa) && (mt_wd != '0));
    a_ft_root: assert property (@(posedge clk) disable iff (rst) ft_we && !scanning |-> is_root(ft_wa));
    a_hroot: assert property (@(posedge clk) disable iff (rst) (st == S_CMP) && h_rv |-> is_root(h_root));
    a_L_root: assert property (@(posedge clk) disable iff (rst)
        ((st == S_CMP) || (st == S_FIN)) && (L != '0) |-> is_root(L) && ({1'b0, L} < next_label));
    a_union: assert property (@(posedge clk) disable iff (rst)
        (st == S_UN1) |-> (u_lo < u_hi) && (smt[u_hi] == u_hi) && (smt[u_lo] == u_lo));
    a_label_cap: assert property (@(posedge clk) disable iff (rst)
        next_label <= (LW+1)'(MAX_LABELS) && next_label != '0 && (lab_full == (next_label == (LW+1)'(MAX_LABELS))));
    // ---- run entries: well-formed, and the extractor's sums are exact (sx = sum of x, sy = y * area)
    wire [XB:0]  ea   = {1'b0, e_e} - {1'b0, e_s} + 1'b1;
    wire [31:0]  esx  = 32'(({1'b0, e_s} + {1'b0, e_e})) * 32'(ea) / 2;
    wire [31:0]  esy  = 32'(y) * 32'(ea);
    a_entry_kind: assert property (@(posedge clk) disable iff (rst)
        (st == S_IDLE) && f_valid && !e_abort |-> (e_rv || e_eor) && (!e_extra || (e_rv && e_eor)) && (!e_eof || e_eor));
    a_entry_run: assert property (@(posedge clk) disable iff (rst)
        (st == S_IDLE) && f_valid && !e_abort && e_rv |->
            (e_s <= e_e) && ({{(16-XB){1'b0}}, e_e} < cfg_w) && (32'(e_sx) == esx) && (32'(e_sy) == esy)
            && (!e_extra || ({{(16-XB){1'b0}}, e_e} + 16'd3 == cfg_w)));
    a_entry_abort: assert property (@(posedge clk) disable iff (rst)
        (st == S_IDLE) && f_valid && e_abort |-> !e_rv && !e_eor && !e_eof && !e_extra);
    // ---- run table: runs of a row are written left to right with >= 1 background pixel between them
    wire [XB-1:0] w_s = pr_wd[XB + LW +: XB];
    wire [XB-1:0] w_e = pr_wd[LW +: XB];
    wire [LW-1:0] w_l = pr_wd[0 +: LW];
    logic          row_any;
    logic [XB-1:0] row_last_e;
    always_ff @(posedge clk)
        if (rst || st == S_EOR || scanning) row_any <= 1'b0;   // row end, frame end or abort
        else if (pr_we) begin row_any <= 1'b1; row_last_e <= w_e; end
    a_pr_order: assert property (@(posedge clk) disable iff (rst)
        pr_we |-> (w_s <= w_e) && (!row_any || ({1'b0, row_last_e} + 2'd2 <= {1'b0, w_s})) && (w_l != '0)
                  && ({1'b0, w_l} < next_label + (LW+1)'(1)) && ({1'b0, k} < (XB+1)'(MAX_W / 2)));
    a_head_idx: assert property (@(posedge clk) disable iff (rst) (st == S_CMP) |-> (h_v == (j < n_prev)));
    // ---- liveness: one entry's work is bounded (every previous-row run is visited once per current run at
    // most twice, each visit <= advance 2 + compare 2 + find (depth <= MAX_LABELS-1) + union 4)
    logic [31:0] busy_run;
    always_ff @(posedge clk)
        if (rst || st == S_IDLE || scanning) busy_run <= '0; else busy_run <= busy_run + 1'b1;
    a_busy_bounded: assert property (@(posedge clk) disable iff (rst)
        busy_run < 32'(16 + 2 * MAX_W * (MAX_LABELS + 12)));
    logic [31:0] scan_wait;
    always_ff @(posedge clk)
        if (rst || !scanning) scan_wait <= '0; else if (r_ready || !r_valid) scan_wait <= scan_wait + 1'b1;
    a_scan_live: assert property (@(posedge clk) disable iff (rst) scan_wait < 32'(8 * MAX_LABELS + 16));

    // ---- covers
    c_pop_run:     cover property (@(posedge clk) disable iff (rst) (st == S_IDLE) && f_valid && !e_abort && e_rv && !e_eor);
    c_pop_eor:     cover property (@(posedge clk) disable iff (rst) (st == S_IDLE) && f_valid && !e_abort && !e_rv);
    c_pop_run_eor: cover property (@(posedge clk) disable iff (rst) (st == S_IDLE) && f_valid && !e_abort && e_rv && e_eor && !e_extra);
    c_pop_extra:   cover property (@(posedge clk) disable iff (rst) (st == S_IDLE) && f_valid && !e_abort && e_extra);
    c_pop_abort:   cover property (@(posedge clk) disable iff (rst) (st == S_IDLE) && f_valid && e_abort);
    c_left:        cover property (@(posedge clk) disable iff (rst) (st == S_CMP) && h_left);
    c_ovl_keep:    cover property (@(posedge clk) disable iff (rst) (st == S_CMP) && h_ovl && h_rv && h_keep);
    c_ovl_adv:     cover property (@(posedge clk) disable iff (rst) (st == S_CMP) && h_ovl && h_rv && !h_keep);
    c_union:       cover property (@(posedge clk) disable iff (rst) st == S_UN1);
    c_find_hop:    cover property (@(posedge clk) disable iff (rst) (st == S_FCHK) && (f_q != f_cur));
    c_find_comp:   cover property (@(posedge clk) disable iff (rst) (st == S_FCHK) && (f_q == f_cur) && f_dep[1]);
    c_alloc:       cover property (@(posedge clk) disable iff (rst) (st == S_FIN) && (L == '0) && !lab_full);
    c_overflow:    cover property (@(posedge clk) disable iff (rst) (st == S_FIN) && (L == '0) && lab_full);
    c_flush:       cover property (@(posedge clk) disable iff (rst) (st == S_FIN) && (L != '0));
    c_rec_bp:      cover property (@(posedge clk) disable iff (rst) r_valid && !r_ready);
endmodule

// ---------------------------------------------------------------------------- eof_scanner checker (copy of ccl_scan_sva)
module rle_scan_sva #(
    parameter int LW = 12
) (
    input logic          clk,
    input logic          rst,
    input logic [2:0]    st,
    input logic          start,
    input logic          emit,
    input logic [LW-1:0] l,
    input logic [LW-1:0] n,
    input logic          disc,
    input logic          r_valid,
    input logic          r_ready,
    input logic          r_last,
    input logic [15:0]   blob_count
);
    localparam logic [2:0] SC_IDLE = 3'd0, SC_DEC = 3'd5;
    logic [LW-1:0] last_l;
    logic          any;
    logic [15:0]   nrec;
    always_ff @(posedge clk) begin
        if (rst || (st == SC_IDLE && start)) begin
            any <= 1'b0; last_l <= '0; nrec <= '0;
        end else begin
            if (st == SC_DEC && emit) begin any <= 1'b1; last_l <= l; end
            if (r_valid && r_ready && !r_last) nrec <= nrec + 1'b1;
        end
    end
    a_emit_once: assert property (@(posedge clk) disable iff (rst) (st == SC_DEC) && emit |-> !any || (l > last_l));
    a_emit_range: assert property (@(posedge clk) disable iff (rst) (st == SC_DEC) |-> (l >= 1) && (l <= n));
    a_discard_silent: assert property (@(posedge clk) disable iff (rst) (st == SC_DEC) && disc |-> !emit);
    a_marker_count: assert property (@(posedge clk) disable iff (rst)
        r_valid && r_ready && r_last |-> (nrec == 16'(5 * blob_count + 1)));
    a_start_idle: assert property (@(posedge clk) disable iff (rst) start |-> (st == SC_IDLE));
    c_emit:    cover property (@(posedge clk) disable iff (rst) (st == SC_DEC) && emit);
    c_noemit:  cover property (@(posedge clk) disable iff (rst) (st == SC_DEC) && !emit && !disc);
    c_discard: cover property (@(posedge clk) disable iff (rst) (st == SC_DEC) && disc);
    c_zero:    cover property (@(posedge clk) disable iff (rst) start && (n == '0));
endmodule

// ---------------------------------------------------------------------------- rle_top checker
module rle_top_sva (
    input logic        clk,
    input logic        rst,
    input logic [15:0] s_axis_tdata,
    input logic        s_axis_tuser,
    input logic        s_axis_tlast,
    input logic        s_axis_tvalid,
    input logic        s_axis_tready,
    input logic [31:0] m_axis_tdata,
    input logic        m_axis_tlast,
    input logic        m_axis_tvalid,
    input logic        m_axis_tready,
    input logic        frame_start,
    input logic        frame_done,
    input logic        framing_err_pulse,
    input logic        g_valid, g_ready, g_b1, g_eol, g_odd,
    input logic        q_valid, q_ready,
    input logic        h_valid, h_ready
);
    a_s_stable: assert property (@(posedge clk) disable iff (rst)
        s_axis_tvalid && !s_axis_tready |=> s_axis_tvalid && $stable(s_axis_tdata) &&
                                            $stable(s_axis_tuser) && $stable(s_axis_tlast));
    a_m_stable: assert property (@(posedge clk) disable iff (rst)
        m_axis_tvalid && !m_axis_tready |=> m_axis_tvalid && $stable(m_axis_tdata) && $stable(m_axis_tlast));
    logic [31:0] n_start, n_mark, n_done;
    always_ff @(posedge clk)
        if (rst) begin n_start <= '0; n_mark <= '0; n_done <= '0; end
        else begin
            if (frame_start) n_start <= n_start + 1'b1;
            if (m_axis_tvalid && m_axis_tready && m_axis_tlast) n_mark <= n_mark + 1'b1;
            if (frame_done) n_done <= n_done + 1'b1;
        end
    a_marker_le_start: assert property (@(posedge clk) disable iff (rst) n_mark <= n_start && n_done <= n_start);
    a_one_in_flight:   assert property (@(posedge clk) disable iff (rst) n_start <= n_done + 32'd1);
    a_done_open:       assert property (@(posedge clk) disable iff (rst) frame_done |-> (n_start != 32'd0));
    logic [31:0] prev_beat;
    always_ff @(posedge clk) if (!rst && m_axis_tvalid && m_axis_tready) prev_beat <= m_axis_tdata;
    a_m0_tag: assert property (@(posedge clk) disable iff (rst)
        m_axis_tvalid && m_axis_tready && m_axis_tlast |-> (prev_beat[31:24] == 8'hEF));
    // odd width: the padding pixel never reaches the extractor
    a_odd_pad: assert property (@(posedge clk) disable iff (rst) g_valid && g_eol && g_odd |-> !g_b1);
    logic [31:0] in_wait;
    always_ff @(posedge clk)
        if (rst || !s_axis_tvalid || s_axis_tready) in_wait <= '0;
        else if (m_axis_tready) in_wait <= in_wait + 1'b1;
    a_in_live: assert property (@(posedge clk) disable iff (rst) in_wait < 32'd2000000);
    c_framing:   cover property (@(posedge clk) disable iff (rst) framing_err_pulse);
    c_in_bp:     cover property (@(posedge clk) disable iff (rst) s_axis_tvalid && !s_axis_tready && n_start != n_done);
    c_out_bp:    cover property (@(posedge clk) disable iff (rst) m_axis_tvalid && !m_axis_tready);
    c_fifo_full: cover property (@(posedge clk) disable iff (rst) q_valid && !q_ready);
    c_skid_full: cover property (@(posedge clk) disable iff (rst) g_valid && !g_ready);
    c_odd_eol:   cover property (@(posedge clk) disable iff (rst) g_valid && g_ready && g_eol && g_odd);
    c_two_px:    cover property (@(posedge clk) disable iff (rst) h_valid && h_ready && !g_odd);
endmodule

bind cca_rle_core rle_core_sva #(.MAX_W(MAX_W), .MAX_LABELS(MAX_LABELS)) u_core_sva (
    .clk(clk), .rst(rst), .st(st), .f_valid(f_valid),
    .e_abort(e_abort), .e_eof(e_eof), .e_eor(e_eor), .e_extra(e_extra), .e_rv(e_rv), .e_s(e_s), .e_e(e_e),
    .e_sx(e_sx), .e_sy(e_sy), .cfg_w(cfg_w), .y(y), .k(k), .j(j), .n_prev(n_prev),
    .mt_we(mt_we), .mt_wa(mt_wa), .mt_wd(mt_wd), .ft_we(ft_we), .ft_wa(ft_wa), .pr_we(pr_we), .pr_wd(pr_wd),
    .L(L), .h_root(h_root), .u_lo(u_lo), .u_hi(u_hi), .h_v(h_v), .h_rv(h_rv), .h_left(h_left), .h_ovl(h_ovl),
    .h_keep(h_keep), .lab_full(lab_full), .next_label(next_label), .f_cur(f_cur), .f_q(f_q), .f_dep(f_dep),
    .r_valid(r_valid), .r_ready(r_ready), .r_last(r_last), .r_data(r_data),
    .mg_lo_area(u_loq[O_AREA +: AB]), .mg_hi_area(u_hiq[O_AREA +: AB]), .mg_run_area(run_feat[O_AREA +: AB]));

bind eof_scanner rle_scan_sva #(.LW(LW)) u_scan_sva (
    .clk(clk), .rst(rst), .st(st), .start(start), .emit(emit), .l(l), .n(n), .disc(disc),
    .r_valid(r_valid), .r_ready(r_ready), .r_last(r_last), .blob_count(blob_count));

bind rle_top rle_top_sva u_top_sva (
    .clk(clk), .rst(rst), .s_axis_tdata(s_axis_tdata), .s_axis_tuser(s_axis_tuser),
    .s_axis_tlast(s_axis_tlast), .s_axis_tvalid(s_axis_tvalid), .s_axis_tready(s_axis_tready),
    .m_axis_tdata(m_axis_tdata), .m_axis_tlast(m_axis_tlast), .m_axis_tvalid(m_axis_tvalid),
    .m_axis_tready(m_axis_tready), .frame_start(u_guard.start), .frame_done(frame_done),
    .framing_err_pulse(framing_err_pulse), .g_valid(g_valid), .g_ready(g_ready), .g_b1(g_b1), .g_eol(g_eol),
    .g_odd(u_guard.lat_odd), .q_valid(q_valid), .q_ready(q_ready), .h_valid(h_valid), .h_ready(h_ready));
