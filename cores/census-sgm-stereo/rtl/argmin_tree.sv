// Argmin tree: same structure, carries the index; the LEFT (lower index)
// child wins ties, so the result equals numpy.argmin (lowest d on ties).
module argmin_tree #(
    parameter N = 64,
    parameter W = 8,
    parameter REG_EVERY = 2
) (
    input  wire                  clk,
    input  wire                  ce,
    input  wire [N*W-1:0]        din,
    output wire [$clog2(N)-1:0]  idx,
    output wire [W-1:0]          vmin
);
    localparam LEVELS = $clog2(N);
    localparam IW = (LEVELS < 1) ? 1 : LEVELS;
    localparam NW = W + IW;
    wire [2*N*NW-1:0] node /* verilator split_var */;
    assign node[0 +: NW] = {NW{1'b0}};
    genvar i;
    generate
        for (i = 0; i < N; i = i + 1) begin : leaf
            wire [IW-1:0] ix = i;
            assign node[(N+i)*NW +: NW] = {ix, din[i*W +: W]};
        end
        for (i = 1; i < N; i = i + 1) begin : nd
            localparam integer LVL = $clog2(i + 1) - 1;
            localparam integer HT = LEVELS - LVL;
            wire [NW-1:0] a = node[(2*i)*NW +: NW];
            wire [NW-1:0] b = node[(2*i+1)*NW +: NW];
            // strict '<': on a tie the left child (lower index) is kept
            wire [NW-1:0] mn = (b[W-1:0] < a[W-1:0]) ? b : a;
            if (REG_EVERY > 0 && ((HT % REG_EVERY) == 0 || HT == LEVELS)) begin : r
                reg [NW-1:0] q;
                always @(posedge clk) if (ce) q <= mn;
                assign node[i*NW +: NW] = q;
            end else begin : c
                assign node[i*NW +: NW] = mn;
            end
        end
    endgenerate
    assign vmin = node[NW +: W];
    assign idx  = node[NW + W +: IW];
endmodule
