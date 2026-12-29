// Concurrent-SVA checkers for the label-recycling variant (cca_core_rc / ccl_top_rc, docs/spec_rc.md),
// attached with `bind` (Verilator 5.020 --assert). Same conventions as tb/sva/ccl_sva.sv: no ## delays (auxiliary
// counters instead), every assertion and cover labelled, covers counted with --coverage-user.
//
// The checker keeps a simulation-only shadow of the label life cycle, built from the RAM write ports and the FSM
// events only (independent of rp/fp/wp arithmetic):
//   lstate(l) : FREE -> ROOT (allocation) -> PENDING (killed as the hi label of a union) -> FREE (release)
//                       ROOT -> FREE (completed: record decision, label pushed back)
//   sLB / sMT / sFL : shadow row buffer, merger table and free-list RAM.
// Free-list invariants checked against it:
//   a_rc_alloc_free      a label is allocated only while FREE (never while live), from the free-list head
//   a_rc_union_live      both union operands are live roots
//   a_rc_complete_root   a completed label is a live root (=> each blob instance completes exactly once)
//   a_rc_complete_unref  ... and no row-buffer entry or window register still resolves to it
//   a_rc_release_pending released labels are PENDING and unreachable from the row buffer / window registers
//   a_rc_live_count      live (shadow ROOT+PENDING) + free (fp-rp) == LABEL_CAP, pending == wp-fp
//   a_rc_live_bound      live <= floor((3*cfg_w+1)/4) (docs/spec_rc.md 4) and <= LABEL_CAP
//   a_rc_frame_end       at every well-formed marker: all labels free, allocations == completions + kills,
//                        records == completions with area >= MIN_AREA == blob counter, 5 beats per record
// plus record-port stability, union never on an EOL pixel, find depth < live labels, bounded stall bursts, and
//   a_rc_height          a frame has at most MAX_W rows: the core's row counter y is log2(MAX_W) bits and would
//                        wrap on a taller frame (ymin/ymax/completion wrong); ccl_top_rc clamps HEIGHT to MAX_W

