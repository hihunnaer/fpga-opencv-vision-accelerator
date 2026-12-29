// lk_formal: SymbiYosys harness for cca_link_core (v2.0) at small parameters (RINGS x COLS frames, MAX_LABELS).
// Clocked immediate assertions (Yosys 0.33 rejects concurrent SVA); they mirror tb/sva/rimg_sva.sv. Internal
// state is observed through the `ifdef FORMAL output ports of cca_link_core.
//
// Environment: the core is driven directly with per-pixel {obst, link_left, link_up, link_wrap} (the front end is
// verified in simulation). With FRAME_ANYCONST one symbolic frame (anyconst) is repeated back to back, so every
// run covers consecutive frames (state leaks). Link bits are constrained to the front-end contract: links only
// between obstacle pixels, no left link on ring 0, no up link on column 0, wrap links only on the last column.
// Features: px = ring, py = column, pz = ring - column (small, position dependent). N_MIN = 1, or with NMIN_ANY
// a symbolic (anyconst, unconstrained 20-bit) N_MIN.
//   K1  MT writes keep parent <= label; union operands are distinct roots (shadow MT from the write port);
//       FT read-modify-writes target roots; provisional label <= allocated labels; no same-address read+write
//   K2  find cache coherent in S_PIX: c_raw != 0 -> root_sMT(c_raw) == c_root
//   K3  at every footer: emitted object points + filtered + dropped == obstacle pixels (counted by the harness)
//       == footer word 2; without overflow (MAX_LABELS-1 >= RINGS*COLS) the number of objects == the number of
//       connected components of the symbolic link graph (reference: min-label propagation, no union-find) and
//       no pixel is dropped. With NMIN_ANY (symbolic N_MIN): emitted objects / their points == the components
//       of size >= N_MIN / their pixels, footer filtered count (word 1 [31:16]) and filtered points (word 3) ==
//       the components of size < N_MIN / their pixels (reference component sizes from the same propagation)
//   K4  object / debug ports hold valid and data under back-pressure; packets are 8 beats, TLAST on beat 7
//   K5  bounded completion: a frame's footer is sent at most FRAME_MAX cycles after its first pixel is presented
//       (so a BMC depth > FRAME_MAX + 2 checks K3 for EVERY symbolic frame, not just the short ones)
// Defines: R, CC, ML (core parameters), FRAME_ANYCONST, VALID_ONE, OREADY_ONE, DBG (debug stream on),
// NMIN_ANY, CHECK_K, COVER_WRAP / COVER_DROP / COVER_COMPRESS (written as assert(!c): FAIL = cover reached), FRAME_MAX.
`default_nettype none

`ifndef R
`define R 3
`endif
`ifndef CC
`define CC 2
`endif
`ifndef ML
`define ML 8
`endif
`ifndef FRAME_MAX
`define FRAME_MAX 400
`endif

module lk_formal (
    input wire        clk,
    input wire        in_valid,
    input wire        in_o_ready,
    input wire        in_d_ready,
    input wire [3:0]  in_pix
);
    localparam int RINGS = `R;
    localparam int COLS = `CC;
    localparam int N = RINGS * COLS;
    localparam int ML = `ML;
    localparam int LW = $clog2(ML);
    localparam logic [4:0] S_PIX = 5'd0, S_FCHK = 5'd3, S_UN1 = 5'd4, S_UN4 = 5'd7, S_FL3 = 5'd10;

    reg init_done = 1'b0;
    always @(posedge clk) init_done <= 1'b1;
    wire rst = !init_done;

    // ------------------------------------------------------------------ frame environment
    reg [7:0] gx, gy;
    wire [7:0] gi = gy * RINGS + gx;
`ifdef FRAME_ANYCONST
    (* anyconst *) reg [N-1:0] img_o, img_l, img_u, img_w;
`else
    reg [N-1:0] img_o, img_l, img_u, img_w;
    always @(*) begin img_o = '0; img_l = '0; img_u = '0; img_w = '0;
        img_o[gi] = in_pix[0]; img_l[gi] = in_pix[1]; img_u[gi] = in_pix[2]; img_w[gi] = in_pix[3]; end
