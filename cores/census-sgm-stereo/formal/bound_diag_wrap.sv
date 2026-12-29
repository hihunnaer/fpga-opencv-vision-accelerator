// bound_diag: one row-buffer step of the feed-forward paths (rtl/path_diag.sv).
//
// The real path_diag is instantiated; its row-buffer read word u_dut.rdata is cut
// (yosys `cutpoint`, driven by $anyseq) and exposed as probe_rdata, so the previous
// row word is an arbitrary value constrained only by the inductive precondition:
//   every lane is any 6-bit value (<= 63, weaker than <= 24 + P2) and
//   m = min_d lane[d]                       (what the min tree writes).
// Inputs: cost lanes <= 24, p1 any 6-bit value, p2 <= 39, everything else free.
//
// Checked (every cycle, combinational):
//   * u_dut.lnew lane == reference recurrence computed in 10-bit arithmetic,
//     C + min(Lq[d], Lq[d-1]+P1, Lq[d+1]+P1, m+P2) - m   (or C on restart),
//     and that value <= 24 + P2 <= 63 -> the 6-bit truncation never drops bits.
//   * sgm_step() from rtl/sgm_step.svh on the same operands has bits [7:6] == 0.
//   * the word written back to the row buffer is {min_d L[d], L}: the written m is
//     the true minimum of the written lanes (closes the precondition for row y+1).
module bound_diag_wrap #(
    parameter D = 8,
    parameter integer DXSEL = 1      // DX = DXSEL - 1 (chparam cannot pass -1)
) (
    input  wire           clk,
    input  wire           ce,
    input  wire           rst,
    input  wire [10:0]    xa,
    input  wire signed [12:0] ya,
    input  wire           va,
    input  wire           en,
    input  wire [10:0]    xb,
    input  wire signed [12:0] yb,
    input  wire [10:0]    W,
    input  wire [D*5-1:0] cost,
    input  wire [5:0]     p1,
    input  wire [5:0]     p2
);
`include "sgm_step.svh"
    localparam integer DX = DXSEL - 1;
    wire [D*6-1:0] L;
    path_diag #(.D(D), .DX(DX), .AW(4), .MIN_REG_EVERY(0), .MIN_W(16)) u_dut (
        .clk(clk), .ce(ce), .rst(rst), .xa(xa), .ya(ya), .va(va), .en(en),
        .xb(xb), .yb(yb), .W(W), .cost(cost), .p1(p1), .p2(p2), .L(L));

    // driven by `connect -set` in the .sby script (internal nets of u_dut)
    wire [D*6+5:0] probe_rdata;     // u_dut.rdata (cut point)
    wire [D*6-1:0] probe_lnew;      // u_dut.lnew
    wire           probe_restart;   // u_dut.restart
    wire [D*6+5:0] probe_wdata;     // u_dut.wdata

    wire [D*6-1:0] lq = probe_rdata[D*6-1:0];
    wire [5:0]     mq = probe_rdata[D*6 +: 6];

    integer i;
    reg [5:0] qmin, lmin;
    always @* begin
        qmin = 6'd63;
        lmin = 6'd63;
        for (i = 0; i < D; i = i + 1) begin
            if (lq[i*6 +: 6] < qmin) qmin = lq[i*6 +: 6];
            if (L[i*6 +: 6]  < lmin) lmin = L[i*6 +: 6];
        end
    end

`ifdef FORMAL
    integer k;
    always @* begin
        for (k = 0; k < D; k = k + 1)
            assume (cost[k*5 +: 5] <= 5'd24);
`ifdef NEG_P2
        assume (p2 <= 6'd40);           // sanity mutation: must FAIL
`else
        assume (p2 <= 6'd39);
`endif
        assume (mq == qmin);
    end

    // write-back word: {min(L), L}
    always @* begin
        assert (probe_wdata[D*6-1:0] == L);
        assert (probe_wdata[D*6 +: 6] == lmin);
    end

    genvar d;
    generate
        for (d = 0; d < D; d = d + 1) begin : chk
            wire [9:0] c10  = {5'd0, cost[d*5 +: 5]};
            wire [9:0] q10  = {4'd0, lq[d*6 +: 6]};
            wire [9:0] lo10 = (d > 0)     ? {4'd0, lq[((d > 0) ? d-1 : 0)*6 +: 6]}   + {4'd0, p1} : 10'd1023;
            wire [9:0] hi10 = (d < D - 1) ? {4'd0, lq[((d < D-1) ? d+1 : d)*6 +: 6]} + {4'd0, p1} : 10'd1023;
            wire [9:0] mp10 = {4'd0, mq} + {4'd0, p2};
            wire [9:0] t1   = (q10 < mp10) ? q10 : mp10;
            wire [9:0] t2   = (lo10 < t1) ? lo10 : t1;
            wire [9:0] t3   = (hi10 < t2) ? hi10 : t2;
            wire [9:0] ref_step = c10 + t3 - {4'd0, mq};
            wire [9:0] ref_l = probe_restart ? c10 : ref_step;
            wire [7:0] st = sgm_step(cost[d*5 +: 5], lq[d*6 +: 6],
                                     (d > 0) ? lq[((d > 0) ? d-1 : 0)*6 +: 6] : 6'd0, (d > 0),
                                     (d < D - 1) ? lq[((d < D-1) ? d+1 : d)*6 +: 6] : 6'd0, (d < D - 1),
                                     mq, p1, p2);
            always @* begin
                assert (t3 >= {4'd0, mq});                         // min(...) - m >= 0
                assert (ref_l <= 10'd24 + {4'd0, p2});             // L <= 24 + P2
                assert (ref_l <= 10'd63);
                assert ({4'd0, probe_lnew[d*6 +: 6]} == ref_l);     // RTL == reference, no truncation
                assert (st[7:6] == 2'b00);                         // function-level bound
                if (!probe_restart) assert ({2'b00, st} == ref_step);
            end
        end
    endgenerate
`endif
endmodule
