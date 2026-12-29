// Concurrent-SVA checker for cca_link_core (v2.0, docs/spec_v2.md); rimg_fe / rimg_top checkers: tb/sva/rimg_sva.sv.
// Bound in the top-level build (tb/v2/Makefile ASSERT=1) and in the core-level build (scripts/v2_core_exhaustive.py).
// attached with `bind` (Verilator 5.020 --assert). Conventions as tb/sva/ccl_sva_rc.sv: no ## delays, every
// assertion and cover labelled, covers counted with --coverage-user (reports/v2/coverage).
//
// cca_link_core: a shadow parent table sMT is rebuilt from the MT write port only.
//   a_lk_mt_le        every MT write keeps parent <= label (union by smaller root / compression to the root)
//   a_lk_alloc_seq    allocation writes MT[L] = L for L = n_alloc+1 <= MAX_LABELS-1 (labels 1, 2, 3, ...)
//   a_lk_union_roots  both union operands are distinct roots in sMT, lo < hi, lo != 0
//   a_lk_cache        the one-entry find cache is coherent: when a pixel uses it, c_raw == LB[x] and
//                     root_sMT(c_raw) == c_root (the cache never holds a stale root)
//   a_lk_left_root    the left label used by a pixel is a root
//   a_lk_ft_root      every FT read-modify-write (union, flush) targets a root
//   a_lk_label_range  provisional labels are allocated labels (<= n_alloc after the accept)
//   a_lk_drop_full    a pixel is dropped only when all MAX_LABELS-1 labels are allocated
//   a_lk_no_rw        no RAM is read and written at the same address in one cycle (sdp_ram no_rw_check)
//   a_lk_conserve     at the footer: emitted object points + filtered points + dropped pixels == obstacle
//                     pixels accepted (shadow count) == footer word 2; objects emitted == footer n_obj
//   a_lk_find_depth   a find chases fewer than n_alloc hops (every node is a distinct allocated label)
//   a_lk_stall        a stall burst while receiving a frame is <= 12 + n_alloc cycles (union 4 + two
//                     flushes 6 + row 1 + one find depth+3, depth < n_alloc)
//   a_lk_*_stable     object / debug ports hold valid and data while not accepted
// rimg_fe: output stability, links only between obstacle pixels, wrap link only on the last column.
// rimg_top: one frame in flight (pixel (0,0) accepted only when idle), 8-beat packets with TLAST on beat 7,
//   TUSER constant within a packet, footer word 0 tag 0xEF.

