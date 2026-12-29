// cca_core: single-pass union-find connected-component labelling (8-connectivity) with
// on-the-fly feature accumulation. See docs/spec.md section 3 for the labelling rule and the
// exact stall-cycle cost model (mirrored by golden/ccl_model.py).
//
// Storage: LB (label row buffer, SDP), MT (merger table, SDP), FT (feature table, SDP RMW).
// All RAM writes are serialised by one stall FSM: never two write ports on any RAM.
module cca_core #(
    parameter int MAX_W      = 1024,
    parameter int MAX_LABELS = 4096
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
    output logic [15:0] st_blob_count,
    output logic [15:0] st_labels_used,
    output logic [31:0] st_stall_cycles,
    output logic        st_overflow,
    output logic        st_abort
`ifdef FORMAL
    // formal-only observation ports (Yosys 0.33 has no hierarchical references); no functional effect
    ,output logic [4:0]                    f_st
    ,output logic [$clog2(MAX_LABELS)-1:0] f_A, f_B, f_C, f_D
    ,output logic [$clog2(MAX_LABELS):0]   f_next_label
    ,output logic                          f_mt_we, f_mt_re, f_ft_we
    ,output logic [$clog2(MAX_LABELS)-1:0] f_mt_wa, f_mt_wd, f_mt_ra, f_mt_q, f_ft_wa
    ,output logic [1:0]                    f_f_dep
    ,output logic [$clog2(MAX_LABELS)-1:0] f_f_cur, f_f_orig, f_f_q, f_u_lo, f_u_hi, f_fl_root
    ,output logic                          f_started, f_pixdone, f_overflow, f_aborted
    ,output logic                          f_do_union, f_ovf_now, f_acc, f_acca
    ,output logic [2:0]                    f_sc_st
    ,output logic                          f_sc_emit, f_sc_start
    ,output logic [$clog2(MAX_LABELS)-1:0] f_sc_l, f_sc_n
    ,output logic                          f_sc_disc
    ,output logic                          f_ft_re, f_lb_we, f_lb_re
    ,output logic [$clog2(MAX_LABELS)-1:0] f_ft_ra
    ,output logic [$clog2(MAX_W)-1:0]      f_lb_wa, f_lb_ra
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

    // ------------------------------------------------------------------ feature merge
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
    logic          lb_we, lb_re;
    logic [XB-1:0] lb_wa, lb_ra;
    logic [LW-1:0] lb_wd, lb_q;
    logic          mt_we, mt_re;
    logic [LW-1:0] mt_wa, mt_ra, mt_wd, mt_q;
    logic          ft_we, ft_re;
    logic [LW-1:0] ft_wa, ft_ra;
    logic [FW-1:0] ft_wd, ft_q;

    sdp_ram #(.DW(LW), .DEPTH(MAX_W)) u_lb (
        .clk(clk), .we(lb_we), .wa(lb_wa), .wd(lb_wd), .re(lb_re), .ra(lb_ra), .rd(lb_q));
    sdp_ram #(.DW(LW), .DEPTH(MAX_LABELS)) u_mt (
        .clk(clk), .we(mt_we), .wa(mt_wa), .wd(mt_wd), .re(mt_re), .ra(mt_ra), .rd(mt_q));
    sdp_ram #(.DW(FW), .DEPTH(MAX_LABELS)) u_ft (
        .clk(clk), .we(ft_we), .wa(ft_wa), .wd(ft_wd), .re(ft_re), .ra(ft_ra), .rd(ft_q));

    // ------------------------------------------------------------------ state
    localparam logic [4:0] S_PIX = 5'd0, S_UN1 = 5'd1, S_UN2 = 5'd2, S_UN3 = 5'd3,
                           S_FL1 = 5'd4, S_FL2 = 5'd5, S_FRD = 5'd6, S_FCHK = 5'd7,
                           S_PR0 = 5'd8, S_PR1 = 5'd9, S_PR2 = 5'd10, S_SCAN = 5'd11,
                           S_SWAIT = 5'd12, S_UN4 = 5'd13, S_FL3 = 5'd14;
    localparam logic [4:0] S_PR3 = 5'd16, S_FCH1 = 5'd17;
    logic [4:0]    st;
    logic [XB-1:0] x, y;
    logic [LW-1:0] A, B, C, D, rawC, rawB;
    logic [LW-1:0] lbr;        // registered LB[x+2] (raw C' of the next pixel): no RAM->compare path
    logic [LW:0]   next_label;
    logic          overflow, aborted;
    logic          lab_full;   // registered (next_label == MAX_LABELS)
    // current run
    logic          run_act;
    // a run lies inside one row: area <= MAX_W, sum_x < MAX_W^2/2, sum_y < MAX_W^2 -> narrower than FT fields
    localparam int RA = XB + 1;
    localparam int RS = 2 * XB;
    logic [RA-1:0] run_area;
    logic [XB-1:0] run_xmin, run_xmax, run_y;
    logic [RS-1:0] run_sx, run_sy;
    // pending micro-ops
    logic          p_find, p_prep, p_scan;   // pending micro-ops after union / flush
    logic [LW-1:0] u_lo, u_hi, fl_root;
    logic [FW-1:0] u_hiq, u_loq;   // registered FT read data (timing: no RAM->merge->RAM path)
    // find unit
    logic [LW-1:0] f_cur, f_orig, f_q;   // f_cur: node, f_q: registered MT[f_cur]
    logic [1:0]    f_dep;      // saturating: only ">=2" matters
    logic          f_tgtB, prep_needC;
    // stall accounting
    logic          started, pixdone;
    logic [31:0]   stall_cnt;

    // ------------------------------------------------------------------ accept-cycle logic
    wire           acc  = (st == S_PIX) && i_valid && !i_abort;   // pixel accept
    wire           acca = (st == S_PIX) && i_valid && i_abort;    // abort accept
    wire           fg   = i_bit;
    wire [LW-1:0]  X    = (D != '0) ? D : A;
    wire [LW-1:0]  Lpre = (D != '0) ? D : (A != '0) ? A : (B != '0) ? B : C;
    wire           need_alloc = fg && (Lpre == '0);
    localparam logic [LW:0] MAXL = (LW+1)'(MAX_LABELS);
    wire           alloc_ok   = need_alloc && !lab_full;
    wire           ovf_now    = need_alloc && !alloc_ok;
    wire           do_union   = fg && (X != '0) && (C != '0) && (C != X);
    wire [LW-1:0]  lo = (X < C) ? X : C;
    wire [LW-1:0]  hi = (X < C) ? C : X;
    wire [LW-1:0]  Lf = do_union ? lo : !fg ? '0 : alloc_ok ? next_label[LW-1:0] : Lpre;
    // same as (Lf != 0) but without the lo/hi compare chain (a union implies Lpre != 0)
    wire           labeled  = fg && ((Lpre != '0) || !lab_full);
    wire           flush_now = (!labeled && run_act) || (labeled && i_eol);
    wire [16:0]    x17 = {{(17-XB){1'b0}}, x};
    wire           y0 = (y == '0);
    wire [LW-1:0]  rawN = (!y0 && (x17 + 17'd2 < {1'b0, cfg_w})) ? lbr : '0;
    wire           find_next = !i_eol && (rawN != '0) && (rawN != rawC);


    // dispatch after union / flush
    function automatic [4:0] after_flush(input ps, input pp, input pf);
        after_flush = ps ? S_SCAN : pp ? S_PR0 : pf ? S_FRD : S_PIX;
    endfunction

    // ------------------------------------------------------------------ scanner
    logic          sc_start, sc_busy, sc_done;
    logic          sc_mt_re, sc_mt_we, sc_ft_re, sc_ft_we;
    logic [LW-1:0] sc_mt_ra, sc_mt_wa, sc_ft_ra, sc_ft_wa;
    logic [15:0]   sc_blobs;
    logic [7:0]    sc_fid;
    wire  [LW-1:0] n_used = next_label[LW-1:0] - 1'b1;

    eof_scanner #(.LW(LW), .XB(XB), .FW(FW)) u_scan (
        .clk(clk), .rst(rst), .start(sc_start), .n_labels(n_used),
        .discard(overflow || aborted), .flag_ovf(overflow), .flag_abort(aborted),
        .min_area(cfg_min_area),
        .mt_re(sc_mt_re), .mt_ra(sc_mt_ra), .mt_q(mt_q), .mt_we(sc_mt_we), .mt_wa(sc_mt_wa),
        .ft_re(sc_ft_re), .ft_ra(sc_ft_ra), .ft_q(ft_q), .ft_we(sc_ft_we), .ft_wa(sc_ft_wa),
        .r_valid(r_valid), .r_data(r_data), .r_last(r_last), .r_ready(r_ready),
        .busy(sc_busy), .done(sc_done), .blob_count(sc_blobs), .frame_id(sc_fid)
`ifdef FORMAL
        , .f_st(f_sc_st), .f_emit(f_sc_emit), .f_l(f_sc_l), .f_n(f_sc_n), .f_disc(f_sc_disc)
