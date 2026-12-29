// h264_i4_engine.sv -- Intra4x4 luma path of one macroblock (Stretch 2), bit-exact with
// golden/intra4x4.py i4_path():
//   for each 4x4 block in luma4x4BlkIdx order (each predicted from already reconstructed samples):
//     neighbours T[0..7] (T[4..7] = T[3] if top-right unavailable), L[0..3], Q
//     9 predictions (constant wiring from edge filters, rtl/h264_i4_pred.svh)
//     cost[m] = SAD + lambda(qp) * (m == predicted mode ? 1 : 4), unavailable modes excluded,
//     minimum, ties -> lowest mode number
//     residual -> 4x4 core transform -> quant (all 16 coefficients) -> level buffer
//     dequant -> IDCT -> + prediction -> clip -> recon port, local neighbour registers
// Outputs per MB: total cost (for the I4/I16 decision), modes, prev_flag/rem codes, cbp per 8x8, big.
// Ports for the level buffer / recon buffer are muxed in by h264_mb_core while this engine runs.
module h264_i4_engine (
    input  logic         clk,
    input  logic         rst_n,
    input  logic         start,          // pulse; inputs below stable until done
    input  logic [5:0]   qp,
    input  logic         inter,          // P MB (Stretch 6): prediction from pred_data (MC), no mode search,
                                         // inter rounding; same residual / recon path and ports
    input  logic         avail_a,        // left MB available
    input  logic         avail_b,        // top MB available
    input  logic         avail_tr,       // top-right MB available (mby > 0 && mbx < w-1)
    input  logic [127:0] top_y,          // row above the MB, x = 0..15 at [x*8 +: 8]
    input  logic [31:0]  top_right,      // row above, x = 16..19
    input  logic [7:0]   tl_y,
    input  logic [127:0] left_y,         // column left of the MB, y = 0..15
    input  logic [15:0]  mode_left,      // 4x4 modes of the left MB, column 3, rows 0..3 (4 bits each)
    input  logic [15:0]  mode_top,       // 4x4 modes of the top MB, row 3, columns 0..3
    // source read (1-cycle latency, 4 samples per word)
    output logic [3:0]   src_y,
    output logic [1:0]   src_xw,
    input  logic [31:0]  src_data,
    input  logic [31:0]  pred_data,      // inter: MC prediction at (src_y, src_xw), same 1-cycle latency
    // level buffer write: word = blk*4 + row, 4 x 13-bit lanes (raster row of the block)
    output logic         lw_we,
    output logic [5:0]   lw_addr,
    output logic [51:0]  lw_data,
    // reconstruction write: luma row y, word xw (4 samples)
    output logic         rw_we,
    output logic [3:0]   rw_y,
    output logic [1:0]   rw_xw,
    output logic [31:0]  rw_data,
    output logic         done,
    output logic         busy,
    output logic [16:0]  cost,
    output logic [63:0]  modes,          // block b at [b*4 +: 4] (luma4x4BlkIdx)
    output logic [63:0]  mcode,          // {prev_intra4x4_pred_mode_flag, rem[2:0]} per block
    output logic [3:0]   cbp8,           // coded 8x8 luma blocks
    output logic [15:0]  nz16,           // 4x4 blocks with a nonzero level, raster (gy*4 + gx): P deblocking bS 2
    output logic         big,            // some |level| > 2063 (I_PCM fallback; cannot happen with 8-bit input)
    output logic [9:0]   lam6            // lambda(qp) * 6: I_NxN header penalty for the MB decision
);
    localparam logic [3:0] E_IDLE = 4'd0, E_SRC = 4'd1, E_SAD = 4'd2, E_COST = 4'd3, E_MIN1 = 4'd4,
                           E_MIN2 = 4'd5, E_PSEL = 4'd6, E_RES = 4'd7, E_FWD = 4'd8, E_Q = 4'd9,
                           E_DQ = 4'd10, E_IDCT = 4'd11, E_REC = 4'd12, E_WR = 4'd13;
    logic [3:0] st;
    logic [3:0] b;            // block index (luma4x4BlkIdx)
    logic [3:0] cnt;
    logic [1:0] gx, gy;       // block position in 4x4 units
    assign gx = {b[2], b[0]};
    assign gy = {b[3], b[1]};

    // ---------------------------------------------------------------- lambda (golden LAMBDA)
    function automatic [6:0] lam_f(input logic [5:0] q);
        case (q)
            6'd16, 6'd17, 6'd18, 6'd19: lam_f = 7'd2;
            6'd20, 6'd21, 6'd22: lam_f = 7'd3;
            6'd23, 6'd24, 6'd25: lam_f = 7'd4;
            6'd26: lam_f = 7'd5;
            6'd27, 6'd28: lam_f = 7'd6;
            6'd29: lam_f = 7'd7;  6'd30: lam_f = 7'd8;  6'd31: lam_f = 7'd9;  6'd32: lam_f = 7'd10;
            6'd33: lam_f = 7'd11; 6'd34: lam_f = 7'd13; 6'd35: lam_f = 7'd14; 6'd36: lam_f = 7'd16;
            6'd37: lam_f = 7'd18; 6'd38: lam_f = 7'd20; 6'd39: lam_f = 7'd23; 6'd40: lam_f = 7'd25;
            6'd41: lam_f = 7'd29; 6'd42: lam_f = 7'd32; 6'd43: lam_f = 7'd36; 6'd44: lam_f = 7'd40;
            6'd45: lam_f = 7'd45; 6'd46: lam_f = 7'd51; 6'd47: lam_f = 7'd57; 6'd48: lam_f = 7'd64;
            6'd49: lam_f = 7'd72; 6'd50: lam_f = 7'd81; 6'd51: lam_f = 7'd91;
            default: lam_f = 7'd1;
        endcase
    endfunction
    logic [6:0] lam;
    always_ff @(posedge clk) begin
        lam  <= lam_f(qp);
        lam6 <= 10'({lam, 2'b00}) + 10'({lam, 1'b0});
    end

    // ---------------------------------------------------------------- local reconstruction state
    logic [127:0] rowr [0:2];      // luma rows 3, 7, 11 of this MB (reconstructed)
    logic [127:0] colr [0:2];      // luma columns 3, 7, 11
    logic [63:0]  lmodes;          // modes by raster position gy*4+gx

    // top-right availability inside the MB for gy > 0, gx < 3 (constant per block index)
    localparam logic [15:0] ATR_IN = 16'h5744;

    // ---------------------------------------------------------------- neighbour setup (E_SRC, cnt 0 and 1)
    // cnt 0: select the row above / the column on the left of the block, neighbour modes (registered)
    // cnt 1: edge array E, predicted mode
    logic [127:0] trow_r;
    logic [31:0]  l03_r;
    logic [3:0]   ma_r, mb_r;
    logic         atr_r;
    logic [103:0] e_r;             // E[0..12] = L3 L2 L1 L0 Q T0..T7
    logic         at_r, al_r;
    logic [3:0]   pm_r;
    always_ff @(posedge clk) begin
        if (st == E_SRC && cnt == 4'd0) begin
            logic [127:0] trow;
            logic [31:0]  l03;
            logic [3:0]   ma, mb;
            at_r <= (gy != 2'd0) || avail_b;
            al_r <= (gx != 2'd0) || avail_a;
            if (gy == 2'd0)      atr_r <= avail_b && ((gx != 2'd3) || avail_tr);
            else if (gx == 2'd3) atr_r <= 1'b0;
            else                 atr_r <= ATR_IN[b];
            trow = top_y;
            for (int k = 1; k < 4; k++) if (gy == 2'(k)) trow = rowr[k-1];
            trow_r <= trow;
            l03 = '0;
            if (gx == 2'd0) begin
                for (int k = 0; k < 4; k++) if (gy == 2'(k)) l03 = left_y[k*32 +: 32];
            end else begin
                for (int c = 1; c < 4; c++)
                    if (gx == 2'(c))
                        for (int k = 0; k < 4; k++) if (gy == 2'(k)) l03 = colr[c-1][k*32 +: 32];
            end
            l03_r <= l03;
            // neighbour modes for 8.3.1.1 (non-I4 / unavailable neighbours: handled below and by the caller)
            ma = '0; mb = '0;
            if (gx == 2'd0) begin
                for (int k = 0; k < 4; k++) if (gy == 2'(k)) ma = mode_left[k*4 +: 4];
            end else
                for (int k = 0; k < 16; k++) if ({gy, gx - 2'd1} == 4'(k)) ma = lmodes[k*4 +: 4];
            if (gy == 2'd0) begin
                for (int k = 0; k < 4; k++) if (gx == 2'(k)) mb = mode_top[k*4 +: 4];
            end else
                for (int k = 0; k < 16; k++) if ({gy - 2'd1, gx} == 4'(k)) mb = lmodes[k*4 +: 4];
            ma_r <= ma; mb_r <= mb;
        end
        if (st == E_SRC && cnt == 4'd1) begin
            logic [31:0] t03, t47;
            logic [7:0]  q;
            t03 = '0; t47 = '0; q = '0;
            for (int k = 0; k < 4; k++) if (gx == 2'(k)) t03 = trow_r[k*32 +: 32];
            for (int k = 0; k < 3; k++) if (gx == 2'(k)) t47 = trow_r[(k+1)*32 +: 32];
            if (gx == 2'd3) t47 = top_right;           // only used when gy == 0 (atr)
            if (!atr_r) t47 = {4{t03[31:24]}};
            if (gx == 2'd0) begin
                if (gy == 2'd0) q = tl_y;
                else for (int k = 1; k < 4; k++) if (gy == 2'(k)) q = left_y[(k*32-8) +: 8];
            end else
                for (int k = 1; k < 4; k++) if (gx == 2'(k)) q = trow_r[(k*32-8) +: 8];
            // E: L3 L2 L1 L0 Q T0..T7 (E[0] at [7:0])
            e_r <= {t47, t03, q, l03_r[7:0], l03_r[15:8], l03_r[23:16], l03_r[31:24]};
            pm_r <= !(at_r && al_r) ? 4'd2 : ((ma_r < mb_r) ? ma_r : mb_r);
        end
    end

    // ---------------------------------------------------------------- edge filters (E_SRC, cnt 2)
    logic [79:0] f2_r;             // F2[0..9] (all that the 9 modes use)
    logic [95:0] f3_r;             // F3[0..11] (index 0 unused)
    logic [7:0]  sddl_r, shu_r, dc_r;
    always_ff @(posedge clk) begin
        if (st == E_SRC && cnt == 4'd2) begin
            logic [9:0] st4, sl4;
            for (int i = 0; i < 10; i++)
                f2_r[i*8 +: 8] <= 8'((9'(e_r[i*8 +: 8]) + 9'(e_r[(i+1)*8 +: 8]) + 9'd1) >> 1);
            f3_r[7:0] <= '0;
            for (int i = 1; i < 12; i++)
                f3_r[i*8 +: 8] <= 8'((10'(e_r[(i-1)*8 +: 8]) + {1'b0, e_r[i*8 +: 8], 1'b0} + 10'(e_r[(i+1)*8 +: 8]) + 10'd2) >> 2);
            sddl_r <= 8'((10'(e_r[11*8 +: 8]) + 10'(e_r[12*8 +: 8]) * 10'd3 + 10'd2) >> 2);
            shu_r  <= 8'((10'(e_r[1*8 +: 8]) + 10'(e_r[0 +: 8]) * 10'd3 + 10'd2) >> 2);
            st4 = 10'(e_r[5*8 +: 8]) + 10'(e_r[6*8 +: 8]) + 10'(e_r[7*8 +: 8]) + 10'(e_r[8*8 +: 8]);
            sl4 = 10'(e_r[0 +: 8]) + 10'(e_r[8 +: 8]) + 10'(e_r[16 +: 8]) + 10'(e_r[24 +: 8]);
            if (at_r && al_r) dc_r <= 8'((11'(st4) + 11'(sl4) + 11'd4) >> 3);
            else if (al_r)    dc_r <= 8'((sl4 + 10'd2) >> 2);
            else if (at_r)    dc_r <= 8'((st4 + 10'd2) >> 2);
            else              dc_r <= 8'd128;
        end
    end

    // ---------------------------------------------------------------- 9 predictions (wiring)
    logic [9*16*8-1:0] pr;
`include "h264_i4_pred.svh"

    // ---------------------------------------------------------------- source block
    logic [127:0] src_r;           // raster 4x4
    logic [127:0] mcp_r;           // inter: MC prediction of the block
    logic         srd_v;
    logic [1:0]   srd_i;
    assign src_y  = {gy, cnt[1:0]};
    assign src_xw = gx;
    always_ff @(posedge clk) begin
        srd_v <= rst_n && (st == E_SRC) && (cnt < 4'd4);
        srd_i <= cnt[1:0];
        if (srd_v) begin
            src_r[srd_i*32 +: 32] <= src_data;
            mcp_r[srd_i*32 +: 32] <= pred_data;
        end
    end

    // ---------------------------------------------------------------- SAD (one row of all modes per cycle)
    function automatic [7:0] ad8(input logic [7:0] a, input logic [7:0] c);
        begin
            ad8 = (a > c) ? (a - c) : (c - a);
        end
    endfunction
    // stage 1: row cnt of all 9 predictions and of the source registered; stage 2: |diff| sums;
    // stage 3: accumulate
    logic [9*32-1:0]  prow_r;
    logic [31:0]      srow_r;
    logic [9*10-1:0]  rs_r;        // registered row sums
    logic             p_v, p_first, rs_v, rs_first;
    logic [9*13-1:0]  sad_r;
    always_ff @(posedge clk) begin
        p_v <= rst_n && (st == E_SAD) && (cnt < 4'd4);
        p_first <= (cnt == 4'd0);
        rs_v <= rst_n && p_v;
        rs_first <= p_first;
        for (int y = 0; y < 4; y++)
            if (cnt[1:0] == 2'(y)) begin
                srow_r <= src_r[y*32 +: 32];
                for (int m = 0; m < 9; m++) prow_r[m*32 +: 32] <= pr[(m*16 + y*4)*8 +: 32];
            end
        for (int m = 0; m < 9; m++) begin
            logic [9:0] sm;
            sm = '0;
            for (int x = 0; x < 4; x++) sm = sm + 10'(ad8(srow_r[x*8 +: 8], prow_r[(m*4 + x)*8 +: 8]));
            rs_r[m*10 +: 10] <= sm;
        end
        if (rs_v)
            for (int m = 0; m < 9; m++)
                sad_r[m*13 +: 13] <= (rs_first ? 13'd0 : sad_r[m*13 +: 13]) + 13'(rs_r[m*10 +: 10]);
    end

    // ---------------------------------------------------------------- cost, minimum
    logic [9*14-1:0] cst_r;
    logic [13:0] c03, c47, c8b, bc;
    logic [3:0]  m03, m47, bm;
    always_ff @(posedge clk) begin
        if (st == E_COST)
            for (int m = 0; m < 9; m++) begin
                logic ok;
                case (m)
                    0, 3, 7: ok = at_r;
                    1, 8:    ok = al_r;
                    2:       ok = 1'b1;
                    default: ok = at_r && al_r;     // 4, 5, 6 need T, L and Q
                endcase
                cst_r[m*14 +: 14] <= ok ? (14'(sad_r[m*13 +: 13]) + ((pm_r == 4'(m)) ? 14'(lam) : 14'({lam, 2'b00})))
                                        : 14'h3fff;
            end
        if (st == E_MIN1) begin       // ties keep the lower mode number at every level
            logic [13:0] a0, a1, a2, a3, a4, a5, a6, a7;
            logic [13:0] x01, x23, x45, x67;
            logic [3:0]  y01, y23, y45, y67;
            a0 = cst_r[0*14 +: 14]; a1 = cst_r[1*14 +: 14]; a2 = cst_r[2*14 +: 14]; a3 = cst_r[3*14 +: 14];
            a4 = cst_r[4*14 +: 14]; a5 = cst_r[5*14 +: 14]; a6 = cst_r[6*14 +: 14]; a7 = cst_r[7*14 +: 14];
            if (a1 < a0) begin x01 = a1; y01 = 4'd1; end else begin x01 = a0; y01 = 4'd0; end
            if (a3 < a2) begin x23 = a3; y23 = 4'd3; end else begin x23 = a2; y23 = 4'd2; end
            if (a5 < a4) begin x45 = a5; y45 = 4'd5; end else begin x45 = a4; y45 = 4'd4; end
            if (a7 < a6) begin x67 = a7; y67 = 4'd7; end else begin x67 = a6; y67 = 4'd6; end
            if (x23 < x01) begin c03 <= x23; m03 <= y23; end else begin c03 <= x01; m03 <= y01; end
            if (x67 < x45) begin c47 <= x67; m47 <= y67; end else begin c47 <= x45; m47 <= y45; end
            c8b <= cst_r[8*14 +: 14];
        end
        if (st == E_MIN2) begin
            logic [13:0] x;
            logic [3:0]  y;
            if (c47 < c03) begin x = c47; y = m47; end else begin x = c03; y = m03; end
            if (c8b < x) begin bc <= c8b; bm <= 4'd8; end else begin bc <= x; bm <= y; end
        end
    end

    // ---------------------------------------------------------------- residual, transform
    logic [127:0] psel_r;          // prediction of the chosen mode, raster
    logic [16*9-1:0]  res_r;
    logic [16*16-1:0] coef_c, coef_r;
    h264_fwd4x4 u_fwd (.res(res_r), .coef(coef_c));
    always_ff @(posedge clk) begin
        if (st == E_PSEL) begin
            logic [127:0] v;
            v = '0;
            for (int m = 0; m < 9; m++) if (bm == 4'(m)) v = pr[m*128 +: 128];
            psel_r <= inter ? mcp_r : v;
        end
        if (st == E_RES)
            for (int p = 0; p < 16; p++)
                res_r[p*9 +: 9] <= 9'({1'b0, src_r[p*8 +: 8]}) - 9'({1'b0, psel_r[p*8 +: 8]});
        if (st == E_FWD) coef_r <= coef_c;
    end

    // ---------------------------------------------------------------- quantisation (4 lanes, one row per cycle)
    function automatic [1:0] pcls(input logic r0, input logic c0);
        begin
            if (!r0 && !c0) pcls = 2'd0;
            else if (r0 && c0) pcls = 2'd1;
            else pcls = 2'd2;
        end
    endfunction
    logic        q_in_v;
    logic [17:0] q_w [0:3];
    logic [1:0]  q_cls [0:3];
    logic [3:0]  q_ov;
    logic [15:0] q_lev [0:3];
    logic [3:0]  q_big;
    logic [2:0]  qo;
    always_ff @(posedge clk) begin
        q_in_v <= rst_n && (st == E_Q) && (cnt < 4'd4);
        for (int k = 0; k < 4; k++) begin
            q_w[k]   <= 18'($signed(coef_r[{cnt[1:0], 2'(k)}*16 +: 16]));
            q_cls[k] <= pcls(cnt[0], k[0]);
        end
    end
    genvar gk;
    generate
        for (gk = 0; gk < 4; gk++) begin : g_q
            h264_quant u_q (.clk(clk), .rst_n(rst_n), .in_valid(q_in_v), .w(q_w[gk]), .qp(qp),
                            .cls(q_cls[gk]), .is_dc(1'b0), .inter(inter), .out_valid(q_ov[gk]),
                            .level(q_lev[gk]), .big(q_big[gk]));
        end
    endgenerate
    logic [16*16-1:0] lev_r;
    logic             blk_nz;
    always_comb begin
        lw_we = q_ov[0];
        lw_addr = {b, qo[1:0]};
        for (int k = 0; k < 4; k++) lw_data[k*13 +: 13] = q_lev[k][12:0];
    end

    // ---------------------------------------------------------------- dequant (16 lanes) + IDCT
    logic [15:0] kq_c [0:2];
    logic [15:0] kq_r [0:2];
    genvar gc;
    generate
        for (gc = 0; gc < 3; gc++) begin : g_k
            h264_dequant_ac u_k (.level(16'd1), .qp(qp), .cls(2'(gc)), .d(kq_c[gc]));
        end
    endgenerate
    always_ff @(posedge clk) for (int c = 0; c < 3; c++) kq_r[c] <= kq_c[c];
    logic [16*16-1:0] d_r;
    logic [16*12-1:0] idct_c, idct_r;
    h264_idct4x4_p u_idct (.clk(clk), .d(d_r), .r(idct_c));
    always_ff @(posedge clk) begin
        if (st == E_DQ)
            for (int p = 0; p < 16; p++) begin
                logic [1:0] c;
                c = pcls(p[2], p[0]);
                d_r[p*16 +: 16] <= lev_r[p*16 +: 16] * kq_r[c];       // low 16 bits (golden dequant_ac)
            end
        if (st == E_IDCT && cnt == 4'd1) idct_r <= idct_c;
    end

    // ---------------------------------------------------------------- reconstruction
    function automatic [7:0] clip8(input logic signed [12:0] v);
        begin
            if (v < 0) clip8 = 8'd0;
            else if (v > 13'sd255) clip8 = 8'd255;
            else clip8 = v[7:0];
        end
    endfunction
    logic [127:0] rec_r;
    always_ff @(posedge clk)
        if (st == E_REC)
            for (int p = 0; p < 16; p++)
                rec_r[p*8 +: 8] <= clip8(13'($signed({1'b0, psel_r[p*8 +: 8]})) + 13'($signed(idct_r[p*12 +: 12])));

    assign rw_we   = (st == E_WR) && (cnt < 4'd4);
    assign rw_y    = {gy, cnt[1:0]};
    assign rw_xw   = gx;
    always_comb begin
        rw_data = '0;
        for (int y = 0; y < 4; y++) if (cnt[1:0] == 2'(y)) rw_data = rec_r[y*32 +: 32];
    end

    // ---------------------------------------------------------------- main FSM
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            st <= E_IDLE; b <= '0; cnt <= '0; done <= 1'b0;
            cost <= '0; modes <= '0; mcode <= '0; cbp8 <= '0; big <= 1'b0; lmodes <= '0; qo <= '0; nz16 <= '0;
            blk_nz <= 1'b0;
        end else begin
            done <= 1'b0;
            case (st)
                E_IDLE: if (start) begin
                    b <= '0; cnt <= '0;
                    cost <= '0; cbp8 <= '0; big <= 1'b0; nz16 <= '0;
                    st <= E_SRC;
                end
                E_SRC: begin           // cnt 0-1: neighbours, 2: filters, 0..3 read issue, data at 1..4
                    cnt <= cnt + 4'd1;
                    if (cnt == 4'd4) begin cnt <= '0; st <= inter ? E_PSEL : E_SAD; end
                end
                E_SAD: begin           // rows issued at cnt 0..3, accumulated 3 cycles later
                    cnt <= cnt + 4'd1;
                    if (cnt == 4'd6) begin cnt <= '0; st <= E_COST; end
                end
                E_COST: st <= E_MIN1;
                E_MIN1: st <= E_MIN2;
                E_MIN2: st <= E_PSEL;
                E_PSEL: if (inter) st <= E_RES; else begin
                    cost <= cost + 17'(bc);
                    for (int k = 0; k < 16; k++)
                        if (b == 4'(k)) begin
                            modes[k*4 +: 4] <= bm;
                            mcode[k*4 +: 4] <= (bm == pm_r) ? 4'b1000 : {1'b0, (bm < pm_r) ? bm[2:0] : 3'(bm - 4'd1)};
                        end
                    for (int k = 0; k < 16; k++) if ({gy, gx} == 4'(k)) lmodes[k*4 +: 4] <= bm;
                    st <= E_RES;
                end
                E_RES: st <= E_FWD;
                E_FWD: begin cnt <= '0; qo <= '0; blk_nz <= 1'b0; st <= E_Q; end
                E_Q: begin
                    if (cnt < 4'd4) cnt <= cnt + 4'd1;
                    if (qo == 3'd4) begin
                        if (blk_nz) cbp8[b[3:2]] <= 1'b1;
                        for (int k = 0; k < 16; k++) if ({gy, gx} == 4'(k)) nz16[k] <= blk_nz;
                        st <= E_DQ;
                    end
                end
                E_DQ: begin cnt <= '0; st <= E_IDCT; end
                E_IDCT: begin
                    cnt <= cnt + 4'd1;
                    if (cnt == 4'd1) begin cnt <= '0; st <= E_REC; end
                end
                E_REC: begin cnt <= '0; st <= E_WR; end
                E_WR: begin
                    cnt <= cnt + 4'd1;
                    if (cnt == 4'd0) begin
                        // neighbour state for the following blocks
                        for (int k = 0; k < 3; k++)
                            if (gy == 2'(k))
                                for (int c = 0; c < 4; c++) if (gx == 2'(c)) rowr[k][c*32 +: 32] <= rec_r[96 +: 32];
                        for (int k = 0; k < 3; k++)
                            if (gx == 2'(k))
                                for (int r = 0; r < 4; r++)
                                    if (gy == 2'(r))
                                        colr[k][r*32 +: 32] <= {rec_r[15*8 +: 8], rec_r[11*8 +: 8], rec_r[7*8 +: 8], rec_r[3*8 +: 8]};
                    end
                    if (cnt == 4'd3) begin
                        cnt <= '0;
                        if (b == 4'd15) begin
                            done <= 1'b1;
                            st <= E_IDLE;
                        end else begin
                            b <= b + 4'd1;
                            st <= E_SRC;
                        end
                    end
                end
                default: st <= E_IDLE;
            endcase
            // quantiser outputs (4 lanes in lock-step)
            if (q_ov[0]) begin
                qo <= qo + 3'd1;
                for (int r = 0; r < 4; r++)
                    if (qo[1:0] == 2'(r))
                        for (int k = 0; k < 4; k++) lev_r[(r*4+k)*16 +: 16] <= q_lev[k];
                for (int k = 0; k < 4; k++) if (q_lev[k] != 16'd0) blk_nz <= 1'b1;
                if (q_big != 4'd0) big <= 1'b1;
            end
        end
    end

    assign busy = (st != E_IDLE);

    logic unused;
    assign unused = ^{q_ov[3:1], f3_r[7:0]};
endmodule