`endif
    // front-end contract on the link bits
    integer k;
    always @(*) begin
        for (k = 0; k < N; k = k + 1) begin
            if (img_l[k]) assume (img_o[k] && (k % RINGS != 0) && img_o[(k >= 1) ? k - 1 : 0]);
            if (img_u[k]) assume (img_o[k] && (k >= RINGS) && img_o[(k >= RINGS) ? k - RINGS : 0]);
            if (img_w[k]) assume (img_o[k] && (k >= N - RINGS) && img_o[k % RINGS]);
        end
    end
`ifdef VALID_ONE
    wire i_valid = 1'b1;
`else
    wire i_valid = in_valid;
`endif
`ifdef OREADY_ONE
    wire o_ready = 1'b1;
    wire d_ready = 1'b1;
`else
    wire o_ready = in_o_ready;
    wire d_ready = in_d_ready;
`endif
`ifdef NMIN_ANY
    (* anyconst *) reg [19:0] n_min;
`else
    wire [19:0] n_min = 20'd1;
`endif
`ifdef DBG
    wire dbg_en = 1'b1;
`else
    wire dbg_en = 1'b0;
`endif

    wire        i_ready, o_valid, o_last, o_user, d_valid, d_last, frame_done, st_overflow;
    wire [31:0] o_data, d_data, st_stall;
    wire [15:0] st_n_obj, st_n_alloc;
    wire [4:0]  f_st;
    wire        f_acc, f_union, f_alloc, f_drop, f_started, f_pixdone;
    wire [LW-1:0] f_lf, f_u_lo, f_u_hi, f_D, f_c_raw, f_c_root, f_n_alloc;
    wire        f_mt_we, f_mt_re, f_ft_we, f_ft_re;
    wire [LW-1:0] f_mt_wa, f_mt_wd, f_mt_ra, f_ft_wa, f_ft_ra;
    wire [31:0] f_n_obst, f_dropped, f_filt_pts;
    wire [19:0] f_cnt_q;

    wire [15:0] px = 16'(gx);
    wire [15:0] py = 16'(gy);
    cca_link_core #(.RINGS(RINGS), .COLS(COLS), .MAX_LABELS(ML)) dut (
        .clk(clk), .rst(rst), .i_valid(i_valid), .i_ready(i_ready),
        .i_obst(img_o[gi]), .i_ll(img_l[gi]), .i_lu(img_u[gi]), .i_lw(img_w[gi]), .i_cls({img_o[gi], 1'b0}),
        .i_px(px), .i_py(py), .i_pz(px - py),
        .cfg_n_min(n_min), .cfg_dbg_en(dbg_en),
        .o_valid(o_valid), .o_ready(o_ready), .o_data(o_data), .o_last(o_last), .o_user(o_user),
        .d_valid(d_valid), .d_ready(d_ready), .d_data(d_data), .d_last(d_last),
        .frame_done(frame_done), .st_n_obj(st_n_obj), .st_n_alloc(st_n_alloc), .st_stall(st_stall),
        .st_overflow(st_overflow),
        .f_st(f_st), .f_acc(f_acc), .f_union(f_union), .f_alloc(f_alloc), .f_drop(f_drop), .f_started(f_started),
        .f_pixdone(f_pixdone), .f_lf(f_lf), .f_u_lo(f_u_lo), .f_u_hi(f_u_hi), .f_D(f_D), .f_c_raw(f_c_raw),
        .f_c_root(f_c_root), .f_n_alloc(f_n_alloc), .f_mt_we(f_mt_we), .f_mt_re(f_mt_re), .f_ft_we(f_ft_we),
        .f_ft_re(f_ft_re), .f_mt_wa(f_mt_wa), .f_mt_wd(f_mt_wd), .f_mt_ra(f_mt_ra), .f_ft_wa(f_ft_wa),
        .f_ft_ra(f_ft_ra), .f_n_obst(f_n_obst), .f_dropped(f_dropped), .f_filt_pts(f_filt_pts), .f_cnt_q(f_cnt_q));

    wire acc = i_valid && i_ready;
`ifndef VALID_ONE
    // AXI4-Stream source rule (as rimg_fe drives the core: its pipeline holds on !i_ready): once presented, a pixel
    // stays valid and unchanged until accepted. Without it the core's pass-through debug beat (d_valid follows
    // i_valid) cannot be stable, which is an environment artefact, not a core property.
    reg       hold_q;
    reg [3:0] pix_q;
    always @(posedge clk) begin hold_q <= !rst && i_valid && !i_ready; pix_q <= in_pix; end
    always @(*) if (hold_q) begin
        assume (i_valid);
