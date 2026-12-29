// ccl_formal_rc: SymbiYosys harness for cca_core_rc (label recycling) in a small build: MAX_W=4, MAX_LABELS=4,
// LABEL_CAP=3 = floor((3*4+1)/4), i.e. exactly the live-label bound of docs/spec_rc.md 4 for frames of width <= 4.
// Clocked immediate assertions (Yosys 0.33 rejects concurrent SVA); they mirror tb/sva/ccl_sva_rc.sv. Internal
// state is observed through the `ifdef FORMAL output ports of cca_core_rc.
//
// Shadow label life cycle (registers, 4 labels): FREE -> ROOT (alloc) -> PEND (union hi) -> FREE (release at the
// row end, from the free-list slots [fp, fp+n)), ROOT -> FREE (complete). Shadow free-list RAM sFL from the FL
// write port.
//   R1  allocation only of FREE labels, from the free-list head; union operands live roots; completion of live roots
//   R2  released labels are exactly PENDING ones; live (shadow) + free (fp-rp) == LABEL_CAP; pending == wp-fp
//   R3  NO OVERFLOW: an allocation is never refused (LABEL_CAP >= bound), live <= floor((3W+1)/4)
//   R4  frame end: every label free again; records == marker blob_count; area conservation (sum of record areas
//       == foreground pixels accepted, MIN_AREA = 0); abort flag consistent
//   R5  record-port stability under back-pressure; no RAM read+write of the same address in one cycle
// Covers: label reused within a frame and that frame's marker reached; record emitted before the frame's last
// pixel; pending labels released at a row end (not the virtual row).
// Defines: WMAX/HMAX (frame bounds), FRAME_ANYCONST (one symbolic image per run), VALID_ONE, R_READY_ONE, NO_ABORT,
// FIX_W/FIX_H (fixed geometry), CHECK_R, COVER_R.
`default_nettype none

`ifndef WMAX
`define WMAX 4
`endif
`ifndef HMAX
`define HMAX 3
`endif

module ccl_formal_rc (
    input wire        clk,
    input wire        in_valid,
    input wire        in_bit,
    input wire        in_abort,
    input wire        in_r_ready,
    input wire [2:0]  in_w,
    input wire [2:0]  in_h
);
    localparam int MAX_W = 4;
    localparam int MAX_LABELS = 4;
    localparam int CAP = 3;
    localparam int LW = 2;
    localparam int XB = 2;
    localparam logic [4:0] S_PIX = 5'd0, S_UN1 = 5'd1, S_RE3 = 5'd18, S_EMIT = 5'd19, S_REND = 5'd20,
                           S_M0 = 5'd21, S_M1 = 5'd22, S_INIT = 5'd23, S_INIT2 = 5'd24;
    localparam logic [1:0] FREE = 2'd0, ROOT = 2'd1, PEND = 2'd2;

    reg init_done = 1'b0;
    always @(posedge clk) init_done <= 1'b1;
    wire rst = !init_done;

    // ------------------------------------------------------------------ frame environment
    reg  [2:0]  cfg_w, cfg_h;
    reg  [2:0]  gx, gy;
    reg         fopen, fwait, fabort;
`ifdef VALID_ONE
    wire        i_valid = 1'b1;
`else
    wire        i_valid = in_valid;
`endif
`ifdef FRAME_ANYCONST
    (* anyconst *) reg [`WMAX*`HMAX-1:0] img;
    wire        i_bit = img[gy * `WMAX + gx];
`else
    wire        i_bit = in_bit;
`endif
`ifdef NO_ABORT
    wire        i_abort = 1'b0;
`else
    wire        i_abort = in_abort;
`endif
`ifdef R_READY_ONE
    wire        r_ready = 1'b1;
