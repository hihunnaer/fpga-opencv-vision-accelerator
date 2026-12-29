// Heap-ordered minimum tree over N (power of 2) unsigned W-bit values.
// Leaves are node N..2N-1, the root is node 1. A level h (counted from the
// leaves, h = 1 just above them) is registered when REG_EVERY > 0 and
// (h % REG_EVERY == 0 || h == LEVELS). REG_EVERY = 0 gives a combinational tree.
// Latency = (REG_EVERY == 0) ? 0 : ceil(LEVELS / REG_EVERY).
module min_tree #(
    parameter N = 64,
    parameter W = 6,
    parameter REG_EVERY = 0
) (
    input  wire           clk,
    input  wire           ce,
    input  wire [N*W-1:0] din,
    output wire [W-1:0]   dmin
);
    localparam LEVELS = $clog2(N);
    wire [2*N*W-1:0] node /* verilator split_var */;
    assign node[N*W +: N*W] = din;
    assign node[0 +: W] = {W{1'b0}};
    genvar i;
    generate
        for (i = 1; i < N; i = i + 1) begin : nd
            localparam integer LVL = $clog2(i + 1) - 1;
            localparam integer HT = LEVELS - LVL;
            wire [W-1:0] a = node[(2*i)*W +: W];
            wire [W-1:0] b = node[(2*i+1)*W +: W];
            wire [W-1:0] mn = (b < a) ? b : a;
            if (REG_EVERY > 0 && ((HT % REG_EVERY) == 0 || HT == LEVELS)) begin : r
                reg [W-1:0] q;
                always @(posedge clk) if (ce) q <= mn;
                assign node[i*W +: W] = q;
            end else begin : c
                assign node[i*W +: W] = mn;
            end
        end
    endgenerate
    assign dmin = node[W +: W];
endmodule

