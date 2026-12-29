// ccl_formal: SymbiYosys harness for cca_core (+ eof_scanner) in the formal build (MAX_W=6, MAX_LABELS=16;
// MAX_LABELS overridable with -DML=<n> so that label overflow is reachable on <=6x6 frames, e.g. ML=4/8).
//
// Clocked immediate assertions (Yosys 0.33 rejects concurrent SVA). They mirror tb/sva/ccl_sva.sv.
// Internal state is observed through the `ifdef FORMAL` output ports of cca_core / eof_scanner
// (Yosys 0.33 has no hierarchical references). Property groups are selected by defines given in the .sby:
//   CHECK_P1  union-find order invariant  (MT[l] <= l)              -> prove, abc pdr
//   CHECK_P2  FT writes only to roots, window registers are roots   -> prove, abc pdr
//   CHECK_P3  area conservation (MIN_AREA = 0)                      -> bmc,   smtbmc z3
//   CHECK_P4  record-stream / marker / scanner protocol             -> bmc,   smtbmc z3
//   COVER_C1  find chains (first-hop compression, depth >= 3)      -> cover, smtbmc z3
// Environment knobs (defines): WMAX, HMAX (frame size bounds), NO_ABORT, MIN_AREA_ZERO, R_READY_ONE.
`default_nettype none

`ifndef WMAX
`define WMAX 6
`endif
`ifndef HMAX
`define HMAX 6
`endif
`ifndef ML
`define ML 16
`endif

module ccl_formal (
    input wire        clk,
    // free (per-cycle anyseq) environment inputs
    input wire        in_valid,
    input wire        in_bit,
    input wire        in_abort,
    input wire        in_r_ready,
    input wire [2:0]  in_w,
    input wire [2:0]  in_h,
    input wire [20:0] in_min_area
);
    localparam int MAX_W = 6;
    localparam int MAX_LABELS = `ML;
    localparam int LW = $clog2(MAX_LABELS);
    localparam logic [4:0] S_PIX = 5'd0, S_UN1 = 5'd1, S_UN2 = 5'd2, S_UN3 = 5'd3, S_FRD = 5'd6, S_FCHK = 5'd7,
                           S_SCAN = 5'd11, S_SWAIT = 5'd12, S_UN4 = 5'd13, S_FCH1 = 5'd17;
    localparam logic [2:0] SC_IDLE = 3'd0, SC_CHK = 3'd1, SC_DEC = 3'd5;   // emit decided in SC_DEC

    // ------------------------------------------------------------------ reset: asserted in cycle 0 only
    reg init_done = 1'b0;
    always @(posedge clk) init_done <= 1'b1;
    wire rst = !init_done;

    // ------------------------------------------------------------------ frame environment
    reg  [2:0]  cfg_w, cfg_h;          // frame geometry, constant while a frame is open
    reg  [20:0] cfg_min_area;
    reg  [2:0]  gx, gy;                // position of the next pixel
    reg         fopen;                 // >=1 pixel of the current frame accepted
    reg         fwait;                 // eof pixel or abort accepted, waiting for frame_done
    reg         fabort;                // current/last frame aborted (harness knowledge)

`ifdef VALID_ONE
    wire        i_valid = 1'b1;               // no input bubbles (covers / deep runs)
`else
    wire        i_valid = in_valid;
`endif
`ifdef FRAME_ANYCONST
    // one symbolic image (all 2^(WMAX*HMAX) contents at once), repeated every frame: far fewer free
    // per-cycle choices, so the BMC reaches the depth of a complete frame + scan
    (* anyconst *) reg [`WMAX*`HMAX-1:0] img;
    wire        i_bit   = img[gy * `WMAX + gx];
