// Horizontal (left->right) SGM path: the loop-carried recurrence and the Fmax limiter.
//
// Golden: L'(d) = C(d) + min(L(d), L(d-1)+P1, L(d+1)+P1, m+P2) - m,  m = min_d L(d)
// Rewritten (identical result, shorter loop):
//   u(d)  = min(L(d), Lp1(d-1), Lp1(d+1))      Lp1 = L + P1, registered one cycle earlier
//   L'(d) = min(u(d) + (C(d) - m), C(d) + P2)  (C - m) and (C + P2) do not depend on u
// because every candidate is >= m, so C + min(u, m+P2) - m = min(C + u - m, C + P2).
// The loop is now: registers -> 2 compare levels -> add -> compare -> D-input min tree
// -> registers; the +P1 adders run in parallel with the min tree, outside the loop.
// II=2 moves u and the C-only terms into the cycle after the tick (v1.4), so the tick cycle is
// only subtract -> compare -> restart mux -> 2 tree levels.
// Restart (L = C) at x = 0.
module path_h #(
    parameter D = 64,
    parameter II = 1                 // 2: the loop is split over the tick cycle and the next one
) (
    input  wire           clk,
    input  wire           ce,
    input  wire           en,        // valid pixel this tick
    input  wire           ce_b,      // II=2 only: the cycle right after a tick (never a tick itself)
    input  wire           restart,   // x == 0
    input  wire [D*5-1:0] cost,
    input  wire [5:0]     p1,
    input  wire [5:0]     p2,
    output reg  [D*6-1:0] L,
    output reg  [5:0]     m
);
    // per-II registers: the other mode leaves its set unused (constant-folded away)
    /* verilator lint_off UNUSEDSIGNAL */
    /* verilator lint_off UNDRIVEN */
    reg  [D*7-1:0] lp1;              // II=1: L + P1 per lane (7 b, <= 126)
    reg  [D*8-1:0] uc;               // II=2: u + C   (8 b, <= 157), computed in the off cycle
    reg  [D*7-1:0] cp2;              // II=2: C + P2  (7 b, <= 70),  computed in the off cycle
    wire [D*6-1:0] lnew;
    wire [D*7-1:0] lp1new;
    wire [D*8-1:0] ucnew;
    wire [D*7-1:0] cp2new;
    /* verilator lint_on UNDRIVEN */
    /* verilator lint_on UNUSEDSIGNAL */
    genvar d;
    generate
        for (d = 0; d < D; d = d + 1) begin : g
            wire [4:0] c = cost[d*5 +: 5];
            wire [8:0] st;                                      // final L before the 6-bit cut
            if (II == 2) begin : s2s
                // off cycle (L registered, C of the next tick already stable):
                //   u = min(L(d), L(d-1)+P1, L(d+1)+P1), uc = u + C, cp2 = C + P2
                // tick: L' = min(uc - m, cp2)
                wire [6:0] a  = {1'b0, L[d*6 +: 6]};
                wire [6:0] lohi;                                // min(L(d-1), L(d+1)) + P1, edge lanes have one
                if (d == 0) begin : e0
                    assign lohi = {1'b0, L[(d+1)*6 +: 6]} + {1'b0, p1};
                end else if (d == D - 1) begin : e1
                    assign lohi = {1'b0, L[(d-1)*6 +: 6]} + {1'b0, p1};
                end else begin : mid
                    wire [5:0] lo = L[(d-1)*6 +: 6];
                    wire [5:0] hi = L[(d+1)*6 +: 6];
                    assign lohi = {1'b0, ((hi < lo) ? hi : lo)} + {1'b0, p1};
                end
                wire [6:0] u    = (lohi < a) ? lohi : a;
                assign ucnew[d*8 +: 8]  = {1'b0, u} + {3'd0, c};
                assign cp2new[d*7 +: 7] = {2'd0, c} + {1'b0, p2};
                wire [8:0] s1 = {1'b0, uc[d*8 +: 8]} - {3'd0, m};     // = C + u - m >= C >= 0
                assign st = ({2'b00, cp2[d*7 +: 7]} < s1) ? {2'b00, cp2[d*7 +: 7]} : s1;
                assign lp1new[d*7 +: 7] = 7'd0;
            end else begin : s1s
                wire [6:0] a  = {1'b0, L[d*6 +: 6]};
                wire [6:0] lohi;                                // min(Lp1(d-1), Lp1(d+1)), edge lanes have one
                if (d == 0) begin : e0
                    assign lohi = lp1[(d+1)*7 +: 7];
                end else if (d == D - 1) begin : e1
                    assign lohi = lp1[(d-1)*7 +: 7];
                end else begin : mid
                    wire [6:0] lo = lp1[(d-1)*7 +: 7];
                    wire [6:0] hi = lp1[(d+1)*7 +: 7];
                    assign lohi = (hi < lo) ? hi : lo;
                end
                wire [6:0] u    = (lohi < a) ? lohi : a;
                wire [8:0] cm   = {4'd0, c} - {3'd0, m};        // C - m, two's complement
                wire [8:0] s1   = {2'b00, u} + cm;              // = C + u - m >= C >= 0
                wire [8:0] s2   = {4'd0, c} + {3'd0, p2};       // = C + P2 <= 63
                assign st = (s2 < s1) ? s2 : s1;
                // L+P1 from the new value, in parallel with the min tree
                assign lp1new[d*7 +: 7] = {1'b0, lnew[d*6 +: 6]} + {1'b0, p1};
                assign ucnew[d*8 +: 8]  = 8'd0;
                assign cp2new[d*7 +: 7] = 7'd0;
            end
            assign lnew[d*6 +: 6] = restart ? {1'b0, c} : st[5:0];
`ifdef FORMAL
            always @* if (en && !restart) assert (st[8:6] == 3'b000);
`endif
`ifdef SIM_ASSERT
            always @(posedge clk) if (ce && en && !restart && st[8:6] != 3'b000)
                $error("path_h: L overflow d=%0d value=%0d", d, st);
`endif
        end
    endgenerate
    wire [5:0] mnew;
    generate
        if (II == 2) begin : ii2
            // tick:      uc/cp2/m -> L' = min(uc - m, cp2) -> L, plus two min-tree levels -> pm (D/4 minima)
            // off cycle: pm -> remaining min-tree levels -> m (only after a valid tick), and from the
            //            registered L and the next tick's C: uc = min(L, L(d+-1)+P1) + C, cp2 = C + P2
            //            (every off cycle: C changes on every tick, valid or not)
            // Both halves are single-cycle paths; the next tick is at least 2 cycles later.
            localparam G = (D >= 4) ? D / 4 : 1;
            reg  en_q;
            wire [G*6-1:0] pnew;
            reg  [G*6-1:0] pm;
            genvar gi;
            for (gi = 0; gi < G; gi = gi + 1) begin : grp
                wire [5:0] a0 = lnew[(4*gi+0)*6 +: 6];
                wire [5:0] a1 = lnew[(4*gi+1)*6 +: 6];
                wire [5:0] a2 = lnew[(4*gi+2)*6 +: 6];
                wire [5:0] a3 = lnew[(4*gi+3)*6 +: 6];
                wire [5:0] b0 = (a1 < a0) ? a1 : a0;
                wire [5:0] b1 = (a3 < a2) ? a3 : a2;
                assign pnew[gi*6 +: 6] = (b1 < b0) ? b1 : b0;
            end
            min_tree #(.N(G), .W(6), .REG_EVERY(0)) u_min (.clk(clk), .ce(ce), .din(pm), .dmin(mnew));
            always @(posedge clk) begin
                if (ce) en_q <= en;
                if (ce && en) begin L <= lnew; pm <= pnew; end
                if (ce_b) begin
                    uc  <= ucnew;
                    cp2 <= cp2new;
                end
                if (ce_b && en_q) m <= mnew;
            end
        end else begin : ii1
            min_tree #(.N(D), .W(6), .REG_EVERY(0)) u_min (.clk(clk), .ce(ce), .din(lnew), .dmin(mnew));
            always @(posedge clk)
                if (ce && en) begin
                    L   <= lnew;
                    lp1 <= lp1new;
                    m   <= mnew;
                end
        end
    endgenerate
endmodule
