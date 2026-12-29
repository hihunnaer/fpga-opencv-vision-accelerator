// bound_s: S = L_TL + L_T + L_TR + L_H fits in 8 bits.
//
// The real sgm_core (D=4, PATHS=4) is instantiated. The four path instances
// (u_tl, u_t, u_tr, hpath.u_h) are replaced by yosys `cutpoint`s, so each path
// output lane is an arbitrary 6-bit value (<= 63) in every cycle - this is exactly
// the guarantee given by bound_h / bound_diag. Checked:
//   * sgm_core's own `ifdef FORMAL` assert: the 10-bit sum has bits [9:8] == 0;
//   * every 8-bit S lane register is <= 252 = 4 x 63 once it has been written.
module bound_s_wrap #(
    parameter D = 4
) (
    input  wire        clk,
    input  wire        ce,
    input  wire        rst,
    input  wire [23:0] cl,
    input  wire [23:0] cr,
    input  wire        live_a,
    input  wire [10:0] x_a,
    input  wire signed [12:0] y_a,
    input  wire [10:0] W,
    input  wire [11:0] H,
    input  wire [5:0]  p1,
    input  wire [5:0]  p2,
    output wire [$clog2(D)-1:0] disp,
    output wire        live_e,
    output wire [10:0] x_e,
    output wire signed [12:0] y_e
);
    sgm_core #(.D(D), .PATHS(4), .AW(5), .MIN_W(16), .WTA_REG_EVERY(2),
               .DIAG_MIN_REG_EVERY(0)) u_core (
        .clk(clk), .ce(ce), .rst(rst), .cl(cl), .cr(cr), .live_a(live_a), .x_a(x_a),
        .y_a(y_a), .W(W), .H(H), .p1(p1), .p2(p2), .disp(disp), .live_e(live_e),
        .x_e(x_e), .y_e(y_e));

    wire [D*8-1:0] probe_S;     // u_core.S (connect -set in the .sby script)
    reg written = 1'b0;
    always @(posedge clk) if (ce) written <= 1'b1;

`ifdef FORMAL
    integer i;
    always @* if (written)
        for (i = 0; i < D; i = i + 1)
`ifdef NEG_S
            assert (probe_S[i*8 +: 8] <= 8'd251);   // sanity mutation: must FAIL (252 reachable)
`else
            assert (probe_S[i*8 +: 8] <= 8'd252);
`endif
`endif
endmodule
