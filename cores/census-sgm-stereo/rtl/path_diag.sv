// Feed-forward SGM path from the previous row: TL (DX=-1), T (DX=0), TR (DX=+1).
// L(x,y) depends only on row y-1, so there is no single-cycle loop: the previous
// row's {m, L[D-1:0]} word is read from a W x (6D+6) row buffer built from
// explicit 1024 x 18 b simple-dual-port banks.
//
// Timing (ticks; pixel P=(x,y) is at the cost stage in tick k):
//   tick k-1 : read issued at address x+DX (from the census-output stage)
//   tick k   : rdata valid -> step -> L register
//   tick k+1+M_REG : {m, L} written at address x  (write delay L_w = M_REG + 2,
//                    M_REG = min-tree latency)
// Row-buffer rule (docs/spec.md): 2 <= L_w <= MIN_W - 2.
//   L_w >= 2   : TL reads address x-1 of row y-1 strictly before row y overwrites it.
//   L_w <= W-2 : TR reads address x+1 of row y-1 strictly after row y-1 wrote it.
module path_diag #(
    parameter D = 64,
    parameter integer DX = 0,
    parameter AW = 10,
    parameter MIN_REG_EVERY = 0,  // min-tree pipelining (0 = combinational)
    parameter MIN_W = 16,
    parameter II = 1                // 2: the off cycle computes min(Lq(d-1), Lq(d+1)) and m+P2 from the EBR word
) (
    input  wire           clk,
    input  wire           ce,
    input  wire           ce_b,     // II=2 only: the cycle right after a tick
    input  wire           rst,
    // read-issue stage (one tick before the cost stage)
    input  wire [10:0]    xa,
    input  wire signed [12:0] ya,  // used by the testbench shadow model only
    input  wire           va,      // used by the testbench shadow model only
    // cost stage
    input  wire           en,
    input  wire [10:0]    xb,
    input  wire signed [12:0] yb,
    input  wire [10:0]    W,
    input  wire [D*5-1:0] cost,
    input  wire [5:0]     p1,
    input  wire [5:0]     p2,
    output reg  [D*6-1:0] L
);
`include "sgm_step.svh"
    localparam WD = D * 6 + 6;
    localparam LEVELS = $clog2(D);
    localparam M_REG = (MIN_REG_EVERY == 0) ? 0 : (LEVELS + MIN_REG_EVERY - 1) / MIN_REG_EVERY;
    localparam LW = M_REG + 2;
    initial begin
        if (LW < 2 || LW > MIN_W - 2) begin
            $display("path_diag: write delay L_w=%0d violates 2 <= L_w <= MIN_W-2", LW);
            $finish;
        end
    end

    // ---------------- row buffer ----------------
    localparam [10:0] DXU = DX[10:0];           // two's complement, wraps like the address
    wire [10:0] ra_full = xa + DXU;
    wire [AW-1:0] raddr = ra_full[AW-1:0];
    wire [WD-1:0] rdata;
    wire          we;
    wire [AW-1:0] waddr;
    wire [WD-1:0] wdata;
    sdp_banked #(.WIDTH(WD), .AW(AW)) u_rb (
        .clk(clk), .we(we), .waddr(waddr), .wdata(wdata),
        .re(ce), .raddr(raddr), .rdata(rdata));

    wire restart = (yb == 13'sd0) ||
                   ((DX < 0) && (xb == 11'd0)) ||
                   ((DX > 0) && (xb == W - 11'd1));

    wire [D*6-1:0] lnew;
    genvar d;
    generate
        if (II == 2) begin : rq2
            // II=2: the off cycle takes the EBR word straight in and does one operation per value:
            // lq (raw), lh = min(Lq(d-1), Lq(d+1)), mp = mq + P2. The tick cycle finishes
            // u = min(lq, mp, lh + P1) and L' = C + u - mq.
            wire [D*6-1:0] lq = rdata[D*6-1:0];
            wire [5:0]     mq = rdata[D*6 +: 6];
            reg  [D*6-1:0] lqr;
            reg  [D*6-1:0] lhr;
            reg  [5:0]     mqr;
            reg  [6:0]     mpr;
            wire [D*6-1:0] lhnew;
            for (d = 0; d < D; d = d + 1) begin : g
                if (d == 0) begin : e0
                    assign lhnew[d*6 +: 6] = lq[(d+1)*6 +: 6];
                end else if (d == D - 1) begin : e1
                    assign lhnew[d*6 +: 6] = lq[(d-1)*6 +: 6];
                end else begin : mid
                    wire [5:0] lo = lq[(d-1)*6 +: 6];
                    wire [5:0] hi = lq[(d+1)*6 +: 6];
                    assign lhnew[d*6 +: 6] = (hi < lo) ? hi : lo;
                end
                wire [6:0] a    = {1'b0, lqr[d*6 +: 6]};
                wire [6:0] am   = (mpr < a) ? mpr : a;
                wire [6:0] lohi = {1'b0, lhr[d*6 +: 6]} + {1'b0, p1};
                wire [6:0] u    = (lohi < am) ? lohi : am;
                wire [8:0] st = {4'd0, cost[d*5 +: 5]} + {2'd0, u} - {3'd0, mqr};
                assign lnew[d*6 +: 6] = restart ? {1'b0, cost[d*5 +: 5]} : st[5:0];
`ifdef SIM_ASSERT
                always @(posedge clk) if (ce && en && !restart && st[8:6] != 3'b000)
                    $error("path_diag%0d: L overflow d=%0d value=%0d", DX, d, st);
`endif
            end
            always @(posedge clk) if (ce_b) begin
                lqr <= lq;
                lhr <= lhnew;
                mqr <= mq;
                mpr <= {1'b0, mq} + {1'b0, p2};
            end
        end else begin : rq1
            wire [D*6-1:0] lq = rdata[D*6-1:0];
            wire [5:0]     mq = rdata[D*6 +: 6];
            for (d = 0; d < D; d = d + 1) begin : g
                wire [5:0] lo = (d > 0)     ? lq[((d > 0) ? d-1 : 0)*6 +: 6]   : 6'd0;
                wire [5:0] hi = (d < D - 1) ? lq[((d < D-1) ? d+1 : d)*6 +: 6] : 6'd0;
                wire [7:0] st = sgm_step(cost[d*5 +: 5], lq[d*6 +: 6], lo, (d > 0), hi, (d < D - 1), mq, p1, p2);
                assign lnew[d*6 +: 6] = restart ? {1'b0, cost[d*5 +: 5]} : st[5:0];
`ifdef SIM_ASSERT
                always @(posedge clk) if (ce && en && !restart && st[7:6] != 2'b00)
                    $error("path_diag%0d: L overflow d=%0d value=%0d", DX, d, st);
`endif
            end
        end
    endgenerate

    reg        vc;
    reg [10:0] xc;
    reg signed [12:0] yc;        // row of the write (observed by the shadow model only)
    always @(posedge clk) begin
        if (rst) vc <= 1'b0;
        else if (ce) vc <= en;
        if (ce) begin
            L  <= lnew;
            xc <= xb;
            yc <= yb;
        end
    end

    // ---------------- min over d, then write {m, L} ----------------
    wire [5:0] mc;
    min_tree #(.N(D), .W(6), .REG_EVERY(MIN_REG_EVERY)) u_min (
        .clk(clk), .ce(ce), .din(L), .dmin(mc));
    generate
        if (M_REG == 0) begin : nodly
            assign we    = ce & vc;
            assign waddr = xc[AW-1:0];
            assign wdata = {mc, L};
        end else begin : dly
            // delay L / x / valid by the tree latency
            reg [D*6-1:0] ld [0:M_REG-1];
            reg [10:0]    xd [0:M_REG-1];
            reg           vd [0:M_REG-1];
            integer i;
            always @(posedge clk) begin
                if (rst) begin
                    for (i = 0; i < M_REG; i = i + 1) vd[i] <= 1'b0;
                end else if (ce) begin
                    vd[0] <= vc;
                    for (i = 1; i < M_REG; i = i + 1) vd[i] <= vd[i-1];
                end
                if (ce) begin
                    ld[0] <= L; xd[0] <= xc;
                    for (i = 1; i < M_REG; i = i + 1) begin
                        ld[i] <= ld[i-1]; xd[i] <= xd[i-1];
                    end
                end
            end
            assign we    = ce & vd[M_REG-1];
            assign waddr = xd[M_REG-1][AW-1:0];
            assign wdata = {mc, ld[M_REG-1]};
        end
    endgenerate
endmodule
