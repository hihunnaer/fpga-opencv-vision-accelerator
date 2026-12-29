// AF statistics (v1.7): contrast focus value per zone, 8 x 6 zones.
//   Y   = BT.601 luma of the gamma output (CSC stage-2 tap, same as the AE histogram)
//   f(x)= 2 Y(x) - Y(x-1) - Y(x+1)   horizontal [-1 2 -1], reflect-101 at the line ends
//         (== cv2.filter2D(Y, CV_16S, [[-1, 2, -1]], borderType=BORDER_REFLECT_101))
//   v   = max(|f| - CORE, 0)          coring
//   zone (zr, zc), zc = 0..7, zr = 0..5:
//         X0 + zc*ZW <= gx < X0 + (zc+1)*ZW,  Y0 + zr*ZH <= y < Y0 + (zr+1)*ZH
//         gx = x + X_OFFSET, and only STATS_X0 <= gx < STATS_X1 (2 px/clk stripes)
//   FV[z] = sum v, YS[z] = sum Y over the zone (32-bit, modulo 2^32)
// Line filter: the response of centre c needs Y(c+1), so it is produced when
// pixel c+1 arrives; at the end of a line the arriving pixel also yields the
// last centre (reflect-101: f = 2 Y(W-1) - 2 Y(W-2)), i.e. up to two centres
// per cycle (two accumulation lanes).
// Accumulation: 8 column accumulators for the current zone row; at the last
// centre of the zone row's last line (or of the frame) all 8 are written in
// parallel into 8 small column memories (2 banks x 8 rows x 64 bit), row flag
// set.  Publication = the AWB/AE hand-shake (`publish`): bank swap, visible
// row flags <- accumulating row flags.  The last write of a frame happens two
// ce edges after its last pixel passes the luma tap, i.e. before the pixel
// can enter the output buffer (CSC latency 5), which is when `publish` fires.
// Read: rd_idx[5:0] = zone (zr*8 + zc), rd_idx[6] = 0 FV / 1 YS; 1-cycle read.
module af_stats (
    input  logic        clk,
    input  logic        rst,         // datapath reset
    input  logic        vis_rst,     // hard reset: bank pointer + visible flags
    input  logic        ce,
    input  logic        in_valid,
    input  logic [7:0]  in_y,
    input  logic        in_drop,
    input  logic        in_sof,
    input  logic        in_eol,
    input  logic        in_eof,
    input  logic [11:0] xoff,
    input  logic [11:0] sx0,
    input  logic [11:0] sx1,
    input  logic [11:0] win_x0,
    input  logic [11:0] win_y0,
    input  logic [11:0] zw,
    input  logic [11:0] zh,
    input  logic [7:0]  core,
    input  logic        publish,
    input  logic [6:0]  rd_idx,
    output logic [31:0] rd_data
);
    // ------------------------------------------------------------------
    // zone boundaries (static during a frame: rebuilt every cycle from the shadow
    // registers, which change only when the pipeline is empty)
    // ------------------------------------------------------------------
    logic [16*9-1:0] bx;                // bx[k] = X0 + k*ZW, k = 0..8
    logic [16*7-1:0] by;                // by[k] = Y0 + k*ZH, k = 0..6
    integer i;
    always_ff @(posedge clk) begin
        bx[15:0] <= {4'd0, win_x0};
        by[15:0] <= {4'd0, win_y0};
        for (i = 1; i < 9; i = i + 1) bx[i*16 +: 16] <= bx[(i-1)*16 +: 16] + {4'd0, zw};
        for (i = 1; i < 7; i = i + 1) by[i*16 +: 16] <= by[(i-1)*16 +: 16] + {4'd0, zh};
    end

    // ------------------------------------------------------------------
    // stage A: line filter, up to two centres per cycle
    // ------------------------------------------------------------------
    logic [11:0] lx, ly;                 // position of the arriving pixel
    logic [11:0] lxc, lyc;
    assign lxc = in_sof ? 12'd0 : lx;
    assign lyc = in_sof ? 12'd0 : ly;
    logic [7:0]  pm1;                    // Y(x-1)
    logic        x0f, x1f;               // the arriving pixel is x = 0 / x = 1 (registered)
    // Filter with the operands that depend on earlier pixels precomputed when those
    // pixels arrived (timing, bug_log #32).  For centre c = x-1 (pixel x arriving, y = Y(x)):
    //   f1 = 2 Y(x-1) - Y(x-2) - y        (x >= 2)
    //   f1 = 2 Y(0) - 2 y                  (x = 1, reflect-101: Y(-1) = Y(1))
    //   p1 = f1 - CORE = P1 - k y,  q1 = -f1 - CORE = Q1 + k y,  k = 2 at x = 1 else 1
    // and at an EOL also centre c = x (reflect-101: f2 = 2 y - 2 Y(x-1)):
    //   p2 = 2 y - R2P,  q2 = R2Q - 2 y,   R2P = 2 Y(x-1) + CORE, R2Q = 2 Y(x-1) - CORE
    // cored v = max(|f| - CORE, 0) = p > 0 ? p : (q > 0 ? q : 0)   (p, q never both > 0)
    logic signed [11:0] P1, Q1, R2P, R2Q;
    logic signed [11:0] yv, y2v, cv;
    assign yv  = $signed({4'd0, in_y});
    assign y2v = $signed({3'd0, in_y, 1'b0});
    assign cv  = $signed({4'd0, core});
    always_ff @(posedge clk) begin
        if (rst) begin
            lx <= '0; ly <= '0; x0f <= 1'b1; x1f <= 1'b0;
        end else if (ce && in_valid) begin
            lx <= in_eol ? 12'd0 : lxc + 12'd1;
            // ly returns to 0 after the frame, so the registered zone-row state (below)
            // is already right for the first line of the next frame
            ly <= (in_eol && in_eof) ? 12'd0 : (in_eol ? lyc + 12'd1 : lyc);
            x0f <= in_eol;
            x1f <= !in_eol && (in_sof || x0f);
            pm1 <= in_y;
            // next pixel's centre is this pixel: 2 y - Y(x-1) (or 2 y - 2 y' at x = 1, handled by k)
            if (!in_eol && (in_sof || x0f)) begin
                P1 <= y2v - cv;                       // next is x = 1: f1 = 2 y - 2 y'
                Q1 <= -y2v - cv;
            end else begin
                P1 <= y2v - $signed({4'd0, pm1}) - cv;
                Q1 <= $signed({4'd0, pm1}) - y2v - cv;
            end
            R2P <= y2v + cv;
            R2Q <= y2v - cv;
        end
    end

    // centre 1: c = x-1 (exists when x >= 1); centre 2: c = x (only at EOL)
    logic        c1v, c2v;
    logic [9:0]  y1, y2;                 // zero-extended luma of the centres
    logic signed [11:0] p1, q1, p2, q2, ky;
    logic [9:0]  v1, v2;
    assign c1v = in_valid && !in_drop && !in_sof && !x0f;
    assign c2v = in_valid && !in_drop && in_eol;
    assign ky  = x1f ? y2v : yv;
    assign p1  = P1 - ky;
    assign q1  = Q1 + ky;
    assign p2  = y2v - R2P;
    assign q2  = R2Q - y2v;
    // |f| <= 510, so a positive p or q fits in 10 bits
    // x > 0 as sign / zero bits (no compare carry chain after the subtract, timing)
    logic p1pos, q1pos, p2pos, q2pos;
    assign p1pos = !p1[11] && (p1[10:0] != 11'd0);
    assign q1pos = !q1[11] && (q1[10:0] != 11'd0);
    assign p2pos = !p2[11] && (p2[10:0] != 11'd0);
    assign q2pos = !q2[11] && (q2[10:0] != 11'd0);
    assign v1  = p1pos ? p1[9:0] : (q1pos ? q1[9:0] : 10'd0);
    assign v2  = p2pos ? p2[9:0] : (q2pos ? q2[9:0] : 10'd0);
    assign y1  = {2'b00, pm1};
    assign y2  = {2'b00, in_y};

    // ------------------------------------------------------------------
    // zone membership without any compare on the pixel position (timing, bug_log #32)
    //  * zone row: a function of ly only (constant during a line), registered every
    //    clock.  ly changes at an EOL; the first centre of the next line is produced
    //    by its pixel x = 1, at least two clock edges later, so the registered
    //    value is current whenever it is used (EOL pixels: x = W-1 >= 1).
    //  * zone column / stats window: tracked incrementally, since gx advances by 1
    //    per pixel within a line: zone k -> k+1 when gx + 1 == bx[k+1]; outside-left
    //    -> zone 0 when gx + 1 == bx[0]; window entered at SX0, left at SX1.  At a
    //    line start (EOL, SOF, reset) the state is reloaded from the per-frame
    //    static values for gx = X_OFFSET (full compares on registers only).
    // ------------------------------------------------------------------
    // per-frame static values (inputs are shadow registers / bx, by; settle long before
    // the first pixel of a frame reaches the luma tap: the 5x5 windows delay it by >= 2 lines)
    logic [3:0]  zs;                     // zone of gx = X_OFFSET (8 = outside)
    logic        sxs, sxok, zok;
    logic [12:0] xoff1;
    logic [15:0] xo;
    integer rs, ry, rc, rn;
    assign xo = {4'd0, xoff};
    always_ff @(posedge clk) begin
        zs <= 4'd8;
        if (xo >= bx[15:0] && xo < bx[8*16 +: 16]) begin
            zs <= 4'd0;
            for (rs = 1; rs < 8; rs = rs + 1) if (xo >= bx[rs*16 +: 16]) zs <= rs[3:0];
        end
        sxs   <= (xoff >= sx0) && (xoff < sx1);
        sxok  <= sx0 < sx1;
        zok   <= zw != 12'd0;
        xoff1 <= {1'b0, xoff} + 13'd1;
    end
    // boundary watched in zone zs (16'hFFFF = none: right of the window, or ZW = 0)
    logic [15:0] nbs;
    always_ff @(posedge clk) begin
        nbs <= 16'hFFFF;
        if (zs == 4'd8) begin
            if (zok && xo < bx[15:0]) nbs <= bx[15:0];
        end else begin
            for (rn = 0; rn < 8; rn = rn + 1) if (zs == rn[3:0]) nbs <= bx[(rn+1)*16 +: 16];
        end
    end

    // zone row of line ly
    logic [15:0] yq;
    logic [2:0]  zr;
    logic        rowin, rowlast;
    assign yq = {4'd0, ly};
    always_ff @(posedge clk) begin
        rowin <= (yq >= by[15:0]) && (yq < by[6*16 +: 16]);
        zr <= 3'd0;
        for (ry = 1; ry < 6; ry = ry + 1) if (yq >= by[ry*16 +: 16]) zr <= ry[2:0];
        // last line of the zone row: boundaries strictly increase (ZH >= 1 whenever rowin
        // can be true), so y + 1 == by[k+1] for at most one k, and then y is in zone row k
        rowlast <= 1'b0;
        for (ry = 1; ry < 7; ry = ry + 1) if (yq + 16'd1 == by[ry*16 +: 16]) rowlast <= 1'b1;
    end

    // incremental column state of the arriving pixel (cur) and of the previous one (prev)
    logic [3:0]  zcur, zprev, zuse, znext;
    logic        sxcur, sxprev, sxuse, sxnext;
    logic [12:0] gx1r, gx1u;             // gx + 1 of the arriving pixel
    // the boundary that ends the current zone (nbr) is kept in a register next to the zone
    // index, so the per-pixel path is one equality on registers; the boundary after it is
    // selected in parallel (timing, bug_log #32)
    logic [15:0] nbr, nbuse, nbnext, nbadv, g1u;
    logic        hit;
    always_comb begin
        zuse  = in_sof ? zs : zcur;
        sxuse = in_sof ? sxs : sxcur;
        nbuse = in_sof ? nbs : nbr;
        gx1u  = in_sof ? xoff1 : gx1r;
        g1u   = {3'd0, gx1u};
        // boundary after the next one: zone 8 (left) -> 0: bx[1]; k -> k+1: bx[k+2]; 7 -> 8: none
        nbadv = (zuse == 4'd8) ? bx[16 +: 16] : 16'hFFFF;
        for (rc = 0; rc < 7; rc = rc + 1) if (zuse == rc[3:0]) nbadv = bx[(rc+2)*16 +: 16];
        hit    = (g1u == nbuse);
        znext  = hit ? ((zuse == 4'd8) ? 4'd0 : zuse + 4'd1) : zuse;
        nbnext = hit ? nbadv : nbuse;
        sxnext = sxuse;
        if (gx1u == {1'b0, sx1}) sxnext = 1'b0;
        else if (sxok && gx1u == {1'b0, sx0}) sxnext = 1'b1;
    end
    always_ff @(posedge clk) begin
        if (rst) begin
            zcur <= zs; nbr <= nbs; sxcur <= sxs; gx1r <= xoff1; zprev <= 4'd8; sxprev <= 1'b0;
        end else if (ce && in_valid) begin
            zprev  <= zuse;
            sxprev <= sxuse;
            if (in_eol) begin
                zcur <= zs; nbr <= nbs; sxcur <= sxs; gx1r <= xoff1;
            end else begin
                zcur <= znext; nbr <= nbnext; sxcur <= sxnext; gx1r <= gx1u + 13'd1;
            end
        end else if (lx == 12'd0) begin
            zcur <= zs; nbr <= nbs; sxcur <= sxs; gx1r <= xoff1;   // idle at a line start: follow the config
        end
    end

    logic        a1v, a2v, a_last, a_rowend;
    logic [2:0]  a_zc1, a_zc2;           // valid only with a1v / a2v (inside the window)
    logic [2:0]  a_zr;
    logic [9:0]  a_v1, a_v2, a_l1, a_l2;
    always_ff @(posedge clk) begin
        if (rst) begin
            a1v <= 1'b0; a2v <= 1'b0; a_last <= 1'b0; a_rowend <= 1'b0;
        end else if (ce) begin
            a1v      <= c1v && rowin && sxprev && !zprev[3];
            a2v      <= c2v && rowin && sxuse && !zuse[3];
            a_last   <= in_valid && !in_drop && in_eol;
            a_rowend <= rowin && (rowlast || in_eof);
            a_zc1    <= zprev[2:0];
            a_zc2    <= zuse[2:0];
            a_zr     <= zr;
            a_v1     <= v1;
            a_v2     <= v2;
            a_l1     <= y1;
            a_l2     <= y2;
        end
    end

    // ------------------------------------------------------------------
    // stage B: accumulate, write a finished zone row
    // ------------------------------------------------------------------
    logic [32*8-1:0] acc_fv, acc_ys, nfv, nys;
    logic [10:0] inc_fv, inc_ys;
    logic        h1, h2;
    integer c;
    always_comb begin
        for (c = 0; c < 8; c = c + 1) begin
            h1 = a1v && (a_zc1 == c[2:0]);
            h2 = a2v && (a_zc2 == c[2:0]);
            inc_fv = (h1 ? {1'b0, a_v1} : 11'd0) + (h2 ? {1'b0, a_v2} : 11'd0);
            inc_ys = (h1 ? {1'b0, a_l1} : 11'd0) + (h2 ? {1'b0, a_l2} : 11'd0);
            nfv[c*32 +: 32] = acc_fv[c*32 +: 32] + {21'd0, inc_fv};
            nys[c*32 +: 32] = acc_ys[c*32 +: 32] + {21'd0, inc_ys};
        end
    end
    logic wr;
    logic [2:0] zr_w;
    assign zr_w = a_zr;
    assign wr = ce && a_last && a_rowend;

    logic       bank;
    logic [5:0] rf_acc, rf_vis;            // zone-row written flags
    always_ff @(posedge clk) begin
        if (rst) begin
            acc_fv <= '0; acc_ys <= '0; rf_acc <= '0;
        end else if (ce) begin
            if (a_last && a_rowend) begin
                acc_fv <= '0; acc_ys <= '0;
                rf_acc[zr_w] <= 1'b1;
            end else begin
                acc_fv <= nfv; acc_ys <= nys;
            end
            if (in_valid && in_sof) begin
                rf_acc <= '0;                // new frame (its first centre is produced a cycle later)
                acc_fv <= '0; acc_ys <= '0;
            end
        end
    end
    always_ff @(posedge clk) begin
        if (vis_rst) begin
            bank <= 1'b0; rf_vis <= '0;
        end else if (publish) begin
            bank <= ~bank; rf_vis <= rf_acc;
        end
    end

    // 8 column memories, 2 banks x 8 rows x {FV, YS}
    logic [64*8-1:0] rd_col;
    logic [2:0]  rzc;
    logic        rsel, rok;
    genvar g;
    generate
        for (g = 0; g < 8; g = g + 1) begin : col
            logic [63:0] m [0:15];
            always_ff @(posedge clk) begin
                if (wr) m[{bank, zr_w}] <= {nfv[g*32 +: 32], nys[g*32 +: 32]};
                rd_col[g*64 +: 64] <= m[{~bank, rd_idx[5:3]}];
            end
        end
    endgenerate
    always_ff @(posedge clk) begin
        rzc  <= rd_idx[2:0];
        rsel <= rd_idx[6];
        rok  <= (rd_idx[5:3] < 3'd6) && rf_vis[rd_idx[5:3]];
    end
    logic [63:0] rsel_col;
    assign rsel_col = rd_col[rzc*64 +: 64];
    assign rd_data = !rok ? 32'd0 : (rsel ? rsel_col[31:0] : rsel_col[63:32]);

`ifndef SYNTHESIS
    always_ff @(posedge clk) if (!rst) assert (!(publish && wr));
`endif
endmodule