`endif
        );

    assign i_ready = (st == S_PIX);

    // ------------------------------------------------------------------ RAM port control
    wire [FW-1:0] run_feat = {{(AB-RA){1'b0}}, run_area, run_xmin, run_xmax, run_y, run_y,
                              {(SB-RS){1'b0}}, run_sx, {(SB-RS){1'b0}}, run_sy};
    always_comb begin
        lb_we = 1'b0; lb_wa = x; lb_wd = Lf;
        lb_re = 1'b0; lb_ra = x + XB'(4);
        mt_we = 1'b0; mt_wa = '0; mt_wd = '0; mt_re = 1'b0; mt_ra = '0;
        ft_we = 1'b0; ft_wa = '0; ft_wd = '0; ft_re = 1'b0; ft_ra = '0;
        case (st)
            S_PIX: begin
                // addresses/data depend on the state only; just the enables depend on the pixel decision
                mt_wa = next_label[LW-1:0]; mt_wd = next_label[LW-1:0];
                ft_wa = next_label[LW-1:0]; ft_wd = '0;
                lb_we = acc;
                lb_re = acc && (x17 + 17'd4 < {1'b0, cfg_w});
                mt_we = acc && alloc_ok;
                ft_we = acc && alloc_ok;
            end
            S_UN1: begin
                mt_we = 1'b1; mt_wa = u_hi; mt_wd = u_lo;
                ft_re = 1'b1; ft_ra = u_hi;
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
                // speculative chase: the read address comes straight from the RAM output (no compare
                // in the address path); decisions are taken one cycle later on registered data
                mt_re = 1'b1; mt_ra = mt_q;
            end
            S_FCHK: begin
                if (f_q == f_cur) begin
                    if (f_dep[1]) begin
                        mt_we = 1'b1; mt_wa = f_orig; mt_wd = f_cur;   // first-hop compression (depth >= 2)
                    end
                end else begin
                    mt_re = 1'b1; mt_ra = mt_q;
                end
            end
            S_PR0: begin lb_re = 1'b1; lb_ra = '0; end
            S_PR1: begin lb_re = 1'b1; lb_ra = {{(XB-1){1'b0}}, 1'b1}; end
            S_PR2: begin lb_re = (cfg_w > 16'd2); lb_ra = {{(XB-2){1'b0}}, 2'd2}; end
            S_PR3: begin lb_re = (cfg_w > 16'd3); lb_ra = {{(XB-2){1'b0}}, 2'd3}; end
            S_SCAN, S_SWAIT: begin
                mt_re = sc_mt_re; mt_ra = sc_mt_ra; mt_we = sc_mt_we; mt_wa = sc_mt_wa; mt_wd = '0;
                ft_re = sc_ft_re; ft_ra = sc_ft_ra; ft_we = sc_ft_we; ft_wa = sc_ft_wa; ft_wd = '0;
            end
            default: ;
        endcase
    end

    // ------------------------------------------------------------------ sequential
    wire          pr3_needC = (rawC != '0) && (rawC != rawB);

    always_ff @(posedge clk) begin
        sc_start   <= 1'b0;
        frame_done <= 1'b0;
        if (rst) begin
            st <= S_PIX;
            x <= '0; y <= '0; A <= '0; B <= '0; C <= '0; D <= '0; rawC <= '0; rawB <= '0; lbr <= '0;
            next_label <= {{LW{1'b0}}, 1'b1};
            overflow <= 1'b0; aborted <= 1'b0; run_act <= 1'b0; lab_full <= 1'b0;
            run_area <= '0; run_xmin <= '0; run_xmax <= '0; run_y <= '0; run_sx <= '0; run_sy <= '0;
            p_find <= 1'b0; p_prep <= 1'b0; p_scan <= 1'b0;
            u_lo <= '0; u_hi <= '0; fl_root <= '0; u_hiq <= '0; u_loq <= '0;
            f_cur <= '0; f_orig <= '0; f_q <= '0; f_dep <= '0; f_tgtB <= 1'b0; prep_needC <= 1'b0;
            started <= 1'b0; pixdone <= 1'b0; stall_cnt <= '0;
            st_blob_count <= '0; st_labels_used <= '0; st_stall_cycles <= '0;
            st_overflow <= 1'b0; st_abort <= 1'b0;
        end else begin
            // stall accounting: core not ready, strictly between first and last pixel accept
            if (started && !pixdone && st != S_PIX) stall_cnt <= stall_cnt + 1'b1;

            case (st)
                // -------------------------------------------------- pixel accept
                S_PIX: begin
                    if (acca) begin
                        aborted <= 1'b1; pixdone <= 1'b1;
                        sc_start <= 1'b1; st <= S_SWAIT;
                    end else if (acc) begin
                        started <= 1'b1;
                        if (i_eof) pixdone <= 1'b1;
                        if (alloc_ok) begin
                            next_label <= next_label + 1'b1;
                            lab_full   <= (next_label + 1'b1 == MAXL);
                        end
                        if (ovf_now) overflow <= 1'b1;
                        // run accumulation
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
                        run_act <= labeled && !i_eol;
                        fl_root <= labeled ? Lf : D;
                        u_lo <= lo; u_hi <= hi;
                        p_scan  <= i_eof;
                        p_prep  <= i_eol && !i_eof;
                        p_find  <= find_next;
                        lbr     <= lb_q;           // LB[x+3] -> raw C' source of pixel x+1
                        f_cur   <= rawN; f_orig <= rawN; f_dep <= '0; f_tgtB <= 1'b0;
                        // window update
                        if (i_eol) begin
                            x <= '0; y <= y + 1'b1;
                            A <= '0; B <= '0; C <= '0; D <= '0; rawC <= '0;
                        end else begin
                            x <= x + 1'b1;
                            // union => B == 0 (B non-zero is 8-adjacent to A, C and D, so X == B == C),
                            // hence substituting hi->lo only ever changes C: A' = B, B' = union ? lo : C
                            A <= B;
                            B <= do_union ? lo : C;
                            D <= Lf;
                            rawC <= rawN;
                            C <= (rawN == '0) ? '0 : (rawN == rawC) ? (do_union ? lo : C) : '0;
                        end
                        if (do_union)       st <= S_UN1;
                        else if (flush_now) st <= S_FL1;
                        else                st <= after_flush(i_eof, i_eol && !i_eof, find_next);
                        if (!do_union && !flush_now && i_eof) sc_start <= 1'b1;
                    end
                end
                // -------------------------------------------------- union (4 cycles)
                S_UN1: st <= S_UN2;
                S_UN2: begin u_hiq <= ft_q; st <= S_UN3; end
                S_UN3: begin u_loq <= ft_q; st <= S_UN4; end
                // a union never happens on an EOL pixel (C is outside the frame there), so no flush,
                // row prep or scan can follow it: only the pending find (SVA a_no_union_eol)
                S_UN4: st <= p_find ? S_FRD : S_PIX;
                // -------------------------------------------------- flush (3 cycles)
                S_FL1: st <= S_FL2;
                S_FL2: begin u_loq <= ft_q; st <= S_FL3; end
                S_FL3: begin
                    st <= after_flush(p_scan, p_prep, p_find);
                    if (p_scan) sc_start <= 1'b1;
                end
                // -------------------------------------------------- find (depth+3 cycles)
                S_FRD: st <= S_FCH1;
                S_FCH1: begin f_q <= mt_q; st <= S_FCHK; end
                S_FCHK: begin
                    if (f_q == f_cur) begin
                        if (f_tgtB) begin
                            B <= f_cur;
                            if (rawC == rawB) C <= f_cur;
                            if (prep_needC) begin
                                f_cur <= rawC; f_orig <= rawC; f_dep <= '0; f_tgtB <= 1'b0;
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
                S_PR1: begin rawB <= lb_q; st <= S_PR2; end                         // LB[0]
                S_PR2: begin rawC <= (cfg_w > 16'd1) ? lb_q : '0; st <= S_PR3; end   // LB[1]
                S_PR3: begin
                    lbr <= lb_q;                                                     // LB[2]
                    prep_needC <= pr3_needC;
                    if (rawB != '0) begin
                        f_cur <= rawB; f_orig <= rawB; f_dep <= '0; f_tgtB <= 1'b1;
                        st <= S_FRD;
                    end else if (pr3_needC) begin
                        f_cur <= rawC; f_orig <= rawC; f_dep <= '0; f_tgtB <= 1'b0;
                        st <= S_FRD;
                    end else st <= S_PIX;
                end
                // -------------------------------------------------- EOF scan
                S_SCAN: st <= S_SWAIT;
                S_SWAIT: if (sc_done) begin
                    frame_done      <= 1'b1;
                    st_blob_count   <= sc_blobs;
                    st_labels_used  <= {{(16-LW){1'b0}}, n_used};
                    st_stall_cycles <= stall_cnt;
                    st_overflow     <= overflow;
                    st_abort        <= aborted;
                    // reset per-frame state
                    st <= S_PIX;
                    x <= '0; y <= '0; A <= '0; B <= '0; C <= '0; D <= '0; rawC <= '0; rawB <= '0;
                    next_label <= {{LW{1'b0}}, 1'b1};
                    overflow <= 1'b0; aborted <= 1'b0; run_act <= 1'b0; lab_full <= 1'b0;
                    started <= 1'b0; pixdone <= 1'b0; stall_cnt <= '0;
                    p_find <= 1'b0; p_prep <= 1'b0; p_scan <= 1'b0;
                end
                /* verilator coverage_off */
                default: st <= S_PIX;   // unreachable: all 19 states decoded
                /* verilator coverage_on */
            endcase
        end
    end

    wire unused_ok = &{1'b0, sc_busy, sc_fid};

`ifdef FORMAL
    assign f_st = st;
    assign f_A = A; assign f_B = B; assign f_C = C; assign f_D = D;
    assign f_next_label = next_label;
    assign f_mt_we = mt_we; assign f_mt_wa = mt_wa; assign f_mt_wd = mt_wd;
    assign f_mt_re = mt_re; assign f_mt_ra = mt_ra; assign f_mt_q = mt_q;
    assign f_ft_we = ft_we; assign f_ft_wa = ft_wa;
    assign f_f_dep = f_dep; assign f_f_cur = f_cur; assign f_f_orig = f_orig; assign f_f_q = f_q;
    assign f_u_lo = u_lo; assign f_u_hi = u_hi; assign f_fl_root = fl_root;
    assign f_started = started; assign f_pixdone = pixdone;
    assign f_overflow = overflow; assign f_aborted = aborted;
    assign f_do_union = do_union; assign f_ovf_now = ovf_now; assign f_acc = acc; assign f_acca = acca;
    assign f_sc_start = sc_start;
    assign f_ft_re = ft_re; assign f_ft_ra = ft_ra;
    assign f_lb_we = lb_we; assign f_lb_wa = lb_wa; assign f_lb_re = lb_re; assign f_lb_ra = lb_ra;
`endif
endmodule