`else
    wire        i_bit   = in_bit;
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
    wire [15:0] st_blob_count, st_labels_used;
    wire [31:0] st_stall_cycles;
    wire        st_overflow, st_abort;

    // observation ports
    wire [4:0]    f_st;
    wire [LW-1:0] f_A, f_B, f_C, f_D;
    wire [LW:0]   f_next_label;
    wire          f_mt_we, f_mt_re, f_ft_we;
    wire [LW-1:0] f_mt_wa, f_mt_wd, f_mt_ra, f_mt_q, f_ft_wa;
    wire [1:0]    f_f_dep;
    wire [LW-1:0] f_f_cur, f_f_orig, f_f_q, f_u_lo, f_u_hi, f_fl_root;
    wire          f_started, f_pixdone, f_overflow, f_aborted, f_do_union, f_ovf_now, f_acc, f_acca;
    wire [2:0]    f_sc_st;
    wire          f_sc_emit, f_sc_start, f_sc_disc;
    wire [LW-1:0] f_sc_l, f_sc_n;
    wire          f_ft_re, f_lb_we, f_lb_re;
    wire [LW-1:0] f_ft_ra;
    wire [2:0]    f_lb_wa, f_lb_ra;

    cca_core #(.MAX_W(MAX_W), .MAX_LABELS(MAX_LABELS)) dut (
        .clk(clk), .rst(rst),
        .i_valid(i_valid), .i_ready(i_ready), .i_bit(i_bit), .i_eol(i_eol), .i_eof(i_eof), .i_abort(i_abort),
        .cfg_w({13'd0, cfg_w}), .cfg_min_area(cfg_min_area),
        .r_valid(r_valid), .r_data(r_data), .r_last(r_last), .r_ready(r_ready),
        .frame_done(frame_done), .st_blob_count(st_blob_count), .st_labels_used(st_labels_used),
        .st_stall_cycles(st_stall_cycles), .st_overflow(st_overflow), .st_abort(st_abort),
        .f_st(f_st), .f_A(f_A), .f_B(f_B), .f_C(f_C), .f_D(f_D), .f_next_label(f_next_label),
        .f_mt_we(f_mt_we), .f_mt_re(f_mt_re), .f_ft_we(f_ft_we),
        .f_mt_wa(f_mt_wa), .f_mt_wd(f_mt_wd), .f_mt_ra(f_mt_ra), .f_mt_q(f_mt_q), .f_ft_wa(f_ft_wa),
        .f_f_dep(f_f_dep), .f_f_cur(f_f_cur), .f_f_orig(f_f_orig), .f_f_q(f_f_q), .f_u_lo(f_u_lo), .f_u_hi(f_u_hi),
        .f_fl_root(f_fl_root), .f_started(f_started), .f_pixdone(f_pixdone), .f_overflow(f_overflow),
        .f_aborted(f_aborted), .f_do_union(f_do_union), .f_ovf_now(f_ovf_now), .f_acc(f_acc), .f_acca(f_acca),
        .f_sc_st(f_sc_st), .f_sc_emit(f_sc_emit), .f_sc_start(f_sc_start), .f_sc_l(f_sc_l), .f_sc_n(f_sc_n),
.f_sc_disc(f_sc_disc),
        .f_ft_re(f_ft_re), .f_ft_ra(f_ft_ra), .f_lb_we(f_lb_we), .f_lb_wa(f_lb_wa), .f_lb_re(f_lb_re), .f_lb_ra(f_lb_ra));

    wire acc_pix   = i_valid && i_ready && !i_abort;   // pixel accepted
    wire acc_abort = i_valid && i_ready && i_abort;    // abort beat accepted
    // first beat of a frame (the core is ready again in the frame_done cycle, so a frame may start there)
    wire fstart    = (acc_pix || acc_abort) && !fopen && (!fwait || frame_done);
    wire rhs       = r_valid && r_ready;
    wire scanning  = (f_st == S_SCAN) || (f_st == S_SWAIT);

    // geometry/config: 1..WMAX x 1..HMAX, may change only while no frame is open
    always @(*) begin
        assume (cfg_w >= 3'd1 && cfg_w <= 3'(`WMAX));
        assume (cfg_h >= 3'd1 && cfg_h <= 3'(`HMAX));
`ifdef MIN_AREA_ZERO
        assume (cfg_min_area == 21'd0);
`endif
    end

    always @(posedge clk) begin
        if (rst) begin
            gx <= 3'd0; gy <= 3'd0; fopen <= 1'b0; fwait <= 1'b0; fabort <= 1'b0;
        end else begin
            if (!fopen && !fwait && !(acc_pix || acc_abort)) begin
                cfg_w <= in_w; cfg_h <= in_h; cfg_min_area <= in_min_area;
            end
            if (frame_done) fwait <= 1'b0;      // before the accept logic: a new frame may start this cycle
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
    reg  [2:0]  rb;            // beat index within a 5-beat record / marker
    reg  [31:0] prev_beat;
    reg  [6:0]  area_sum;      // sum of record beat 3 (area) this frame (max 36 < 128)
    reg  [6:0]  fg_cnt;        // foreground pixels accepted this frame
    reg  [4:0]  rec_cnt;       // complete records this frame
    reg         pend;          // frame started, marker not yet seen
    reg         past_valid;
    reg         p_rv_stall;    // r_valid && !r_ready in previous cycle
    reg  [31:0] p_rdata;
    reg         p_rlast;
    reg         p_rhs_last, p2_rhs_last;
    reg  [7:0]  wait_cnt;      // cycles in fwait with the record port free

    always @(posedge clk) begin
        past_valid <= init_done;
        p_rv_stall <= r_valid && !r_ready;
        p_rdata    <= r_data;
        p_rlast    <= r_last;
        p_rhs_last <= rhs && r_last;
        p2_rhs_last <= p_rhs_last;
        if (rst) begin
            rb <= 3'd0; area_sum <= '0; fg_cnt <= '0; rec_cnt <= '0; pend <= 1'b0; wait_cnt <= '0;
        end else begin
            if (acc_pix && i_bit) fg_cnt <= fg_cnt + 7'd1;
            if (fstart) pend <= 1'b1;
            if (!fwait || frame_done) wait_cnt <= '0;
            else if (r_ready || !r_valid) wait_cnt <= wait_cnt + 8'd1;
            if (rhs) begin
                prev_beat <= r_data;
                if (r_last) begin
                    rb <= 3'd0; area_sum <= '0; fg_cnt <= '0; rec_cnt <= '0; pend <= 1'b0;
                end else begin
                    rb <= (rb == 3'd4) ? 3'd0 : rb + 3'd1;
                    if (rb == 3'd2) area_sum <= area_sum + r_data[6:0];
                    if (rb == 3'd4) rec_cnt <= rec_cnt + 5'd1;
                end
            end
        end
    end

    // overflow seen in the current frame (cleared at the marker)
    reg frame_ovf;
    always @(posedge clk)
        if (rst || (rhs && r_last)) frame_ovf <= 1'b0;
        else if (f_acc && f_ovf_now) frame_ovf <= 1'b1;
    reg [1:0] n_mark;  // markers accepted (saturating)
    always @(posedge clk) if (rst) n_mark <= 2'd0; else if (rhs && r_last && n_mark != 2'd3) n_mark <= n_mark + 2'd1;
`ifdef COVER_OVF
    // overflow is reachable (needs MAX_LABELS-1 < allocatable labels, i.e. -DML=4 or 8 on <=6x6 frames)
    always @(posedge clk) if (init_done) begin
        cover (f_acc && f_ovf_now);
        cover (rhs && r_last && r_data[0]);
    end
`endif
`ifdef COVER_TWO
    // second complete marker (two consecutive frames), first one with overflow
    always @(posedge clk) if (init_done) cover (rhs && r_last && n_mark == 2'd1);
`endif

    // ------------------------------------------------------------------ tracked label + MT shadow
    (* anyconst *) reg [LW-1:0] trk;
    reg [LW-1:0] sh_mt;        // shadow of MT[trk], updated from the MT write port (no init: RAM is uninitialised)
    always @(posedge clk) if (f_mt_we && f_mt_wa == trk) sh_mt <= f_mt_wd;
    wire trk_alloc = ({1'b0, trk} < f_next_label);
    // is_root for the tracked label, as seen by a write in the current cycle (same-cycle MT write wins)
    wire trk_root_now = (f_mt_we && f_mt_wa == trk) ? (f_mt_wd == trk) : (sh_mt == trk);
    always @(*) assume (trk != '0);

    // scanner bookkeeping (no record twice)
    reg          sc_any;
    reg [LW-1:0] sc_last_l;
    reg          trk_emitted;
    always @(posedge clk) begin
        if (rst || (f_sc_st == SC_IDLE && f_sc_start)) begin
            sc_any <= 1'b0; sc_last_l <= '0; trk_emitted <= 1'b0;
        end else if (f_sc_st == SC_DEC && f_sc_emit) begin
            sc_any <= 1'b1; sc_last_l <= f_sc_l;
            if (f_sc_l == trk) trk_emitted <= 1'b1;
        end
    end

    // ================================================================== properties
    always @(posedge clk) if (init_done) begin
`ifdef CHECK_P1
        // P1a: every MT write in the pixel phase links downwards (MT[l] <= l) and never to background
        if (f_mt_we && !scanning) assert (f_mt_wd <= f_mt_wa && f_mt_wd != '0);
        // P1b: scanner MT writes only clear
        if (f_mt_we && scanning) assert (f_mt_wd == '0);
        // P1c: tracked label: allocated => 1 <= MT[l] <= l (pixel phase)
        if (!scanning && trk_alloc) assert (sh_mt != '0 && sh_mt <= trk);
        // P1d: label counter bound
        assert (f_next_label <= (LW+1)'(MAX_LABELS) && f_next_label != '0);
`ifdef AUX
        // auxiliary invariants (true facts, also checked) that strengthen the PDR induction
        if (f_st == S_FRD || f_st == S_FCH1 || f_st == S_FCHK)
            assert (f_f_cur != '0 && f_f_cur <= f_f_orig && {1'b0, f_f_orig} < f_next_label);
        if (f_st == S_FCHK) assert (f_f_q != '0 && f_f_q <= f_f_cur);
        if (f_st == S_FCHK && f_f_cur == trk) assert (f_f_q == sh_mt);                 // f_q == MT[f_cur]
        if (f_st == S_FCH1 && f_f_cur == trk) assert (f_mt_q == sh_mt);                // RAM out == MT[f_cur]
        if (f_st == S_FCHK && f_f_q != f_f_cur && f_f_q == trk) assert (f_mt_q == sh_mt); // speculative chase
        if (f_st == S_UN1 || f_st == S_UN2 || f_st == S_UN3 || f_st == S_UN4)
            assert (f_u_lo != '0 && f_u_lo < f_u_hi && {1'b0, f_u_hi} < f_next_label);
        if (f_st == S_PIX) assert ({1'b0, f_A} < f_next_label && {1'b0, f_B} < f_next_label &&
                                   {1'b0, f_C} < f_next_label && {1'b0, f_D} < f_next_label);
        assert (f_st <= 5'd14 || f_st == 5'd16 || f_st == 5'd17);
`endif
`endif
`ifdef CHECK_P2
        // P2a: FT writes in the pixel phase go to roots (tracked label)
        if (f_ft_we && !scanning && f_ft_wa == trk) assert (trk_root_now);
        // P2b: FT writes in the pixel phase go to allocated labels (or the label being allocated)
        if (f_ft_we && !scanning) assert (f_ft_wa != '0 &&
            (({1'b0, f_ft_wa} < f_next_label) || (f_st == S_PIX && {1'b0, f_ft_wa} == f_next_label)));
        // P2c: window registers hold allocated labels and (tracked) roots while waiting for a pixel
        if (f_st == S_PIX) assert ({1'b0, f_A} < f_next_label && {1'b0, f_B} < f_next_label &&
                                   {1'b0, f_C} < f_next_label && {1'b0, f_D} < f_next_label);
        if (f_st == S_PIX && f_started && !f_pixdone)
            assert ((f_A != trk || trk_root_now) && (f_B != trk || trk_root_now) &&
                    (f_C != trk || trk_root_now) && (f_D != trk || trk_root_now));
        // P2d: a union links a root (hi) below another root (lo)
        if (f_st == S_UN1) assert (f_mt_we && (f_mt_wd != trk || sh_mt == trk) && (f_mt_wa != trk || sh_mt == trk));
`endif
`ifdef CHECK_P3
        // P3: area conservation (MIN_AREA = 0): sum of emitted areas == fg pixels accepted,
        //     for frames without overflow/abort; flag consistency with the harness' abort knowledge
        if (rhs && r_last) begin
            assert (r_data[1] == fabort);
            if (!r_data[0] && !r_data[1]) assert (area_sum == fg_cnt);
        end
`endif
`ifdef CHECK_P4
`ifndef P4_NO_CTRL
        // P4a: record stream stability
        if (past_valid && p_rv_stall) assert (r_valid && r_data == p_rdata && r_last == p_rlast);
        // P4b: exactly one marker per frame: a marker only for an open frame whose last pixel/abort was
        //      accepted; no new frame before the previous marker; bounded drain (r_ready-fair) => at least one
        if (rhs && r_last) assert (pend && fwait);
        if (fstart) assert (!pend);
        // marker handshake at t -> scanner done at t+1 -> frame_done at t+2
        if (frame_done) assert (p2_rhs_last);
        assert (wait_cnt < 8'd120);
`endif
`ifndef P4_NO_SCAN
        // P4c: marker framing: M0 tag, blob_count == records in this group, record/marker beat alignment
        if (rhs && r_last) begin
            assert (rb == 3'd1 && prev_beat[31:24] == 8'hEF && prev_beat[15:0] == {11'd0, rec_cnt});
            if (r_data[1:0] != 2'b00) assert (rec_cnt == '0);
        end
        if (rhs && !r_last && rb == 3'd0 && r_data[31:24] != 8'hEF) assert (r_data[31:16] < 16'(MAX_W) && r_data[15:0] < 16'(MAX_W));
        // P4d: no record emitted twice per frame (emitted labels strictly increase; tracked root at most once)
        if (f_sc_st == SC_DEC && f_sc_emit) assert (!sc_any || f_sc_l > sc_last_l);
        if (f_sc_st == SC_DEC && f_sc_emit && f_sc_l == trk) assert (!trk_emitted);
        if (f_sc_st == SC_CHK || f_sc_st == SC_DEC) assert (f_sc_l >= 1 && f_sc_l <= f_sc_n);
        if (f_sc_st == SC_DEC && f_sc_disc) assert (!f_sc_emit);
        if (f_sc_start) assert (f_sc_st == SC_IDLE);
`endif
`ifndef P4_NO_CTRL
        // P4e: input not ready while scanning, nor at all between the eof/abort accept and frame_done
        if (scanning) assert (!i_ready);
        if (fwait && !frame_done) assert (!i_ready);
`endif
`ifndef P4_NO_RAM
        // P4h: overflow bookkeeping: M1 overflow flag == an allocation was refused in this frame;
        //      on overflow labels_used == MAX_LABELS-1
        if (rhs && r_last) begin
            assert (r_data[0] == (frame_ovf || (f_acc && f_ovf_now)));
            if (r_data[0]) assert (r_data[31:16] == 16'(MAX_LABELS - 1));
        end
        // P4g: sdp_ram is (* no_rw_check *): no RAM is read and written at the same address in one cycle
        assert (!(f_mt_we && f_mt_re && f_mt_wa == f_mt_ra));
        assert (!(f_ft_we && f_ft_re && f_ft_wa == f_ft_ra));
        assert (!(f_lb_we && f_lb_re && f_lb_wa == f_lb_ra));
        // P4f: harness/DUT agree on accept
        assert (acc_pix == f_acc && acc_abort == f_acca);
`endif
`endif
    end

`ifdef COVER_C1
    // C1a: find of depth >= 2 reaching its root -> first-hop compression write MT[f_orig] <= root in the final
    //      S_FCHK cycle (decision on the registered f_q = MT[f_cur]) (chain l -> p -> root)
    // C1b: find of depth >= 3 (chain l -> p -> q -> root), the "3-deep merge chain"
    // C1c: a complete frame (marker accepted) after C1b, so the trace contains the whole frame + scan
    wire c1a = f_st == S_FCHK && f_f_q == f_f_cur && f_f_dep[1] && f_mt_we && f_mt_wa == f_f_orig && f_mt_wd == f_f_cur;
    wire c1b = f_st == S_FCHK && f_f_q == f_f_cur && f_f_dep == 2'd3;
`ifdef COVER_AS_ASSERT
    // the same covers as safety targets for `abc pdr` (sby cover mode only drives smtbmc): a counterexample
    // to assert(!c) is a witness trace for cover(c). Prove-PASS would mean the cover is unreachable.
    always @(posedge clk) if (init_done) begin
`ifdef C1_A
        assert (!c1a);
`endif
`ifdef C1_B
        assert (!c1b);
`endif
    end
`endif
    reg seen_c1b;
    always @(posedge clk) if (rst) seen_c1b <= 1'b0;
        else if (f_st == S_FCHK && f_f_q == f_f_cur && f_f_dep == 2'd3) seen_c1b <= 1'b1;
    always @(posedge clk) if (init_done) begin
`ifdef C1_A
        cover (c1a);
`endif
`ifdef C1_B
        cover (c1b);
`endif
`ifdef C1_C
        cover (seen_c1b && rhs && r_last && r_data[1:0] == 2'b00);
`endif
`ifdef C4_FRAME
        // depth witness for P4: a complete 4x4 frame with core stalls and record back-pressure
        cover (frame_cov_ok && rhs && r_last);
`endif
`ifdef C4_WORST
        // depth-formula check: the worst-case 4x4 frame of formal/frame_depth.py, no bubbles, no back-pressure
        cover (rhs && r_last && worst_seen);
`endif
    end
`endif

`ifdef FRAME_PAT
    // directed frame: drive exactly the image `FRAME_PAT (bit gy*PAT_W+gx), `PAT_W x `PAT_H, i_valid=1
    // (use with NO_ABORT; r_ready per R_READY_ONE). With FRAME_PAT2 the second and later frames use that image
    // instead (two-frame runs: the scanner must have cleared MT/FT for frame 2 to be correct).
    localparam logic [`PAT_W*`PAT_H-1:0] FPAT = `FRAME_PAT;
`ifdef FRAME_PAT2
    localparam logic [`PAT_W*`PAT_H-1:0] FPAT2 = `FRAME_PAT2;
`else
    localparam logic [`PAT_W*`PAT_H-1:0] FPAT2 = `FRAME_PAT;
`endif
    reg not_first;     // a marker has been accepted
    always @(posedge clk) if (rst) not_first <= 1'b0; else if (rhs && r_last) not_first <= 1'b1;
    always @(*) begin
        assume (cfg_w == 3'(`PAT_W) && cfg_h == 3'(`PAT_H));
        if (init_done) assume (in_valid);
        assume (in_bit == (not_first ? FPAT2[gy * `PAT_W + gx] : FPAT[gy * `PAT_W + gx]));
    end
`endif
    reg worst_seen;
    always @(posedge clk) if (rst) worst_seen <= 1'b0; else if (acc_pix && i_eof) worst_seen <= 1'b1;

    // 4x4 full-frame witness bookkeeping (used by C4_FRAME)
    reg saw_stall, saw_bp, saw_44;
    wire frame_cov_ok = saw_stall && saw_bp && saw_44;
    always @(posedge clk) begin
        if (rst) begin saw_stall <= 1'b0; saw_bp <= 1'b0; saw_44 <= 1'b0; end
        else begin
            if (f_started && !f_pixdone && !i_ready && i_valid) saw_stall <= 1'b1;
            if (r_valid && !r_ready) saw_bp <= 1'b1;
            if (acc_pix && i_eof && cfg_w == 3'd4 && cfg_h == 3'd4 && !fabort) saw_44 <= 1'b1;
        end
    end
endmodule
`default_nettype wire