`ifndef FRAME_ANYCONST
        assume (in_pix == pix_q);
`endif
    end
`endif
    wire ofire = o_valid && o_ready;
    wire footer_end = ofire && o_user && o_last;

    // ------------------------------------------------------------------ reference: components of the link graph
    reg [7:0] rl [0:N-1];
    reg [7:0] ncomp, nobst_ref, csz, ncomp_ge, nfilt_ref;
    reg [31:0] pts_ge, filt_ref;
    integer it, e, f2;
    always @(*) begin
        for (e = 0; e < N; e = e + 1) rl[e] = img_o[e] ? 8'(e + 1) : 8'd0;
        for (it = 0; it < N; it = it + 1)
            for (e = 0; e < N; e = e + 1) begin
                if (img_l[e] && e >= 1) begin
                    if (rl[(e >= 1) ? e - 1 : 0] < rl[e]) rl[e] = rl[(e >= 1) ? e - 1 : 0];
                    else rl[(e >= 1) ? e - 1 : 0] = rl[e];
                end
                if (img_u[e] && e >= RINGS) begin
                    if (rl[(e >= RINGS) ? e - RINGS : 0] < rl[e]) rl[e] = rl[(e >= RINGS) ? e - RINGS : 0];
                    else rl[(e >= RINGS) ? e - RINGS : 0] = rl[e];
                end
                if (img_w[e]) begin
                    if (rl[e % RINGS] < rl[e]) rl[e] = rl[e % RINGS]; else rl[e % RINGS] = rl[e];
                end
            end
        ncomp = 8'd0; nobst_ref = 8'd0; ncomp_ge = 8'd0; nfilt_ref = 8'd0; pts_ge = 0; filt_ref = 0;
        for (e = 0; e < N; e = e + 1) begin
            if (img_o[e]) nobst_ref = nobst_ref + 8'd1;
            if (img_o[e] && rl[e] == 8'(e + 1)) begin
                ncomp = ncomp + 8'd1;
                csz = 8'd0;
                for (f2 = 0; f2 < N; f2 = f2 + 1) if (img_o[f2] && rl[f2] == 8'(e + 1)) csz = csz + 8'd1;
                if ({12'd0, csz} >= n_min) begin ncomp_ge = ncomp_ge + 8'd1; pts_ge = pts_ge + {24'd0, csz}; end
                else begin nfilt_ref = nfilt_ref + 8'd1; filt_ref = filt_ref + {24'd0, csz}; end
            end
        end
    end

    // ------------------------------------------------------------------ shadow MT, harness counters
    reg [LW-1:0] sMT [0:ML-1];
    integer m;
    initial for (m = 0; m < ML; m = m + 1) sMT[m] = LW'(m);
    always @(posedge clk) if (!rst && f_mt_we) sMT[f_mt_wa] <= f_mt_wd;
    function automatic [LW-1:0] sroot(input [LW-1:0] l);
        integer j;
        reg [LW-1:0] c;
        begin
            c = l;
            for (j = 0; j < ML; j = j + 1) c = sMT[c];
            sroot = c;
        end
    endfunction

    reg [31:0] obst_cnt, emit_pts, emit_n, fcyc;
    reg [2:0]  pk;
    reg        fopen, wrapped, dropped_any, compressed;
    reg [31:0] foot1, foot2, foot3;
    reg        p_ov, p_dv;
    reg [33:0] p_o;
    reg [32:0] p_d;
    always @(posedge clk) begin
        if (rst) begin
            gx <= 8'd0; gy <= 8'd0; obst_cnt <= 0; emit_pts <= 0; emit_n <= 0; pk <= 3'd0; fopen <= 1'b0; fcyc <= 0;
            wrapped <= 1'b0; dropped_any <= 1'b0; compressed <= 1'b0; foot1 <= 0; foot2 <= 0; foot3 <= 0; p_ov <= 1'b0; p_dv <= 1'b0;
            p_o <= 0; p_d <= 0;
        end else begin
            p_ov <= o_valid && !o_ready; p_o <= {o_user, o_last, o_data};
            p_dv <= d_valid && !d_ready; p_d <= {d_last, d_data};
            if (i_valid) fopen <= 1'b1;
            if (fopen && !footer_end) fcyc <= fcyc + 1; else fcyc <= 0;
            if (acc) begin
                if (img_o[gi]) obst_cnt <= obst_cnt + 1;
                if (gx == 8'(RINGS - 1)) begin
                    gx <= 8'd0;
                    gy <= (gy == 8'(COLS - 1)) ? 8'd0 : gy + 8'd1;
                end else gx <= gx + 8'd1;
            end
            if (ofire) begin
                pk <= pk + 3'd1;
                if (pk == 3'd0 && !o_user) begin emit_pts <= emit_pts + {12'd0, o_data[19:0]}; emit_n <= emit_n + 1; end
                if (pk == 3'd1 && o_user) foot1 <= o_data;
                if (pk == 3'd2 && o_user) foot2 <= o_data;
                if (pk == 3'd3 && o_user) foot3 <= o_data;
                if (pk == 3'd5 && o_user && o_data[31:16] != 16'd0) wrapped <= 1'b1;
            end
            if (f_drop) dropped_any <= 1'b1;
            if (f_st == S_FCHK && f_mt_we) compressed <= 1'b1;
            if (footer_end) begin obst_cnt <= 0; emit_pts <= 0; emit_n <= 0; fopen <= 1'b0; end
        end
    end

`ifdef CHECK_K
    always @(posedge clk) begin
        if (!rst) begin
            // K1
            if (f_mt_we) assert (f_mt_wd <= f_mt_wa);
            if (f_st == S_UN1) assert (sMT[f_u_lo] == f_u_lo && sMT[f_u_hi] == f_u_hi && f_u_lo < f_u_hi && f_u_lo != '0);
            if (f_ft_we && (f_st == S_UN4 || f_st == S_FL3)) assert (sMT[f_ft_wa] == f_ft_wa);
            if (f_acc) assert (f_lf <= (f_alloc ? f_n_alloc + 1'b1 : f_n_alloc));
            assert (!(f_mt_we && f_mt_re && f_mt_wa == f_mt_ra));
            assert (!(f_ft_we && f_ft_re && f_ft_wa == f_ft_ra));
            // K2
            if (f_st == S_PIX && f_c_raw != '0) assert (sroot(f_c_raw) == f_c_root && sMT[f_c_root] == f_c_root);
            // K3
            if (footer_end) begin
                assert (emit_pts + f_filt_pts + f_dropped == obst_cnt);
                assert (foot2 == obst_cnt && f_n_obst == obst_cnt);
`ifdef FRAME_ANYCONST
                assert (obst_cnt == {24'd0, nobst_ref});
`ifdef NMIN_ANY
                // footer words 1 and 3 are sent before footer_end (beats 1, 3 of the 8-beat footer)
                if (ML - 1 >= N) assert (emit_n == {24'd0, ncomp_ge} && emit_pts == pts_ge && f_dropped == 0
                                         && foot1[31:16] == {8'd0, nfilt_ref} && foot3 == filt_ref);
`else
                if (ML - 1 >= N) assert (emit_n == {24'd0, ncomp} && f_dropped == 0);
`endif
`endif
            end
            // K4
            if (p_ov) assert (o_valid && {o_user, o_last, o_data} == p_o);
            if (p_dv) assert (d_valid && {d_last, d_data} == p_d);
            if (ofire) assert (o_last == (pk == 3'd7));
`ifdef BOUNDED
            // K5 (only meaningful with VALID_ONE and OREADY_ONE)
            assert (fcyc <= `FRAME_MAX);
`endif
        end
    end
`endif
`ifdef COVER_WRAP
    always @(posedge clk) if (!rst) assert (!(footer_end && wrapped));
`endif
`ifdef COVER_DROP
    always @(posedge clk) if (!rst) assert (!(footer_end && dropped_any));
`endif
`ifdef COVER_COMPRESS
    always @(posedge clk) if (!rst) assert (!(footer_end && compressed));
`endif
endmodule
