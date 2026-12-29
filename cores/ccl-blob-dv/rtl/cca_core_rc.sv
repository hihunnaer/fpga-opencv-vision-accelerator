// cca_core_rc: single-pass union-find CCL (8-connectivity) with LABEL RECYCLING and streaming emission.
// Contract: docs/spec_rc.md (cost model mirrored by golden/ccl_model_rc.py). Derived from cca_core (v1):
// same labelling rule, window-of-roots, union by smaller root, first-hop compression, run flush, costs.
//
// What is new (docs/spec_rc.md 3):
//   * free-list deque FL (SDP RAM, MAX_LABELS entries, pointers rp <= fp <= mark <= wp, mod MAX_LABELS):
//       [rp, fp) free labels: allocation takes FL[rp] (= fl_q, the RAM's registered output), a completed root is
//                 pushed back at rp-1 (immediately reusable);
//       [fp, wp) pending labels: the hi label of every union is appended at wp; labels killed during row r are
//                 released (fp <= mark) at the end of row r+1, when no row-buffer entry or find path can reach them.
//   * candidate queue CQ (SDP RAM, ceil(MAX_W/2) entries): the root found at the start of every run of the
//     previous row (row prep finds + pixel finds on a run start) is queued during the row.
//   * row-end pass after every row (S_RE*): each queued root whose blob has no pixel in the row just finished is
//     complete: its record is emitted (if area >= MIN_AREA), FT[root] is cleared (duplicates see area 0) and the
//     label is pushed back onto the free list.
//   * after the last real row a virtual background row (generated internally, i_ready = 0) runs the same
//     machinery, so its row-end pass emits every remaining blob; then all pending labels are released and the
//     2-beat EOF marker is sent.
//   * INIT sweep after reset and after an abort: FL[i] = i+1 for i < LABEL_CAP (LABEL_CAP+1 cycles).
// Bound (docs/spec_rc.md 4): at most floor((3W+1)/4) labels are live at any time for a frame of width W, so
// MAX_LABELS-1 >= floor((3*MAX_W+1)/4) makes allocation failure impossible; it is still flagged (overflow) if
// a build is deliberately sized below the bound.
// All RAM writes are serialised by one FSM: never two write ports on any RAM.
module cca_core_rc #(
    parameter int MAX_W      = 1024,
    parameter int MAX_LABELS = 1024,
    parameter int LABEL_CAP  = MAX_LABELS - 1    // usable labels (1..LABEL_CAP); < MAX_LABELS
) (
    input  logic        clk,
    input  logic        rst,
    // pixel stream from morph_open3
    input  logic        i_valid,
    output logic        i_ready,
    input  logic        i_bit,
    input  logic        i_eol,
    input  logic        i_eof,
    input  logic        i_abort,
    // latched frame config
    input  logic [15:0] cfg_w,
    input  logic [20:0] cfg_min_area,
    // record stream (to FIFO)
    output logic        r_valid,
    output logic [31:0] r_data,
    output logic        r_last,
    input  logic        r_ready,
    // per-frame status (valid at frame_done)
    output logic        frame_done,
    output logic [31:0] st_blob_count,
    output logic [15:0] st_peak_live,
    output logic [31:0] st_allocs,
    output logic [31:0] st_stall_cycles,
    output logic        st_overflow,
    output logic        st_abort
`ifdef FORMAL
    // formal-only observation ports (Yosys 0.33 has no hierarchical references); no functional effect
    ,output logic [4:0]                    f_st
    ,output logic [$clog2(MAX_LABELS)-1:0] f_A, f_B, f_C, f_D
    ,output logic [$clog2(MAX_LABELS)-1:0] f_rp, f_fp, f_wp, f_mark, f_fl_q, f_re_c, f_re_mt
    ,output logic                          f_mt_we, f_mt_re, f_ft_we, f_ft_re, f_fl_we, f_fl_re, f_lb_we, f_lb_re
    ,output logic [$clog2(MAX_LABELS)-1:0] f_mt_wa, f_mt_wd, f_mt_ra, f_mt_q, f_ft_wa, f_ft_ra, f_fl_wa, f_fl_wd, f_fl_ra
    ,output logic [$clog2(MAX_W)-1:0]      f_lb_wa, f_lb_ra
    ,output logic                          f_acc, f_acca, f_alloc, f_do_union, f_ovf_now, f_complete, f_vrow
    ,output logic                          f_started, f_pixdone, f_overflow, f_aborted
    ,output logic [$clog2(MAX_LABELS)-1:0] f_f_cur, f_f_q, f_f_orig, f_u_lo, f_u_hi
    ,output logic [$clog2(MAX_W)-1:0]      f_y
`endif
);
    localparam int LW = $clog2(MAX_LABELS);
    localparam int XB = $clog2(MAX_W);
    localparam int AB = 2 * XB + 1;
    localparam int SB = 3 * XB;
    localparam int FW = AB + 4 * XB + 2 * SB;
    localparam int O_SY = 0;
    localparam int O_SX = SB;
    localparam int O_YMAX = 2 * SB;
    localparam int O_YMIN = 2 * SB + XB;
    localparam int O_XMAX = 2 * SB + 2 * XB;
    localparam int O_XMIN = 2 * SB + 3 * XB;
    localparam int O_AREA = 2 * SB + 4 * XB;
    localparam int CQD = (MAX_W + 1) / 2;            // max runs in one row
    localparam int CQA = (CQD > 1) ? $clog2(CQD) : 1;
    localparam int CQN = $clog2(CQD + 1);
    localparam logic [LW-1:0] CAP = LW'(LABEL_CAP);

    // ------------------------------------------------------------------ feature merge (as v1)
    function automatic [FW-1:0] ft_merge(input [FW-1:0] a, input [FW-1:0] b);
        logic [XB-1:0] xmn, xmx, ymn, ymx;
        begin
            xmn = (a[O_XMIN +: XB] < b[O_XMIN +: XB]) ? a[O_XMIN +: XB] : b[O_XMIN +: XB];
            xmx = (a[O_XMAX +: XB] > b[O_XMAX +: XB]) ? a[O_XMAX +: XB] : b[O_XMAX +: XB];
            ymn = (a[O_YMIN +: XB] < b[O_YMIN +: XB]) ? a[O_YMIN +: XB] : b[O_YMIN +: XB];
            ymx = (a[O_YMAX +: XB] > b[O_YMAX +: XB]) ? a[O_YMAX +: XB] : b[O_YMAX +: XB];
            if (a[O_AREA +: AB] == '0)
                ft_merge = b;
            else if (b[O_AREA +: AB] == '0)
                ft_merge = a;
            else
                ft_merge = {a[O_AREA +: AB] + b[O_AREA +: AB], xmn, xmx, ymn, ymx,
                            a[O_SX +: SB] + b[O_SX +: SB], a[O_SY +: SB] + b[O_SY +: SB]};
        end
    endfunction

    // ------------------------------------------------------------------ RAMs
    logic           lb_we, lb_re;
    logic [XB-1:0]  lb_wa, lb_ra;
    logic [LW-1:0]  lb_wd, lb_q;
    logic           mt_we, mt_re;
    logic [LW-1:0]  mt_wa, mt_ra, mt_wd, mt_q;
    logic           ft_we, ft_re;
    logic [LW-1:0]  ft_wa, ft_ra;
    logic [FW-1:0]  ft_wd, ft_q;
    logic           fl_we, fl_re;
    logic [LW-1:0]  fl_wa, fl_ra, fl_wd, fl_q;
    logic           cq_we, cq_re;
    logic [CQA-1:0] cq_wa, cq_ra;
    logic [LW-1:0]  cq_wd, cq_q;

    sdp_ram #(.DW(LW), .DEPTH(MAX_W)) u_lb (
        .clk(clk), .we(lb_we), .wa(lb_wa), .wd(lb_wd), .re(lb_re), .ra(lb_ra), .rd(lb_q));
    sdp_ram #(.DW(LW), .DEPTH(MAX_LABELS)) u_mt (
        .clk(clk), .we(mt_we), .wa(mt_wa), .wd(mt_wd), .re(mt_re), .ra(mt_ra), .rd(mt_q));
    sdp_ram #(.DW(FW), .DEPTH(MAX_LABELS)) u_ft (
        .clk(clk), .we(ft_we), .wa(ft_wa), .wd(ft_wd), .re(ft_re), .ra(ft_ra), .rd(ft_q));
    sdp_ram #(.DW(LW), .DEPTH(MAX_LABELS)) u_fl (
        .clk(clk), .we(fl_we), .wa(fl_wa), .wd(fl_wd), .re(fl_re), .ra(fl_ra), .rd(fl_q));
    sdp_ram #(.DW(LW), .DEPTH(CQD), .AW(CQA)) u_cq (
        .clk(clk), .we(cq_we), .wa(cq_wa), .wd(cq_wd), .re(cq_re), .ra(cq_ra), .rd(cq_q));

    // ------------------------------------------------------------------ state
    localparam logic [4:0] S_PIX = 5'd0, S_UN1 = 5'd1, S_UN2 = 5'd2, S_UN3 = 5'd3, S_UN4 = 5'd4,
                           S_FL1 = 5'd5, S_FL2 = 5'd6, S_FL3 = 5'd7, S_FRD = 5'd8, S_FCH1 = 5'd9,
                           S_FCHK = 5'd10, S_PR0 = 5'd11, S_PR1 = 5'd12, S_PR2 = 5'd13, S_PR3 = 5'd14,
                           S_RE0 = 5'd15, S_RE1 = 5'd16, S_RE2 = 5'd17, S_RE3 = 5'd18, S_EMIT = 5'd19,
                           S_REND = 5'd20, S_M0 = 5'd21, S_M1 = 5'd22, S_INIT = 5'd23, S_INIT2 = 5'd24;
    logic [4:0]    st;
    logic [XB-1:0] x, y, y_fin;   // y_fin: row index of the row whose row-end pass runs
    logic [LW-1:0] A, B, C, D, rawC, rawB;
    logic [LW-1:0] lbr;           // registered LB[x+2] (raw C' of the next pixel)
    logic          overflow, aborted, vrow, veol;
    // free-list deque
    logic [LW-1:0] rp, fp, wp, mark, init_cnt;
    logic          fl_empty;      // registered (rp == fp)
    // candidate queue / row-end pass
    logic [CQN-1:0] cq_n, ri;
    logic           f_push;       // current find pushes its root into CQ (run start in the previous row)
    logic           re_last;
    logic [LW-1:0]  re_c, re_mt;
    logic [FW-1:0]  feat;         // FT word of the candidate, registered (decision and record beats)
    logic [2:0]     beat;
    // current run
    logic          run_act;
    localparam int RA = XB + 1;
    localparam int RS = 2 * XB;
    logic [RA-1:0] run_area;
    logic [XB-1:0] run_xmin, run_xmax, run_y;
    logic [RS-1:0] run_sx, run_sy;
    // pending micro-ops
    logic          p_find, p_eol, p_eof;
    logic [LW-1:0] u_lo, u_hi, fl_root;
    logic [FW-1:0] u_hiq, u_loq;
    // find unit
    logic [LW-1:0] f_cur, f_orig, f_q;
    logic [1:0]    f_dep;
    logic          f_tgtB, prep_needC;
    // stall accounting / per-frame counters
    logic          started, pixdone;
    logic [31:0]   stall_cnt, blob_cnt, alloc_cnt;
    logic [LW-1:0] peak;
    logic [7:0]    frame_id;

    // ------------------------------------------------------------------ accept-cycle logic
    wire           in_pix = (st == S_PIX);
    wire           acc  = in_pix && (vrow || (i_valid && !i_abort));   // pixel accept (real or virtual)
    wire           acca = in_pix && !vrow && i_valid && i_abort;       // abort accept
    wire           fg   = !vrow && i_bit;
    wire           eol  = vrow ? veol : i_eol;
    wire           eof  = !vrow && i_eof;
    wire [LW-1:0]  X    = (D != '0) ? D : A;
    wire [LW-1:0]  Lpre = (D != '0) ? D : (A != '0) ? A : (B != '0) ? B : C;
    wire           need_alloc = fg && (Lpre == '0);
    wire           alloc_ok   = need_alloc && !fl_empty;
    wire           ovf_now    = need_alloc && fl_empty;
    wire           do_union   = fg && (X != '0) && (C != '0) && (C != X);
    wire [LW-1:0]  lo = (X < C) ? X : C;
    wire [LW-1:0]  hi = (X < C) ? C : X;
    wire [LW-1:0]  Lf = do_union ? lo : !fg ? '0 : alloc_ok ? fl_q : Lpre;
    wire           labeled  = fg && ((Lpre != '0) || !fl_empty);
    wire           flush_now = (!labeled && run_act) || (labeled && eol);
    wire [16:0]    x17 = {{(17-XB){1'b0}}, x};
    wire           y0 = (y == '0) && !vrow;     // the virtual row reads the row buffer even if y wrapped
    wire [LW-1:0]  rawN = (!y0 && (x17 + 17'd2 < {1'b0, cfg_w})) ? lbr : '0;
    wire           find_next = !eol && (rawN != '0) && (rawN != rawC);
    wire           push_next = find_next && (rawC == '0);    // raw upper label starts a run

    // live labels = allocated and not free = LABEL_CAP - (fp - rp)
    wire [LW-1:0]  n_free = fp - rp;
    wire [LW-1:0]  n_live = CAP - n_free;

    // row-end decision on registered data
    wire [AB-1:0]  re_area = feat[O_AREA +: AB];
    wire           complete = (re_mt == re_c) && (re_area != '0) && (vrow || (feat[O_YMAX +: XB] != y_fin));
    wire           re_emit  = complete && ({{(32-AB){1'b0}}, re_area} >= {11'd0, cfg_min_area});

    function automatic [4:0] after_flush(input pe, input pf);
        after_flush = pe ? S_RE0 : pf ? S_FRD : S_PIX;
    endfunction

    assign i_ready = in_pix && !vrow;

    // ------------------------------------------------------------------ record stream
    wire [XB-1:0] f_xmin = feat[O_XMIN +: XB];
    wire [XB-1:0] f_xmax = feat[O_XMAX +: XB];
    wire [XB-1:0] f_ymin = feat[O_YMIN +: XB];
    wire [XB-1:0] f_ymax = feat[O_YMAX +: XB];
    wire [XB:0]   f_w1 = {1'b0, f_xmax} - {1'b0, f_xmin} + 1'b1;
    wire [XB:0]   f_h1 = {1'b0, f_ymax} - {1'b0, f_ymin} + 1'b1;
    wire [15:0]   bc16 = (blob_cnt[31:16] != '0) ? 16'hFFFF : blob_cnt[15:0];   // saturating marker field
    always_comb begin
        r_valid = 1'b0; r_last = 1'b0; r_data = 32'd0;
        case (st)
            S_EMIT: begin
                r_valid = 1'b1;
                case (beat)
                    3'd0: r_data = {{(16-XB){1'b0}}, f_ymin, {(16-XB){1'b0}}, f_xmin};
                    3'd1: r_data = {{(15-XB){1'b0}}, f_h1, {(15-XB){1'b0}}, f_w1};
                    3'd2: r_data = {{(32-AB){1'b0}}, feat[O_AREA +: AB]};
                    3'd3: r_data = {{(32-SB){1'b0}}, feat[O_SX +: SB]};
                    default: r_data = {{(32-SB){1'b0}}, feat[O_SY +: SB]};
                endcase
            end
            S_M0: begin
                r_valid = 1'b1;
                r_data = {8'hEF, frame_id, bc16};
            end
            S_M1: begin
                r_valid = 1'b1; r_last = 1'b1;
                r_data = {{(16-LW){1'b0}}, peak, 14'd0, aborted, overflow};
            end
            default: ;
        endcase
    end

    // ------------------------------------------------------------------ RAM port control
    wire [FW-1:0] run_feat = {{(AB-RA){1'b0}}, run_area, run_xmin, run_xmax, run_y, run_y,
                              {(SB-RS){1'b0}}, run_sx, {(SB-RS){1'b0}}, run_sy};
    always_comb begin
        lb_we = 1'b0; lb_wa = x; lb_wd = Lf;
        lb_re = 1'b0; lb_ra = x + XB'(4);
        mt_we = 1'b0; mt_wa = '0; mt_wd = '0; mt_re = 1'b0; mt_ra = '0;
        ft_we = 1'b0; ft_wa = '0; ft_wd = '0; ft_re = 1'b0; ft_ra = '0;
        fl_we = 1'b0; fl_wa = wp; fl_wd = u_hi; fl_re = 1'b0; fl_ra = rp + 1'b1;
        cq_we = 1'b0; cq_wa = cq_n[CQA-1:0]; cq_wd = f_cur; cq_re = 1'b0; cq_ra = '0;
        case (st)
            S_PIX: begin
                mt_wa = fl_q; mt_wd = fl_q;
                ft_wa = fl_q; ft_wd = '0;
                lb_we = acc;
                lb_re = acc && (x17 + 17'd4 < {1'b0, cfg_w});
                mt_we = acc && alloc_ok;
                ft_we = acc && alloc_ok;
                fl_re = acc && alloc_ok;            // prefetch the next free label (FL[rp+1])
            end
            S_UN1: begin
                mt_we = 1'b1; mt_wa = u_hi; mt_wd = u_lo;
                ft_re = 1'b1; ft_ra = u_hi;
                fl_we = 1'b1;                       // pending: FL[wp] = hi
            end
            S_UN2: begin
                ft_re = 1'b1; ft_ra = u_lo;
            end
            S_UN4: begin
                ft_we = 1'b1; ft_wa = u_lo; ft_wd = ft_merge(u_loq, u_hiq);
            end
            S_FL1: begin
                ft_re = 1'b1; ft_ra = fl_root;
            end
            S_FL3: begin
                ft_we = 1'b1; ft_wa = fl_root; ft_wd = ft_merge(u_loq, run_feat);
            end
            S_FRD: begin
                mt_re = 1'b1; mt_ra = f_cur;
            end
            S_FCH1: begin
                mt_re = 1'b1; mt_ra = mt_q;
            end
            S_FCHK: begin
                if (f_q == f_cur) begin
                    if (f_dep[1]) begin
                        mt_we = 1'b1; mt_wa = f_orig; mt_wd = f_cur;   // first-hop compression (depth >= 2)
                    end
                    cq_we = f_push;                                    // candidate: root of a previous-row run
                end else begin
                    mt_re = 1'b1; mt_ra = mt_q;
                end
            end
            S_PR0: begin lb_re = 1'b1; lb_ra = '0; end
            S_PR1: begin lb_re = 1'b1; lb_ra = {{(XB-1){1'b0}}, 1'b1}; end
            S_PR2: begin lb_re = (cfg_w > 16'd2); lb_ra = {{(XB-2){1'b0}}, 2'd2}; end
            S_PR3: begin lb_re = (cfg_w > 16'd3); lb_ra = {{(XB-2){1'b0}}, 2'd3}; end
            S_RE0: begin
                cq_re = (cq_n != '0); cq_ra = '0;
            end
            S_RE1: begin
                // candidate address straight from the CQ output register; prefetch the next candidate
                mt_re = 1'b1; mt_ra = cq_q;
                ft_re = 1'b1; ft_ra = cq_q;
                cq_re = (ri + 1'b1 != cq_n); cq_ra = CQA'(ri + 1'b1);
            end
            S_RE3: begin
                // complete: clear FT[c] (a duplicate candidate then sees area 0), push c at the free-list head
                ft_we = complete; ft_wa = re_c; ft_wd = '0;
                fl_we = complete; fl_wa = rp - 1'b1; fl_wd = re_c;
            end
            S_REND: begin
                fl_re = 1'b1; fl_ra = rp;            // refresh the free-list head (fl_q == FL[rp])
            end
            S_INIT: begin
                fl_we = 1'b1; fl_wa = init_cnt; fl_wd = init_cnt + 1'b1;
            end
            S_INIT2: begin
                fl_re = 1'b1; fl_ra = '0;
            end
            default: ;
        endcase
    end

    // ------------------------------------------------------------------ sequential
    wire pr3_needC = (rawC != '0) && (rawC != rawB);

    always_ff @(posedge clk) begin
        frame_done <= 1'b0;
        if (rst) begin
            st <= S_INIT; init_cnt <= '0;
            x <= '0; y <= '0; y_fin <= '0; A <= '0; B <= '0; C <= '0; D <= '0; rawC <= '0; rawB <= '0; lbr <= '0;
            overflow <= 1'b0; aborted <= 1'b0; vrow <= 1'b0; veol <= 1'b0; run_act <= 1'b0;
            rp <= '0; fp <= CAP; wp <= CAP; mark <= CAP; fl_empty <= 1'b1;   // FL contents written by S_INIT
            cq_n <= '0; ri <= '0; f_push <= 1'b0; re_last <= 1'b0; re_c <= '0; re_mt <= '0; feat <= '0; beat <= '0;
            run_area <= '0; run_xmin <= '0; run_xmax <= '0; run_y <= '0; run_sx <= '0; run_sy <= '0;
            p_find <= 1'b0; p_eol <= 1'b0; p_eof <= 1'b0;
            u_lo <= '0; u_hi <= '0; fl_root <= '0; u_hiq <= '0; u_loq <= '0;
            f_cur <= '0; f_orig <= '0; f_q <= '0; f_dep <= '0; f_tgtB <= 1'b0; prep_needC <= 1'b0;
            started <= 1'b0; pixdone <= 1'b0; stall_cnt <= '0; blob_cnt <= '0; alloc_cnt <= '0; peak <= '0;
            frame_id <= '0;
            st_blob_count <= '0; st_peak_live <= '0; st_allocs <= '0; st_stall_cycles <= '0;
            st_overflow <= 1'b0; st_abort <= 1'b0;
        end else begin
            // intrinsic stall accounting: not ready strictly between first and last pixel accept, excluding
            // cycles in which a record beat waits for r_ready (back-pressure)
            if (started && !pixdone && st != S_PIX && !(st == S_EMIT && !r_ready)) stall_cnt <= stall_cnt + 1'b1;
            if (n_live > peak) peak <= n_live;

            case (st)
                // -------------------------------------------------- pixel accept (real or virtual)
                S_PIX: begin
                    if (acca) begin
                        aborted <= 1'b1; pixdone <= 1'b1;
                        // drop the frame: every label free again (FL rewritten by S_INIT)
                        rp <= '0; fp <= CAP; wp <= CAP; mark <= CAP; fl_empty <= 1'b1;
                        init_cnt <= '0; st <= S_INIT;
                    end else if (acc) begin
                        if (!vrow) started <= 1'b1;
                        if (eof) pixdone <= 1'b1;
                        if (alloc_ok) begin
                            rp <= rp + 1'b1;
                            fl_empty <= (rp + 1'b1 == fp);
                            alloc_cnt <= alloc_cnt + 1'b1;
                        end
                        if (ovf_now) overflow <= 1'b1;
                        if (labeled) begin
                            if (run_act) begin
                                run_area <= run_area + 1'b1;
                                run_xmax <= x;
                                run_sx <= run_sx + {{(RS-XB){1'b0}}, x};
                                run_sy <= run_sy + {{(RS-XB){1'b0}}, y};
                            end else begin
                                run_area <= {{(RA-1){1'b0}}, 1'b1};
                                run_xmin <= x; run_xmax <= x; run_y <= y;
                                run_sx <= {{(RS-XB){1'b0}}, x};
                                run_sy <= {{(RS-XB){1'b0}}, y};
                            end
                        end
                        run_act <= labeled && !eol;
                        fl_root <= labeled ? Lf : D;
                        u_lo <= lo; u_hi <= hi;
                        p_eol   <= eol;
                        p_eof   <= eof;
                        p_find  <= find_next;
                        f_push  <= push_next;
                        lbr     <= lb_q;
                        f_cur   <= rawN; f_orig <= rawN; f_dep <= '0; f_tgtB <= 1'b0;
                        veol    <= (x17 + 17'd2 == {1'b0, cfg_w});
                        if (eol) begin
                            x <= '0; y <= y + 1'b1; y_fin <= y;
                            A <= '0; B <= '0; C <= '0; D <= '0; rawC <= '0;
                        end else begin
                            x <= x + 1'b1;
                            // union => B == 0 (B non-zero is 8-adjacent to A, C and D): A' = B, B' = union ? lo : C
                            A <= B;
                            B <= do_union ? lo : C;
                            D <= Lf;
                            rawC <= rawN;
                            C <= (rawN == '0) ? '0 : (rawN == rawC) ? (do_union ? lo : C) : '0;
                        end
                        if (do_union)       st <= S_UN1;
                        else if (flush_now) st <= S_FL1;
                        else                st <= after_flush(eol, find_next);
                    end
                end
                // -------------------------------------------------- union (4 cycles; hi appended to the pending list)
                S_UN1: begin wp <= wp + 1'b1; st <= S_UN2; end
                S_UN2: begin u_hiq <= ft_q; st <= S_UN3; end
                S_UN3: begin u_loq <= ft_q; st <= S_UN4; end
                S_UN4: st <= p_find ? S_FRD : S_PIX;     // never on an EOL pixel (SVA a_rc_no_union_eol)
                // -------------------------------------------------- flush (3 cycles)
                S_FL1: st <= S_FL2;
                S_FL2: begin u_loq <= ft_q; st <= S_FL3; end
                S_FL3: st <= after_flush(p_eol, p_find);
                // -------------------------------------------------- find (depth+3 cycles)
                S_FRD: st <= S_FCH1;
                S_FCH1: begin f_q <= mt_q; st <= S_FCHK; end
                S_FCHK: begin
                    if (f_q == f_cur) begin
                        if (f_push) cq_n <= cq_n + 1'b1;
                        if (f_tgtB) begin
                            B <= f_cur;
                            if (rawC == rawB) C <= f_cur;
                            if (prep_needC) begin
                                f_cur <= rawC; f_orig <= rawC; f_dep <= '0; f_tgtB <= 1'b0;
                                f_push <= 1'b0;          // rawB != 0: position 1 continues the run of position 0
                                st <= S_FRD;
                            end else st <= S_PIX;
                        end else begin
                            C <= f_cur;
                            st <= S_PIX;
                        end
                    end else begin
                        f_cur <= f_q;
                        f_q   <= mt_q;
                        if (f_dep != 2'd3) f_dep <= f_dep + 1'b1;
                    end
                end
                // -------------------------------------------------- row prep (4 cycles + finds)
                S_PR0: st <= S_PR1;
                S_PR1: begin rawB <= lb_q; st <= S_PR2; end
                S_PR2: begin rawC <= (cfg_w > 16'd1) ? lb_q : '0; st <= S_PR3; end
                S_PR3: begin
                    lbr <= lb_q;
                    prep_needC <= pr3_needC;
                    if (rawB != '0) begin
                        f_cur <= rawB; f_orig <= rawB; f_dep <= '0; f_tgtB <= 1'b1; f_push <= 1'b1;
                        st <= S_FRD;
                    end else if (pr3_needC) begin
                        f_cur <= rawC; f_orig <= rawC; f_dep <= '0; f_tgtB <= 1'b0; f_push <= 1'b1;
                        st <= S_FRD;
                    end else st <= S_PIX;
                end
                // -------------------------------------------------- row-end pass (2 + 3/candidate + 5/record)
                S_RE0: begin
                    ri <= '0;
                    st <= (cq_n == '0) ? S_REND : S_RE1;
                end
                S_RE1: begin
                    re_c <= cq_q; re_last <= (ri + 1'b1 == cq_n);
                    st <= S_RE2;
                end
                S_RE2: begin re_mt <= mt_q; feat <= ft_q; st <= S_RE3; end
                S_RE3: begin
                    ri <= ri + 1'b1;
                    if (complete) begin
                        rp <= rp - 1'b1;
                        fl_empty <= 1'b0;
                    end
                    if (re_emit) begin
                        blob_cnt <= blob_cnt + 1'b1;
                        beat <= '0; st <= S_EMIT;
                    end else st <= re_last ? S_REND : S_RE1;
                end
                S_EMIT: if (r_ready) begin
                    if (beat == 3'd4) st <= re_last ? S_REND : S_RE1;
                    else beat <= beat + 1'b1;
                end
                S_REND: begin
                    // release the labels killed in the row before the finished one (fp <= mark); at the end of
                    // the virtual row release everything (fp <= wp)
                    fp <= vrow ? wp : mark;
                    fl_empty <= (rp == (vrow ? wp : mark));
                    mark <= wp;
                    cq_n <= '0;
                    veol <= (cfg_w == 16'd1);
                    if (vrow) st <= S_M0;
                    else begin
                        if (p_eof) vrow <= 1'b1;
                        st <= S_PR0;
                    end
                end
                // -------------------------------------------------- EOF marker
                S_M0: if (r_ready) st <= S_M1;
                S_M1: if (r_ready) begin
                    frame_done      <= 1'b1;
                    st_blob_count   <= blob_cnt;
                    st_peak_live    <= {{(16-LW){1'b0}}, peak};
                    st_allocs       <= alloc_cnt;
                    st_stall_cycles <= stall_cnt;
                    st_overflow     <= overflow;
                    st_abort        <= aborted;
                    frame_id        <= frame_id + 1'b1;
                    st <= S_PIX;
                    x <= '0; y <= '0; A <= '0; B <= '0; C <= '0; D <= '0; rawC <= '0; rawB <= '0;
                    overflow <= 1'b0; aborted <= 1'b0; vrow <= 1'b0; run_act <= 1'b0;
                    started <= 1'b0; pixdone <= 1'b0; stall_cnt <= '0; blob_cnt <= '0; alloc_cnt <= '0;
                    peak <= n_live;
                    p_find <= 1'b0; p_eol <= 1'b0; p_eof <= 1'b0; cq_n <= '0;
                end
                // -------------------------------------------------- free-list (re)initialisation
                S_INIT: begin
                    init_cnt <= init_cnt + 1'b1;
                    if (init_cnt == CAP - 1'b1) st <= S_INIT2;
                end
                S_INIT2: begin
                    fl_empty <= 1'b0;
                    cq_n <= '0; vrow <= 1'b0; run_act <= 1'b0;
                    x <= '0; y <= '0; A <= '0; B <= '0; C <= '0; D <= '0; rawC <= '0; rawB <= '0;
                    st <= aborted ? S_M0 : S_PIX;
                end
                /* verilator coverage_off */
                default: st <= S_PIX;   // unreachable: all 25 states decoded
                /* verilator coverage_on */
            endcase
        end
    end

`ifdef FORMAL
    assign f_st = st;
    assign f_A = A; assign f_B = B; assign f_C = C; assign f_D = D;
    assign f_rp = rp; assign f_fp = fp; assign f_wp = wp; assign f_mark = mark; assign f_fl_q = fl_q;
    assign f_re_c = re_c; assign f_re_mt = re_mt;
    assign f_mt_we = mt_we; assign f_mt_re = mt_re; assign f_ft_we = ft_we; assign f_ft_re = ft_re;
    assign f_fl_we = fl_we; assign f_fl_re = fl_re; assign f_lb_we = lb_we; assign f_lb_re = lb_re;
    assign f_mt_wa = mt_wa; assign f_mt_wd = mt_wd; assign f_mt_ra = mt_ra; assign f_mt_q = mt_q;
    assign f_ft_wa = ft_wa; assign f_ft_ra = ft_ra; assign f_fl_wa = fl_wa; assign f_fl_wd = fl_wd; assign f_fl_ra = fl_ra;
    assign f_lb_wa = lb_wa; assign f_lb_ra = lb_ra;
    assign f_acc = acc; assign f_acca = acca; assign f_alloc = acc && alloc_ok; assign f_do_union = do_union;
    assign f_ovf_now = acc && ovf_now; assign f_complete = (st == S_RE3) && complete; assign f_vrow = vrow;
    assign f_started = started; assign f_pixdone = pixdone; assign f_overflow = overflow; assign f_aborted = aborted;
    assign f_f_cur = f_cur; assign f_f_q = f_q; assign f_f_orig = f_orig; assign f_u_lo = u_lo; assign f_u_hi = u_hi;
    assign f_y = y_fin;
`endif
endmodule
