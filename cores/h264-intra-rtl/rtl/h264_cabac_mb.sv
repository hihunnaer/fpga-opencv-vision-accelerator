// h264_cabac_mb.sv -- CABAC binarization + ctxIdxInc of one macroblock (golden/cabac.py SliceCoder).
//
// Started by h264_bs_ctrl per MB with the packet metadata; reads the MB's levels from the level-buffer
// bank (same layout as the CAVLC path: luma 4x4 block b at word 4b, luma DC at 64, chroma DC at 68/69,
// chroma AC at 70 + 4*(4*comp + b); 4 x 13-bit raster lanes per word) and emits bins to
// h264_cabac_engine, one per clock when the engine is ready:
//   mb_skip_flag (P), mb_type (I: I_NxN / I16x16 / I_PCM, P: P_L0_16x16 / I_PCM), Intra4x4 modes,
//   intra_chroma_pred_mode, mvd_l0 (UEG3), coded_block_pattern, mb_qp_delta (always 0), residual
//   blocks (coded_block_flag, significance map, coeff_abs_level_minus1 UEG0, sign), end_of_slice_flag.
// I_PCM: after mb_type (terminate 1 = EncodeFlush) pcm_req is raised; h264_bs_ctrl writes the
// alignment + samples, re-initialises the engine and pulses pcm_done; then end_of_slice_flag.
// Neighbour state (9.3.3.1.1): left MB in registers, top MB in a line buffer indexed by mbx;
// A / B are available when mbx > 0 / the MB row above is in the same slice (topav; v2.1 slices are
// whole MB rows, so A is always in the slice when mbx > 0).
module h264_cabac_mb #(
    parameter int MAX_W = 2048
) (
    input  logic        clk,
    input  logic        rst_n,
    input  logic        start,
    // MB metadata (stable while busy)
    input  logic        isp,            // P slice
    input  logic        skip,
    input  logic        pcm,
    input  logic        i4,
    input  logic        cbpl,           // I16: AC present (cbp luma 15)
    input  logic [3:0]  cbpl4,          // I_NxN / P: coded 8x8 blocks
    input  logic [1:0]  cbpc,
    input  logic [1:0]  cmode,
    input  logic [1:0]  lmode,
    input  logic [63:0] mcode,          // I_NxN: {flag, rem[2:0]} per block
    input  logic [7:0]  mvdx,
    input  logic [7:0]  mvdy,
    input  logic [7:0]  mbx,
    input  logic        topav,          // MB above available (exists, same slice)
    input  logic        last_mb,        // last MB of the slice (end_of_slice_flag)
    // level buffer
    output logic [6:0]  lb_addr,
    input  logic [51:0] lb_data,        // 1-cycle latency
    // engine
    output logic        b_valid,
    input  logic        b_ready,
    output logic [1:0]  b_kind,
    output logic [8:0]  b_ctx,
    output logic        b_val,
    output logic        pcm_req,
    input  logic        pcm_done,
    output logic        done
);
    localparam int MAX_WMB = MAX_W / 16;
    localparam logic [2:0] T_I16 = 3'd0, T_I4 = 3'd1, T_PCM = 3'd2, T_SKIP = 3'd3, T_P16 = 3'd4;
    localparam logic [1:0] K_DEC = 2'd0, K_BYP = 2'd1, K_TERM = 2'd2;

    // ------------------------------------------------------------------ neighbour records
    // {type[2:0], cbp_l[3:0], cbp_c[1:0], cm_nz, |mvdx|[6:0], |mvdy|[6:0], dc_cbf, cbf4 edge[3:0],
    //  cdc_cbf[1:0], cac edge[3:0] = {cr[1:0], cb[1:0]}}  (35 bits)
    // edge: top record = bottom row (x 0..3 / chroma x 0..1), left record = right column (y 0..3 / 0..1)
    logic [34:0] top_mem [0:MAX_WMB-1];
    logic [34:0] top_q, left_r, top_r;
    logic        av_a, av_b;
    logic [2:0]  a_t, b_t;
    logic [3:0]  a_cl, b_cl;
    logic [1:0]  a_cc, b_cc;
    /* verilator lint_off UNUSEDSIGNAL */
    logic        b_cm;
    /* verilator lint_on UNUSEDSIGNAL */
    logic        a_cm, a_dc, b_dc;
    /* verilator lint_off UNUSEDSIGNAL */
    logic [6:0]  b_mx, b_my;            // top_r copies; the header ctxIdxInc reads top_q in S_NB2 (q_*)
    /* verilator lint_on UNUSEDSIGNAL */
    logic [6:0]  a_mx, a_my;
    logic [3:0]  a_e4, b_e4, a_ec, b_ec;
    logic [1:0]  a_cd, b_cd;
    assign {a_t, a_cl, a_cc, a_cm, a_mx, a_my, a_dc, a_e4, a_cd, a_ec} = left_r;
    assign {b_t, b_cl, b_cc, b_cm, b_mx, b_my, b_dc, b_e4, b_cd, b_ec} = top_r;

    // ------------------------------------------------------------------ current MB
    logic [2:0]  ty;
    logic [3:0]  cl;                    // cbp luma (I16: 0 / 15)
    logic [15:0] cbf4;                  // by luma4x4BlkIdx
    logic [7:0]  cacf;                  // [comp*4 + cy*2 + cx]
    logic [1:0]  cdcf;
    logic        dcf;
    logic [6:0]  amx, amy;
    always_comb begin
        if (isp) ty = skip ? T_SKIP : (pcm ? T_PCM : T_P16);
        else ty = pcm ? T_PCM : (i4 ? T_I4 : T_I16);
        cl = (ty == T_I16) ? {4{cbpl}} : ((ty == T_PCM || ty == T_SKIP) ? 4'd0 : cbpl4);
        amx = mvdx[7] ? 7'(-mvdx) : mvdx[6:0];
        amy = mvdy[7] ? 7'(-mvdy) : mvdy[6:0];
    end
    logic intra;
    assign intra = (ty == T_I16) || (ty == T_I4);

    // ------------------------------------------------------------------ sequencer
    localparam logic [4:0] S_IDLE = 5'd0, S_NB = 5'd1, S_SKIP = 5'd2, S_MBT = 5'd3, S_I4M = 5'd4,
                           S_CPM = 5'd5, S_MVD = 5'd6, S_CBP = 5'd7, S_QPD = 5'd8, S_BSEL = 5'd9,
                           S_LD = 5'd10, S_CBF = 5'd11, S_MAP = 5'd12, S_LP0 = 5'd13, S_LPN = 5'd14,
                           S_SUF = 5'd15, S_SGN = 5'd16, S_PCMW = 5'd17, S_EOS = 5'd18, S_END = 5'd19,
                           S_BSEL0 = 5'd20, S_NB2 = 5'd21, S_NZ = 5'd22, S_LV = 5'd23;
    logic [4:0]  st;
    logic [4:0]  sub;                   // step inside an element
    logic [3:0]  ib;                    // I4 block
    logic        comp;                  // mvd component
    logic [4:0]  bi;                    // residual block 0..26 (as h264_bs_ctrl)

    // ---- residual block decode (registered from bi)
    logic        r_en, r_ldc, r_cdc, r_ch, r_cmp, r_16;
    logic [6:0]  r_base;
    logic [2:0]  r_nw;
    logic [2:0]  r_cat;
    logic [3:0]  r_blk;                 // luma blkIdx / chroma 4x4 index (cy*2+cx)
    always_ff @(posedge clk) begin
        logic [3:0] lb;
        logic [2:0] j;
        lb = 4'(bi - 5'd1);
        j  = 3'(bi - 5'd19);
        r_en <= 1'b0; r_ldc <= 1'b0; r_cdc <= 1'b0; r_ch <= 1'b0; r_cmp <= 1'b0; r_16 <= 1'b0;
        r_base <= '0; r_nw <= 3'd4; r_cat <= 3'd2; r_blk <= '0;
        if (bi == 5'd0) begin
            r_en <= (ty == T_I16); r_base <= 7'd64; r_ldc <= 1'b1; r_cat <= 3'd0; r_16 <= 1'b1;
        end else if (bi <= 5'd16) begin
            r_en <= cl[lb[3:2]]; r_base <= 7'({lb, 2'b00}); r_blk <= lb;
            r_cat <= (ty == T_I16) ? 3'd1 : 3'd2; r_16 <= (ty != T_I16);
        end else if (bi <= 5'd18) begin
            r_en <= (cbpc != 2'd0); r_cmp <= !bi[0]; r_base <= bi[0] ? 7'd68 : 7'd69; r_nw <= 3'd1;
            r_cdc <= 1'b1; r_ch <= 1'b1; r_cat <= 3'd3;
        end else if (bi <= 5'd26) begin
            r_en <= (cbpc == 2'd2); r_cmp <= j[2]; r_ch <= 1'b1; r_cat <= 3'd4;
            r_base <= 7'd70 + 7'({j, 2'b00}); r_blk <= {2'b00, j[1:0]};
        end
    end

    // ---- coefficients of the block in scan order
    logic [16*13-1:0] raster;
    localparam logic [63:0] ZZ = {4'd15, 4'd14, 4'd11, 4'd7, 4'd10, 4'd13, 4'd12, 4'd9,
                                  4'd6, 4'd3, 4'd2, 4'd5, 4'd8, 4'd4, 4'd1, 4'd0};
    logic [16*13-1:0] sc;               // scan order
    logic [4:0]  ncoef;                 // 4 / 15 / 16
    always_comb begin
        sc = '0;
        ncoef = r_cdc ? 5'd4 : (r_16 ? 5'd16 : 5'd15);
        for (int k = 0; k < 16; k++) begin
            logic [3:0] s;
            s = '0;
            if (r_cdc) begin
                if (k < 4) sc[k*13 +: 13] = raster[k*13 +: 13];
            end else if (r_16) begin
                s = ZZ[k*4 +: 4]; sc[k*13 +: 13] = raster[s*13 +: 13];
            end else if (k < 15) begin
                s = ZZ[(k+1)*4 +: 4]; sc[k*13 +: 13] = raster[s*13 +: 13];
            end
        end
    end
    logic [15:0] nz;
    logic [3:0]  lastp;
    always_comb begin
        lastp = '0;
        for (int k = 0; k < 16; k++) begin
            nz[k] = (sc[k*13 +: 13] != 13'd0);
            if (nz[k]) lastp = 4'(k);
        end
    end
    logic [15:0] nzq;                   // registered copies (timing)
    logic [3:0]  lastq;
    logic [16*13-1:0] scq;

    // ---- level coding state
    logic [3:0]  ci;                    // map position / current level position
    logic [11:0] la;                    // |level| - 1 of the current coefficient
    logic        lsg;
    logic [3:0]  gt1, eq1;
    logic [3:0]  pc;                    // prefix bin index
    logic [1:0]  ph;                    // mvd / level suffix phase: 0 prefix, 1 unary, 2 remainder, 3 sign
    logic [3:0]  nun;                   // UEG_k: number of unary ones
    logic [3:0]  kb;                    // UEG_k: remainder bits (k0 + nun)
    logic [11:0] rr;                    // UEG_k: remainder
    logic [3:0]  sp;                    // suffix step
    // next nonzero position below ci
    logic [3:0]  nxt;
    logic        has_nxt;
    always_comb begin
        nxt = '0; has_nxt = 1'b0;
        for (int k = 0; k < 16; k++)
            if (nzq[k] && 4'(k) < ci) begin nxt = 4'(k); has_nxt = 1'b1; end
    end
    logic [12:0] cur_lv;
    always_comb begin
        cur_lv = '0;
        for (int k = 0; k < 16; k++) if (ci == 4'(k)) cur_lv = scq[k*13 +: 13];
    end

    // ---- coded_block_flag ctxIdxInc of the block
    logic [1:0] cbf_inc;
    always_comb begin
        logic ta, tb;
        logic [1:0] gx, gy, g1, g2;
        logic       cx, cy;
        logic [3:0] na_, nb_;
        gx = {r_blk[2], r_blk[0]}; gy = {r_blk[3], r_blk[1]};
        cx = r_blk[0]; cy = r_blk[1];
        g1 = gx - 2'd1; g2 = gy - 2'd1;
        na_ = {gy[1], g1[1], gy[0], g1[0]};                     // blkIdx of (gx-1, gy)
        nb_ = {g2[1], gx[1], g2[0], gx[0]};                     // blkIdx of (gx, gy-1)
        ta = 1'b0; tb = 1'b0;
        case (r_cat)
            3'd0: begin
                ta = !av_a ? intra : ((a_t == T_PCM) ? 1'b1 : ((a_t == T_I16) ? a_dc : 1'b0));
                tb = !av_b ? intra : ((b_t == T_PCM) ? 1'b1 : ((b_t == T_I16) ? b_dc : 1'b0));
            end
            3'd1, 3'd2: begin
                if (gx != 2'd0)
                    ta = cl[na_[3:2]] ? cbf4[na_] : 1'b0;
                else
                    ta = !av_a ? intra : ((a_t == T_PCM) ? 1'b1 : ((a_t == T_SKIP || !a_cl[{gy[1], 1'b1}]) ? 1'b0 : a_e4[gy]));
                if (gy != 2'd0)
                    tb = cl[nb_[3:2]] ? cbf4[nb_] : 1'b0;
                else
                    tb = !av_b ? intra : ((b_t == T_PCM) ? 1'b1 : ((b_t == T_SKIP || !b_cl[{1'b1, gx[1]}]) ? 1'b0 : b_e4[gx]));
            end
            3'd3: begin
                ta = !av_a ? intra : ((a_t == T_PCM) ? 1'b1 : ((a_t == T_SKIP || a_cc == 2'd0) ? 1'b0 : a_cd[r_cmp]));
                tb = !av_b ? intra : ((b_t == T_PCM) ? 1'b1 : ((b_t == T_SKIP || b_cc == 2'd0) ? 1'b0 : b_cd[r_cmp]));
            end
            default: begin
                if (cx) ta = cacf[{r_cmp, cy, 1'b0}];
                else ta = !av_a ? intra : ((a_t == T_PCM) ? 1'b1 : ((a_t == T_SKIP || a_cc != 2'd2) ? 1'b0 : a_ec[{r_cmp, cy}]));
                if (cy) tb = cacf[{r_cmp, 1'b0, cx}];
                else tb = !av_b ? intra : ((b_t == T_PCM) ? 1'b1 : ((b_t == T_SKIP || b_cc != 2'd2) ? 1'b0 : b_ec[{r_cmp, cx}]));
            end
        endcase
        cbf_inc = {tb, ta};
    end
    // ctxIdxOffsets (frame)
    logic [8:0] cat_cbf, cat_sig, cat_abs;
    logic [8:0] cbf_ctx_q;
    always_comb begin
        case (r_cat)
            3'd0: begin cat_cbf = 9'd85;  cat_sig = 9'd0;  cat_abs = 9'd227; end
            3'd1: begin cat_cbf = 9'd89;  cat_sig = 9'd15; cat_abs = 9'd237; end
            3'd2: begin cat_cbf = 9'd93;  cat_sig = 9'd29; cat_abs = 9'd247; end
            3'd3: begin cat_cbf = 9'd97;  cat_sig = 9'd44; cat_abs = 9'd257; end
            default: begin cat_cbf = 9'd101; cat_sig = 9'd47; cat_abs = 9'd266; end
        endcase
    end

    // ---- header element helpers
    // The neighbour-dependent ctxIdxInc values are registered in S_NB2 from the sources of av_a / av_b /
    // top_r (timing, v2.1: av -> ctxIdx -> ctx RAM address was the critical path); S_SKIP / S_MBT come
    // the cycle after S_NB2, so they cannot use a copy registered from av_a / top_r.
    logic [1:0] skip_inc, mbt_inc, cpm_inc, mvd_inc, mvdx_inc, mvdy_inc;
    logic [6:0] mvd_abs;
    logic       mvd_neg;
    logic [2:0]  q_t;                    // fields of top_q (the record that becomes top_r)
    logic        q_cm;
    logic [6:0]  q_mx, q_my;
    assign q_t = top_q[34:32], q_cm = top_q[25];
    assign q_mx = top_q[24:18], q_my = top_q[17:11];
    function automatic logic [1:0] mvinc(input logic ava, input logic [6:0] va, input logic avb, input logic [6:0] vb);
        logic [7:0] s;
        s = (ava ? {1'b0, va} : 8'd0) + (avb ? {1'b0, vb} : 8'd0);
        mvinc = (s < 8'd3) ? 2'd0 : ((s > 8'd32) ? 2'd2 : 2'd1);
    endfunction
    always_comb begin
        mvd_inc = comp ? mvdy_inc : mvdx_inc;
        mvd_abs = comp ? amy_r : amx_r;
        mvd_neg = comp ? mvdy[7] : mvdx[7];
    end
    // coded_block_pattern prefix condTermFlags
    function automatic logic lterm(input logic av, input logic [2:0] t, input logic [3:0] c, input logic [1:0] b8);
        if (!av || t == T_PCM) lterm = 1'b0;
        else if (t == T_SKIP) lterm = 1'b1;
        else lterm = !c[b8];
    endfunction
    function automatic logic cterm(input logic av, input logic [2:0] t, input logic [1:0] c, input logic b1);
        if (!av) cterm = 1'b0;
        else if (t == T_PCM) cterm = 1'b1;
        else if (t == T_SKIP) cterm = 1'b0;
        else cterm = b1 ? (c == 2'd2) : (c != 2'd0);
    endfunction
    // registered copies of the neighbour CBP terms (timing, v2.1): av_a/av_b/left_r/top_r are stable
    // from S_NB2 on and the CBP bins come >= 2 cycles later (S_MBT first)
    logic la1_q, la3_q, lb2_q, lb3_q, ca0_q, cb0_q, ca1_q, cb1_q;
    always_ff @(posedge clk) begin
        la1_q <= lterm(av_a, a_t, a_cl, 2'd1); la3_q <= lterm(av_a, a_t, a_cl, 2'd3);
        lb2_q <= lterm(av_b, b_t, b_cl, 2'd2); lb3_q <= lterm(av_b, b_t, b_cl, 2'd3);
        ca0_q <= cterm(av_a, a_t, a_cc, 1'b0); cb0_q <= cterm(av_b, b_t, b_cc, 1'b0);
        ca1_q <= cterm(av_a, a_t, a_cc, 1'b1); cb1_q <= cterm(av_b, b_t, b_cc, 1'b1);
    end

    // ---- current bin
    logic [3:0] mc;
    assign mc = mcode[ib*4 +: 4];
    always_comb begin
        b_valid = 1'b0; b_kind = K_DEC; b_ctx = '0; b_val = 1'b0;
        case (st)
            S_SKIP: begin b_valid = 1'b1; b_ctx = 9'd11 + 9'(skip_inc); b_val = (ty == T_SKIP); end
            S_MBT: begin
                b_valid = 1'b1;
                if (isp) begin
                    case (sub)
                        5'd0: begin b_ctx = 9'd14; b_val = (ty == T_PCM); end
                        5'd1: begin b_ctx = (ty == T_PCM) ? 9'd17 : 9'd15; b_val = (ty == T_PCM); end
                        5'd2: begin
                            if (ty == T_PCM) begin b_kind = K_TERM; b_ctx = 9'd276; b_val = 1'b1; end
                            else begin b_ctx = 9'd16; b_val = 1'b0; end
                        end
                        default: ;
                    endcase
                end else begin
                    case (sub)
                        5'd0: begin b_ctx = 9'd3 + 9'(mbt_inc); b_val = (ty != T_I4); end
                        5'd1: begin b_kind = K_TERM; b_ctx = 9'd276; b_val = (ty == T_PCM); end
                        5'd2: begin b_ctx = 9'd6; b_val = cbpl; end
                        5'd3: begin b_ctx = 9'd7; b_val = (cbpc != 2'd0); end
                        5'd4: if (cbpc != 2'd0) begin b_ctx = 9'd8; b_val = (cbpc == 2'd2); end
                              else begin b_ctx = 9'd9; b_val = lmode[1]; end
                        5'd5: if (cbpc != 2'd0) begin b_ctx = 9'd9; b_val = lmode[1]; end
                              else begin b_ctx = 9'd10; b_val = lmode[0]; end
                        default: begin b_ctx = 9'd10; b_val = lmode[0]; end
                    endcase
                end
            end
            S_I4M: begin
                b_valid = 1'b1;
                if (sub == 5'd0) begin b_ctx = 9'd68; b_val = mc[3]; end
                else begin b_ctx = 9'd69; b_val = mc[sub[1:0] - 2'd1]; end
            end
            S_CPM: begin
                b_valid = 1'b1;
                if (sub == 5'd0) begin b_ctx = 9'd64 + 9'(cpm_inc); b_val = (cmode != 2'd0); end
                else begin b_ctx = 9'd67; b_val = (sub == 5'd1) ? (cmode > 2'd1) : (cmode > 2'd2); end
            end
            S_MVD: begin
                b_valid = 1'b1;
                case (ph)
                    2'd0: begin                                          // TU prefix, cMax 9
                        b_ctx = (comp ? 9'd47 : 9'd40) + ((pc == 4'd0) ? 9'(mvd_inc) : ((pc >= 4'd4) ? 9'd6 : 9'(pc) + 9'd2));
                        b_val = (7'(pc) < mvd_abs);
                    end
                    2'd1: begin b_kind = K_BYP; b_val = (sp < nun); end  // UEG3 suffix: unary
                    2'd2: begin b_kind = K_BYP; b_val = rr[sp]; end      // remainder, MSB first
                    default: begin b_kind = K_BYP; b_val = mvd_neg; end  // sign
                endcase
            end
            S_CBP: begin
                b_valid = 1'b1;
                case (sub)
                    5'd0: begin b_ctx = 9'd73 + 9'(la1_q) + 9'({lb2_q, 1'b0}); b_val = cl[0]; end
                    5'd1: begin b_ctx = 9'd73 + 9'(!cl[0]) + 9'({lb3_q, 1'b0}); b_val = cl[1]; end
                    5'd2: begin b_ctx = 9'd73 + 9'(la3_q) + 9'({!cl[0], 1'b0}); b_val = cl[2]; end
                    5'd3: begin b_ctx = 9'd73 + 9'(!cl[2]) + 9'({!cl[1], 1'b0}); b_val = cl[3]; end
                    5'd4: begin b_ctx = 9'd77 + 9'(ca0_q) + 9'({cb0_q, 1'b0}); b_val = (cbpc != 2'd0); end
                    default: begin b_ctx = 9'd81 + 9'(ca1_q) + 9'({cb1_q, 1'b0}); b_val = (cbpc == 2'd2); end
                endcase
            end
            S_QPD: begin b_valid = 1'b1; b_ctx = 9'd60; b_val = 1'b0; end
            S_CBF: begin b_valid = 1'b1; b_ctx = cbf_ctx_q; b_val = (nzq != 16'd0); end
            S_MAP: begin
                b_valid = 1'b1;
                b_ctx = (sub[0] ? 9'd166 : 9'd105) + cat_sig + ((r_cat == 3'd3) ? ((ci > 4'd2) ? 9'd2 : 9'(ci)) : 9'(ci));
                b_val = sub[0] ? (ci == lastq) : nzq[ci];
            end
            S_LP0: begin
                b_valid = 1'b1;
                b_ctx = cat_abs + ((gt1 != 4'd0) ? 9'd0 : ((eq1 >= 4'd3) ? 9'd4 : 9'(eq1) + 9'd1));
                b_val = (la != 12'd0);
            end
            S_LPN: begin
                b_valid = 1'b1;
                b_ctx = cat_abs + 9'd5 + ((r_cat == 3'd3) ? ((gt1 >= 4'd3) ? 9'd3 : 9'(gt1)) : ((gt1 >= 4'd4) ? 9'd4 : 9'(gt1)));
                b_val = (12'(pc) < la);
            end
            S_SUF: begin
                b_valid = 1'b1; b_kind = K_BYP;
                b_val = (ph == 2'd2) ? rr[sp] : (sp < nun);
            end
            S_SGN: begin b_valid = 1'b1; b_kind = K_BYP; b_val = lsg; end
            S_EOS: begin b_valid = 1'b1; b_kind = K_TERM; b_ctx = 9'd276; b_val = last_mb; end
            default: ;
        endcase
    end
    logic go;
    assign go = b_valid && b_ready;

    // UEG_k suffix (9.3.2.3): while v >= 2^k { 1; v -= 2^k; k++ }; 0; then k bits of v (MSB first).
    // Closed form (timing: the loop unrolled was a 12-stage compare/subtract chain): with
    // v' = v + 2^k0 the loop ends with k = msb(v'), n = k - k0 ones, remainder = v' without its msb.
    function automatic [19:0] egk(input logic [11:0] v0, input logic [1:0] k0);   // {nun, k, v}
        logic [12:0] vp;
        logic [11:0] rem;               // remainder < 2^k <= 2^12
        logic [3:0]  k;
        begin
            vp = 13'(v0) + (13'd1 << k0);
            k = '0;
            for (int i = 0; i < 13; i++) if (vp[i]) k = 4'(i);
            rem = vp[11:0] & ~(12'd1 << k);
            egk = {k - 4'(k0), k, rem};
        end
    endfunction

    // ------------------------------------------------------------------ state machine
    logic [6:0] ld_cnt;
    logic       ld_v, ld_v2;
    logic [1:0] ld_i, ld_i2;
    logic [51:0] lbq;
    assign lb_addr = r_base + ld_cnt;
    always_ff @(posedge clk) begin
        lbq <= lb_data;
        ld_v2 <= ld_v && (st == S_LD);
        ld_i2 <= ld_i;
    end
    // |mvd| and its UEG3 suffix decomposition, registered from the (MB-stable) metadata (timing); the
    // mvd bins come >= 5 cycles after the start of the MB
    logic [6:0]  amx_r, amy_r;
    logic [19:0] egx, egy;
    always_ff @(posedge clk) begin
        amx_r <= amx; amy_r <= amy;
        egx <= egk(12'(amx_r) - 12'd9, 2'd3);
        egy <= egk(12'(amy_r) - 12'd9, 2'd3);
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            st <= S_IDLE; done <= 1'b0; pcm_req <= 1'b0; left_r <= '0;
        end else begin
            done <= 1'b0;
            case (st)
                S_IDLE: if (start) st <= S_NB;
                S_NB: st <= S_NB2;                       // top_q valid next cycle
                S_NB2: begin
                    av_a <= (mbx != 8'd0); av_b <= topav;
                    top_r <= top_q;
                    skip_inc <= 2'((mbx != 8'd0) && a_t != T_SKIP) + 2'(topav && q_t != T_SKIP);
                    mbt_inc  <= 2'((mbx != 8'd0) && a_t != T_I4) + 2'(topav && q_t != T_I4);
                    cpm_inc  <= 2'((mbx != 8'd0) && (a_t == T_I16 || a_t == T_I4) && a_cm)
                              + 2'(topav && (q_t == T_I16 || q_t == T_I4) && q_cm);
                    mvdx_inc <= mvinc((mbx != 8'd0) && a_t == T_P16, a_mx, topav && q_t == T_P16, q_mx);
                    mvdy_inc <= mvinc((mbx != 8'd0) && a_t == T_P16, a_my, topav && q_t == T_P16, q_my);
                    cbf4 <= '0; cacf <= '0; cdcf <= '0; dcf <= 1'b0;
                    sub <= '0; ib <= '0; comp <= 1'b0; pc <= '0; ph <= '0; sp <= '0;
                    st <= isp ? S_SKIP : S_MBT;
                end
                S_SKIP: if (go) st <= (ty == T_SKIP) ? S_EOS : S_MBT;
                S_MBT: if (go) begin
                    sub <= sub + 5'd1;
                    if (isp) begin
                        if (sub == 5'd2) begin
                            sub <= '0; pc <= '0; ph <= '0; sp <= '0; comp <= 1'b0;
                            if (ty == T_PCM) begin pcm_req <= 1'b1; st <= S_PCMW; end
                            else st <= S_MVD;
                        end
                    end else if (ty == T_I4) begin
                        sub <= '0; ib <= '0; st <= S_I4M;
                    end else if (ty == T_PCM && sub == 5'd1) begin
                        pcm_req <= 1'b1; st <= S_PCMW;
                    end else if (sub == ((cbpc != 2'd0) ? 5'd6 : 5'd5)) begin
                        sub <= '0; st <= S_CPM;
                    end
                end
                S_I4M: if (go) begin
                    if (sub == 5'd0 && !mc[3]) sub <= 5'd1;
                    else if (sub == 5'd0 || sub == 5'd3) begin
                        sub <= '0; ib <= ib + 4'd1;
                        if (ib == 4'd15) st <= S_CPM;
                    end else sub <= sub + 5'd1;
                end
                S_CPM: if (go) begin
                    if (sub == 5'd0 && cmode == 2'd0 || sub == 5'd1 && cmode == 2'd1 || sub == 5'd2) begin
                        sub <= '0;
                        st <= (ty == T_I16) ? S_QPD : S_CBP;
                    end else sub <= sub + 5'd1;
                end
                S_MVD: if (go) begin
                    case (ph)
                        2'd0: begin
                            if (7'(pc) < mvd_abs) begin
                                if (pc == 4'd8) begin                    // 9 ones: UEG3 suffix of |v| - 9
                                    {nun, kb, rr} <= comp ? egy : egx;
                                    sp <= '0; ph <= 2'd1;
                                end else pc <= pc + 4'd1;
                            end else if (mvd_abs == 7'd0) begin          // value 0: no sign
                                pc <= '0;
                                if (comp) st <= S_CBP; else comp <= 1'b1;
                            end else ph <= 2'd3;
                        end
                        2'd1: begin
                            if (sp < nun) sp <= sp + 4'd1;
                            else begin sp <= kb - 4'd1; ph <= 2'd2; end   // kb >= 3
                        end
                        2'd2: if (sp == 4'd0) ph <= 2'd3; else sp <= sp - 4'd1;
                        default: begin
                            ph <= 2'd0; pc <= '0;
                            if (comp) st <= S_CBP; else comp <= 1'b1;
                        end
                    endcase
                end
                S_CBP: if (go) begin
                    sub <= sub + 5'd1;
                    if (sub == 5'd5 || (sub == 5'd4 && cbpc == 2'd0)) begin
                        sub <= '0;
                        if (cl != 4'd0 || cbpc != 2'd0) st <= S_QPD;
                        else st <= S_EOS;
                    end
                end
                S_QPD: if (go) begin bi <= '0; st <= S_BSEL0; end
                S_BSEL0: st <= S_BSEL;                   // registered block decode settles
                S_BSEL: begin
                    if (bi == 5'd27) st <= S_EOS;
                    else if (!r_en) begin bi <= bi + 5'd1; st <= S_BSEL0; end
                    else begin ld_cnt <= '0; ld_v <= 1'b0; raster <= '0; st <= S_LD; end
                end
                S_LD: begin
                    if (ld_cnt < 7'(r_nw)) ld_cnt <= ld_cnt + 7'd1;
                    ld_v <= (ld_cnt < 7'(r_nw)); ld_i <= ld_cnt[1:0];
                    if (ld_v2) begin
                        for (int e = 0; e < 4; e++)
                            if (ld_i2 == 2'(e))
                                for (int k = 0; k < 4; k++)
                                    raster[(e*4+k)*13 +: 13] <= lbq[k*13 +: 13];
                        if (3'(ld_i2) == r_nw - 3'd1) begin sub <= '0; st <= S_NZ; end
                    end
                end
                S_NZ: begin                              // scan-order copy registered
                    nzq <= nz; lastq <= lastp; scq <= sc;
                    cbf_ctx_q <= cat_cbf + 9'(cbf_inc);  // timing: registered (inputs stable since S_BSEL)
                    st <= S_CBF;
                end
                S_CBF: if (go) begin
                    if (r_ldc) dcf <= (nzq != 16'd0);
                    else if (r_cdc) cdcf[r_cmp] <= (nzq != 16'd0);
                    else if (r_ch) cacf[{r_cmp, r_blk[1:0]}] <= (nzq != 16'd0);
                    else cbf4[r_blk] <= (nzq != 16'd0);
                    if (nzq == 16'd0) begin bi <= bi + 5'd1; st <= S_BSEL0; end
                    else begin ci <= '0; sub <= '0; st <= S_MAP; end
                end
                S_MAP: if (go) begin
                    if (!sub[0]) begin                   // significant_coeff_flag
                        if (nzq[ci]) sub <= 5'd1;
                        else if (5'(ci) == ncoef - 5'd2) begin ci <= lastq; st <= S_LV; end
                        else ci <= ci + 4'd1;
                    end else begin                       // last_significant_coeff_flag
                        sub <= '0;
                        if (ci == lastq || 5'(ci) == ncoef - 5'd2) begin ci <= lastq; st <= S_LV; end
                        else ci <= ci + 4'd1;
                    end
                    gt1 <= '0; eq1 <= '0;
                end
                S_LV: begin                              // load the coefficient at ci
                    la <= (cur_lv[12] ? 12'(-cur_lv) : 12'(cur_lv)) - 12'd1;
                    lsg <= cur_lv[12];
                    pc <= 4'd1; sp <= '0; ph <= 2'd1;
                    st <= S_LP0;
                end
                S_LP0: if (go) begin
                    if (la == 12'd0) st <= S_SGN;
                    else st <= S_LPN;
                end
                S_LPN: if (go) begin
                    if (12'(pc) >= la) st <= S_SGN;                  // terminating 0 emitted
                    else if (pc == 4'd13) begin                      // 14 ones: UEG0 suffix of |level| - 15
                        {nun, kb, rr} <= egk(la - 12'd14, 2'd0);
                        sp <= '0; ph <= 2'd1;
                        st <= S_SUF;
                    end else pc <= pc + 4'd1;
                end
                S_SUF: if (go) begin
                    if (ph == 2'd1) begin
                        if (sp < nun) sp <= sp + 4'd1;
                        else if (kb == 4'd0) st <= S_SGN;
                        else begin sp <= kb - 4'd1; ph <= 2'd2; end
                    end else begin
                        if (sp == 4'd0) st <= S_SGN;
                        else sp <= sp - 4'd1;
                    end
                end
                S_SGN: if (go) begin
                    if (la == 12'd0) eq1 <= eq1 + 4'd1;
                    else gt1 <= gt1 + 4'd1;
                    if (has_nxt) begin ci <= nxt; st <= S_LV; end
                    else begin bi <= bi + 5'd1; st <= S_BSEL0; end
                end
                S_PCMW: if (pcm_done) begin pcm_req <= 1'b0; st <= S_EOS; end
                S_EOS: if (go) st <= S_END;
                S_END: begin
                    // neighbour records of this MB
                    left_r <= {ty, cl, cbpc_eff, cm_nz, amx_eff, amy_eff, dcf, cbf4[15], cbf4[13], cbf4[7], cbf4[5],
                               cdcf, cacf[7], cacf[5], cacf[3], cacf[1]};
                    done <= 1'b1;
                    st <= S_IDLE;
                end
                default: st <= S_IDLE;
            endcase
        end
    end
    logic [1:0] cbpc_eff;
    logic       cm_nz;
    logic [6:0] amx_eff, amy_eff;
    assign cbpc_eff = (ty == T_PCM || ty == T_SKIP) ? 2'd0 : cbpc;
    assign cm_nz    = (cmode != 2'd0);
    assign amx_eff  = (ty == T_P16) ? amx : 7'd0;
    assign amy_eff  = (ty == T_P16) ? amy : 7'd0;
    // top line buffer: written at S_END (bottom row), read at S_NB
    always_ff @(posedge clk) begin
        if (st == S_END)
            top_mem[mbx[$clog2(MAX_WMB)-1:0]] <= {ty, cl, cbpc_eff, cm_nz, amx_eff, amy_eff, dcf,
                                                  cbf4[15], cbf4[14], cbf4[11], cbf4[10],
                                                  cdcf, cacf[7], cacf[6], cacf[3], cacf[2]};
        top_q <= top_mem[mbx[$clog2(MAX_WMB)-1:0]];
    end
endmodule
