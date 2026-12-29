// Variant A: broadcast 8 x COLS MAC array (COLS = 8 by default).
//   row r = input lane (activation byte r), column c = output channel.
//   Activation word broadcast to all columns; u8 x s8 product registered;
//   per-column pipelined adder tree (3 registered levels) -> 8 x s20 partial sums.
// Port contract (shared with the future systolic variant):
//   * act_valid/act_in sampled at the clock edge; psum_valid/psum_out appear LAT cycles later.
//   * wl_valid/wl_row/wl_data write one row of the SHADOW weight bank per cycle
//     (byte c of wl_data = weight of output channel c for input lane wl_row).
//   * w_swap copies shadow -> active at the clock edge; an activation sampled at the
//     same edge still uses the OLD active bank; a shadow write at the same edge is
//     not seen by the swap (non-blocking semantics).
//   * pe_active: per-PE "product register holds a valid product" bitmap (debug).
module mac_array_a #(
    parameter int LAT  = 4,
    parameter int COLS = 8      // output-channel columns (design-space sweep: 4 / 8 / 16)
) (
    input  logic         clk,
    input  logic         rst,
    input  logic         ce,
    input  logic         act_valid,
    input  logic [63:0]  act_in,
    input  logic         wl_valid,
    input  logic [2:0]   wl_row,
    input  logic [COLS*8-1:0]  wl_data,
    input  logic         w_swap,
    output logic         psum_valid,
    output logic [COLS*20-1:0] psum_out,
    output logic [COLS*8-1:0]  pe_active
);
    // weights: [(r*COLS+c)*8 +: 8]
    logic [COLS*64-1:0] w_act;
    logic [COLS*64-1:0] w_sh;
    // products: [(c*8+r)*17 +: 17]
    logic [COLS*136-1:0] prod;
    // tree level 1: [(c*4+k)*18 +: 18], level 2: [(c*2+k)*19 +: 19], level 3: [c*20 +: 20]
    logic [COLS*72-1:0] lv1;
    logic [COLS*38-1:0] lv2;
    logic [COLS*20-1:0] lv3;
    logic [2:0]   vpipe;   // valid of prod, lv1, lv2
    logic         v3;

`ifndef SYNTHESIS
    initial begin
        if (LAT != 4) $fatal(1, "mac_array_a: LAT must be 4");
    end
`endif

    genvar r, c, k;
    generate
        for (r = 0; r < 8; r = r + 1) begin : g_wrow
            always_ff @(posedge clk) begin
                if (ce) begin
                    if (w_swap) w_act[r*COLS*8 +: COLS*8] <= w_sh[r*COLS*8 +: COLS*8];
                    if (wl_valid && (wl_row == r[2:0])) w_sh[r*COLS*8 +: COLS*8] <= wl_data;
                end
            end
        end
        for (c = 0; c < COLS; c = c + 1) begin : g_col
            for (r = 0; r < 8; r = r + 1) begin : g_pe
                always_ff @(posedge clk) begin
                    if (ce) prod[(c*8+r)*17 +: 17] <= $signed({1'b0, act_in[r*8 +: 8]}) * $signed(w_act[(r*COLS+c)*8 +: 8]);
                end
            end
            for (k = 0; k < 4; k = k + 1) begin : g_l1
                always_ff @(posedge clk) begin
                    if (ce) lv1[(c*4+k)*18 +: 18] <= $signed(prod[(c*8+2*k)*17 +: 17]) + $signed(prod[(c*8+2*k+1)*17 +: 17]);
                end
            end
            for (k = 0; k < 2; k = k + 1) begin : g_l2
                always_ff @(posedge clk) begin
                    if (ce) lv2[(c*2+k)*19 +: 19] <= $signed(lv1[(c*4+2*k)*18 +: 18]) + $signed(lv1[(c*4+2*k+1)*18 +: 18]);
                end
            end
            always_ff @(posedge clk) begin
                if (ce) lv3[c*20 +: 20] <= $signed(lv2[(c*2)*19 +: 19]) + $signed(lv2[(c*2+1)*19 +: 19]);
            end
        end
    endgenerate

    always_ff @(posedge clk) begin
        if (rst) begin
            vpipe <= 3'b000;
            v3    <= 1'b0;
        end else if (ce) begin
            vpipe <= {vpipe[1:0], act_valid};
            v3    <= vpipe[2];
        end
    end

    assign psum_valid = v3;
    assign psum_out   = lv3;
    assign pe_active  = {(COLS*8){vpipe[0]}};
endmodule