`else
    wire        r_ready = in_r_ready;
`endif
    wire        i_eol = (gx == cfg_w - 3'd1);
    wire        i_eof = i_eol && (gy == cfg_h - 3'd1);

    wire        i_ready, r_valid, r_last, frame_done;
    wire [31:0] r_data;
    wire [31:0] st_blob_count, st_allocs, st_stall_cycles;
    wire [15:0] st_peak_live;
    wire        st_overflow, st_abort;

    wire [4:0]    f_st;
    wire [LW-1:0] f_A, f_B, f_C, f_D, f_rp, f_fp, f_wp, f_mark, f_fl_q, f_re_c, f_re_mt;
    wire          f_mt_we, f_mt_re, f_ft_we, f_ft_re, f_fl_we, f_fl_re, f_lb_we, f_lb_re;
    wire [LW-1:0] f_mt_wa, f_mt_wd, f_mt_ra, f_mt_q, f_ft_wa, f_ft_ra, f_fl_wa, f_fl_wd, f_fl_ra;
    wire [XB-1:0] f_lb_wa, f_lb_ra, f_y;
    wire          f_acc, f_acca, f_alloc, f_do_union, f_ovf_now, f_complete, f_vrow;
    wire          f_started, f_pixdone, f_overflow, f_aborted;
    wire [LW-1:0] f_f_cur, f_f_q, f_f_orig, f_u_lo, f_u_hi;

    cca_core_rc #(.MAX_W(MAX_W), .MAX_LABELS(MAX_LABELS), .LABEL_CAP(CAP)) dut (
        .clk(clk), .rst(rst),
        .i_valid(i_valid), .i_ready(i_ready), .i_bit(i_bit), .i_eol(i_eol), .i_eof(i_eof), .i_abort(i_abort),
        .cfg_w({13'd0, cfg_w}), .cfg_min_area(21'd0),
        .r_valid(r_valid), .r_data(r_data), .r_last(r_last), .r_ready(r_ready),
        .frame_done(frame_done), .st_blob_count(st_blob_count), .st_peak_live(st_peak_live), .st_allocs(st_allocs),
        .st_stall_cycles(st_stall_cycles), .st_overflow(st_overflow), .st_abort(st_abort),
        .f_st(f_st), .f_A(f_A), .f_B(f_B), .f_C(f_C), .f_D(f_D),
        .f_rp(f_rp), .f_fp(f_fp), .f_wp(f_wp), .f_mark(f_mark), .f_fl_q(f_fl_q), .f_re_c(f_re_c), .f_re_mt(f_re_mt),
        .f_mt_we(f_mt_we), .f_mt_re(f_mt_re), .f_ft_we(f_ft_we), .f_ft_re(f_ft_re), .f_fl_we(f_fl_we),
        .f_fl_re(f_fl_re), .f_lb_we(f_lb_we), .f_lb_re(f_lb_re),
        .f_mt_wa(f_mt_wa), .f_mt_wd(f_mt_wd), .f_mt_ra(f_mt_ra), .f_mt_q(f_mt_q), .f_ft_wa(f_ft_wa),
        .f_ft_ra(f_ft_ra), .f_fl_wa(f_fl_wa), .f_fl_wd(f_fl_wd), .f_fl_ra(f_fl_ra),
        .f_lb_wa(f_lb_wa), .f_lb_ra(f_lb_ra),
        .f_acc(f_acc), .f_acca(f_acca), .f_alloc(f_alloc), .f_do_union(f_do_union), .f_ovf_now(f_ovf_now),
        .f_complete(f_complete), .f_vrow(f_vrow),
        .f_started(f_started), .f_pixdone(f_pixdone), .f_overflow(f_overflow), .f_aborted(f_aborted),
        .f_f_cur(f_f_cur), .f_f_q(f_f_q), .f_f_orig(f_f_orig), .f_u_lo(f_u_lo), .f_u_hi(f_u_hi), .f_y(f_y));

    wire acc_pix   = i_valid && i_ready && !i_abort;
    wire acc_abort = i_valid && i_ready && i_abort;
    wire fstart    = (acc_pix || acc_abort) && !fopen && (!fwait || frame_done);
    wire rhs       = r_valid && r_ready;

    always @(*) begin
        assume (cfg_w >= 3'd1 && cfg_w <= 3'(`WMAX));
        assume (cfg_h >= 3'd1 && cfg_h <= 3'(`HMAX));
`ifdef FIX_W
        assume (cfg_w == 3'(`FIX_W));
