// h264_me.sv -- integer-pel motion estimation + motion compensation for one P macroblock
// (Stretch 6), bit-exact with golden/pframe.py encode_p_frame():
//   full search of integer mvs (dx, dy) in [-8, 8]^2, rows dy = -8..8, columns dx = -8..8,
//   cost = SAD16x16 + lambda(qp) * (bits(se(4dx - mvp_x)) + bits(se(4dy - mvp_y))),
//   the first minimum wins; reference samples outside the picture are edge-clamped;
//   luma prediction = integer copy, chroma = bilinear at the 1/8-sample position given by the
//   quarter-sample luma mv (odd integer luma mv -> half-sample chroma).
// Sequence (the reference picture is in h264_refstore, one 32-bit word per read, 2-cycle latency
// after ref_addr, which is itself two register stages after the issuing state):
//   M_SRC   64 source words from the MB-row buffer (stage A's port, idle meanwhile)
//   M_WIN   256 words: luma window 32 x 32 (MB +- 8), clamping per row / per word (picture
//           edges are word aligned because W is a multiple of 16)
//   M_SRCH  one candidate row (16 |diff|) per cycle: 289 x 16 cycles, 4-stage pipeline (cost compare in stage 4)
//   M_PRED  best candidate rows -> luma prediction RAM (read by h264_i4_engine in inter mode)
//   M_CH    2 x 9 rows x 3 words around the displaced chroma block; when a row is complete it is
//           aligned to the block and, with the previous row, gives one predicted row (8 bilinear
//           units) -> chroma prediction RAM (16 x 64 bits, read by stage A like its other
//           prediction sources).
// About 5000 cycles per MB.
module h264_me #(
    parameter int RSTR_Y = 44,       // reference luma stride in words (P_MAX_W / 4)
    parameter int RSTR_C = 22,       // reference chroma stride in words (P_MAX_W / 8)
    parameter int RBASE_CB = 6336,   // word offset of Cb in a reference bank (P_MAX_W * P_MAX_H / 4)
    parameter int RBASE_CR = 7920,   // word offset of Cr
    parameter int RAW = 14           // reference address width (one bank)
) (
    input  logic         clk,
    input  logic         rst_n,
    input  logic         start,
    input  logic [7:0]   mbx, mby, w_mbs, h_mbs,
    input  logic [5:0]   qp,
    input  logic signed [7:0] mvp_x, mvp_y,     // quarter samples
    // source MB-row buffer (luma)
    output logic [3:0]   src_y,
    output logic [8:0]   src_xw,
    input  logic [31:0]  src_data,
    // reference picture
    output logic [RAW-1:0] ref_addr,
    input  logic [31:0]  ref_data,
    // results
    output logic         done,
    output logic signed [7:0] mv_x, mv_y,     // quarter samples (4 * integer)
    // luma prediction read port (raster rows, word = 4 samples, 1-cycle latency)
    input  logic [3:0]   pl_y,
    input  logic [1:0]   pl_xw,
    output logic [31:0]  pl_data,
    // chroma prediction read port: row (comp, y) -> 8 samples, x at [x*8 +: 8], 1-cycle latency
    input  logic         pc_comp,
    input  logic [2:0]   pc_y,
    output logic [63:0]  pc_data
);
    localparam logic [3:0] M_IDLE = 4'd0, M_SRC = 4'd1, M_WIN = 4'd2, M_SRCH = 4'd3, M_COST = 4'd4,
                           M_PRED = 4'd5, M_CH = 4'd6, M_CHB = 4'd7, M_DONE = 4'd8;
    logic [3:0] st;

    function automatic [6:0] lam_f(input logic [5:0] q);       // golden intra4x4.LAMBDA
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
    // number of bits of se(v): 2*floor(log2(k+1)) + 1 with k = 2|v| - (v > 0)
    function automatic [4:0] se_bits(input logic signed [8:0] v);
        logic [9:0] k;
        logic [3:0] m;
        begin
            k = {(v[8] ? 9'(-v) : 9'(v)), 1'b0};
            if (!v[8] && v != 9'sd0) k = k - 10'd1;
            k = k + 10'd1;
            m = '0;
            for (int i = 1; i < 10; i++) if (k[i]) m = 4'(i);
            se_bits = {m, 1'b1};
        end
    endfunction
    function automatic [7:0] ad8(input logic [7:0] a, input logic [7:0] b);
        ad8 = (a > b) ? (a - b) : (b - a);
    endfunction

    logic [6:0]  lam;
    logic [11:0] wq, hl, cwq, chl;      // luma words / last row, chroma words / last row
    logic signed [8:0] mvpx9, mvpy9;
    always_ff @(posedge clk) begin
        lam <= lam_f(qp);
        wq  <= 12'({w_mbs, 2'b00});
        hl  <= 12'({h_mbs, 4'b0000}) - 12'd1;
        cwq <= 12'({w_mbs, 1'b0});
        chl <= 12'({h_mbs, 3'b000}) - 12'd1;
        mvpx9 <= 9'(mvp_x); mvpy9 <= 9'(mvp_y);
    end

    // luma window rows (x0-8 .. x0+23) as 8 word-column memories (one write port each -> one EBR each)
    // and the source MB as 4 word-column memories
    logic [255:0] win_q;
    logic [4:0]   win_ra;
    logic         win_we, src_we;
    logic [4:0]   win_wa;
    logic [2:0]   win_wk;
    logic [3:0]   src_wa, src_ra;
    logic [1:0]   src_wk;
    logic [31:0]  wdat;
    logic [127:0] srow_q;
    genvar gw;
    generate
        for (gw = 0; gw < 8; gw++) begin : g_win
            logic [31:0] m [0:31];
            always_ff @(posedge clk) begin
                if (win_we && win_wk == 3'(gw)) m[win_wa] <= wdat;
                win_q[gw*32 +: 32] <= m[win_ra];
            end
        end
        for (gw = 0; gw < 4; gw++) begin : g_src
            logic [31:0] m [0:15];
            always_ff @(posedge clk) begin
                if (src_we && src_wk == 2'(gw)) m[src_wa] <= wdat;
                srow_q[gw*32 +: 32] <= m[src_ra];
            end
        end
    endgenerate

    logic [9:0]  cnt;
    logic        rv;
    logic [9:0]  ri;
    logic [1:0]  rcl;                   // {left, right} edge replication of the word in flight
    // reference reads: issue (rv0/ri0/rcl0) -> address register -> refstore EBR -> refstore output
    // register; rv/ri/rcl are the stage whose data is on ref_data
    logic        rv0, rv1, rv2;
    logic [9:0]  ri0, ri1, ri2;
    logic [1:0]  rcl0, rcl1, rcl2;

    logic signed [4:0] dx, dy;
    logic [3:0]  sr;
    logic signed [4:0] best_dx, best_dy;
    logic [17:0] best_c;

    // window word geometry for item cnt: row cnt[7:3], word cnt[2:0] -> x word mbx*4 - 2 + k
    logic signed [12:0] wy_s, wx_s;
    always_comb begin
        wy_s = $signed({1'b0, 12'({mby, 4'b0000})}) - 13'sd8 + $signed({8'd0, cnt[7:3]});
        wx_s = $signed({1'b0, 12'({mbx, 2'b00})}) - 13'sd2 + $signed({10'd0, cnt[2:0]});
    end
    // chroma: block start column x0c = mbx*8 + floor(dx/2); rows mby*8 + floor(dy/2) + r
    logic [1:0]  ch_comp;
    logic [3:0]  ch_r;
    logic [1:0]  ch_k;
    logic signed [4:0]  cdx, cdy;
    logic signed [12:0] cy_s, cx_s;
    logic [1:0]  cofs;
    assign cdx  = best_dx >>> 1;
    assign cdy  = best_dy >>> 1;
    assign cofs = 2'(cdx);              // (mbx*8 + cdx) & 3
    always_comb begin
        cy_s = $signed({1'b0, 12'({mby, 3'b000})}) + 13'(cdy) + $signed({9'd0, ch_r});
        cx_s = (($signed({1'b0, 12'({mbx, 3'b000})}) + 13'(cdx)) >>> 2) + $signed({11'd0, ch_k});
    end

    // read address in two registered stages (clamped row/column, then row * stride + column):
    // data 4 cycles after issue
    logic [1:0]  ra_sel, ra_sel_r;      // 0: none, 1: luma, 2: Cb, 3: Cr
    logic [11:0] ry, rx, ry_r, rx_r;
    always_ff @(posedge clk) begin
        ra_sel_r <= ra_sel; ry_r <= ry; rx_r <= rx;
        case (ra_sel_r)
            2'd1:    ref_addr <= RAW'(32'(ry_r) * RSTR_Y + 32'(rx_r));
            2'd2:    ref_addr <= RAW'(RBASE_CB + 32'(ry_r) * RSTR_C + 32'(rx_r));
            2'd3:    ref_addr <= RAW'(RBASE_CR + 32'(ry_r) * RSTR_C + 32'(rx_r));
            default: ref_addr <= '0;
        endcase
    end
    always_comb begin
        ra_sel = 2'd0;
        src_y  = cnt[5:2];
        src_xw = 9'({mbx, 2'b00}) + 9'(cnt[1:0]);
        win_ra = (st == M_SRCH || st == M_PRED) ? 5'(dy + 5'sd8 + $signed({1'b0, sr})) : 5'd0;
        src_ra = sr;
        // memory writes: source words (M_SRC) and window words (M_WIN), one word per cycle
        src_we = (st == M_SRC) && rv;  src_wa = ri[5:2]; src_wk = ri[1:0];
        win_we = (st == M_WIN) && rv;  win_wa = ri[7:3]; win_wk = ri[2:0];
        wdat   = (st == M_SRC) ? src_data : rwd;
        ry = '0; rx = '0;
        if (st == M_WIN) begin
            ry = wy_s[12] ? 12'd0 : ((12'(wy_s) > hl) ? hl : 12'(wy_s));
            rx = wx_s[12] ? 12'd0 : ((12'(wx_s) >= wq) ? wq - 12'd1 : 12'(wx_s));
            ra_sel = 2'd1;
        end else if (st == M_CH) begin
            ry = cy_s[12] ? 12'd0 : ((12'(cy_s) > chl) ? chl : 12'(cy_s));
            rx = cx_s[12] ? 12'd0 : ((12'(cx_s) >= cwq) ? cwq - 12'd1 : 12'(cx_s));
            ra_sel = ch_comp[0] ? 2'd3 : 2'd2;
        end
    end
    logic [31:0] rwd;                   // reference word after edge replication
    always_comb begin
        rwd = ref_data;
        if (rcl[1]) rwd = {4{ref_data[7:0]}};
        if (rcl[0]) rwd = {4{ref_data[31:24]}};
    end

    // ---------------------------------------------------------------- search pipeline
    // issue (cycle t): window row address; t+1: byte select -> cand1, src row -> srow1b;
    // t+2: row |diff| sum -> rsum; t+3: accumulate, at the 16th row compare the cost.
    logic        pv1, pv2, pv3, pl1, pl2, pl3, pv4;
    logic signed [4:0] pdx1, pdy1, pdx2, pdy2, pdx3, pdy3, pdx4, pdy4;
    logic [5:0]  mvb2;                  // mvd bits of the candidate in stage 2 (<= 2*19)
    logic [12:0] mvc3;                  // lambda * mvd bits, stage 3
    logic [17:0] cst4;                  // candidate cost, stage 4 (compare)
    logic [127:0] srow2, cand2;
    logic [11:0] rsum;                  // 16 |diff| <= 4080
    logic [15:0] sad;                   // 16x16 SAD <= 65280
    logic [127:0] csel;                 // one 17:1 byte-offset select shared by search and prediction
    always_comb begin
        logic signed [4:0] o;
        o = pp_v ? dx : pdx1;
        csel = '0;
        for (int k = 0; k < 17; k++) if (o + 5'sd8 == 5'(k)) csel = win_q[k*8 +: 128];
    end
    always_ff @(posedge clk) begin
        logic [11:0]  s;
        cand2 <= csel; srow2 <= srow_q;     // source row read together with the window row
        pv2 <= rst_n && pv1; pdx2 <= pdx1; pdy2 <= pdy1; pl2 <= pl1;
        mvb2 <= 6'(se_bits(9'($signed({pdx1, 2'b00})) - mvpx9)) + 6'(se_bits(9'($signed({pdy1, 2'b00})) - mvpy9));
        mvc3 <= 13'(lam) * 13'(mvb2);
        s = '0;
        for (int x = 0; x < 16; x++) s = s + 12'(ad8(cand2[x*8 +: 8], srow2[x*8 +: 8]));
        rsum <= s;
        pv3 <= rst_n && pv2; pdx3 <= pdx2; pdy3 <= pdy2; pl3 <= pl2;
    end

    // ---------------------------------------------------------------- luma prediction RAM (4 x 16 words)
    logic [31:0] plm0 [0:15];
    logic [31:0] plm1 [0:15];
    logic [31:0] plm2 [0:15];
    logic [31:0] plm3 [0:15];
    logic        pp_v, pw_go;
    logic [3:0]  pp_r, pw_row;
    logic [127:0] prow_q;
    always_ff @(posedge clk) begin
        if (pp_v) prow_q <= csel;
        pw_go <= rst_n && pp_v; pw_row <= pp_r;
        if (pw_go) begin
            plm0[pw_row] <= prow_q[31:0];   plm1[pw_row] <= prow_q[63:32];
            plm2[pw_row] <= prow_q[95:64];  plm3[pw_row] <= prow_q[127:96];
        end
        case (pl_xw)
            2'd0:    pl_data <= plm0[pl_y];
            2'd1:    pl_data <= plm1[pl_y];
            2'd2:    pl_data <= plm2[pl_y];
            default: pl_data <= plm3[pl_y];
        endcase
    end

    // ---------------------------------------------------------------- chroma rows -> prediction rows
    logic [95:0] crow;                  // 12 samples of the row being loaded
    logic [71:0] prev9;                 // previous row, 9 samples aligned to the block
    logic        fx, fy;                // half-sample flags
    assign fx = best_dx[0];
    assign fy = best_dy[0];
    logic [63:0] pcm [0:15];            // chroma prediction rows, address comp*8 + y
    logic        pcw;
    logic [3:0]  pcw_a;
    logic [63:0] pcw_d;
    always_ff @(posedge clk) begin
        if (pcw) pcm[pcw_a] <= pcw_d;
        pc_data <= pcm[{pc_comp, pc_y}];
    end
    // bilinear of one row: A/B from prev9 (row r-1), C/D from cur9 (row r): A, (A+B+1)>>1, (A+C+1)>>1,
    // (A+B+C+D+2)>>2 for (fx, fy) = 00, 10, 01, 11
    function automatic [63:0] bil(input logic [71:0] up, input logic [71:0] dn, input logic hx, input logic hy);
        for (int x = 0; x < 8; x++) begin
            logic [9:0] a, b, c, d;
            a = 10'(up[x*8 +: 8]); b = 10'(up[(x+1)*8 +: 8]); c = 10'(dn[x*8 +: 8]); d = 10'(dn[(x+1)*8 +: 8]);
            case ({hx, hy})
                2'b00:   bil[x*8 +: 8] = a[7:0];
                2'b10:   bil[x*8 +: 8] = 8'((a + b + 10'd1) >> 1);
                2'b01:   bil[x*8 +: 8] = 8'((a + c + 10'd1) >> 1);
                default: bil[x*8 +: 8] = 8'((a + b + c + d + 10'd2) >> 2);
            endcase
        end
    endfunction

    // ---------------------------------------------------------------- main FSM
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            st <= M_IDLE; done <= 1'b0; cnt <= '0; rv <= 1'b0; mv_x <= '0; mv_y <= '0;
            pv1 <= 1'b0; pp_v <= 1'b0; sad <= '0; pcw <= 1'b0; pv4 <= 1'b0; rv0 <= 1'b0; rv1 <= 1'b0; rv2 <= 1'b0;
        end else begin
            done <= 1'b0;
            pv1 <= 1'b0;
            pp_v <= 1'b0;
            pcw <= 1'b0;
            case (st)
                M_IDLE: if (start) begin cnt <= '0; rv <= 1'b0; rv0 <= 1'b0; rv1 <= 1'b0; rv2 <= 1'b0; st <= M_SRC; end
                M_SRC: begin
                    if (cnt < 10'd64) cnt <= cnt + 10'd1;
                    rv <= (cnt < 10'd64); ri <= cnt;
                    // (source words are written through src_we / wdat, see below)
                    if (rv && ri == 10'd63) begin cnt <= '0; rv <= 1'b0; st <= M_WIN; end
                end
                M_WIN: begin
                    if (cnt < 10'd256) cnt <= cnt + 10'd1;
                    rv0 <= (cnt < 10'd256); ri0 <= cnt;
                    rcl0 <= {wx_s[12], !wx_s[12] && (12'(wx_s) >= wq)};
                    // (window words are written through win_we / wdat, see below)
                    if (rv && ri == 10'd255) begin
                        dx <= -5'sd8; dy <= -5'sd8; sr <= '0;
                        best_c <= 18'h3ffff; best_dx <= '0; best_dy <= '0; sad <= '0;
                        st <= M_SRCH;
                    end
                end
                M_SRCH: begin
                    pv1 <= 1'b1; pdx1 <= dx; pdy1 <= dy; pl1 <= (sr == 4'd15);
                    sr <= sr + 4'd1;
                    if (sr == 4'd15) begin
                        if (dx == 5'sd8) begin
                            dx <= -5'sd8;
                            if (dy == 5'sd8) st <= M_COST; else dy <= dy + 5'sd1;
                        end else dx <= dx + 5'sd1;
                    end
                end
                M_COST: if (!pv1 && !pv2 && !pv3 && !pv4) begin
                    mv_x <= 8'($signed({best_dx, 2'b00}));
                    mv_y <= 8'($signed({best_dy, 2'b00}));
                    dx <= best_dx; dy <= best_dy; sr <= '0;
                    st <= M_PRED;
                end
                M_PRED: begin
                    pp_v <= 1'b1; pp_r <= sr;
                    sr <= sr + 4'd1;
                    if (sr == 4'd15) begin
                        ch_comp <= '0; ch_r <= '0; ch_k <= '0; rv0 <= 1'b0;
                        st <= M_CH;
                    end
                end
                M_CH, M_CHB: begin
                    if (st == M_CH) begin
                        rv0 <= 1'b1; ri0 <= {3'b000, ch_comp[0], ch_r, ch_k};
                        rcl0 <= {cx_s[12], !cx_s[12] && (12'(cx_s) >= cwq)};
                        if (ch_k == 2'd2) begin
                            ch_k <= '0;
                            if (ch_r == 4'd8) begin
                                ch_r <= '0;
                                if (ch_comp == 2'd1) st <= M_CHB; else ch_comp <= ch_comp + 2'd1;
                            end else ch_r <= ch_r + 4'd1;
                        end else ch_k <= ch_k + 2'd1;
                    end else begin
                        rv0 <= 1'b0;
                        if (!rv0 && !rv1 && !rv2 && !rv) st <= M_DONE;
                    end
                    if (rv) begin
                        logic [95:0] r12;
                        logic [71:0] cur9;
                        r12 = crow;
                        for (int k = 0; k < 3; k++) if (ri[1:0] == 2'(k)) r12[k*32 +: 32] = rwd;
                        crow <= r12;
                        if (ri[1:0] == 2'd2) begin              // row complete: align to the block
                            cur9 = '0;
                            for (int o = 0; o < 4; o++) if (cofs == 2'(o)) cur9 = r12[o*8 +: 72];
                            prev9 <= cur9;
                            if (ri[5:2] != 4'd0) begin          // rows r-1, r -> predicted row r-1
                                pcw <= 1'b1;
                                pcw_a <= {ri[6], 3'(ri[5:2] - 4'd1)};
                                pcw_d <= bil(prev9, cur9, fx, fy);
                            end
                        end
                    end
                end
                M_DONE: begin done <= 1'b1; st <= M_IDLE; end
                default: st <= M_IDLE;
            endcase
            // reference-read delay line (window and chroma loads)
            if (st == M_WIN || st == M_CH || st == M_CHB) begin
                rv1 <= rv0; ri1 <= ri0; rcl1 <= rcl0;
                rv2 <= rv1; ri2 <= ri1; rcl2 <= rcl1;
                rv  <= rv2; ri  <= ri2; rcl  <= rcl2;
            end
            // accumulate (stage 3), compare (stage 4)
            pv4 <= pv3 && pl3;
            if (pv3) begin
                logic [15:0] tot;
                tot = sad + 16'(rsum);
                if (pl3) begin
                    cst4 <= 18'(tot) + 18'(mvc3); pdx4 <= pdx3; pdy4 <= pdy3;
                    sad <= '0;
                end else sad <= tot;
            end
            if (pv4 && cst4 < best_c) begin best_c <= cst4; best_dx <= pdx4; best_dy <= pdy4; end
        end
    end

endmodule