// ---------------------------------------------------------------------------- cca_core_rc checker
module ccl_core_rc_sva #(
    parameter int MAX_W      = 1024,
    parameter int MAX_LABELS = 1024,
    parameter int LABEL_CAP  = MAX_LABELS - 1,
    parameter int LW         = $clog2(MAX_LABELS),
    parameter int XB         = $clog2(MAX_W)
) (
    input logic          clk,
    input logic          rst,
    input logic [4:0]    st,
    input logic          i_valid,
    input logic          i_ready,
    input logic          i_abort,
    input logic          acc,
    input logic          acca,
    input logic          alloc_ok,
    input logic          ovf_now,
    input logic          do_union,
    input logic          eol,
    input logic          i_eof,
    input logic [XB-1:0] y,
    input logic          vrow,
    input logic [15:0]   cfg_w,
    input logic [LW-1:0] fl_q,
    input logic [LW-1:0] u_lo,
    input logic [LW-1:0] u_hi,
    input logic [LW-1:0] rp,
    input logic [LW-1:0] fp,
    input logic [LW-1:0] wp,
    input logic [LW-1:0] mark,
    input logic [LW-1:0] n_live,
    input logic          complete,
    input logic          re_emit,
    input logic [LW-1:0] re_c,
    input logic [LW-1:0] re_mt,
    input logic          re_area_zero,
    input logic          lb_we,
    input logic [XB-1:0] lb_wa,
    input logic [LW-1:0] lb_wd,
    input logic          mt_we,
    input logic [LW-1:0] mt_wa,
    input logic [LW-1:0] mt_wd,
    input logic          fl_we,
    input logic [LW-1:0] fl_wa,
    input logic [LW-1:0] fl_wd,
    input logic [LW-1:0] A, B, C, D,
    input logic [LW-1:0] f_cur,
    input logic [LW-1:0] f_q,
    input logic [1:0]    f_dep,
    input logic          started,
    input logic          pixdone,
    input logic          aborted,
    input logic          r_valid,
    input logic          r_ready,
    input logic [31:0]   r_data,
    input logic          r_last,
    input logic          frame_done,
    input logic [31:0]   blob_cnt
);
    localparam logic [4:0] S_PIX = 5'd0, S_UN1 = 5'd1, S_FRD = 5'd8, S_FCHK = 5'd10, S_RE3 = 5'd18,
                           S_EMIT = 5'd19, S_REND = 5'd20, S_M0 = 5'd21, S_M1 = 5'd22, S_INIT = 5'd23,
                           S_INIT2 = 5'd24;
    localparam int M = MAX_LABELS;
    localparam int CQD = (MAX_W + 1) / 2;
    localparam int LBND_MAX = (3 * MAX_W + 1) / 4;
    localparam logic [1:0] FREE = 2'd0, ROOT = 2'd1, PEND = 2'd2;

    function automatic logic [LW:0] live_bound(input logic [15:0] w);
        logic [17:0] t;
        begin
            t = (18'(w) * 18'd3 + 18'd1) >> 2;
            live_bound = (t > 18'(M)) ? (LW+1)'(M) : t[LW:0];
        end
    endfunction

    // ------------------------------------------------------------------ shadow state
    // Bulk operations are O(1): a generation counter `gen` invalidates every entry at reset / INIT (lgen[l] != gen
    // means FREE), and PENDING labels form a FIFO numbered by append order (lseq), released while lseq < n_rel.
    logic [1:0]    lst   [0:M-1];
    logic [31:0]   lgen  [0:M-1];
    logic [31:0]   lseq  [0:M-1];      // append number of a PENDING label
    logic [31:0]   lfrm  [0:M-1];      // frame number of the last allocation of the label
    logic [LW-1:0] sLB   [0:MAX_W-1];
    logic [LW-1:0] sMT   [0:M-1];
    logic [LW-1:0] sFL   [0:M-1];
    logic [31:0]   gen, n_app, n_rel, frame_no;
    logic [LW:0]   nonfree, npend;
    logic [31:0]   f_alloc, f_comp, f_kill, f_emit, f_rec;
    initial begin
        for (int i = 0; i < M; i++) begin
            lst[i] = FREE; lgen[i] = '0; lseq[i] = '0; lfrm[i] = '0; sMT[i] = LW'(i); sFL[i] = '0;
        end
        for (int i = 0; i < MAX_W; i++) sLB[i] = '0;
        gen = 32'd1;
    end

    wire [LW-1:0] tgt = vrow ? wp : mark;          // release target at S_REND
    wire [LW-1:0] rel_n = tgt - fp;                 // number of labels released at S_REND
    wire          ev_alloc = acc && alloc_ok;
    wire          ev_union = (st == S_UN1);
    wire          ev_comp  = (st == S_RE3) && complete;
    wire          ev_rel   = (st == S_REND);

    function automatic logic [1:0] lstate(input logic [LW-1:0] l);
        if (lgen[l] != gen) lstate = FREE;
        else if (lst[l] == PEND && lseq[l] < n_rel) lstate = FREE;
        else lstate = lst[l];
    endfunction

    // root of a raw label in the shadow MT (bounded walk)
    function automatic logic [LW-1:0] sroot(input logic en, input logic [LW-1:0] l);
        logic [LW-1:0] c;
        begin
            c = l;
            if (en) for (int k = 0; k < M && sMT[c] != c; k++) c = sMT[c];
            sroot = c;
        end
    endfunction
    // l reachable from the row buffer (any node on the find path of an entry) or held in a window register
    function automatic logic reachable(input logic en, input logic [LW-1:0] l);
        logic [LW-1:0] c;
        logic hit;
        begin
            hit = 1'b0;
            if (en && l != '0) begin
                if (A == l || B == l || C == l || D == l) hit = 1'b1;
                for (int x = 0; x < MAX_W && x < int'(cfg_w); x++) begin
                    if (sLB[x] != '0) begin
                        c = sLB[x];
                        if (c == l) hit = 1'b1;
                        for (int k = 0; k < M && sMT[c] != c; k++) begin
                            c = sMT[c];
                            if (c == l) hit = 1'b1;
                        end
                    end
                end
            end
            reachable = hit;
        end
    endfunction
    function automatic logic in_release(input logic [LW-1:0] l);
        in_release = (lstate(l) == PEND) && (lseq[l] < n_rel + 32'(rel_n));
    endfunction
    // the free-list slots [fp, fp+rel_n) must hold exactly the next rel_n PENDING labels in kill order, none of
    // them reachable from the row buffer or a window register
    function automatic logic release_bad(input logic en);
        logic bad;
        logic [LW-1:0] c, l;
        begin
            bad = 1'b0;
            if (en) begin
                for (int i = 0; i < M && LW'(i) < rel_n; i++) begin
                        l = sFL[LW'(fp + LW'(i))];
                        if (lstate(l) != PEND || l == '0 || lseq[l] != n_rel + 32'(i)) bad = 1'b1;
                        if (A == l || B == l || C == l || D == l) bad = 1'b1;
                    end
                for (int x = 0; x < MAX_W && x < int'(cfg_w); x++)
                    if (sLB[x] != '0) begin
                        c = sLB[x];
                        if (in_release(c)) bad = 1'b1;
                        for (int k = 0; k < M && sMT[c] != c; k++) begin
                            c = sMT[c];
                            if (in_release(c)) bad = 1'b1;
                        end
                    end
            end
            release_bad = bad;
        end
    endfunction

    always_ff @(posedge clk) begin
        if (rst || st == S_INIT2) begin
            gen <= gen + 1'b1;
            nonfree <= '0; npend <= '0;
            f_alloc <= '0; f_comp <= '0; f_kill <= '0; f_emit <= '0; f_rec <= '0;
            if (rst) begin n_app <= '0; n_rel <= '0; frame_no <= '0; end
            else n_rel <= n_app;                     // abort: the pending FIFO is dropped (labels FREE by gen)
        end else begin
            if (ev_alloc) begin
                lst[fl_q] <= ROOT; lgen[fl_q] <= gen; lfrm[fl_q] <= frame_no;
                f_alloc <= f_alloc + 1'b1;
            end
            if (ev_union) begin
                lst[u_hi] <= PEND; lseq[u_hi] <= n_app;
                n_app <= n_app + 1'b1;
                f_kill <= f_kill + 1'b1;
            end
            if (ev_comp) begin
                lst[re_c] <= FREE;
                f_comp <= f_comp + 1'b1;
            end
            if (ev_comp && re_emit) f_emit <= f_emit + 1'b1;
            if (r_valid && r_ready && !r_last && st == S_EMIT) f_rec <= f_rec + 1'b1;
            if (ev_rel) n_rel <= n_rel + 32'(rel_n);
            nonfree <= nonfree + (LW+1)'(ev_alloc) - (LW+1)'(ev_comp) - (ev_rel ? {1'b0, rel_n} : '0);
            npend   <= npend + (LW+1)'(ev_union) - (ev_rel ? {1'b0, rel_n} : '0);
            if (frame_done) begin
                f_alloc <= '0; f_comp <= '0; f_kill <= '0; f_emit <= '0; f_rec <= '0;
                frame_no <= frame_no + 1'b1;
            end
            if (lb_we) sLB[lb_wa] <= lb_wd;
            if (fl_we) sFL[fl_wa] <= fl_wd;
        end
        if (!rst && mt_we) sMT[mt_wa] <= mt_wd;
    end

    // ------------------------------------------------------------------ free-list invariants
    a_rc_alloc_free: assert property (@(posedge clk) disable iff (rst)
        ev_alloc |-> (lstate(fl_q) == FREE) && (fl_q != '0) && (int'(fl_q) <= LABEL_CAP) && (fl_q == sFL[rp]));
    a_rc_union_live: assert property (@(posedge clk) disable iff (rst)
        ev_union |-> (lstate(u_hi) == ROOT) && (lstate(u_lo) == ROOT) && (u_lo < u_hi) && (u_lo != '0));
    a_rc_complete_root: assert property (@(posedge clk) disable iff (rst)
        ev_comp |-> (lstate(re_c) == ROOT) && (re_c != '0));
    a_rc_complete_unref: assert property (@(posedge clk) disable iff (rst)
        ev_comp |-> !reachable(ev_comp, re_c));
    a_rc_release_pending: assert property (@(posedge clk) disable iff (rst)
        ev_rel |-> !release_bad(ev_rel) && ({1'b0, rel_n} <= npend));
    a_rc_live_count: assert property (@(posedge clk) disable iff (rst)
        (st != S_INIT) && (st != S_INIT2) |-> (nonfree == (LW+1)'(LABEL_CAP) - {1'b0, LW'(fp - rp)})
                                            && (npend == {1'b0, LW'(wp - fp)}) && (n_live == nonfree[LW-1:0]));
    a_rc_live_bound: assert property (@(posedge clk) disable iff (rst)
        ({1'b0, n_live} <= live_bound(cfg_w)) && (int'(n_live) <= LABEL_CAP));
    a_rc_ptr_order: assert property (@(posedge clk) disable iff (rst)
        (st != S_INIT) && (st != S_INIT2) |-> (LW'(fp - rp) <= LW'(wp - rp)) && (LW'(mark - fp) <= LW'(wp - fp)));
    a_rc_frame_end: assert property (@(posedge clk) disable iff (rst)
        (st == S_M1) && r_valid && r_ready && !aborted |->
            (nonfree == '0) && (f_alloc == f_comp + f_kill) && (f_emit == blob_cnt) && (f_rec == 32'(5) * f_emit));
    a_rc_window_live: assert property (@(posedge clk) disable iff (rst)
        (st == S_PIX) && started && !pixdone |->
            (A == '0 || lstate(A) == ROOT) && (B == '0 || lstate(B) == ROOT) &&
            (C == '0 || lstate(C) == ROOT) && (D == '0 || lstate(D) == ROOT));
    a_rc_root_of_lb: assert property (@(posedge clk) disable iff (rst)
        (st == S_PIX) && started && !pixdone && (C != '0) |-> (lstate(sroot((st == S_PIX) && (C != '0), C)) == ROOT));

    // ------------------------------------------------------------------ protocol / structure
    a_rc_rec_stable: assert property (@(posedge clk) disable iff (rst)
        r_valid && !r_ready |=> r_valid && $stable(r_data) && $stable(r_last));
    a_rc_no_union_eol: assert property (@(posedge clk) disable iff (rst) acc && eol |-> !do_union);
    a_rc_no_ready_busy: assert property (@(posedge clk) disable iff (rst) (st != S_PIX) || vrow |-> !i_ready);
    a_rc_height: assert property (@(posedge clk) disable iff (rst)
        acc && !vrow && eol && (y == XB'(MAX_W - 1)) |-> i_eof);
    a_rc_emit_complete: assert property (@(posedge clk) disable iff (rst) (st == S_RE3) && re_emit |-> complete);

    // find depth: every node on the path is a distinct allocated label, so hops < live labels
    logic [31:0] hops;
    always_ff @(posedge clk)
        if (rst || st == S_FRD) hops <= '0; else if (st == S_FCHK && f_q != f_cur) hops <= hops + 1'b1;
    a_rc_find_depth: assert property (@(posedge clk) disable iff (rst) (st == S_FCHK) |-> hops < 32'(n_live));

    // bounded stall burst while a frame is being received (back-pressure, the virtual row, INIT and the marker
    // excluded): EOL pixel = flush 3 + row-end pass 2 + 8 per candidate + row prep 4 + 2 finds (depth < live)
    logic [31:0] stall_run;
    always_ff @(posedge clk)
        if (rst || i_ready || vrow || st == S_INIT || st == S_INIT2 || st == S_M0 || st == S_M1 || !started || pixdone)
            stall_run <= '0;
        else if (!(st == S_EMIT && !r_ready)) stall_run <= stall_run + 1'b1;
    a_rc_stall_bounded: assert property (@(posedge clk) disable iff (rst)
        stall_run < 32'(16 + 8 * CQD + 2 * (LBND_MAX + 3)));

    // ------------------------------------------------------------------ covers
    c_rc_alloc:        cover property (@(posedge clk) disable iff (rst) ev_alloc);
    c_rc_recycle:      cover property (@(posedge clk) disable iff (rst) ev_alloc && (lgen[fl_q] == gen) && (lfrm[fl_q] == frame_no));
    c_rc_union:        cover property (@(posedge clk) disable iff (rst) ev_union);
    c_rc_emit_mid:     cover property (@(posedge clk) disable iff (rst) ev_comp && re_emit && !vrow && !pixdone);
    c_rc_emit_vrow:    cover property (@(posedge clk) disable iff (rst) ev_comp && re_emit && vrow);
    c_rc_filtered:     cover property (@(posedge clk) disable iff (rst) ev_comp && !re_emit);
    c_rc_cand_open:    cover property (@(posedge clk) disable iff (rst) (st == S_RE3) && !complete && (re_mt == re_c) && !re_area_zero);
    c_rc_cand_dup:     cover property (@(posedge clk) disable iff (rst) (st == S_RE3) && (re_mt == re_c) && re_area_zero);
    c_rc_cand_nonroot: cover property (@(posedge clk) disable iff (rst) (st == S_RE3) && (re_mt != re_c));
    c_rc_release:      cover property (@(posedge clk) disable iff (rst) ev_rel && (rel_n != '0) && !vrow);
    c_rc_release_eof:  cover property (@(posedge clk) disable iff (rst) ev_rel && (rel_n != '0) && vrow);
    c_rc_peak_bound:   cover property (@(posedge clk) disable iff (rst) (cfg_w >= 16'd4) && ({1'b0, n_live} == live_bound(cfg_w)));
    c_rc_compress:     cover property (@(posedge clk) disable iff (rst) (st == S_FCHK) && (f_q == f_cur) && f_dep[1]);
    c_rc_abort_mid:    cover property (@(posedge clk) disable iff (rst) acca && started);
    c_rc_abort_idle:   cover property (@(posedge clk) disable iff (rst) acca && !started);
    c_rc_rec_bp:       cover property (@(posedge clk) disable iff (rst) r_valid && !r_ready);
    c_rc_blobs_64k:    cover property (@(posedge clk) disable iff (rst) (st == S_M1) && r_valid && r_ready && (blob_cnt > 32'hFFFF));
    c_rc_done:         cover property (@(posedge clk) disable iff (rst) frame_done && !aborted);
    c_rc_stall_in:     cover property (@(posedge clk) disable iff (rst) started && !pixdone && !i_ready && i_valid);
    // allocation refusal is only reachable in builds deliberately sized below the bound (LABEL_CAP < bound)
    if (LABEL_CAP < LBND_MAX) begin : g_under
        c_rc_overflow: cover property (@(posedge clk) disable iff (rst) acc && ovf_now);
    end
endmodule

// ---------------------------------------------------------------------------- ccl_top_rc checker
module ccl_top_rc_sva (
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
    a_rc_s_stable: assert property (@(posedge clk) disable iff (rst)
        s_axis_tvalid && !s_axis_tready |=> s_axis_tvalid && $stable(s_axis_tdata) &&
                                            $stable(s_axis_tuser) && $stable(s_axis_tlast));
    a_rc_m_stable: assert property (@(posedge clk) disable iff (rst)
        m_axis_tvalid && !m_axis_tready |=> m_axis_tvalid && $stable(m_axis_tdata) && $stable(m_axis_tlast));
    // exactly one EOF marker per accepted frame (as v1)
    logic [31:0] n_start, n_mark, n_done;
    always_ff @(posedge clk)
        if (rst) begin n_start <= '0; n_mark <= '0; n_done <= '0; end
        else begin
            if (frame_start_pulse) n_start <= n_start + 1'b1;
            if (m_axis_tvalid && m_axis_tready && m_axis_tlast) n_mark <= n_mark + 1'b1;
            if (frame_done) n_done <= n_done + 1'b1;
        end
    a_rc_marker_le_start: assert property (@(posedge clk) disable iff (rst) n_mark <= n_start && n_done <= n_start);
    a_rc_one_in_flight:   assert property (@(posedge clk) disable iff (rst) n_start <= n_done + 32'd1);
    logic [31:0] prev_beat;
    always_ff @(posedge clk) if (!rst && m_axis_tvalid && m_axis_tready) prev_beat <= m_axis_tdata;
    a_rc_m0_tag: assert property (@(posedge clk) disable iff (rst)
        m_axis_tvalid && m_axis_tready && m_axis_tlast |-> (prev_beat[31:24] == 8'hEF));
    logic [31:0] in_wait;
    always_ff @(posedge clk)
        if (rst || !s_axis_tvalid || s_axis_tready) in_wait <= '0;
        else if (m_axis_tready) in_wait <= in_wait + 1'b1;
    a_rc_in_live: assert property (@(posedge clk) disable iff (rst) in_wait < 32'd200000);
    c_rc_framing: cover property (@(posedge clk) disable iff (rst) framing_err_pulse);
    c_rc_in_bp:   cover property (@(posedge clk) disable iff (rst) s_axis_tvalid && !s_axis_tready);
    c_rc_out_bp:  cover property (@(posedge clk) disable iff (rst) m_axis_tvalid && !m_axis_tready);
endmodule

bind cca_core_rc ccl_core_rc_sva #(.MAX_W(MAX_W), .MAX_LABELS(MAX_LABELS), .LABEL_CAP(LABEL_CAP)) u_rc_sva (
    .clk(clk), .rst(rst), .st(st), .i_valid(i_valid), .i_ready(i_ready), .i_abort(i_abort),
    .acc(acc), .acca(acca), .alloc_ok(alloc_ok), .ovf_now(ovf_now), .do_union(do_union), .eol(eol), .i_eof(i_eof), .y(y), .vrow(vrow),
    .cfg_w(cfg_w), .fl_q(fl_q), .u_lo(u_lo), .u_hi(u_hi), .rp(rp), .fp(fp), .wp(wp), .mark(mark), .n_live(n_live),
    .complete(complete), .re_emit(re_emit), .re_c(re_c), .re_mt(re_mt), .re_area_zero(re_area == '0),
    .lb_we(lb_we), .lb_wa(lb_wa), .lb_wd(lb_wd), .mt_we(mt_we), .mt_wa(mt_wa), .mt_wd(mt_wd),
    .fl_we(fl_we), .fl_wa(fl_wa), .fl_wd(fl_wd), .A(A), .B(B), .C(C), .D(D), .f_cur(f_cur), .f_q(f_q), .f_dep(f_dep),
    .started(started), .pixdone(pixdone), .aborted(aborted), .r_valid(r_valid), .r_ready(r_ready), .r_data(r_data),
    .r_last(r_last), .frame_done(frame_done), .blob_cnt(blob_cnt));

bind ccl_top_rc ccl_top_rc_sva u_top_rc_sva (
    .clk(clk), .rst(rst), .s_axis_tdata(s_axis_tdata), .s_axis_tuser(s_axis_tuser),
    .s_axis_tlast(s_axis_tlast), .s_axis_tvalid(s_axis_tvalid), .s_axis_tready(s_axis_tready),
    .m_axis_tdata(m_axis_tdata), .m_axis_tlast(m_axis_tlast), .m_axis_tvalid(m_axis_tvalid),
    .m_axis_tready(m_axis_tready), .frame_start_pulse(frame_start_pulse), .frame_done(frame_done),
    .framing_err_pulse(framing_err_pulse));