`endif
`ifdef FIX_H
        assume (cfg_h == 3'(`FIX_H));
`endif
    end
    always @(posedge clk) begin
        if (rst) begin
            gx <= 3'd0; gy <= 3'd0; fopen <= 1'b0; fwait <= 1'b0; fabort <= 1'b0;
        end else begin
            if (!fopen && !fwait && !(acc_pix || acc_abort)) begin cfg_w <= in_w; cfg_h <= in_h; end
            if (frame_done) fwait <= 1'b0;
            if (fstart) fabort <= 1'b0;
            if (acc_abort) begin
                fabort <= 1'b1; fwait <= 1'b1; fopen <= 1'b0; gx <= 3'd0; gy <= 3'd0;
            end else if (acc_pix) begin
                if (i_eof) begin
                    fwait <= 1'b1; fopen <= 1'b0; gx <= 3'd0; gy <= 3'd0;
                end else begin
                    fopen <= 1'b1;
                    if (i_eol) begin gx <= 3'd0; gy <= gy + 3'd1; end
                    else gx <= gx + 3'd1;
                end
            end
        end
    end

    // ------------------------------------------------------------------ record-stream parser
    reg  [2:0]  rb;
    reg  [31:0] prev_beat;
    reg  [4:0]  area_sum, fg_cnt, rec_cnt;
    reg         p_rv_stall, past_valid;
    reg  [31:0] p_rdata;
    reg         p_rlast;
    always @(posedge clk) begin
        past_valid <= init_done;
        p_rv_stall <= r_valid && !r_ready;
        p_rdata    <= r_data;
        p_rlast    <= r_last;
        if (rst) begin
            rb <= 3'd0; area_sum <= '0; fg_cnt <= '0; rec_cnt <= '0;
        end else begin
            if (acc_pix && i_bit) fg_cnt <= fg_cnt + 5'd1;
            if (rhs) begin
                prev_beat <= r_data;
                if (r_last) begin
                    rb <= 3'd0; area_sum <= '0; fg_cnt <= '0; rec_cnt <= '0;
                end else if (f_st == S_EMIT) begin
                    rb <= (rb == 3'd4) ? 3'd0 : rb + 3'd1;
                    if (rb == 3'd2) area_sum <= area_sum + r_data[4:0];
                    if (rb == 3'd4) rec_cnt <= rec_cnt + 5'd1;
                end
            end
        end
    end

    // ------------------------------------------------------------------ shadow label life cycle
    reg [7:0]    lsv;                // ls(l) = lsv[2l +: 2]
    reg [7:0]    sflv;               // sFL(i) = sflv[2i +: 2]
    reg [3:0]    used_in_frame;      // allocated earlier in this frame
    reg          reuse_seen;         // a label was re-allocated in this frame after being freed
    wire [LW-1:0] tgt   = f_vrow ? f_wp : f_mark;
    wire [LW-1:0] rel_n = tgt - f_fp;
    wire          ev_union = (f_st == S_UN1);
    wire          ev_comp  = (f_st == S_RE3) && f_complete;
    wire          ev_rel   = (f_st == S_REND);
    wire [LW-1:0] n_free   = f_fp - f_rp;
    wire [2:0]    n_live   = 3'(CAP) - {1'b0, n_free};
    reg  [2:0]    nonfree, npend;
    integer i;
    reg [2:0] nf_next, np_next;
    always @(*) begin
        nf_next = 3'd0; np_next = 3'd0;
        for (i = 1; i < 4; i = i + 1) begin
            if (lsv[2*i +: 2] != FREE) nf_next = nf_next + 3'd1;
            if (lsv[2*i +: 2] == PEND) np_next = np_next + 3'd1;
        end
        nonfree = nf_next; npend = np_next;
    end
    function [2:0] bound3(input [2:0] w);
        bound3 = (w == 3'd1) ? 3'd1 : (w == 3'd2) ? 3'd1 : (w == 3'd3) ? 3'd2 : 3'd3;
    endfunction
    // released slot i (i < rel_n) holds sFL[fp+i]
    wire          rel0 = ev_rel && rel_n > 2'd0, rel1 = ev_rel && rel_n > 2'd1, rel2 = ev_rel && rel_n > 2'd2;
    function [1:0] ls(input [1:0] l);
        ls = lsv[2*l +: 2];
    endfunction
    function [1:0] sfl(input [1:0] a);
        sfl = sflv[2*a +: 2];
    endfunction
    wire [LW-1:0] rl0 = sfl(f_fp), rl1 = sfl(f_fp + 2'd1), rl2 = sfl(f_fp + 2'd2);

    always @(posedge clk) begin
        if (rst || f_st == S_INIT2) begin
            lsv <= 8'd0;
            used_in_frame <= 4'd0; reuse_seen <= 1'b0;
        end else begin
            if (f_alloc) begin
                lsv[2*f_fl_q +: 2] <= ROOT;
                used_in_frame[f_fl_q] <= 1'b1;
                if (used_in_frame[f_fl_q]) reuse_seen <= 1'b1;
            end
            if (ev_union) lsv[2*f_u_hi +: 2] <= PEND;
            if (ev_comp) lsv[2*f_re_c +: 2] <= FREE;
            if (rel0) lsv[2*rl0 +: 2] <= FREE;
            if (rel1) lsv[2*rl1 +: 2] <= FREE;
            if (rel2) lsv[2*rl2 +: 2] <= FREE;
            if (frame_done) begin used_in_frame <= 4'd0; reuse_seen <= 1'b0; end
        end
        if (f_fl_we) sflv[2*f_fl_wa +: 2] <= f_fl_wd;
    end
    reg emit_early;      // a record beat was handed over before the frame's last pixel was accepted
    always @(posedge clk)
        if (rst || frame_done) emit_early <= 1'b0;
        else if (rhs && f_st == S_EMIT && fopen) emit_early <= 1'b1;

`ifdef CHECK_R
    always @(posedge clk) if (init_done) begin
        // R1
        if (f_alloc) assert (ls(f_fl_q) == FREE && f_fl_q != 2'd0 && f_fl_q == sfl(f_rp));
        if (ev_union) assert (ls(f_u_hi) == ROOT && ls(f_u_lo) == ROOT && f_u_lo < f_u_hi && f_u_lo != 2'd0);
        if (ev_comp) assert (ls(f_re_c) == ROOT && f_re_c != 2'd0);
        // R2
        if (rel0) assert (ls(rl0) == PEND);
        if (rel1) assert (ls(rl1) == PEND && rl1 != rl0);
        if (rel2) assert (ls(rl2) == PEND && rl2 != rl0 && rl2 != rl1);
        if (f_st != S_INIT && f_st != S_INIT2) begin
            assert (nonfree == n_live);
            assert (npend == {1'b0, f_wp - f_fp});
        end
        // R3
        if (f_acc) assert (!f_ovf_now);
        assert (!f_overflow);
        if (f_st != S_INIT && f_st != S_INIT2) assert (n_live <= bound3(cfg_w) || !f_started);
        // R4
        if (rhs && r_last) begin
            assert (r_data[1] == fabort && r_data[0] == 1'b0);
            assert (prev_beat[31:24] == 8'hEF && prev_beat[15:0] == {11'd0, rec_cnt} && rb == 3'd0);
            if (!fabort) assert (nonfree == 3'd0 && area_sum == fg_cnt);
        end
        // R5
        if (past_valid && p_rv_stall) assert (r_valid && r_data == p_rdata && r_last == p_rlast);
        assert (!(f_mt_we && f_mt_re && f_mt_wa == f_mt_ra));
        assert (!(f_ft_we && f_ft_re && f_ft_wa == f_ft_ra));
        assert (!(f_fl_we && f_fl_re && f_fl_wa == f_fl_ra));
        assert (!(f_lb_we && f_lb_re && f_lb_wa == f_lb_ra));
        assert (acc_pix == (f_acc && !f_vrow) && acc_abort == f_acca);   // virtual-row pixels are internal
    end
`endif
`ifdef COVER_AS_ASSERT
    // the covers as safety targets for `abc bmc3` (sby cover mode only drives smtbmc/z3, too slow here):
    // a failing trace of assert(!c) is a witness for cover(c)
    always @(posedge clk) if (init_done) begin
`ifdef C_REUSE
        assert (!(reuse_seen && rhs && r_last && !fabort));
`endif
`ifdef C_EARLY
        assert (!(emit_early && rhs && r_last && !fabort));
`endif
`ifdef C_REL
        assert (!(ev_rel && rel_n != 2'd0 && !f_vrow));
`endif
    end
`endif
`ifdef COVER_R
    always @(posedge clk) if (init_done) begin
        cover (reuse_seen && rhs && r_last && !fabort);           // full frame with a label reused, marker sent
        cover (emit_early && rhs && r_last && !fabort);           // record streamed before the last pixel
        cover (ev_rel && rel_n != 2'd0 && !f_vrow);               // pending labels released after a row
    end
`endif
endmodule
`default_nettype wire
