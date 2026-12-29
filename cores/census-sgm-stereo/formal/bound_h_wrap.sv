// bound_h: invariant proof for the loop-carried horizontal SGM path (rtl/path_h.sv).
//
// Free per-cycle inputs: ce, en, restart, cost (each 5-bit lane assumed <= 24),
// p1 (any 6-bit value), p2 (assumed <= 39 in EVERY cycle, may change every cycle).
// Initialization: the first tick with en=1 must be a restart (the RTL restarts at
// x = 0 of every row; L/m have no reset and are garbage before that).
//
// Checked:
//   * path_h's own `ifdef FORMAL` assert: the unclamped step result has no bits set
//     above bit 5 on every enabled non-restart tick (v1.2: st[8:6] == 0), i.e. no
//     6-bit overflow. P1 is NOT held stable: the v1.2 step is min(u + (C-m), C+P2)
//     <= C + P2 for any u, so the bound holds even with a stale lp1 (see README).
//   * every L lane <= 24 + P2(write), where P2(write) is the p2 value used on the
//     tick that last wrote L (so <= 63).
//   * m == min_d L[d]   (or m <= min_d L[d] with -DHELPER_LE, see README)
module bound_h_wrap #(
    parameter D = 8
) (
    input  wire           clk,
    input  wire           ce,
    input  wire           en,
    input  wire           restart,
    input  wire [D*5-1:0] cost,
    input  wire [5:0]     p1,
    input  wire [5:0]     p2
);
    wire [D*6-1:0] L;
    wire [5:0]     m;

    path_h #(.D(D)) u_dut (
        .clk(clk), .ce(ce), .en(en), .restart(restart), .cost(cost),
        .p1(p1), .p2(p2), .L(L), .m(m));

    reg       init_done = 1'b0;   // set by the first committed (ce && en) tick
    reg [5:0] p2_w      = 6'd0;   // p2 used by the tick that last wrote L / m
    always @(posedge clk)
        if (ce && en) begin
            init_done <= 1'b1;
            p2_w      <= p2;
        end

    integer i;
    reg [5:0] lmin;
    reg       lanes_ok;
    always @* begin
        lmin = 6'd63;
        lanes_ok = 1'b1;
        for (i = 0; i < D; i = i + 1) begin
            if (L[i*6 +: 6] < lmin) lmin = L[i*6 +: 6];
            if ({1'b0, L[i*6 +: 6]} > 7'd24 + {1'b0, p2_w}) lanes_ok = 1'b0;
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
        if (en && !init_done) assume (restart);
    end

    always @* begin
        if (init_done) begin
            assert (lanes_ok);
`ifdef HELPER_LE
            assert (m <= lmin);         // weaker helper: all the step bound needs
`else
            assert (m == lmin);
`endif
`ifndef NEG_P2
            assert (p2_w <= 6'd39);
`endif
        end
    end
`endif

`ifdef EQUIV
    // Bonus: functional equivalence of the (re-timed) RTL recurrence with the golden
    //   L'(d) = C(d) + min(L(d), L(d-1)+P1, L(d+1)+P1, m+P2) - m   (restart: L' = C)
    // evaluated in 10-bit arithmetic. P1 is assumed stable after the first committed
    // tick (the RTL latches P1/P2 at SOF), P2 stays free per cycle (<= 39).
    // Helper invariant: the registered L+P1 lanes (u_dut.lp1) equal L + P1.
    wire [D*7-1:0] probe_lp1;    // u_dut.lp1  (connect -set in the .sby script)
    wire [D*6-1:0] probe_lnew;   // u_dut.lnew
    reg  [5:0]     p1_w = 6'd0;
    always @(posedge clk) if (ce && en) p1_w <= p1;
    always @* if (init_done) assume (p1 == p1_w);
    genvar e;
    generate
        for (e = 0; e < D; e = e + 1) begin : eq
            wire [9:0] q10  = {4'd0, L[e*6 +: 6]};
            wire [9:0] lo10 = (e > 0)     ? {4'd0, L[((e > 0) ? e-1 : 0)*6 +: 6]}   + {4'd0, p1} : 10'd1023;
            wire [9:0] hi10 = (e < D - 1) ? {4'd0, L[((e < D-1) ? e+1 : e)*6 +: 6]} + {4'd0, p1} : 10'd1023;
            wire [9:0] mp10 = {4'd0, m} + {4'd0, p2};
            wire [9:0] t1   = (q10 < mp10) ? q10 : mp10;
            wire [9:0] t2   = (lo10 < t1) ? lo10 : t1;
            wire [9:0] t3   = (hi10 < t2) ? hi10 : t2;
            wire [9:0] gold = restart ? {5'd0, cost[e*5 +: 5]}
                                      : {5'd0, cost[e*5 +: 5]} + t3 - {4'd0, m};
            always @* begin
                if (init_done)
                    assert (probe_lp1[e*7 +: 7] == {1'b0, L[e*6 +: 6]} + {1'b0, p1_w});
                if (en && (init_done || restart))
                    assert ({4'd0, probe_lnew[e*6 +: 6]} == gold);
            end
        end
    endgenerate
`endif
endmodule
