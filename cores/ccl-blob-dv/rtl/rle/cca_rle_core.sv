// cca_rle_core: run-based union-find connected-component labelling (8-connectivity), docs/spec_rle.md 4.
// Consumes run entries from the run FIFO (FWFT) and labels runs instead of pixels. Built from the v1 core
// (rtl/cca_core.sv): the same merger table MT (parent <= label, union by smaller root, first-hop path
// compression), the same 121-bit feature word and merge, the same union / flush / find micro-ops, and the
// unchanged v1 eof_scanner (identical record stream and emission order: increasing root label).
//
// Run table PR (SDP, ping-pong by row): {s, e, label} of every labelled run of the previous row (bank pb) and of
// the current row (bank !pb). For a run R = [s, e] of row y the core walks the previous row's runs in order with
// a head register H = PR[j]:
//   H.e + 1 < s          H lies left of R and of every later run of the row: advance (2 cycles)
//   H.s <= e + 1         H overlaps R (8-connectivity): root(H) (find, cached in H.root); first overlap gives the
//                        label, a further one with another root a union (MT[hi] = lo, FT[lo] += FT[hi]);
//                        then keep H for the next run if H.e > e, else advance
//   otherwise            no further overlap: finalise R
// Finalise: no overlap -> allocate (MT[n] = n, FT[n] = run features, 1 cycle); else flush the run features into
// FT[label] (3 cycles). R is written to the current row's bank. A run that needs a label when all MAX_LABELS-1
// are used is dropped and the frame is flagged overflow (no records, as in v1).
// Work cycles (state not IDLE / SWAIT) are counted per frame and reported as STALL_CYCLES (spec_rle.md 4.4).
module cca_rle_core #(
    parameter int MAX_W      = 1024,
    parameter int MAX_LABELS = 4096
) (
    input  logic        clk,
    input  logic        rst,
    // run entries (first-word-fall-through FIFO)
    input  logic        f_valid,
    output logic        f_ready,
    input  logic [5 + 6*$clog2(MAX_W) - 1:0] f_data,
    // latched frame config
    input  logic [15:0] cfg_w,
    input  logic [20:0] cfg_min_area,
    // record stream (to the record FIFO)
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
    ,output logic [$clog2(MAX_LABELS):0]   f_next_label
    ,output logic                          f_mt_we
    ,output logic [$clog2(MAX_LABELS)-1:0] f_mt_wa, f_mt_wd
    ,output logic                          f_ft_we
    ,output logic [$clog2(MAX_LABELS)-1:0] f_ft_wa
    ,output logic [$clog2(MAX_LABELS)-1:0] f_L, f_hroot
    ,output logic                          f_hv, f_hrv, f_overflow, f_aborted
`endif
);
    localparam int LW = $clog2(MAX_LABELS);
    localparam int XB = $clog2(MAX_W);
    localparam int RS = 2 * XB;
    localparam int EW = 5 + 2 * XB + 2 * RS;
    localparam int PW = 2 * XB + LW;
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

    // ------------------------------------------------------------------ feature merge (as in cca_core)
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
    logic          pr_we, pr_re;
    logic [XB-1:0] pr_wa, pr_ra;
    logic [PW-1:0] pr_wd, pr_q;
    logic          mt_we, mt_re;
    logic [LW-1:0] mt_wa, mt_ra, mt_wd, mt_q;
    logic          ft_we, ft_re;
    logic [LW-1:0] ft_wa, ft_ra;
    logic [FW-1:0] ft_wd, ft_q;

    sdp_ram #(.DW(PW), .DEPTH(MAX_W)) u_pr (
        .clk(clk), .we(pr_we), .wa(pr_wa), .wd(pr_wd), .re(pr_re), .ra(pr_ra), .rd(pr_q));
    sdp_ram #(.DW(LW), .DEPTH(MAX_LABELS)) u_mt (
        .clk(clk), .we(mt_we), .wa(mt_wa), .wd(mt_wd), .re(mt_re), .ra(mt_ra), .rd(mt_q));
    sdp_ram #(.DW(FW), .DEPTH(MAX_LABELS)) u_ft (
        .clk(clk), .we(ft_we), .wa(ft_wa), .wd(ft_wd), .re(ft_re), .ra(ft_ra), .rd(ft_q));

    // ------------------------------------------------------------------ state
    localparam logic [4:0] S_IDLE = 5'd0, S_CMP = 5'd1, S_ADV = 5'd2, S_ADV2 = 5'd3, S_FRD = 5'd4,
                           S_FCH1 = 5'd5, S_FCHK = 5'd6, S_UN1 = 5'd7, S_UN2 = 5'd8, S_UN3 = 5'd9,
                           S_UN4 = 5'd10, S_FIN = 5'd11, S_FL2 = 5'd12, S_FL3 = 5'd13, S_EOR = 5'd14,
                           S_EOR2 = 5'd15, S_SWAIT = 5'd16;
    logic [4:0]    st;
    logic [XB-1:0] y, n_prev, j, k;      // row; runs in the previous row; head index; runs written this row
    logic          pb;                   // PR bank of the previous row
    logic [XB-1:0] h_s, h_e;             // head run of the previous row
    logic [LW-1:0] h_lab, h_root;
    logic          h_v, h_rv;            // head valid (j < n_prev); h_root valid (resolved, kept a root)
    logic [LW-1:0] L;                    // label of the current run so far (0 = none yet)
    logic [XB-1:0] rs, re;               // current run
    logic [RS-1:0] rsx, rsy;
    logic          p_extra, p_eor, p_eof, p_keep;
    logic [LW:0]   next_label;
    logic          lab_full, overflow, aborted;
    logic [LW-1:0] u_lo, u_hi;
    logic [FW-1:0] u_hiq, u_loq;
    logic [LW-1:0] f_cur, f_orig, f_q;
    logic [1:0]    f_dep;
    logic [31:0]   stall_cnt;

    // entry fields
    wire           e_abort = f_data[EW-1];
    wire           e_eof   = f_data[EW-2];
    wire           e_eor   = f_data[EW-3];
    wire           e_extra = f_data[EW-4];
    wire           e_rv    = f_data[EW-5];
    wire [XB-1:0]  e_s     = f_data[2*RS + XB +: XB];
    wire [XB-1:0]  e_e     = f_data[2*RS +: XB];
    wire [RS-1:0]  e_sx    = f_data[RS +: RS];
    wire [RS-1:0]  e_sy    = f_data[0 +: RS];

    // head vs run decisions (all operands registered)
    wire [XB:0]    he1    = {1'b0, h_e} + 1'b1;
    wire [XB:0]    re1    = {1'b0, re} + 1'b1;
    wire           h_left = h_v && (he1 < {1'b0, rs});
    wire           h_ovl  = h_v && !h_left && ({1'b0, h_s} <= re1);
    wire           h_keep = (h_e > re);
    wire [LW-1:0]  lo     = (L < h_root) ? L : h_root;
    wire [LW-1:0]  hi     = (L < h_root) ? h_root : L;
    localparam logic [LW:0] MAXL = (LW+1)'(MAX_LABELS);

    // run feature word {area, xmin, xmax, ymin, ymax, sum_x, sum_y}
    wire [XB:0]   r_area   = {1'b0, re} - {1'b0, rs} + 1'b1;
    wire [FW-1:0] run_feat = {{(AB-XB-1){1'b0}}, r_area, rs, re, y, y,
                              {(SB-RS){1'b0}}, rsx, {(SB-RS){1'b0}}, rsy};
    wire [XB-1:0] w_m1     = XB'(cfg_w - 16'd1);
    wire          cur_bank = !pb;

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
        , .f_st(), .f_emit(), .f_l(), .f_n(), .f_disc()
`endif
        );

    assign f_ready = (st == S_IDLE);

    // ------------------------------------------------------------------ RAM port control
    always_comb begin
        pr_we = 1'b0; pr_wa = {cur_bank, k[XB-2:0]}; pr_wd = {rs, re, L};
        pr_re = 1'b0; pr_ra = {pb, j[XB-2:0] + 1'b1};
        mt_we = 1'b0; mt_wa = next_label[LW-1:0]; mt_wd = next_label[LW-1:0]; mt_re = 1'b0; mt_ra = f_cur;
        ft_we = 1'b0; ft_wa = next_label[LW-1:0]; ft_wd = run_feat; ft_re = 1'b0; ft_ra = L;
        case (st)
            S_ADV: pr_re = 1'b1;
            S_EOR: begin pr_re = !p_eof; pr_ra = {cur_bank, {(XB-1){1'b0}}}; end
            S_FRD: mt_re = 1'b1;
            S_FCH1: begin mt_re = 1'b1; mt_ra = mt_q; end   // speculative chase (as in cca_core)
            S_FCHK: begin
                if (f_q == f_cur) begin
                    if (f_dep[1]) begin
                        mt_we = 1'b1; mt_wa = f_orig; mt_wd = f_cur;   // first-hop compression (depth >= 2)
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
            S_FIN: begin
                if (L == '0) begin
                    // allocation: MT[n] = n, FT[n] = run features, PR[cur][k] = {s, e, n}
                    mt_we = !lab_full; ft_we = !lab_full;
                    pr_we = !lab_full; pr_wd = {rs, re, next_label[LW-1:0]};
                end else begin
                    ft_re = 1'b1;     // flush: read FT[L]
                end
            end
            S_FL3: begin
                ft_we = 1'b1; ft_wa = L; ft_wd = ft_merge(u_loq, run_feat);
                pr_we = 1'b1;
            end
            S_SWAIT: begin
                mt_re = sc_mt_re; mt_ra = sc_mt_ra; mt_we = sc_mt_we; mt_wa = sc_mt_wa; mt_wd = '0;
                ft_re = sc_ft_re; ft_ra = sc_ft_ra; ft_we = sc_ft_we; ft_wa = sc_ft_wa; ft_wd = '0;
            end
            default: ;
        endcase
    end


    // ------------------------------------------------------------------ sequential
    always_ff @(posedge clk) begin
        sc_start   <= 1'b0;
        frame_done <= 1'b0;
        if (rst) begin
            st <= S_IDLE;
            y <= '0; n_prev <= '0; j <= '0; k <= '0; pb <= 1'b0;
            h_s <= '0; h_e <= '0; h_lab <= '0; h_root <= '0; h_v <= 1'b0; h_rv <= 1'b0;
            L <= '0; rs <= '0; re <= '0; rsx <= '0; rsy <= '0;
            p_extra <= 1'b0; p_eor <= 1'b0; p_eof <= 1'b0; p_keep <= 1'b0;
            next_label <= {{LW{1'b0}}, 1'b1}; lab_full <= 1'b0; overflow <= 1'b0; aborted <= 1'b0;
            u_lo <= '0; u_hi <= '0; u_hiq <= '0; u_loq <= '0;
            f_cur <= '0; f_orig <= '0; f_q <= '0; f_dep <= '0;
            stall_cnt <= '0;
            st_blob_count <= '0; st_labels_used <= '0; st_stall_cycles <= '0; st_overflow <= 1'b0; st_abort <= 1'b0;
        end else begin
            if (st != S_IDLE && st != S_SWAIT) stall_cnt <= stall_cnt + 1'b1;
            case (st)
                // -------------------------------------------------- take the next entry
                S_IDLE: if (f_valid) begin
                    if (e_abort) begin
                        aborted <= 1'b1; sc_start <= 1'b1; st <= S_SWAIT;
                    end else begin
                        rs <= e_s; re <= e_e; rsx <= e_sx; rsy <= e_sy;
                        p_extra <= e_extra; p_eor <= e_eor; p_eof <= e_eof; L <= '0;
                        st <= e_rv ? S_CMP : S_EOR;      // an entry without a run is a row end
                    end
                end
                // -------------------------------------------------- head vs run
                S_CMP: begin
                    if (h_left) st <= S_ADV;
                    else if (h_ovl) begin
                        if (!h_rv) begin
                            f_cur <= h_lab; f_orig <= h_lab; f_dep <= '0; st <= S_FRD;
                        end else if (L == '0 || L == h_root) begin
                            L <= h_root;
                            st <= h_keep ? S_FIN : S_ADV;
                        end else begin
                            u_lo <= lo; u_hi <= hi; L <= lo; h_root <= lo; p_keep <= h_keep;
                            st <= S_UN1;
                        end
                    end else st <= S_FIN;
                end
                S_ADV: begin j <= j + 1'b1; st <= S_ADV2; end
                S_ADV2: begin
                    {h_s, h_e, h_lab} <= pr_q;
                    h_v <= (j < n_prev); h_rv <= 1'b0;
                    st <= S_CMP;
                end
                // -------------------------------------------------- find (depth + 3 cycles), result -> h_root
                S_FRD: st <= S_FCH1;
                S_FCH1: begin f_q <= mt_q; st <= S_FCHK; end
                S_FCHK: begin
                    if (f_q == f_cur) begin
                        h_root <= f_cur; h_rv <= 1'b1; st <= S_CMP;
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
                S_UN4: st <= p_keep ? S_FIN : S_ADV;
                // -------------------------------------------------- finalise the run
                S_FIN: begin
                    if (L == '0) begin
                        if (lab_full) overflow <= 1'b1;     // run dropped
                        else begin
                            next_label <= next_label + 1'b1;
                            lab_full   <= (next_label + 1'b1 == MAXL);
                            k <= k + 1'b1;
                        end
                        if (p_extra) begin   // the extra single-pixel run (x = W-1) of the same entry
                            rs <= w_m1; re <= w_m1;
                            rsx <= {{(RS-XB){1'b0}}, w_m1}; rsy <= {{(RS-XB){1'b0}}, y};
                            p_extra <= 1'b0; L <= '0; st <= S_CMP;
                        end else st <= p_eor ? S_EOR : S_IDLE;
                    end else st <= S_FL2;
                end
                S_FL2: begin u_loq <= ft_q; st <= S_FL3; end
                S_FL3: begin
                    k <= k + 1'b1;
                    if (p_extra) begin   // the extra single-pixel run (x = W-1) of the same entry
                        rs <= w_m1; re <= w_m1;
                        rsx <= {{(RS-XB){1'b0}}, w_m1}; rsy <= {{(RS-XB){1'b0}}, y};
                        p_extra <= 1'b0; L <= '0; st <= S_CMP;
                    end else st <= p_eor ? S_EOR : S_IDLE;
                end
                // -------------------------------------------------- row end: current row becomes the previous row
                S_EOR: begin
                    if (p_eof) begin
                        sc_start <= 1'b1; st <= S_SWAIT;
                    end else begin
                        pb <= cur_bank; n_prev <= k; k <= '0; j <= '0; y <= y + 1'b1;
                        st <= S_EOR2;
                    end
                end
                S_EOR2: begin
                    {h_s, h_e, h_lab} <= pr_q;
                    h_v <= (n_prev != '0); h_rv <= 1'b0;
                    st <= S_IDLE;
                end
                // -------------------------------------------------- EOF scan (eof_scanner), then reset the frame
                S_SWAIT: if (sc_done) begin
                    frame_done      <= 1'b1;
                    st_blob_count   <= sc_blobs;
                    st_labels_used  <= {{(16-LW){1'b0}}, n_used};
                    st_stall_cycles <= stall_cnt;
                    st_overflow     <= overflow;
                    st_abort        <= aborted;
                    st <= S_IDLE;
                    y <= '0; n_prev <= '0; j <= '0; k <= '0; pb <= 1'b0; h_v <= 1'b0; h_rv <= 1'b0;
                    next_label <= {{LW{1'b0}}, 1'b1}; lab_full <= 1'b0; overflow <= 1'b0; aborted <= 1'b0;
                    stall_cnt <= '0;
                end
                /* verilator coverage_off */
                default: st <= S_IDLE;   // unreachable: all 17 states decoded
                /* verilator coverage_on */
            endcase
        end
    end

    wire unused_ok = &{1'b0, sc_busy, sc_fid};

`ifdef FORMAL
    assign f_st = st; assign f_next_label = next_label;
    assign f_mt_we = mt_we; assign f_mt_wa = mt_wa; assign f_mt_wd = mt_wd;
    assign f_ft_we = ft_we; assign f_ft_wa = ft_wa;
    assign f_L = L; assign f_hroot = h_root; assign f_hv = h_v; assign f_hrv = h_rv;
    assign f_overflow = overflow; assign f_aborted = aborted;
`endif
endmodule
