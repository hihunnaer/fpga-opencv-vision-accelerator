// Concurrent-SVA checkers for ccl-blob-dv, attached with `bind` (Verilator 5.020 --assert only).
// Note: Verilator 5.020 has no ## delays / ranges, so liveness uses auxiliary wait counters.
// The same properties are mirrored as clocked immediate assertions for SymbiYosys in formal/.
// Each assertion has a label. Cover properties are counted in builds with --coverage-user
// (scripts/code_coverage_run.sh) and scripts/code_coverage.py fails the closure if any cover is unhit.

// ---------------------------------------------------------------------------- cca_core checker
module ccl_core_sva #(
    parameter int MAX_W = 1024,
    parameter int MAX_LABELS = 4096,
    parameter int LW = $clog2(MAX_LABELS)
) (
    input logic          clk,
    input logic          rst,
    input logic [4:0]    st,
    input logic          i_valid,
    input logic          i_ready,
    input logic          i_eof,
    input logic          i_eol,
    input logic          i_abort,
    input logic          r_valid,
    input logic          r_ready,
    input logic [31:0]   r_data,
    input logic          r_last,
    input logic          mt_we,
    input logic [LW-1:0] mt_wa,
    input logic [LW-1:0] mt_wd,
    input logic          ft_we,
    input logic [LW-1:0] ft_wa,
    input logic [LW-1:0] A, B, C, D,
    input logic [LW:0]   next_label,
    input logic          ovf_now,
    input logic          do_union,
    input logic [1:0]    f_dep,
    input logic [LW-1:0] mt_q,
    input logic [LW-1:0] f_cur,
    input logic [LW-1:0] f_q,
    input logic          started,
    input logic          pixdone,
    input logic          frame_done
);
    localparam logic [4:0] S_PIX = 5'd0, S_UN1 = 5'd1, S_SCAN = 5'd11, S_SWAIT = 5'd12, S_FCHK = 5'd7;
    wire scanning = (st == S_SCAN) || (st == S_SWAIT);

    // shadow merger table (simulation-only reference of the RAM contents)
    logic [LW-1:0] smt [0:MAX_LABELS-1];
    always_ff @(posedge clk) if (mt_we) smt[mt_wa] <= mt_wd;
    function automatic logic is_root(input logic [LW-1:0] l);
        is_root = (l == '0) || ((mt_we && mt_wa == l) ? (mt_wd == l) : (smt[l] == l));
    endfunction

    // ---- record-stream stability (AXI4-Stream rule on the internal record port)
    a_rec_stable: assert property (@(posedge clk) disable iff (rst)
        r_valid && !r_ready |=> r_valid && $stable(r_data) && $stable(r_last));

    // ---- union-find invariants
    a_mt_le: assert property (@(posedge clk) disable iff (rst)
        mt_we && !scanning |-> (mt_wd <= mt_wa) && (mt_wd != '0));
    a_ft_root: assert property (@(posedge clk) disable iff (rst)
        ft_we && !scanning |-> is_root(ft_wa));
    a_window_roots: assert property (@(posedge clk) disable iff (rst)
        (st == S_PIX) && started && !pixdone |-> is_root(A) && is_root(B) && is_root(C) && is_root(D));
    a_window_alloc: assert property (@(posedge clk) disable iff (rst)
        (st == S_PIX) |-> ({1'b0, A} < next_label) && ({1'b0, B} < next_label) &&
                          ({1'b0, C} < next_label) && ({1'b0, D} < next_label));
    a_label_cap: assert property (@(posedge clk) disable iff (rst)
        next_label <= (LW+1)'(MAX_LABELS) && next_label != '0);
    a_no_ready_scan: assert property (@(posedge clk) disable iff (rst) scanning |-> !i_ready);
    a_union_roots: assert property (@(posedge clk) disable iff (rst)
        (st == S_UN1) |-> mt_we && is_root(mt_wd));

    // ---- liveness via auxiliary counter: a pixel-phase stall burst is bounded.
    // Find depth is NOT bounded by a small constant (union by smaller root + first-hop compression only):
    // a staircase of k teeth gives depth k-1 (review finding), so the bound is row prep 4 + union 4 +
    // flush 3 + two finds of depth <= MAX_LABELS-1 (cost depth+3 each).
    logic [31:0] stall_run;
    always_ff @(posedge clk)
        if (rst || i_ready || scanning) stall_run <= '0; else stall_run <= stall_run + 1'b1;
    a_stall_bounded: assert property (@(posedge clk) disable iff (rst) stall_run < 32'(16 + 2 * (MAX_LABELS + 3)));
    // scan must terminate: per label CHK + DEC (2 cycles) + 5 record beats if emitted, + marker
    logic [31:0] scan_wait;
    always_ff @(posedge clk)
        if (rst || !scanning) scan_wait <= '0; else if (r_ready || !r_valid) scan_wait <= scan_wait + 1'b1;
    a_scan_live: assert property (@(posedge clk) disable iff (rst) scan_wait < 32'(8 * MAX_LABELS + 16));

    // ---- covers
    c_union:      cover property (@(posedge clk) disable iff (rst) (st == S_PIX) && i_valid && do_union);
    c_overflow:   cover property (@(posedge clk) disable iff (rst) (st == S_PIX) && i_valid && ovf_now);
    c_stall:      cover property (@(posedge clk) disable iff (rst) started && !pixdone && !i_ready && i_valid);
    c_chain3:     cover property (@(posedge clk) disable iff (rst) (st == S_FCHK) && (f_q == f_cur) && f_dep[1]);
    c_abort:      cover property (@(posedge clk) disable iff (rst) (st == S_PIX) && i_valid && i_abort && started);
    c_abort_idle: cover property (@(posedge clk) disable iff (rst) (st == S_PIX) && i_valid && i_abort && !started);
    // a union is impossible on an EOL pixel (C is outside the frame): asserted instead of covered
    a_no_union_eol: assert property (@(posedge clk) disable iff (rst) (st == S_PIX) && i_valid && i_eol |-> !do_union);
    c_rec_bp:     cover property (@(posedge clk) disable iff (rst) r_valid && !r_ready);
    c_done:       cover property (@(posedge clk) disable iff (rst) frame_done);
endmodule

// ---------------------------------------------------------------------------- eof_scanner checker
module ccl_scan_sva #(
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
    input logic          done,
    input logic [15:0]   blob_count
);
    localparam logic [2:0] SC_IDLE = 3'd0, SC_CHK = 3'd5;  // decision state (SC_DEC)
    // no record emitted twice per frame: emitted labels strictly increase within a frame
    logic [LW-1:0] last_l;
    logic          any;
    logic [15:0]   nrec;     // record beats (TLAST=0) seen this frame
    always_ff @(posedge clk) begin
        if (rst || (st == SC_IDLE && start)) begin
            any <= 1'b0; last_l <= '0; nrec <= '0;
        end else begin
            if (st == SC_CHK && emit) begin any <= 1'b1; last_l <= l; end
            if (r_valid && r_ready && !r_last) nrec <= nrec + 1'b1;
        end
    end
    a_emit_once: assert property (@(posedge clk) disable iff (rst)
        (st == SC_CHK) && emit |-> !any || (l > last_l));
    a_emit_range: assert property (@(posedge clk) disable iff (rst)
        (st == SC_CHK) |-> (l >= 1) && (l <= n));
    a_discard_silent: assert property (@(posedge clk) disable iff (rst)
        (st == SC_CHK) && disc |-> !emit);
    // marker beat count consistency: 5 record beats per blob + M0 before the TLAST beat
    a_marker_count: assert property (@(posedge clk) disable iff (rst)
        r_valid && r_ready && r_last |-> (nrec == 16'(5 * blob_count + 1)));
    a_start_idle: assert property (@(posedge clk) disable iff (rst) start |-> (st == SC_IDLE));
    c_emit:    cover property (@(posedge clk) disable iff (rst) (st == SC_CHK) && emit);
    c_noemit:  cover property (@(posedge clk) disable iff (rst) (st == SC_CHK) && !emit && !disc);
    c_discard: cover property (@(posedge clk) disable iff (rst) (st == SC_CHK) && disc);
    c_zero:    cover property (@(posedge clk) disable iff (rst) start && (n == '0));
endmodule

// ---------------------------------------------------------------------------- ccl_top checker
module ccl_top_sva (
    input logic        clk,
    input logic        rst,
    input logic [7:0]  s_axis_tdata,
    input logic        s_axis_tuser,
    input logic        s_axis_tlast,
    input logic        s_axis_tvalid,
    input logic        s_axis_tready,
    input logic [31:0] m_axis_tdata,
    input logic        m_axis_tlast,
    input logic        m_axis_tvalid,
    input logic        m_axis_tready,
    input logic        frame_start_pulse,
    input logic        frame_done,
    input logic        framing_err_pulse
);
    // AXI4-Stream stability on both streams (input side checks the testbench driver)
    a_s_stable: assert property (@(posedge clk) disable iff (rst)
        s_axis_tvalid && !s_axis_tready |=> s_axis_tvalid && $stable(s_axis_tdata) &&
                                            $stable(s_axis_tuser) && $stable(s_axis_tlast));
    a_m_stable: assert property (@(posedge clk) disable iff (rst)
        m_axis_tvalid && !m_axis_tready |=> m_axis_tvalid && $stable(m_axis_tdata) && $stable(m_axis_tlast));

    // exactly one EOF marker per accepted frame: starts - markers in {0,1}; marker only when a frame is open
    logic [31:0] n_start, n_mark;
    always_ff @(posedge clk)
        if (rst) begin n_start <= '0; n_mark <= '0; end
        else begin
            if (frame_start_pulse) n_start <= n_start + 1'b1;
            if (m_axis_tvalid && m_axis_tready && m_axis_tlast) n_mark <= n_mark + 1'b1;
        end
    // n_done counts markers pushed by the core (frame_done); the record FIFO may still hold up to
    // FIFO_DEPTH/2 markers downstream, so the one-in-flight rule is checked against n_done.
    logic [31:0] n_done;
    always_ff @(posedge clk) if (rst) n_done <= '0; else if (frame_done) n_done <= n_done + 1'b1;
    a_marker_le_start: assert property (@(posedge clk) disable iff (rst) n_mark <= n_start && n_done <= n_start);
    a_one_in_flight:   assert property (@(posedge clk) disable iff (rst) n_start <= n_done + 32'd1);
    a_done_open:       assert property (@(posedge clk) disable iff (rst) frame_done |-> (n_start != 32'd0));
    // marker beat M0 carries the 0xEF tag
    logic [31:0] prev_beat;
    always_ff @(posedge clk) if (!rst && m_axis_tvalid && m_axis_tready) prev_beat <= m_axis_tdata;
    a_m0_tag: assert property (@(posedge clk) disable iff (rst)
        m_axis_tvalid && m_axis_tready && m_axis_tlast |-> (prev_beat[31:24] == 8'hEF));
    // liveness: an input beat waiting while the output side is free must be accepted within a bound
    // (the bound covers the previous frame's EOF scan at MAX_LABELS plus morph drain)
    logic [31:0] in_wait;
    always_ff @(posedge clk)
        if (rst || !s_axis_tvalid || s_axis_tready) in_wait <= '0;
        else if (m_axis_tready) in_wait <= in_wait + 1'b1;
    a_in_live: assert property (@(posedge clk) disable iff (rst) in_wait < 32'd200000);
    c_framing: cover property (@(posedge clk) disable iff (rst) framing_err_pulse);
    c_in_bp:   cover property (@(posedge clk) disable iff (rst) s_axis_tvalid && !s_axis_tready);
    c_out_bp:  cover property (@(posedge clk) disable iff (rst) m_axis_tvalid && !m_axis_tready);
endmodule

bind cca_core ccl_core_sva #(.MAX_W(MAX_W), .MAX_LABELS(MAX_LABELS)) u_core_sva (
    .clk(clk), .rst(rst), .st(st), .i_valid(i_valid), .i_ready(i_ready), .i_eof(i_eof), .i_eol(i_eol), .i_abort(i_abort),
    .r_valid(r_valid), .r_ready(r_ready), .r_data(r_data), .r_last(r_last),
    .mt_we(mt_we), .mt_wa(mt_wa), .mt_wd(mt_wd), .ft_we(ft_we), .ft_wa(ft_wa),
    .A(A), .B(B), .C(C), .D(D), .next_label(next_label), .ovf_now(ovf_now), .do_union(do_union),
    .f_dep(f_dep), .mt_q(mt_q), .f_cur(f_cur), .f_q(f_q), .started(started), .pixdone(pixdone), .frame_done(frame_done));

bind eof_scanner ccl_scan_sva #(.LW(LW)) u_scan_sva (
    .clk(clk), .rst(rst), .st(st), .start(start), .emit(emit), .l(l), .n(n), .disc(disc),
    .r_valid(r_valid), .r_ready(r_ready), .r_last(r_last), .done(done), .blob_count(blob_count));

bind ccl_top ccl_top_sva u_top_sva (
    .clk(clk), .rst(rst), .s_axis_tdata(s_axis_tdata), .s_axis_tuser(s_axis_tuser),
    .s_axis_tlast(s_axis_tlast), .s_axis_tvalid(s_axis_tvalid), .s_axis_tready(s_axis_tready),
    .m_axis_tdata(m_axis_tdata), .m_axis_tlast(m_axis_tlast), .m_axis_tvalid(m_axis_tvalid),
    .m_axis_tready(m_axis_tready), .frame_start_pulse(frame_start_pulse), .frame_done(frame_done),
    .framing_err_pulse(framing_err_pulse));
