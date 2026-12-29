// sd_conv_dot -- one PE lane of the fold step: N = SIMD*KK int4 x uint8 products followed by a
// pipelined signed binary adder tree (free running, no enable).
//
//   w   : N int4 weights,  term i at w[i*4 +: 4]
//   x   : N uint8 activations, term i at x[i*8 +: 8]
//   out : sum_i w_i*x_i, exact, 12 + clog2(N) bits, LAT = 1 + ceil(clog2(N)/LPS) clocks
// Level 0 = registered products (sd_conv_mul4x8, LUT shift-add unless SD_MUL_DSP).
// Level l (1..L) has ceil(nodes(l-1)/2) adders of width 12+l; a register follows every LPS-th
// level and the last level (at most LPS narrow adds per pipeline stage).
// Every node is its own signal (generate-scope references, no shared flat vector): this keeps
// Icarus event counts linear and Verilator free of false UNOPTFLAT loops.
`default_nettype none
module sd_conv_dot #(
    parameter int N   = 9,
    parameter int LPS = 2,
    parameter int L   = (N > 1) ? $clog2(N) : 0,
    parameter int WO  = 12 + L
) (
    input  wire            clk,
    input  wire [N*4-1:0]  w,
    input  wire [N*8-1:0]  x,
    output wire [WO-1:0]   out
);
    localparam int W0 = 12;

    function automatic integer nodes(input integer n0, input integer l);
        integer i, n;
        begin
            n = n0;
            for (i = 0; i < l; i = i + 1) n = (n + 1) / 2;
            nodes = n;
        end
    endfunction

    genvar l, j;
    generate
        for (l = 0; l <= L; l = l + 1) begin : g_lvl
            localparam int NO  = nodes(N, l);
            localparam int NI  = (l > 0) ? nodes(N, l - 1) : N;
            localparam int WL  = W0 + l;
            localparam bit REG = (l == 0) || ((l % LPS) == 0) || (l == L);
            for (j = 0; j < NO; j = j + 1) begin : g_node
                wire signed [WL-1:0] s;
                wire signed [WL-1:0] v;
                if (l == 0) begin : g_mul
                    sd_conv_mul4x8 u_mul (.w(w[j*4 +: 4]), .x(x[j*8 +: 8]), .p(s));
                end else if (2*j + 1 < NI) begin : g_add
                    assign s = WL'(g_lvl[l-1].g_node[2*j].v) + WL'(g_lvl[l-1].g_node[2*j+1].v);
                end else begin : g_pass
                    assign s = WL'(g_lvl[l-1].g_node[2*j].v);
                end
                if (REG) begin : g_reg
                    reg signed [WL-1:0] r;
                    always @(posedge clk) r <= s;
                    assign v = r;
                end else begin : g_comb
                    assign v = s;
                end
            end
        end
    endgenerate

    assign out = g_lvl[L].g_node[0].v;
endmodule
`default_nettype wire