// ---------------------------------------------------------------------------- cca_link_core checker
module rimg_core_sva #(
    parameter int RINGS = 32,
    parameter int COLS = 1024,
    parameter int MAX_LABELS = 1024,
    parameter int LW = $clog2(MAX_LABELS),
    parameter int XB = (RINGS > 1) ? $clog2(RINGS) : 1
) (
    input logic          clk,
    input logic          rst,
    input logic [4:0]    st,
    input logic          acc,
    input logic          need_find,
    input logic          i_valid,
    input logic          i_ready,
    input logic          i_obst,
    input logic          do_union,
    input logic          alloc_ok,
    input logic          full,
    input logic [LW-1:0] lf,
    input logic [LW-1:0] l_left,
    input logic [LW-1:0] raw_u,
    input logic [LW-1:0] D,
    input logic [LW-1:0] c_raw,
    input logic [LW-1:0] c_root,
    input logic [LW-1:0] n_alloc,
    input logic [LW-1:0] u_lo,
    input logic [LW-1:0] u_hi,
    input logic          mt_we, mt_re, ft_we, ft_re, lb_we, lb_re, l0_we, l0_re,
    input logic [LW-1:0] mt_wa, mt_wd, mt_ra, ft_wa, ft_ra,
    input logic [XB-1:0] lb_wa, lb_ra, l0_ra,
    input logic [LW-1:0] f_cur,
    input logic [LW-1:0] f_q,
    input logic [1:0]    f_dep,
    input logic          started,
    input logic          pixdone,
    input logic [2:0]    beat,
    input logic          o_valid, o_ready, o_last, o_user,
    input logic [31:0]   o_data,
    input logic          d_valid, d_ready, d_last,
    input logic [31:0]   d_data,
    input logic [31:0]   n_obst, dropped, filt_pts,
    input logic [15:0]   n_obj,
    input logic          fl_two, p_fl2, ph_wrap,
    input logic          cfg_dbg_en
);
    localparam logic [4:0] S_PIX = 5'd0, S_FRD = 5'd1, S_FCHK = 5'd3, S_UN1 = 5'd4, S_UN4 = 5'd7, S_FL1 = 5'd8,
                           S_FL3 = 5'd10, S_WRD = 5'd12, S_DOUT = 5'd16, S_SDEC = 5'd20, S_EMIT = 5'd21,
                           S_FOOT = 5'd22;
    localparam int M = MAX_LABELS;
    logic [LW-1:0] sMT [0:M-1];
    initial for (int i = 0; i < M; i++) sMT[i] = LW'(i);
    always_ff @(posedge clk) if (mt_we) sMT[mt_wa] <= mt_wd;   // mirrors the RAM exactly (it has no reset either)

    function automatic logic [LW-1:0] sroot(input logic en, input logic [LW-1:0] l);
        logic [LW-1:0] c;
        begin
            c = l;
            if (en) for (int k = 0; k < M && sMT[c] != c; k++) c = sMT[c];
            sroot = c;
        end
    endfunction

    // shadow per-frame counters
    logic [31:0] s_obst, s_emit_pts, s_emit_n, hops, stall_run;
    always_ff @(posedge clk) begin
        if (rst || (st == S_FOOT && o_valid && o_ready && o_last)) begin
            s_obst <= '0; s_emit_pts <= '0; s_emit_n <= '0;
        end else begin
            if (acc && i_obst) s_obst <= s_obst + 1'b1;
            if (st == S_EMIT && beat == 3'd0 && o_valid && o_ready) begin
                s_emit_pts <= s_emit_pts + {12'd0, o_data[19:0]};
                s_emit_n <= s_emit_n + 1'b1;
            end
        end
        if (rst || st == S_FRD) hops <= '0; else if (st == S_FCHK && f_q != f_cur) hops <= hops + 1'b1;
        if (rst || st == S_PIX || !started || pixdone) stall_run <= '0; else stall_run <= stall_run + 1'b1;
    end
    logic [31:0] foot2;
    always_ff @(posedge clk) if (st == S_FOOT && beat == 3'd2 && o_valid && o_ready) foot2 <= o_data;

    a_lk_mt_le: assert property (@(posedge clk) disable iff (rst) mt_we |-> mt_wd <= mt_wa);
    a_lk_alloc_seq: assert property (@(posedge clk) disable iff (rst)
        acc && alloc_ok |-> mt_we && (mt_wa == n_alloc + 1'b1) && (mt_wd == mt_wa) && (int'(mt_wa) <= M - 1) && !full);
    a_lk_union_roots: assert property (@(posedge clk) disable iff (rst)
        st == S_UN1 |-> (sMT[u_lo] == u_lo) && (sMT[u_hi] == u_hi) && (u_lo < u_hi) && (u_lo != '0));
    a_lk_cache: assert property (@(posedge clk) disable iff (rst)
        acc && (raw_u != '0) |-> (c_raw == raw_u) && (sroot(acc && (raw_u != '0), raw_u) == c_root)
                                 && (sMT[c_root] == c_root));
    a_lk_left_root: assert property (@(posedge clk) disable iff (rst)
        acc && (l_left != '0) |-> (sMT[l_left] == l_left));
    a_lk_ft_root: assert property (@(posedge clk) disable iff (rst)
        ((st == S_UN4) || (st == S_FL3)) && ft_we |-> (sMT[ft_wa] == ft_wa));
    a_lk_label_range: assert property (@(posedge clk) disable iff (rst)
        acc |-> (lf <= (alloc_ok ? n_alloc + 1'b1 : n_alloc)));
    a_lk_drop_full: assert property (@(posedge clk) disable iff (rst)
        acc && i_obst && (lf == '0) |-> full);
    a_lk_no_rw: assert property (@(posedge clk) disable iff (rst)
        !(mt_we && mt_re && mt_wa == mt_ra) && !(ft_we && ft_re && ft_wa == ft_ra) && !(lb_we && lb_re && lb_wa == lb_ra)
        && !(l0_we && l0_re && lb_wa == l0_ra));
    a_lk_conserve: assert property (@(posedge clk) disable iff (rst)
        (st == S_FOOT) && o_valid && o_ready && o_last |->
            (s_emit_pts + filt_pts + dropped == s_obst) && (n_obst == s_obst) && (foot2 == s_obst)
            && (s_emit_n == {16'd0, n_obj}));
    a_lk_find_depth: assert property (@(posedge clk) disable iff (rst) (st == S_FCHK) |-> hops < 32'(n_alloc));
    a_lk_stall: assert property (@(posedge clk) disable iff (rst) stall_run <= 32'd12 + 32'(n_alloc));
    a_lk_ready_pix: assert property (@(posedge clk) disable iff (rst) i_ready |-> (st == S_PIX) && !need_find);
    a_lk_obj_stable: assert property (@(posedge clk) disable iff (rst)
        o_valid && !o_ready |=> o_valid && $stable(o_data) && $stable(o_last) && $stable(o_user));
    a_lk_dbg_stable: assert property (@(posedge clk) disable iff (rst)
        d_valid && !d_ready |=> d_valid && $stable(d_data) && $stable(d_last));
    a_lk_dbg_off: assert property (@(posedge clk) disable iff (rst) !cfg_dbg_en |-> !d_valid);

    c_lk_alloc:       cover property (@(posedge clk) disable iff (rst) acc && alloc_ok);
    c_lk_union:       cover property (@(posedge clk) disable iff (rst) acc && do_union);
    c_lk_find:        cover property (@(posedge clk) disable iff (rst) st == S_FRD && !ph_wrap);
    c_lk_cache_hit:   cover property (@(posedge clk) disable iff (rst) acc && (raw_u != '0) && i_obst);
    c_lk_compress:    cover property (@(posedge clk) disable iff (rst) (st == S_FCHK) && (f_q == f_cur) && f_dep[1]);
    c_lk_flush_two:   cover property (@(posedge clk) disable iff (rst) (st == S_FL3) && !fl_two && p_fl2);
    c_lk_wrap_find:   cover property (@(posedge clk) disable iff (rst) st == S_FRD && ph_wrap);
    c_lk_wrap_union:  cover property (@(posedge clk) disable iff (rst) st == S_UN1 && ph_wrap);
    c_lk_drop:        cover property (@(posedge clk) disable iff (rst) acc && i_obst && (lf == '0));
    c_lk_filtered:    cover property (@(posedge clk) disable iff (rst) (st == S_SDEC) && filt_pts != '0);
    c_lk_emit:        cover property (@(posedge clk) disable iff (rst) st == S_EMIT && o_valid && o_ready && o_last);
    c_lk_obj_bp:      cover property (@(posedge clk) disable iff (rst) o_valid && !o_ready);
    c_lk_dbg_bp:      cover property (@(posedge clk) disable iff (rst) d_valid && !d_ready);
    c_lk_dump:        cover property (@(posedge clk) disable iff (rst) st == S_DOUT && d_ready);
    c_lk_empty_frame: cover property (@(posedge clk) disable iff (rst) st == S_FOOT && n_alloc == '0);
    c_lk_full:        cover property (@(posedge clk) disable iff (rst) full && acc && alloc_ok == 1'b0 && i_obst);
endmodule

bind cca_link_core rimg_core_sva #(.RINGS(RINGS), .COLS(COLS), .MAX_LABELS(MAX_LABELS)) u_lk_sva (
    .clk(clk), .rst(rst), .st(st), .acc(acc), .need_find(need_find), .i_valid(i_valid), .i_ready(i_ready),
    .i_obst(i_obst), .do_union(do_union), .alloc_ok(alloc_ok), .full(full), .lf(lf), .l_left(l_left), .raw_u(raw_u),
    .D(D), .c_raw(c_raw), .c_root(c_root), .n_alloc(n_alloc), .u_lo(u_lo), .u_hi(u_hi),
    .mt_we(mt_we), .mt_re(mt_re), .ft_we(ft_we), .ft_re(ft_re), .lb_we(lb_we), .lb_re(lb_re), .l0_we(l0_we), .l0_re(l0_re),
    .mt_wa(mt_wa), .mt_wd(mt_wd), .mt_ra(mt_ra), .ft_wa(ft_wa), .ft_ra(ft_ra), .lb_wa(lb_wa), .lb_ra(lb_ra), .l0_ra(l0_ra),
    .f_cur(f_cur), .f_q(f_q), .f_dep(f_dep), .started(started), .pixdone(pixdone), .beat(beat),
    .o_valid(o_valid), .o_ready(o_ready), .o_last(o_last), .o_user(o_user), .o_data(o_data),
    .d_valid(d_valid), .d_ready(d_ready), .d_last(d_last), .d_data(d_data),
    .n_obst(n_obst), .dropped(dropped), .filt_pts(filt_pts), .n_obj(n_obj),
    .fl_two(fl_two), .p_fl2(p_fl2), .ph_wrap(ph_wrap), .cfg_dbg_en(cfg_dbg_en));

