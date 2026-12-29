// cca_link_core: single-pass union-find CCL over a LINK graph (4-neighbour: left, up) with 3D feature records,
// azimuth-wrap merge pass, EOF scan, debug stream (provisional labels + parent-table dump) and footer.
// Contract: docs/spec_v2.md 6-7; bit-exact model: golden/rimg_model.py (Core).
//
// Design choice (b) of the v2.0 plan: a NEW core that copies the verified structure of cca_core / cca_core_rc
// (union by smaller root, first-hop path compression, run accumulation + flush, the same union/flush/find
// micro-op sequences and costs, SDP RAMs with all writes serialised by one FSM) instead of parameterising the
// v1 core. Reasons (README "v2.0 design choice"): the v1 core is 8-connected binary CCL, which is not the
// link=1 instance of a 4-neighbour link core; the window-of-roots logic, the feature record and the EOF
// behaviour all differ; and the v1.x gates stay untouched.
//
// Stream geometry: row = one azimuth column (x = ring 0..RINGS-1, TLAST at RINGS-1), COLS rows per frame.
// Per pixel the front end supplies {obst, link_left, link_up, link_wrap}; the core unions only along links.
//   label: left = (x>0 && ll) ? D : 0, up = (y>0 && lu && LB[x]!=0) ? root(LB[x]) : 0
//          both non-zero and different -> union (MT[hi]=lo, FT[lo]=merge), label lo; else the non-zero one;
//          else allocate the next label (MT[L]=L, FT[L]=0); if the 1..MAX_LABELS-1 labels are exhausted the pixel
//          is DROPPED (label 0, no features, no links through it; footer counts it, overflow flag set).
//   root(LB[x]) comes from a one-entry cache (raw -> root); a miss triggers a find BEFORE the pixel is accepted
//   (the pixel is presented and waits, i_ready = 0). Every union involves the cached root, which is updated,
//   so the cache never holds a stale root.
//   run: consecutive left-linked pixels of a row accumulate into a run record; the run is flushed into FT[root]
//   when it ends (3-cycle read-modify-write).
// End of frame: wrap pass (x = 0..RINGS-1: union root(LB0[x]) and root(LB[x]) if the last column's pixel has
// link_wrap), parent-table dump on the debug stream (if enabled), scan l = 1..n_alloc emitting every root with
// count >= N_MIN as 8 beats (TLAST on beat 7), footer (8 beats, TUSER = 1, TLAST on beat 7).
module cca_link_core #(
    parameter int RINGS      = 32,
    parameter int COLS       = 1024,
    parameter int MAX_LABELS = 1024
) (
    input  logic               clk,
    input  logic               rst,
    // pixel stream from rimg_fe
    input  logic               i_valid,
    output logic               i_ready,
    input  logic               i_obst,
    input  logic               i_ll,
    input  logic               i_lu,
    input  logic               i_lw,
    input  logic [1:0]         i_cls,
    input  logic signed [15:0] i_px,
    input  logic signed [15:0] i_py,
    input  logic signed [15:0] i_pz,
    // frame config (latched by the top at frame start)
    input  logic [19:0]        cfg_n_min,
    input  logic               cfg_dbg_en,
    // object stream
    output logic               o_valid,
    input  logic               o_ready,
    output logic [31:0]        o_data,
    output logic               o_last,
    output logic               o_user,
    // debug stream
    output logic               d_valid,
    input  logic               d_ready,
    output logic [31:0]        d_data,
    output logic               d_last,
    // status
    output logic               frame_done,
    output logic [15:0]        st_n_obj,
    output logic [15:0]        st_n_alloc,
    output logic [31:0]        st_stall,
    output logic               st_overflow
`ifdef FORMAL
    ,output logic [4:0]                    f_st
    ,output logic                          f_acc, f_union, f_alloc, f_drop, f_started, f_pixdone
    ,output logic [$clog2(MAX_LABELS)-1:0] f_lf, f_u_lo, f_u_hi, f_D, f_c_raw, f_c_root, f_n_alloc
    ,output logic                          f_mt_we, f_mt_re, f_ft_we, f_ft_re
    ,output logic [$clog2(MAX_LABELS)-1:0] f_mt_wa, f_mt_wd, f_mt_ra, f_ft_wa, f_ft_ra
    ,output logic [31:0]                   f_n_obst, f_dropped, f_filt_pts
    ,output logic [19:0]                   f_cnt_q
`endif
);
    localparam int LW = $clog2(MAX_LABELS);
    localparam int XB = (RINGS > 1) ? $clog2(RINGS) : 1;
    localparam int YB = (COLS > 1) ? $clog2(COLS) : 1;
    localparam int CW = $clog2(RINGS * COLS + 1);
    // FT record, LSB first: sz, sy, sx (s32), zmax, zmin, ymax, ymin, xmax, xmin (s16), cmax, cmin (YB),
    // rmax, rmin (XB), cnt (CW)
    localparam int O_SZ = 0, O_SY = 32, O_SX = 64, O_ZMAX = 96, O_ZMIN = 112, O_YMAX = 128, O_YMIN = 144,
                   O_XMAX = 160, O_XMIN = 176, O_CMAX = 192, O_CMIN = 192 + YB, O_RMAX = 192 + 2 * YB,
                   O_RMIN = 192 + 2 * YB + XB, O_CNT = 192 + 2 * YB + 2 * XB;
    localparam int FW = O_CNT + CW;
    localparam logic [LW-1:0] LMAX = LW'(MAX_LABELS - 1);

    function automatic [FW-1:0] ft_merge(input [FW-1:0] a, input [FW-1:0] b);
        logic [FW-1:0] m;
        begin
            m = '0;
            m[O_CNT +: CW] = a[O_CNT +: CW] + b[O_CNT +: CW];
            m[O_RMIN +: XB] = (a[O_RMIN +: XB] < b[O_RMIN +: XB]) ? a[O_RMIN +: XB] : b[O_RMIN +: XB];
            m[O_RMAX +: XB] = (a[O_RMAX +: XB] > b[O_RMAX +: XB]) ? a[O_RMAX +: XB] : b[O_RMAX +: XB];
            m[O_CMIN +: YB] = (a[O_CMIN +: YB] < b[O_CMIN +: YB]) ? a[O_CMIN +: YB] : b[O_CMIN +: YB];
            m[O_CMAX +: YB] = (a[O_CMAX +: YB] > b[O_CMAX +: YB]) ? a[O_CMAX +: YB] : b[O_CMAX +: YB];
            m[O_XMIN +: 16] = ($signed(a[O_XMIN +: 16]) < $signed(b[O_XMIN +: 16])) ? a[O_XMIN +: 16] : b[O_XMIN +: 16];
            m[O_XMAX +: 16] = ($signed(a[O_XMAX +: 16]) > $signed(b[O_XMAX +: 16])) ? a[O_XMAX +: 16] : b[O_XMAX +: 16];
            m[O_YMIN +: 16] = ($signed(a[O_YMIN +: 16]) < $signed(b[O_YMIN +: 16])) ? a[O_YMIN +: 16] : b[O_YMIN +: 16];
            m[O_YMAX +: 16] = ($signed(a[O_YMAX +: 16]) > $signed(b[O_YMAX +: 16])) ? a[O_YMAX +: 16] : b[O_YMAX +: 16];
            m[O_ZMIN +: 16] = ($signed(a[O_ZMIN +: 16]) < $signed(b[O_ZMIN +: 16])) ? a[O_ZMIN +: 16] : b[O_ZMIN +: 16];
            m[O_ZMAX +: 16] = ($signed(a[O_ZMAX +: 16]) > $signed(b[O_ZMAX +: 16])) ? a[O_ZMAX +: 16] : b[O_ZMAX +: 16];
            m[O_SX +: 32] = a[O_SX +: 32] + b[O_SX +: 32];
            m[O_SY +: 32] = a[O_SY +: 32] + b[O_SY +: 32];
            m[O_SZ +: 32] = a[O_SZ +: 32] + b[O_SZ +: 32];
            if (a[O_CNT +: CW] == '0)      ft_merge = b;
            else if (b[O_CNT +: CW] == '0) ft_merge = a;
            else                           ft_merge = m;
        end
    endfunction

    // ------------------------------------------------------------------ RAMs
    logic          lb_we, lb_re, l0_we, l0_re;
    logic [XB-1:0] lb_wa, lb_ra, l0_ra;
    logic [LW-1:0] lb_wd, lb_q, l0_q;
    logic          mt_we, mt_re, ft_we, ft_re;
    logic [LW-1:0] mt_wa, mt_ra, mt_wd, mt_q, ft_wa, ft_ra;
    logic [FW-1:0] ft_wd, ft_q;

    sdp_ram #(.DW(LW), .DEPTH(RINGS), .AW(XB)) u_lb (
        .clk(clk), .we(lb_we), .wa(lb_wa), .wd(lb_wd), .re(lb_re), .ra(lb_ra), .rd(lb_q));
    sdp_ram #(.DW(LW), .DEPTH(RINGS), .AW(XB)) u_l0 (
        .clk(clk), .we(l0_we), .wa(lb_wa), .wd(lb_wd), .re(l0_re), .ra(l0_ra), .rd(l0_q));
    sdp_ram #(.DW(LW), .DEPTH(MAX_LABELS)) u_mt (
        .clk(clk), .we(mt_we), .wa(mt_wa), .wd(mt_wd), .re(mt_re), .ra(mt_ra), .rd(mt_q));
    sdp_ram #(.DW(FW), .DEPTH(MAX_LABELS)) u_ft (
        .clk(clk), .we(ft_we), .wa(ft_wa), .wd(ft_wd), .re(ft_re), .ra(ft_ra), .rd(ft_q));

    // ------------------------------------------------------------------ state
    localparam logic [4:0] S_PIX = 5'd0, S_FRD = 5'd1, S_FCH1 = 5'd2, S_FCHK = 5'd3, S_UN1 = 5'd4, S_UN2 = 5'd5,
                           S_UN3 = 5'd6, S_UN4 = 5'd7, S_FL1 = 5'd8, S_FL2 = 5'd9, S_FL3 = 5'd10, S_ROW = 5'd11,
                           S_WRD = 5'd12, S_WCAP = 5'd13, S_DRD = 5'd14, S_DCAP = 5'd15, S_DOUT = 5'd16,
                           S_DEND = 5'd17, S_SRD = 5'd18, S_SCAP = 5'd19, S_SDEC = 5'd20, S_EMIT = 5'd21,
                           S_FOOT = 5'd22;
    logic [4:0]    st;
    logic [XB-1:0] x;
    logic [YB-1:0] y;
    logic [LW-1:0] D, c_raw, c_root, n_alloc;
    logic [LW-1:0] u_lo, u_hi, fl_root;
    logic [FW-1:0] u_hiq, u_loq, run, fb, feat, fl_b;
    logic          run_act, p_fl2, p_row, p_eof, fl_two, ph_wrap;
    logic [RINGS-1:0] wb;
    // find unit
    logic [LW-1:0] f_cur, f_orig, f_q, w_ra, w_b;
    logic [1:0]    f_dep, f_tgt;          // f_tgt: 0 pixel (cache), 1 wrap operand A, 2 wrap operand B
    // EOF scan / dump
    logic [LW-1:0] sl, smt;
    logic [2:0]    beat;
    // per-frame counters
    logic          started, pixdone, overflow;
    logic [31:0]   stall_cnt, n_obst, dropped, filt_pts, unions;
    logic [15:0]   n_obj, n_filt, wrap_unions;
    logic [7:0]    frame_id;
    logic          y_nz, y_last;      // registered (y != 0), (y == COLS-1): off the accept path (BUG-20)

    // ------------------------------------------------------------------ accept-cycle logic
    wire           in_pix   = (st == S_PIX);
    wire [LW-1:0]  raw_u    = (y_nz && i_lu) ? lb_q : '0;
    wire           need_find = i_valid && i_obst && (raw_u != '0) && (raw_u != c_raw);
    wire           acc      = in_pix && i_valid && !need_find && (!cfg_dbg_en || d_ready);
    wire [LW-1:0]  l_left   = ((x != '0) && i_ll) ? D : '0;
    wire [LW-1:0]  l_up     = (raw_u != '0) ? c_root : '0;
    // a union needs both labels non-zero, and then l_left == D and l_up == c_root: compare the registers directly
    // (in parallel with the link / line-buffer masking; timing fix BUG-20)
    wire           d_lt_c   = (D < c_root);
    wire           do_union = i_obst && (l_left != '0) && (l_up != '0) && (D != c_root);
    wire [LW-1:0]  lo       = d_lt_c ? D : c_root;
    wire [LW-1:0]  hi       = d_lt_c ? c_root : D;
    wire           need_alloc = i_obst && (l_left == '0) && (l_up == '0);
    wire           full     = (n_alloc == LMAX);
    wire           alloc_ok = need_alloc && !full;
    wire [LW-1:0]  nxt      = n_alloc + 1'b1;
    wire [LW-1:0]  lf       = !i_obst ? '0 : do_union ? lo : (l_left != '0) ? l_left : (l_up != '0) ? l_up :
                              alloc_ok ? nxt : '0;
    // lf != 0 without the label mux: for an obstacle lf is 0 only when it needs a new label and none is left
    // (union / left / up give non-zero labels, nxt never wraps when !full); timing fix BUG-22
    wire           drop     = need_alloc && full;
    wire           lf_nz    = i_obst && !drop;
    wire           cont     = lf_nz && (l_left != '0);
    wire           eol      = (x == XB'(RINGS - 1));
    wire           eof      = eol && y_last;

    // pixel record
    wire [FW-1:0]  prec = {CW'(1), x, x, y, y, i_px, i_px, i_py, i_py, i_pz, i_pz,
                           {{16{i_px[15]}}, i_px}, {{16{i_py[15]}}, i_py}, {{16{i_pz[15]}}, i_pz}};
    // run accumulation one cycle after the accept (v2.1 item 1, timing): the accepted pixel's record and its
    // "continues the run" bit are registered (pa_*) and merged into run in the next cycle; fb (the run before the
    // pixel) is captured at the same time. run / fb are first read in S_FL2, two cycles after an accept, so every
    // consumer sees the same values as before and the cycle sequence is unchanged.
    logic          pa_v, pa_cont;
    logic [FW-1:0] pa_rec;

    assign i_ready = in_pix && !need_find && (!cfg_dbg_en || d_ready);

    function automatic [4:0] route(input f1, input f2, input rw, input ef);
        route = (f1 || f2) ? S_FL1 : rw ? S_ROW : ef ? S_WRD : S_PIX;
    endfunction

    // ------------------------------------------------------------------ output streams
    wire [XB-1:0] o_rmin = feat[O_RMIN +: XB];
    wire [XB-1:0] o_rmax = feat[O_RMAX +: XB];
    wire [YB-1:0] o_cmin = feat[O_CMIN +: YB];
    wire [YB-1:0] o_cmax = feat[O_CMAX +: YB];
    wire [CW-1:0] o_cnt  = feat[O_CNT +: CW];
    always_comb begin
        o_valid = 1'b0; o_last = 1'b0; o_user = 1'b0; o_data = 32'd0;
        if (st == S_EMIT) begin
            o_valid = 1'b1; o_last = (beat == 3'd7);
            case (beat)
                3'd0: o_data = {6'(o_rmin), 6'(o_rmax), 20'(o_cnt)};
                3'd1: o_data = {16'(o_cmin), 16'(o_cmax)};
                3'd2: o_data = {feat[O_XMIN +: 16], feat[O_XMAX +: 16]};
                3'd3: o_data = {feat[O_YMIN +: 16], feat[O_YMAX +: 16]};
                3'd4: o_data = {feat[O_ZMIN +: 16], feat[O_ZMAX +: 16]};
                3'd5: o_data = feat[O_SX +: 32];
                3'd6: o_data = feat[O_SY +: 32];
                default: o_data = feat[O_SZ +: 32];
            endcase
        end else if (st == S_FOOT) begin
            o_valid = 1'b1; o_user = 1'b1; o_last = (beat == 3'd7);
            case (beat)
                3'd0: o_data = {8'hEF, frame_id, n_obj};
                3'd1: o_data = {n_filt, 16'(n_alloc)};
                3'd2: o_data = n_obst;
                3'd3: o_data = filt_pts;
                3'd4: o_data = dropped;
                3'd5: o_data = {wrap_unions, 15'd0, overflow};
                3'd6: o_data = unions;
                default: o_data = stall_cnt;
            endcase
        end
    end
    always_comb begin
        d_valid = 1'b0; d_last = 1'b0; d_data = 32'd0;
        case (st)
            S_PIX: begin
                d_valid = cfg_dbg_en && i_valid && !need_find;
                d_data  = {2'b01, i_cls, i_ll, i_lu, i_lw, 9'd0, 16'(lf)};
            end
            S_DOUT: begin
                d_valid = 1'b1;
                d_data  = {2'b10, 14'(sl), 16'(smt)};
            end
            S_DEND: begin
                d_valid = 1'b1; d_last = 1'b1;
                d_data  = {2'b11, 14'd0, 16'(n_alloc)};
            end
            default: ;
        endcase
    end

    // ------------------------------------------------------------------ RAM port control
    always_comb begin
        lb_we = 1'b0; lb_wa = x; lb_wd = lf; lb_re = 1'b0; lb_ra = x + 1'b1;
        l0_we = 1'b0; l0_re = 1'b0; l0_ra = x;
        mt_we = 1'b0; mt_wa = nxt; mt_wd = nxt; mt_re = 1'b0; mt_ra = '0;
        ft_we = 1'b0; ft_wa = nxt; ft_wd = '0; ft_re = 1'b0; ft_ra = '0;
        case (st)
            S_PIX: begin
                lb_we = acc;
                l0_we = acc && !y_nz;
                lb_re = acc && !eol;                  // LB[x+1] for the next pixel
                mt_we = acc && alloc_ok;
                ft_we = acc && alloc_ok;
            end
            S_FRD:  begin mt_re = 1'b1; mt_ra = f_cur; end
            S_FCH1: begin mt_re = 1'b1; mt_ra = mt_q; end
            S_FCHK: begin
                if (f_q == f_cur) begin
                    if (f_dep[1]) begin
                        mt_we = 1'b1; mt_wa = f_orig; mt_wd = f_cur;     // first-hop compression (depth >= 2)
                    end
                end else begin
                    mt_re = 1'b1; mt_ra = mt_q;
                end
            end
            S_UN1: begin
                mt_we = 1'b1; mt_wa = u_hi; mt_wd = u_lo;
                ft_re = 1'b1; ft_ra = u_hi;
            end
            S_UN2: begin ft_re = 1'b1; ft_ra = u_lo; end
            S_UN4: begin ft_we = 1'b1; ft_wa = u_lo; ft_wd = ft_merge(u_loq, u_hiq); end
            S_FL1: begin ft_re = 1'b1; ft_ra = fl_two ? D : fl_root; end
            S_FL3: begin ft_we = 1'b1; ft_wa = fl_two ? D : fl_root; ft_wd = ft_merge(u_loq, fl_b); end
            S_ROW: begin lb_re = 1'b1; lb_ra = '0; end
            S_WRD: begin lb_re = 1'b1; lb_ra = x; l0_re = 1'b1; end
            S_DRD: begin mt_re = 1'b1; mt_ra = sl; end
            S_SRD: begin mt_re = 1'b1; mt_ra = sl; ft_re = 1'b1; ft_ra = sl; end
            default: ;
        endcase
    end

    // ------------------------------------------------------------------ sequential
    wire [LW-1:0] sl_nx = sl + 1'b1;
    always_ff @(posedge clk) begin
        frame_done <= 1'b0;
        if (rst) begin
            st <= S_PIX; x <= '0; y <= '0; y_nz <= 1'b0; y_last <= (COLS == 1); D <= '0; c_raw <= '0; c_root <= '0; n_alloc <= '0;
            u_lo <= '0; u_hi <= '0; fl_root <= '0; u_hiq <= '0; u_loq <= '0; run <= '0; fb <= '0; feat <= '0; fl_b <= '0;
            pa_v <= 1'b0; pa_cont <= 1'b0; pa_rec <= '0;
            run_act <= 1'b0; p_fl2 <= 1'b0; p_row <= 1'b0; p_eof <= 1'b0; fl_two <= 1'b0;
            ph_wrap <= 1'b0; wb <= '0;
            f_cur <= '0; f_orig <= '0; f_q <= '0; w_ra <= '0; w_b <= '0; f_dep <= '0; f_tgt <= '0;
            sl <= '0; smt <= '0; beat <= '0;
            started <= 1'b0; pixdone <= 1'b0; overflow <= 1'b0;
            stall_cnt <= '0; n_obst <= '0; dropped <= '0; filt_pts <= '0; unions <= '0;
            n_obj <= '0; n_filt <= '0; wrap_unions <= '0; frame_id <= '0;
            st_n_obj <= '0; st_n_alloc <= '0; st_stall <= '0; st_overflow <= 1'b0;
        end else begin
            if (started && !pixdone && st != S_PIX) stall_cnt <= stall_cnt + 1'b1;
            // run accumulation stage (pixel accepted in the previous cycle)
            pa_v <= 1'b0;
            if (pa_v) begin
                fb  <= run;
                run <= pa_cont ? ft_merge(run, pa_rec) : pa_rec;
            end
            case (st)
                // -------------------------------------------------- pixel accept / pre-accept find
                S_PIX: begin
                    // wrap bit of the last column: written while the pixel is presented (x only advances on the
                    // accept and the source holds the pixel, so the value is the accepted pixel's)
                    if (i_valid && y_last) wb[x] <= i_lw;
                    if (in_pix && need_find) begin
                        f_cur <= raw_u; f_orig <= raw_u; f_dep <= '0; f_tgt <= 2'd0;
                        st <= S_FRD;
                    end else if (acc) begin
                        started <= 1'b1;
                        if (eof) pixdone <= 1'b1;
                        if (i_obst) n_obst <= n_obst + 1'b1;
                        if (drop) begin dropped <= dropped + 1'b1; overflow <= 1'b1; end
                        if (alloc_ok) n_alloc <= nxt;
                        fl_root <= D;
                        pa_v <= 1'b1; pa_cont <= cont; pa_rec <= prec;   // run / fb update in the next cycle
                        run_act <= lf_nz && !eol;
                        p_fl2 <= eol && lf_nz;
                        p_row <= eol && !eof;
                        p_eof <= eof;
                        fl_two <= !(run_act && !cont);
                        D <= lf;                    // (x == 0 masks l_left, so no reset at EOL)
                        u_lo <= lo; u_hi <= hi;
                        if (do_union) begin
                            c_root <= lo;
                            unions <= unions + 1'b1;
                        end
                        if (eol) begin
                            x <= '0;
                            if (!eof) begin
                                y <= y + 1'b1; y_nz <= 1'b1; y_last <= (y == YB'(COLS - 2));
                            end
                        end else x <= x + 1'b1;
                        if (do_union) st <= S_UN1;
                        else st <= route(run_act && !cont, eol && lf_nz, eol && !eof, eof);
                    end
                end
                // -------------------------------------------------- find (depth+3 cycles)
                S_FRD: st <= S_FCH1;
                S_FCH1: begin f_q <= mt_q; st <= S_FCHK; end
                S_FCHK: begin
                    if (f_q == f_cur) begin
                        case (f_tgt)
                            2'd0: begin c_raw <= f_orig; c_root <= f_cur; st <= S_PIX; end
                            2'd1: begin
                                w_ra <= f_cur; f_cur <= w_b; f_orig <= w_b; f_dep <= '0; f_tgt <= 2'd2;
                                st <= S_FRD;
                            end
                            default: begin
                                if (f_cur != w_ra) begin
                                    u_lo <= (f_cur < w_ra) ? f_cur : w_ra;
                                    u_hi <= (f_cur < w_ra) ? w_ra : f_cur;
                                    unions <= unions + 1'b1;
                                    wrap_unions <= wrap_unions + 1'b1;
                                    st <= S_UN1;
                                end else if (x == XB'(RINGS - 1)) begin
                                    ph_wrap <= 1'b0; sl <= {{(LW-1){1'b0}}, 1'b1};
                                    st <= cfg_dbg_en ? ((n_alloc == '0) ? S_DEND : S_DRD) : ((n_alloc == '0) ? S_FOOT : S_SRD);
                                    beat <= '0;
                                end else begin
                                    x <= x + 1'b1; st <= S_WRD;
                                end
                            end
                        endcase
                    end else begin
                        f_cur <= f_q;
                        f_q   <= mt_q;
                        if (f_dep != 2'd3) f_dep <= f_dep + 1'b1;
                    end
                end
                // -------------------------------------------------- union (4 cycles)
                S_UN1: st <= S_UN2;
                S_UN2: begin u_hiq <= ft_q; st <= S_UN3; end
                S_UN3: begin u_loq <= ft_q; st <= S_UN4; end
                S_UN4: begin
                    if (ph_wrap) begin
                        if (x == XB'(RINGS - 1)) begin
                            ph_wrap <= 1'b0; sl <= {{(LW-1){1'b0}}, 1'b1}; beat <= '0;
                            st <= cfg_dbg_en ? ((n_alloc == '0) ? S_DEND : S_DRD) : ((n_alloc == '0) ? S_FOOT : S_SRD);
                        end else begin
                            x <= x + 1'b1; st <= S_WRD;
                        end
                    end else st <= route(1'b0, p_fl2, p_row, p_eof);   // a union continues the run: no old-run flush
                end
                // -------------------------------------------------- flush (3 cycles each; old run, then eol run)
                S_FL1: st <= S_FL2;
                // flush operand registered one cycle before the merge (run / fb / fl_two do not change in S_FL*)
                S_FL2: begin u_loq <= ft_q; fl_b <= fl_two ? run : fb; st <= S_FL3; end
                S_FL3: begin
                    if (!fl_two && p_fl2) begin
                        fl_two <= 1'b1; st <= S_FL1;
                    end else st <= route(1'b0, 1'b0, p_row, p_eof);
                end
                // -------------------------------------------------- row change: prefetch LB[0]
                S_ROW: st <= S_PIX;
                // -------------------------------------------------- wrap pass
                S_WRD: begin ph_wrap <= 1'b1; st <= S_WCAP; end
                S_WCAP: begin
                    w_b <= lb_q;
                    if (wb[x] && (l0_q != '0) && (lb_q != '0)) begin
                        f_cur <= l0_q; f_orig <= l0_q; f_dep <= '0; f_tgt <= 2'd1;
                        st <= S_FRD;
                    end else if (x == XB'(RINGS - 1)) begin
                        ph_wrap <= 1'b0; sl <= {{(LW-1){1'b0}}, 1'b1}; beat <= '0;
                        st <= cfg_dbg_en ? ((n_alloc == '0) ? S_DEND : S_DRD) : ((n_alloc == '0) ? S_FOOT : S_SRD);
                    end else begin
                        x <= x + 1'b1; st <= S_WRD;
                    end
                end
                // -------------------------------------------------- parent-table dump (debug stream)
                S_DRD: st <= S_DCAP;
                S_DCAP: begin smt <= mt_q; st <= S_DOUT; end
                S_DOUT: if (d_ready) begin
                    if (sl == n_alloc) st <= S_DEND;
                    else begin sl <= sl_nx; st <= S_DRD; end
                end
                S_DEND: if (d_ready) begin
                    sl <= {{(LW-1){1'b0}}, 1'b1};
                    st <= (n_alloc == '0) ? S_FOOT : S_SRD;
                end
                // -------------------------------------------------- EOF scan
                S_SRD: st <= S_SCAP;
                S_SCAP: begin smt <= mt_q; feat <= ft_q; st <= S_SDEC; end
                S_SDEC: begin
                    if (smt == sl && {{(32-CW){1'b0}}, o_cnt} >= {12'd0, cfg_n_min}) begin
                        n_obj <= n_obj + 1'b1; beat <= '0; st <= S_EMIT;
                    end else begin
                        if (smt == sl) begin
                            n_filt <= n_filt + 1'b1;
                            filt_pts <= filt_pts + {{(32-CW){1'b0}}, o_cnt};
                        end
                        if (sl == n_alloc) begin beat <= '0; st <= S_FOOT; end
                        else begin sl <= sl_nx; st <= S_SRD; end
                    end
                end
                S_EMIT: if (o_ready) begin
                    if (beat == 3'd7) begin
                        beat <= '0;
                        if (sl == n_alloc) st <= S_FOOT;
                        else begin sl <= sl_nx; st <= S_SRD; end
                    end else beat <= beat + 1'b1;
                end
                S_FOOT: if (o_ready) begin
                    if (beat == 3'd7) begin
                        frame_done  <= 1'b1;
                        st_n_obj    <= n_obj;
                        st_n_alloc  <= 16'(n_alloc);
                        st_stall    <= stall_cnt;
                        st_overflow <= overflow;
                        frame_id    <= frame_id + 1'b1;
                        // per-frame reset
                        st <= S_PIX; x <= '0; y <= '0; y_nz <= 1'b0; y_last <= (COLS == 1); D <= '0; c_raw <= '0; c_root <= '0; n_alloc <= '0;
                        run_act <= 1'b0; p_fl2 <= 1'b0; p_row <= 1'b0; p_eof <= 1'b0;
                        started <= 1'b0; pixdone <= 1'b0; overflow <= 1'b0; beat <= '0;
                        stall_cnt <= '0; n_obst <= '0; dropped <= '0; filt_pts <= '0; unions <= '0;
                        n_obj <= '0; n_filt <= '0; wrap_unions <= '0;
                    end else beat <= beat + 1'b1;
                end
                /* verilator coverage_off */
                default: st <= S_PIX;
                /* verilator coverage_on */
            endcase
        end
    end

`ifdef FORMAL
    assign f_st = st;
    assign f_acc = acc; assign f_union = acc && do_union; assign f_alloc = acc && alloc_ok;
    assign f_drop = acc && i_obst && (lf == '0);
    assign f_started = started; assign f_pixdone = pixdone;
    assign f_lf = lf; assign f_u_lo = u_lo; assign f_u_hi = u_hi; assign f_D = D;
    assign f_c_raw = c_raw; assign f_c_root = c_root; assign f_n_alloc = n_alloc;
    assign f_mt_we = mt_we; assign f_mt_re = mt_re; assign f_ft_we = ft_we; assign f_ft_re = ft_re;
    assign f_mt_wa = mt_wa; assign f_mt_wd = mt_wd; assign f_mt_ra = mt_ra; assign f_ft_wa = ft_wa; assign f_ft_ra = ft_ra;
    assign f_n_obst = n_obst; assign f_dropped = dropped; assign f_filt_pts = filt_pts;
    assign f_cnt_q = 20'(o_cnt);
`endif
endmodule
